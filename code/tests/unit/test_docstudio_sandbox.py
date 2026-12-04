# -*- coding: utf-8 -*-
"""按源渲染（job_type = docstudio，D164）的沙箱链路回归：sandbox.spawn_docstudio 建任务这一侧 + worker 分派 + 环境。

钉住：
- spawn_docstudio：按格式选沙箱任务类（docx / pdf → convert，pptx / xlsx → render，与按规格出稿同口径）、源随任务号落盘
  可按任务号取回、下发给 worker 的是同一份源 + 水印开关、返回 {"id", "name", "ext", "queue_pos"}；
  格式不认识抛 ValueError 且不占沙箱名额；沙箱拒绝（SandboxBusy）原样向上抛、不建任务；
- worker 分派（假引擎登记进渲染层登记表，进程内 runpy 跑 worker 源码）：产物生成——源 → 渲染层的参数原样
  （标题 / 模板 / 选项 + 平台解析的水印开关 + 任务所有者），产物名 job<任务号>_<名字>.<格式>，暂存目录与引擎留下的
  中间文件不残留；引擎回的告警只记条数，原文不进日志；
- worker 失败：引擎抛 RenderError（含「本机没有安装文档转换组件 pandoc」）/ 引擎自己出 bug / 回报成功却没有文件
  → 非 0 退出 + stderr 末行是给用户的中文原因 + stdout 不报产物 + 不留半截文件；
- worker 真子进程（-P、净化后的环境）：渲染层按占位包加载得进来，失败原因同样是中文；
- sandbox._run_job 走真子进程：失败原因（中文）落进任务失败通知，工作目录用完即删；
- 环境：worker_env(pandoc=True) 与 chatspec 用的是同一份白名单，只多出 pandoc 目录（目录不存在就什么都不加），
  不含任何 HANHAI_* 变量，也不透传服务进程环境里的 pandoc 线索。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docstudio_sandbox.py -p no:cacheprovider -q -W ignore
"""
import asyncio
import copy
import importlib
import io
import json
import os
import runpy
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

import docstudio_fake_engine
from conftest import run_async
from hanhai_server import codesandbox, db, sandbox, sbox
from hanhai_server.docstudio.render import base as ds_base

# 渲染层子模块要经 importlib 取：docstudio/__init__ 把同名的 render 函数再导出到了包上，
# `from hanhai_server.docstudio import render` 拿到的是那个函数，不是子模块
ds_render = importlib.import_module("hanhai_server.docstudio.render")

OWNER = "ds_unit"
SRC = {"format": "docx", "title": "差旅制度", "template": "gongwen", "markdown": "# 差旅制度\n\n## 一、总则\n\n正文。",
       "options": {"toc": True}, "meta": {"version": 1}}
PRODUCT_EXTS = (".docx", ".pdf", ".pptx", ".xlsx")
# sandbox.py 的 D164 部分还没落盘时整文件跳过：分批落盘的中间态不把单测套件刷红（落盘之后这条恒为假，用例照常跑）
pytestmark = pytest.mark.skipif(not hasattr(sandbox, "spawn_docstudio"),
                                reason="sandbox.py 的 D164 部分（spawn_docstudio / 源存取 / worker docstudio 分派）还没落盘")


async def _reset_rows():
    """clean_db 不清这几张表：上一例留下的沙箱登记行 / 任务行 / 通知会让断言串味，开头结尾各清一次。"""
    async with db.async_session() as s:
        for r in (await s.execute(sa.select(db.SandboxJob))).scalars().all():
            await s.delete(r)
        for r in (await s.execute(sa.select(db.DocJob).where(db.DocJob.owner == OWNER))).scalars().all():
            await s.delete(r)
        for r in (await s.execute(sa.select(db.Notification).where(db.Notification.username == OWNER))).scalars().all():
            await s.delete(r)
        await s.commit()


