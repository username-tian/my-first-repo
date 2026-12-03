# -*- coding: utf-8 -*-
"""沙箱统一执行器（D150）：准入 / 排队 / 超时 / 取消 / 登记 / 清扫 / 恢复 / 对外接口 / 真子进程受限执行。
每例从空的登记与默认限额开始，目录都指到临时目录——不碰真实的 uploads，也不依赖本机是否装了 LibreOffice。"""
import asyncio
import copy
import os
import stat
import sys
import time

import httpx
import jwt
import pytest
import sqlalchemy as sa
from conftest import run_async

from hanhai_server import db, sbox
from hanhai_server.sbox import SandboxBusy


@pytest.fixture(autouse=True)
def fresh(monkeypatch, clean_db, tmp_path):
    sbox._running.clear()
    sbox._waiting.clear()
    sbox._recent.clear()
    sbox._cond = None
    sbox.last_sweep = {}
    _set_limits()
    monkeypatch.setattr(sbox, "UPLOADS", str(tmp_path))
    monkeypatch.setattr(sbox, "SBOX_DIR", str(tmp_path / "sbox"))
    monkeypatch.setattr(sbox, "PREVIEW_DIR", str(tmp_path / "preview"))
    monkeypatch.setattr(sbox, "CODELAB_DIR", str(tmp_path / "codelab"))
    monkeypatch.setattr(sbox, "_disk_at", 0.0)
    monkeypatch.setattr(sbox, "_disk", {})

    async def reset_rows():               # clean_db 不清这两张表：上一例留下的登记行 / 限额会让断言串味
        async with db.async_session() as s:
            for r in (await s.execute(sa.select(db.SandboxJob))).scalars().all():
                await s.delete(r)
            for r in (await s.execute(sa.select(db.Setting).where(db.Setting.key == sbox.SETTING_KEY))).scalars().all():
                await s.delete(r)
            await s.commit()
    run_async(reset_rows())
    return tmp_path


def _set_limits(**over):
    """直接改生效限额（绕过 5 秒缓存与夹取）：嵌套字典深拷贝，别动 DEFAULT_LIMITS。"""
    lim = copy.deepcopy(sbox.DEFAULT_LIMITS)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(lim.get(k), dict):
            lim[k].update(v)
        else:
            lim[k] = v
    sbox._limits = lim
    sbox._limits_at = time.time() + 1e9


# ---------- 限额 ----------

def test_clamp_limits_keeps_defaults_and_clamps_ranges():
    assert sbox._clamp_limits({}) == sbox.DEFAULT_LIMITS
    out = sbox._clamp_limits({"total": 999, "wait_s": 1, "queue_max": -5,
                              "caps": {"render": 0, "convert": 3}, "mem_mb": {"render": 999999},
                              "per_user_running": "x", "preview_cache_gb": 0.5})
    assert out["total"] == 64 and out["wait_s"] == 5 and out["queue_max"] == 0
    assert out["caps"]["render"] == 2 and out["caps"]["convert"] == 3       # 某一类至少 1 个名额，0 不生效
    assert out["mem_mb"]["render"] == 16384 and out["per_user_running"] == 1 and out["preview_cache_gb"] == 0
    assert sbox._clamp_limits("garbage") == sbox.DEFAULT_LIMITS and sbox.DEFAULT_LIMITS["caps"]["render"] == 2


def test_set_limits_round_trips_through_the_database(clean_db):
    async def go():
        merged = await sbox.set_limits({"total": 3, "caps": {"render": 1}})
        assert merged["total"] == 3 and merged["caps"]["render"] == 1 and merged["caps"]["convert"] == 1
        sbox._limits_at = 0.0
        again = await sbox.limits()                                     # 从库里读回来的就是存进去的
        assert again == merged
    run_async(go())


# ---------- 准入与排队 ----------

def test_cap_reached_second_job_waits_then_starts_in_order():
    _set_limits(caps={"render": 1}, total=4)
    j1 = run_async(sbox.reserve("render", "u1", "a"))
    assert j1.status == "running" and sbox.usage()["running"] == 1

    async def go():
        t2 = asyncio.create_task(sbox.reserve("render", "u2", "b"))
        t3 = asyncio.create_task(sbox.reserve("render", "u3", "c"))
        await asyncio.sleep(0.05)
        u = sbox.usage("u3")
        assert (u["running"], u["queued"], u["users"]) == (1, 2, 3) and u["my"] == {"running": 0, "queued": 1, "position": 2}
        assert "owner" not in str(sbox.usage())                       # 给所有用户看的那份不含用户名
        await sbox.finish(j1)
        j2 = await t2                                                 # 先来后到：u2 先拿到名额
        assert j2.status == "running" and j2.queue_wait_ms >= 5       # 真排过队（建登记那几十毫秒也算在等待里，阈值放宽）
        await sbox.finish(j2)                                          # 名额只有一个：u3 要等 u2 结束
        j3 = await t3
        # 排队时长各自从自己的登记时刻算起，后来者未必等得更久（它登记得晚）；钉住的是开跑的先后
        assert j3.status == "running" and j3.queue_wait_ms >= 5 and j3.started >= j2.started
        assert sbox.usage()["running"] == 1 and sbox.usage()["queued"] == 0
        await sbox.finish(j3, ok=False, reason="退出码 1")
    run_async(go())
    assert sbox.usage()["running"] == 0


def test_submit_then_admit_exposes_queue_position_and_can_be_withdrawn():
    """两步写法（D151 沙箱并发验证后改）：submit() 拿到的登记在排队期间就能答「排第几位」；排队中被收尾
    （调用方建任务失败）→ admitted() 抛 SandboxBusy、名额不占。此前 reserve() 排队期间不返回，下载接口
    对排队中的任务只能说「仍在生成中」。"""
    _set_limits(caps={"render": 1})
    j1 = run_async(sbox.submit("render", "u1", "a"))
    assert j1.status == "running" and j1.queue_wait_ms == 0
    j2 = run_async(sbox.submit("render", "u2", "b"))
    assert j2.status == "queued" and sbox.position(j2) == 1 and sbox.usage("u2")["my"]["position"] == 1

    async def go():
        await sbox.finish(j2, ok=False, reason="任务建档失败")          # 还在排队就收尾
        assert sbox.usage()["queued"] == 0 and j2.status == "failed"
        with pytest.raises(SandboxBusy) as ei:
            await sbox.admitted(j2)
        assert "任务建档失败" in str(ei.value)
        await sbox.finish(j1)
        j3 = await sbox.submit("render", "u3", "c")                    # 名额已收回：下一个照常开跑
        assert j3.status == "running" and sbox.usage()["running"] == 1
        await sbox.finish(j3)
    run_async(go())
    assert sbox.usage()["running"] == 0


def test_total_cap_and_per_kind_cap_are_both_enforced():
    _set_limits(caps={"render": 4, "convert": 4}, total=2)
    a = run_async(sbox.reserve("render", "u1"))
    b = run_async(sbox.reserve("convert", "u2"))
    assert a.status == b.status == "running"

    async def go():
        t = asyncio.create_task(sbox.reserve("script", "u3"))
        await asyncio.sleep(0.05)
        assert sbox.usage()["queued"] == 1                            # 总数硬顶 2：第三份只能排队
        await sbox.finish(a)
        j = await t
        assert j.status == "running"
        await sbox.finish(b)
        await sbox.finish(j)
    run_async(go())


def test_one_user_runs_one_at_a_time_but_can_queue():
    _set_limits(caps={"render": 3}, per_user_running=1)
    j1 = run_async(sbox.reserve("render", "u1"))

    async def go():
        t = asyncio.create_task(sbox.reserve("render", "u1"))
        await asyncio.sleep(0.05)
        assert sbox.usage("u1")["my"] == {"running": 1, "queued": 1, "position": 1}
        await sbox.finish(j1)
        assert (await t).status == "running"
    run_async(go())


def test_queue_full_and_too_many_per_user_reject_immediately():
    _set_limits(caps={"render": 1}, per_user_queued=1, queue_max=2)
    run_async(sbox.reserve("render", "u1"))

    async def go():
        waiting = [asyncio.create_task(sbox.reserve("render", o)) for o in ("u2", "u3")]
        await asyncio.sleep(0.05)
        with pytest.raises(SandboxBusy) as e1:                        # 队列已满（2 个在排）
            await sbox.reserve("render", "u4")
        assert e1.value.retry_after == 30 and "排队已满" in str(e1.value)
        _set_limits(caps={"render": 1}, per_user_queued=1, queue_max=10)
        with pytest.raises(SandboxBusy) as e2:                        # 同一人第二次排队
            await sbox.reserve("render", "u2")
        assert "太多" in str(e2.value)
        for t in waiting:
            t.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)
    run_async(go())
    assert sbox._waiting == []