@pytest.fixture(autouse=True)
def isolated(monkeypatch, clean_db, tmp_path):
    """沙箱登记与各目录全部指向临时目录（不碰仓库的 uploads）。"""
    sbox._running.clear()
    sbox._waiting.clear()
    sbox._recent.clear()
    sbox._cond = None
    sbox._limits = copy.deepcopy(sbox.DEFAULT_LIMITS)
    sbox._limits_at = time.time() + 1e9
    for name, rel in (("UPLOADS", "artifacts"), ("SBOX_DIR", "sbox"), ("PREVIEW_DIR", "preview"), ("CODELAB_DIR", "codelab")):
        monkeypatch.setattr(sbox, name, str(tmp_path / rel))
    monkeypatch.setattr(sbox, "_disk_at", 0.0)
    monkeypatch.setattr(sbox, "_disk", {})
    monkeypatch.setattr(sandbox, "UPLOADS", str(tmp_path / "artifacts"))
    monkeypatch.setattr(sandbox, "SPEC_DIR", str(tmp_path / "specs"))
    monkeypatch.setattr(sandbox, "SOURCE_DIR", str(tmp_path / "sources"))
    os.makedirs(sandbox.UPLOADS, exist_ok=True)
    run_async(_reset_rows())
    yield tmp_path
    run_async(_reset_rows())


@pytest.fixture
def fake_engine():
    """把测试引擎登记进渲染层登记表（docx / pdf），测完把登记表与引擎实例缓存原样还原。"""
    reg, inst = dict(ds_base._REGISTRY), dict(ds_base._INSTANCES)
    mod = docstudio_fake_engine
    mod.FAIL, mod.VANISH, mod.CALLS = "", False, []
    target = f"{mod.__name__}:Fake"
    ds_render.register("docx", target)
    ds_render.register("pdf", target)
    yield mod
    mod.FAIL, mod.VANISH, mod.CALLS = "", False, []
    ds_base._REGISTRY.clear()
    ds_base._REGISTRY.update(reg)
    ds_base._INSTANCES.clear()
    ds_base._INSTANCES.update(inst)


def _jobs():
    async def go():
        async with db.async_session() as s:
            return (await s.execute(sa.select(db.DocJob).order_by(db.DocJob.id))).scalars().all()
    return run_async(go())


# ---------- sandbox.spawn_docstudio：建任务这一侧 ----------

def test_spawn_docstudio_saves_the_source_and_picks_the_sandbox_kind(monkeypatch):
    reserved, seen, out = [], {}, {}

    async def _reserve(owner, label, kind="render"):
        reserved.append(kind)
        return SimpleNamespace(kind=kind, owner=owner)
    monkeypatch.setattr(sandbox, "_reserve_slot", _reserve)
    monkeypatch.setattr(sbox, "position", lambda sj: 0)

    async def _run(job_id, job_type, input_name, owner, extra=None, sjob=None):
        seen[job_id] = (job_type, owner, extra)
        async with db.async_session() as s:
            j = await s.get(db.DocJob, job_id)
            j.status = "done"
            await s.commit()
    monkeypatch.setattr(sandbox, "_run_job", _run)

    async def _go():
        for fmt in ("docx", "pdf", "pptx", "xlsx"):
            out[fmt] = await sandbox.spawn_docstudio(OWNER, "稿", {**SRC, "format": fmt}, wm=(fmt != "pptx"))
            await asyncio.sleep(0)                                    # 让后台任务跑起来（它读 extra）
        await asyncio.gather(*list(sandbox._bg_tasks), return_exceptions=True)   # 等四个后台任务收尾

    sandbox._PENDING.clear()
    try:
        run_async(_go())
        assert reserved == ["convert", "convert", "render", "render"]   # Word / PDF 走 convert 类，与按规格出稿同口径
        for fmt, job in out.items():
            assert set(job) == {"id", "name", "ext", "queue_pos"}
            assert job["name"] == "稿" and job["ext"] == fmt and job["queue_pos"] == 0
            src = {**SRC, "format": fmt}
            assert sandbox.load_source(job["id"]) == src               # 源随任务号落盘，下一轮动作按任务号取回
            assert seen[job["id"]] == ("docstudio", OWNER, {"source": src, "wm": fmt != "pptx"})
        rows = _jobs()
        assert [(r.job_type, r.owner, r.input_name) for r in rows] == [("docstudio", OWNER, "稿")] * 4
        assert all(r.status == "done" for r in rows)
        assert sandbox.JOB_TYPES["docstudio"]                          # _run_job 的任务通知按它取名字
        with pytest.raises(ValueError, match="不认识"):
            run_async(sandbox.spawn_docstudio(OWNER, "稿", {**SRC, "format": "rtf"}))
        assert reserved == ["convert", "convert", "render", "render"]  # 格式不认识：不占沙箱名额、不建任务
        assert len(_jobs()) == 4
    finally:
        sandbox._PENDING.clear()


def test_spawn_docstudio_propagates_sandbox_busy_without_creating_a_job(monkeypatch):
    async def _busy(owner, label, kind="render"):
        raise sbox.SandboxBusy("沙箱正忙", retry_after=7)
    monkeypatch.setattr(sandbox, "_reserve_slot", _busy)
    with pytest.raises(sbox.SandboxBusy) as e:
        run_async(sandbox.spawn_docstudio(OWNER, "稿", SRC))
    assert e.value.retry_after == 7 and _jobs() == []


# ---------- worker 的 docstudio 分派 ----------

def _params(source, job_id=920001, name="差旅制度", wm=True):
    """与 sandbox._run_job 下发给 worker 的任务参数同形（docstudio 分支只认 extra.source 与 extra.wm）。"""
    return {"job_id": job_id, "job_type": "docstudio", "input_name": name, "owner": "unit",
            "job_names": {"docstudio": sandbox.JOB_TYPES["docstudio"]}, "font": "",
            "extra": {"source": source, "wm": wm}}


def _run_inline(monkeypatch, capsys, workdir, params):
    """进程内跑 worker 源码（runpy，走真分派）。返回 (退出码或 None, stdout 最后一行, stderr)——
    worker 失败时以非 0 码退出（SystemExit 在这里接住，不往外抛）。"""
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(params, ensure_ascii=False)))
    monkeypatch.chdir(workdir)
    code = None
    try:
        runpy.run_path(sandbox.worker_command()[2], run_name="__main__")
    except SystemExit as e:
        code = e.code
    got = capsys.readouterr()
    return code, got.out.strip(), got.err


def _files(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and not p.name.startswith("_lab"))


def test_worker_docstudio_renders_through_the_registered_engine(fake_engine, monkeypatch, capsys, isolated):
    src = {**SRC, "options": {"toc": True, "wm": True, "pages_hint": 12}}
    code, out, err = _run_inline(monkeypatch, capsys, isolated, _params(src))
    assert code is None and out == "job920001_差旅制度.docx" and (isolated / out).is_file()
    got = json.loads((isolated / out).read_text(encoding="utf-8"))     # 假引擎的产物 = 它收到的参数
    assert got["markdown"] == src["markdown"] and got["title"] == "差旅制度" and got["template"] == "gongwen"
    assert got["options"] == {"toc": True, "pages_hint": 12, "wm": True, "owner": "unit"}   # 源的选项 + 水印开关 + 任务所有者
    assert got["style_params"] is None
    assert os.path.dirname(os.path.abspath(got["out_path"])) == str((isolated / "_ds_out").resolve())   # 在暂存目录里渲染
    assert _files(isolated) == [out]                                   # 暂存目录（含引擎留下的中间文件）已清，只剩产物
    assert "docstudio(docx) 引擎 fake · 页数 3 · 告警 2" in err and "第一条告警" not in err   # 返回值只记统计，告警原文不进日志