def test_wait_timeout_expires_the_job():
    _set_limits(caps={"render": 1}, wait_s=0.15)
    j1 = run_async(sbox.reserve("render", "u1"))

    async def go():
        t0 = time.time()
        with pytest.raises(SandboxBusy) as e:
            await sbox.reserve("render", "u2")
        assert e.value.retry_after == 60 and "超时" in str(e.value) and time.time() - t0 >= 0.1
        async with db.async_session() as s:
            rows = (await s.execute(sa.select(db.SandboxJob).order_by(db.SandboxJob.id))).scalars().all()
        assert [r.status for r in rows] == ["running", "expired"] and "排队超时" in rows[1].reason
        await sbox.finish(j1)
    run_async(go())
    assert sbox._waiting == [] and len(sbox._recent) == 2


def test_cancel_while_waiting_leaves_no_ghost_in_queue():
    j1 = run_async(sbox.reserve("render", "u1"))

    async def go():
        _set_limits(caps={"render": 1}, wait_s=60)
        t = asyncio.create_task(sbox.reserve("render", "u2"))
        await asyncio.sleep(0.05)
        assert sbox.usage()["queued"] == 1
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        assert sbox.usage()["queued"] == 0
        async with db.async_session() as s:
            rows = (await s.execute(sa.select(db.SandboxJob).order_by(db.SandboxJob.id))).scalars().all()
        assert rows[1].status == "cancelled"
        await sbox.finish(j1)
    run_async(go())


def test_peek_tells_immediate_queued_or_reject():
    _set_limits(caps={"render": 1}, per_user_queued=1, queue_max=2)
    assert sbox.peek("render", "u1") == {"busy": False, "reject": False, "position": 0, "retry_after": 0, "msg": ""}
    run_async(sbox.reserve("render", "u1"))
    pk = sbox.peek("render", "u2")
    assert pk["busy"] and not pk["reject"] and pk["position"] == 1 and "排第 1 位" in pk["msg"]
    assert sbox.peek("render", "u1")["reject"] is False            # 本人在跑：还能再排 1 个
    _set_limits(caps={"render": 1}, per_user_queued=0)
    assert sbox.peek("render", "u2")["reject"] and "太多" in sbox.peek("render", "u2")["msg"]
    assert sbox.brief("u1") == {"running": 1, "cap": 5, "queued": 0, "my": {"running": 1, "queued": 0, "position": 0}}


# ---------- track()：自带执行器的调用方 ----------

def test_track_records_outcome_and_failure():
    async def go():
        async with sbox.track("codelab", "u1", "x.py") as j:
            assert j.status == "running" and sbox.usage()["by_kind"]["running"]["codelab"] == 1
            j.ok, j.reason, j.elapsed_ms = False, "超时强杀", 30000
        assert j.status == "failed" and j.reason == "超时强杀"
        with pytest.raises(RuntimeError):
            async with sbox.track("codelab", "u1", "y.py") as j2:
                raise RuntimeError("boom")
        assert j2.status == "failed" and j2.reason.startswith("RuntimeError")
        async with sbox.track("codelab", "u1", "z.py") as j3:
            pass
        assert j3.status == "done"
        assert sbox.usage()["running"] == 0
    run_async(go())


# ---------- 真子进程：环境净化 / stdin / 限额 / 内存峰值 ----------