def test_worker_passes_the_watermark_switch_from_the_platform(fake_engine, monkeypatch, capsys, isolated):
    code, out, _err = _run_inline(monkeypatch, capsys, isolated,
                                  _params({**SRC, "options": {"toc": True, "wm": True}}, wm=False))
    assert code is None
    got = json.loads((isolated / out).read_text(encoding="utf-8"))
    assert got["options"] == {"toc": True, "wm": False, "owner": "unit"}   # 水印以平台按策略解析后下发的为准，不认源里的 wm


def test_worker_passes_the_platform_soffice_through(fake_engine, monkeypatch, capsys, isolated):
    """平台探测的 LibreOffice（docx / pdf 的页码回填与转换降级用）经 extra.soffice 进渲染层的 options；
    没探测到（CI / 没装）就没有这个键。"""
    p = _params(SRC)
    p["extra"]["soffice"] = r"C:\Program Files\LibreOffice\program\soffice.exe"
    code, out, _err = _run_inline(monkeypatch, capsys, isolated, p)
    assert code is None
    got = json.loads((isolated / out).read_text(encoding="utf-8"))
    assert got["options"].get("soffice") == r"C:\Program Files\LibreOffice\program\soffice.exe"


@pytest.mark.parametrize("fail", ["本机没有安装文档转换组件 pandoc", "模板文件读不出来"])
def test_worker_failure_exits_with_a_chinese_reason_and_leaves_no_half_file(fake_engine, monkeypatch, capsys, isolated, fail):
    fake_engine.FAIL = fail                                            # 引擎写了半截文件后抛 RenderError
    code, out, err = _run_inline(monkeypatch, capsys, isolated, _params(SRC))
    assert code not in (0, None) and out == ""                         # stdout 留给产物名：失败时不报产物
    assert err.strip().splitlines()[-1] == f"出稿失败：{fail}"          # 末行 = 给用户的中文原因（任务通知取这一行）
    assert "fake engine told to fail" in err                          # 技术原因在它前面，便于排查
    assert _files(isolated) == [] and not (isolated / "_ds_out").exists()


def test_worker_reports_success_without_a_file_as_failure(fake_engine, monkeypatch, capsys, isolated):
    fake_engine.VANISH = True                                          # 引擎回报成功却没有留下文件
    code, out, err = _run_inline(monkeypatch, capsys, isolated, _params(SRC))
    assert code not in (0, None) and out == ""
    assert err.strip().splitlines()[-1] == "出稿失败：文件没能生成，请稍后重试或换一种格式"
    assert _files(isolated) == []


def test_worker_wraps_engine_bugs_and_renders_nothing(fake_engine, monkeypatch, capsys, isolated):
    def _boom(*a, **k):
        raise RuntimeError("引擎内部出错")
    monkeypatch.setattr(ds_render, "render", _boom)                   # 绕过 base.render 的收口：渲染层自己出的 bug
    code, out, err = _run_inline(monkeypatch, capsys, isolated, _params(SRC))
    assert code not in (0, None) and out == ""
    assert err.strip().splitlines()[-1] == "出稿失败：出稿没能完成（RuntimeError），请稍后重试或换一种格式"
    assert "RuntimeError" in err and "引擎内部出错" in err             # 技术原因在前面
    assert _files(isolated) == []


def test_worker_subprocess_loads_the_render_layer_and_fails_in_chinese(isolated):
    """真子进程（-P、净化后的环境）：渲染层按占位包加载得进来——加载不进来报的会是「组件没有加载成功」。
    这里故意给一份空白的源：渲染层在任何引擎之前就判「没有可渲染的内容」，不依赖本机装没装 pandoc / 排版引擎。"""
    wd = isolated / "wd"
    wd.mkdir()
    p = subprocess.run(sandbox.worker_command(), cwd=wd, env=sandbox.worker_env(str(wd), pandoc=True),
                       input=json.dumps(_params({**SRC, "markdown": "   "})).encode("utf-8"),
                       capture_output=True, timeout=180)
    err = p.stderr.decode("utf-8", "replace")
    assert p.returncode != 0 and p.stdout.decode("utf-8", "replace").strip() == "", err[-600:]
    assert err.strip().splitlines()[-1] == "出稿失败：没有可渲染的内容", err[-600:]
    assert not [x for x in wd.iterdir() if x.suffix in PRODUCT_EXTS]


def test_run_job_puts_the_chinese_reason_on_the_failed_job(isolated):
    """sandbox._run_job 走真子进程（登记 / 准入 / 受限执行 / 回收）：worker 失败 → 任务 failed、通知里是中文原因。"""
    async def seed():
        async with db.async_session() as s:
            j = db.DocJob(job_type="docstudio", input_name="空稿", owner=OWNER, status="running", created_at="t")
            s.add(j)
            await s.commit()
            return j.id
    jid = run_async(seed())
    run_async(sandbox._run_job(jid, "docstudio", "空稿", OWNER, extra={"source": {**SRC, "markdown": " "}, "wm": True}))

    async def check():
        async with db.async_session() as s:
            j = await s.get(db.DocJob, jid)
            notes = (await s.execute(sa.select(db.Notification).where(db.Notification.username == OWNER))).scalars().all()
            return j.status, j.artifact, sorted(f"{n.title} {n.body}" for n in notes)
    status, artifact, notes = run_async(check())
    assert status == "failed" and artifact == ""
    assert notes == [f"任务失败 空稿 {sandbox.JOB_TYPES['docstudio']}（出稿失败：没有可渲染的内容）"]
    assert jid not in sandbox._PENDING
    assert not os.path.isdir(sbox.SBOX_DIR) or not os.listdir(sbox.SBOX_DIR)   # 工作目录用完即删


# ---------- 环境：与 chatspec 同一份白名单，只多 pandoc 目录 ----------

def test_worker_env_is_the_chatspec_allowlist_plus_pandoc_dirs(tmp_path, monkeypatch):
    for k in ("HANHAI_JWT_SECRET", "HANHAI_PG_URL", "HANHAI_KEY_X"):
        monkeypatch.setenv(k, "leak-me")
    monkeypatch.setenv("HANHAI_PANDOC", r"C:\should\not\pass")         # 服务进程环境里的 pandoc 线索不透传
    chatspec = sandbox.worker_env(str(tmp_path))                        # chatspec 那一份（pandoc=False）
    import site
    us = site.getusersitepackages()
    assert sandbox.worker_env(str(tmp_path), pandoc=True) == chatspec   # 没有 pandoc 目录：与 chatspec 完全一致
    assert chatspec == {**codesandbox.sandbox_env(str(tmp_path), sys.executable),
                        **({"PYTHONPATH": us} if os.path.isdir(us) else {})}
    assert not [k for k in chatspec if k.startswith("HANHAI")]
    d1, d2 = tmp_path / "p1", tmp_path / "p2"
    d1.mkdir()
    d2.mkdir()
    monkeypatch.setattr(sandbox, "PANDOC_DIRS", (str(tmp_path / "missing"), str(d2), str(d1), str(d2)))
    env = sandbox.worker_env(str(tmp_path), pandoc=True)
    tail = env.pop("PATH")
    real = os.path.realpath
    assert tail == chatspec["PATH"] + os.pathsep + os.pathsep.join([real(str(d2)), real(str(d1))])   # 接在白名单末尾、去重、只认存在的
    assert env == {k: v for k, v in chatspec.items() if k != "PATH"}
    assert "should" not in tail and not [k for k in env if k.startswith("HANHAI")]
    p = subprocess.run([sys.executable, "-c", "import os; print(sorted(os.environ))"],
                       cwd=str(tmp_path), env=env, capture_output=True, timeout=60)
    seen = p.stdout.decode("utf-8", "replace")
    assert "HANHAI" not in seen and "leak-me" not in seen, seen       # 真起一个子进程看到的环境里也没有