def test_run_limited_subprocess_with_stdin(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()

    async def go():
        r = await sbox.run("script", "u1", "echo", [sys.executable, "-c",
                                                    "import os, sys; print(sys.stdin.read().upper()); "
                                                    "print('HANHAI_JWT_SECRET' in os.environ)"],
                           str(ws), stdin=b"hi")
        assert r["exit"] == 0, r
        assert r["stdout"].split() == ["HI", "False"], r      # stdin 喂到了；环境净化：不带服务进程的密钥
        assert r["queue_wait_ms"] == 0 and r["job_id"] > 0 and r["killed"] is False   # 装得下：没有排队
        assert r["limits"]["mem_mb"] == sbox.DEFAULT_LIMITS["mem_mb"]["script"]
        assert r["peak_mb"] is None or r["peak_mb"] > 0
        bad = await sbox.run("script", "u1", "fail", [sys.executable, "-c", "import sys; sys.exit(3)"], str(ws))
        assert bad["exit"] == 3
        async with db.async_session() as s:
            rows = (await s.execute(sa.select(db.SandboxJob).order_by(db.SandboxJob.id))).scalars().all()
        assert [(r.status, r.reason) for r in rows] == [("done", ""), ("failed", "退出码 3")]
        assert rows[0].kind == "script" and rows[0].owner == "u1" and rows[0].label == "echo"
    run_async(go())


def test_run_limited_kills_on_timeout(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    _set_limits(ttl_s={"script": 1})

    async def go():
        t0 = time.time()
        r = await sbox.run("script", "u1", "loop", [sys.executable, "-c", "import time; time.sleep(30)"], str(ws))
        assert r["killed"] is True and r["exit"] == -9 and time.time() - t0 < 10, r
        async with db.async_session() as s:
            row = (await s.execute(sa.select(db.SandboxJob))).scalars().first()
        assert row.status == "failed" and row.reason == "超时强杀"
    run_async(go())


def test_render_job_runs_through_sbox_and_records_peak_memory():
    """对话出稿的真实链路：sandbox._run_job → sbox（登记 / 准入 / 受限执行）→ 渲染 worker → 产物入库。
    这里量的是真渲染进程的内存峰值（Windows Job 的 PeakJobMemoryUsed）——默认限额按它定。"""
    from hanhai_server import sandbox

    async def seed():
        async with db.async_session() as s:
            j = db.DocJob(job_type="chatdoc", input_name="内存实测", owner="u1", status="running", created_at="t")
            s.add(j)
            await s.commit()
            return j.id
    jid = run_async(seed())
    content = "# 差旅管理办法\n\n" + "\n".join(f"第{i}条 员工出差住宿费实行限额报销，一线城市每人每天六百元。" for i in range(120))
    run_async(sandbox._run_job(jid, "chatdoc", "内存实测", "u1",
                               extra={"content": content, "fmt": "docx", "toc": False, "style": {}, "wm": True}))

    async def check():
        async with db.async_session() as s:
            return await s.get(db.DocJob, jid)
    j = run_async(check())
    assert j.status == "done", j.artifact
    assert j.artifact and os.path.isfile(j.artifact) and os.path.getsize(j.artifact) > 2000
    row = run_async(db.sandbox_jobs_latest())
    print(f"\n[渲染任务内存峰值] peak_mb={row[2]} elapsed_ms={row[3]}")     # 给定默认限额用：看真渲染进程占多少
    # 内存峰值只有 Windows 的 Job Object 量得到（PeakJobMemoryUsed）；Linux 受限模式没有对应读数，
    # run_limited 返回 peak_mb=None、登记为 0——那里只断言耗时与状态，不断言峰值（12-03 CI 转绿时补，Linux 上此前必红）
    peak_ok = row[2] > 0 if sys.platform == "win32" else row[2] >= 0
    assert row[:2] == ("render", "done") and peak_ok and row[3] > 0, row      # 内存峰值（Windows）与耗时都记上了
    assert not os.path.isdir(sbox.SBOX_DIR) or not os.listdir(sbox.SBOX_DIR)     # 工作目录用完即删
    os.remove(j.artifact)

    async def cleanup():                           # 任务通知 / 文档任务行：clean_db 不清这两张表，自己收尾
        async with db.async_session() as s:
            row = await s.get(db.DocJob, jid)
            if row is not None:
                await s.delete(row)
            await s.commit()
        return await db.notifications_delete_for("u1")
    assert run_async(cleanup()) == 1


# ---------- 清扫与恢复 ----------

def _touch(path, age_s):
    """把文件 / 目录的访问与修改时间拨回去 age_s 秒。"""
    t = time.time() - age_s
    os.utime(path, (t, t))


def test_sweep_removes_orphans_keeps_live_trims_preview(tmp_path):
    live = run_async(sbox.reserve("render", "u1"))
    live_dir = sbox.workdir(live)
    orphan = os.path.join(sbox.SBOX_DIR, "999001")
    os.makedirs(orphan)
    _touch(orphan, 3 * 3600)
    fresh_dir = os.path.join(sbox.SBOX_DIR, "999002")              # 不满 1 小时的孤儿：先留着
    os.makedirs(fresh_dir)
    os.makedirs(sbox.PREVIEW_DIR)
    sizes = {"old.pdf": 600, "mid.pdf": 600, "new.pdf": 600}
    for i, (n, sz) in enumerate(sizes.items()):
        p = os.path.join(sbox.PREVIEW_DIR, n)
        open(p, "wb").write(b"x" * sz)
        _touch(p, 3600 * (3 - i))                                   # old 最久未访问
    old_tmp = os.path.join(sbox.CODELAB_DIR, "u1", "_lab_tmp", "cache.bin")
    os.makedirs(os.path.dirname(old_tmp))
    open(old_tmp, "wb").write(b"x")
    _touch(old_tmp, 100 * 3600)
    new_tmp = os.path.join(sbox.CODELAB_DIR, "u1", "_lab_tmp", "keep.bin")
    open(new_tmp, "wb").write(b"x")
    keep_src = os.path.join(sbox.CODELAB_DIR, "u1", "main.py")     # 工作区里的用户文件：永不清
    open(keep_src, "w").write("print(1)")
    _touch(keep_src, 1000 * 3600)
    arti = os.path.join(sbox.UPLOADS, "job1_x.docx")                # 产物：永不清
    open(arti, "wb").write(b"PK")
    _touch(arti, 1000 * 3600)

    async def go():
        # 预览缓存上限设成 1e-6 GB（1000 字节）：三份共 1800 字节超出，从最久未访问的开始删到 ≤ 900 为止
        _set_limits(preview_cache_gb=1e-6, workdir_ttl_min=60)
        return await sbox.sweep()
    rep = run_async(go())
    assert not os.path.exists(orphan) and os.path.exists(live_dir) and os.path.exists(fresh_dir)
    assert rep["workdirs"] == 1 and rep["codelab_tmp"] == 1 and rep["errors"] == 0
    assert rep["preview_files"] == 2 and not os.path.exists(os.path.join(sbox.PREVIEW_DIR, "old.pdf")) \
        and not os.path.exists(os.path.join(sbox.PREVIEW_DIR, "mid.pdf")) and os.path.exists(os.path.join(sbox.PREVIEW_DIR, "new.pdf"))
    assert os.path.exists(new_tmp) and os.path.exists(keep_src) and os.path.exists(arti)
    assert sbox.last_sweep is rep and sbox.disk_usage()["artifacts"] == 2
    run_async(sbox.finish(live))


def test_discard_workdir_removes_read_only_directories(tmp_path):
    """Windows 给重定向 USERPROFILE 下的 Documents 打只读属性（LibreOffice 起来时系统建的），普通 rmtree 删不掉——
    12-02 隔离实例实测每次转换都留下 <任务号>/_lab_home/Documents，定时清扫同样删不动，工作目录只增不减。"""
    d = tmp_path / "sbox" / "7"
    doc = d / "_lab_home" / "Documents"
    doc.mkdir(parents=True)
    (d / "out.pdf").write_bytes(b"%PDF")
    os.chmod(doc, stat.S_IREAD)
    assert run_async(sbox.discard_workdir(str(d))) is True and not d.exists()
    assert run_async(sbox.discard_workdir(str(d))) is True            # 已不存在：静默成功
    sbox._remove(str(tmp_path / "nope"), {"errors": 0}, "workdirs")   # 不存在的路径：不抛


def test_recover_marks_stale_rows_and_clears_workdirs(tmp_path):
    async def seed():
        async with db.async_session() as s:
            s.add_all([db.SandboxJob(kind="render", owner="u1", status="running", created_at="t"),
                       db.SandboxJob(kind="convert", owner="u2", status="queued", created_at="t"),
                       db.SandboxJob(kind="render", owner="u3", status="done", created_at="t")])
            await s.commit()
    run_async(seed())
    os.makedirs(os.path.join(sbox.SBOX_DIR, "1"))
    assert run_async(sbox.recover()) == 2

    async def check():
        async with db.async_session() as s:
            rows = (await s.execute(sa.select(db.SandboxJob).order_by(db.SandboxJob.id))).scalars().all()
        return [(r.status, r.reason) for r in rows]
    assert run_async(check()) == [("failed", "服务重启，任务未完成"), ("failed", "服务重启，任务未完成"), ("done", "")]
    assert os.listdir(sbox.SBOX_DIR) == []


# ---------- 对外接口 ----------

@pytest.fixture
def api(clean_db):
    from hanhai_server.main import app
    from hanhai_server.auth import JWT_SECRET, _thash
    import secrets
    now = int(time.time())
    toks = {}

    async def seed():
        async with db.async_session() as s:
            for name, role in (("u1", "user"), ("s1", "sys")):
                s.add(db.User(username=name, display_name=name, role=role, pwd="x", status="active"))
                tok = jwt.encode({"sub": name, "role": role, "iat": now * 1000, "exp": now + 3600,
                                  "jti": secrets.token_hex(4)}, JWT_SECRET, algorithm="HS256")
                s.add(db.LoginSession(username=name, token_hash=_thash(tok), iat=now * 1000, exp=now + 3600))
                toks[name] = tok
            await s.commit()
    run_async(seed())
    return app, toks


def _call(app, tok, method, path, body=None):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            return await c.request(method, path, json=body, headers={"Authorization": "Bearer " + tok} if tok else {})
    return run_async(go())


def test_endpoints_require_login_and_sys_for_admin_view(api):
    app, t = api
    assert _call(app, "", "GET", "/api/sandbox/usage").status_code == 401
    r = _call(app, t["u1"], "GET", "/api/sandbox/usage")
    assert r.status_code == 200 and set(r.json()) >= {"running", "queued", "users", "by_kind", "my", "total_cap"}
    assert _call(app, t["u1"], "GET", "/api/sys/sandbox").status_code == 403
    assert _call(app, t["u1"], "POST", "/api/sys/sandbox-limits", {"patch": {"total": 1}}).status_code == 403
    assert _call(app, t["u1"], "POST", "/api/sys/sandbox/sweep").status_code == 403
    r = _call(app, t["s1"], "GET", "/api/sys/sandbox")
    assert r.status_code == 200 and set(r.json()) >= {"limits", "default_limits", "running_jobs", "waiting_jobs",
                                                       "disk", "last_sweep", "isolation", "converters", "kinds"}
    r = _call(app, t["s1"], "POST", "/api/sys/sandbox-limits", {"patch": {"total": 2, "caps": {"render": 1}}})
    assert r.status_code == 200 and r.json()["limits"]["total"] == 2 and r.json()["limits"]["caps"]["render"] == 1
    sbox._limits_at = 0.0
    assert _call(app, t["u1"], "GET", "/api/sandbox/usage").json()["total_cap"] == 2     # 下一轮即生效
    r = _call(app, t["s1"], "POST", "/api/sys/sandbox/sweep")
    assert r.status_code == 200 and r.json()["ok"] and "workdirs" in r.json()["report"]

    async def audited():
        async with db.async_session() as s:
            return (await s.execute(sa.text("select action from audit_logs order by id"))).scalars().all()
    assert run_async(audited()) == ["sbox_limits_set", "sbox_sweep"]


def test_spawn_or_429_turns_sandbox_busy_into_retry_after():
    """转文档 / 转 PPT 接口被沙箱拒绝（队列满 / 这个人提交太多）时回 429 + Retry-After，而不是 500。"""
    from fastapi import HTTPException
    from hanhai_server.routers import chat

    async def fine():
        return {"id": 7, "queue_pos": 2}

    async def rejected():
        raise SandboxBusy("你提交给沙箱的任务太多：请等前面的任务结束再提交", 30)

    async def go():
        assert await chat._spawn_or_429(fine()) == {"id": 7, "queue_pos": 2}
        with pytest.raises(HTTPException) as ei:
            await chat._spawn_or_429(rejected())
        return ei.value
    e = run_async(go())
    assert e.status_code == 429 and e.detail.startswith("你提交给沙箱的任务太多") and e.headers == {"Retry-After": "30"}
