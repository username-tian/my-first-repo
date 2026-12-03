# -*- coding: utf-8 -*-
"""D158 智能任务 / 定时任务：多选知识库、指定模型、产出物清单。

覆盖：定时任务建任务（多库 / 单库旧写法 / 越权 403 / 没选库 400 / 模型不在名单 400）、
多库任务的执行范围与模型、删库时多库任务只摘掉被删的库、智能任务的知识库校验与产出物清单推断、
列库工具只在所选库内。只连临时 SQLite；不调模型（执行引擎的模型链打桩）。"""
import json
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from conftest import run_async

from hanhai_server.db import (Chunk, Document, KbSpace, Notification, SchedRun, SchedTask, User,
                              async_session)


def _seed(kbs=(("制度库", "towner"),), tasks=(), docs=()):
    """kbs: (库名, 归属人)；tasks: SchedTask 字段字典；docs: (标题, 所属库 id)"""
    async def go():
        async with async_session() as s:
            s.add(User(username="towner", display_name="任务主", role="user", status="active"))
            s.add(User(username="other", display_name="别人", role="user", status="active"))
            await s.flush()
            for i, (name, owner) in enumerate(kbs, 1):
                s.add(KbSpace(id=i, name=name, owner=owner, scope="personal", pub_status="private"))
            await s.flush()
            for i, (title, kb_id) in enumerate(docs, 1):
                s.add(Document(id=i, kb_id=kb_id, title=title))
                await s.flush()
                s.add(Chunk(doc_id=i, chunk_no=1, page_no=1, content=f"{title} 正文"))
            for t in tasks:
                s.add(SchedTask(**t))
            await s.commit()
    run_async(go())


def _user(name):
    async def go():
        async with async_session() as s:
            for u in (await s.execute(sa.select(User).where(User.username == name))).scalars().all():
                return u
            raise AssertionError(f"没有用户 {name}")
    return run_async(go())


def _sched_rows():
    """(任务清单, 运行记录, 通知标题)——全走 ORM 查询，不做字符串拼接"""
    async def go():
        async with async_session() as s:
            tasks, runs, titles = [], [], []
            for t in (await s.execute(sa.select(SchedTask).order_by(SchedTask.id))).scalars().all():
                tasks.append((t.id, t.kb_id, list(t.kb_ids or []), t.model))
            for r in (await s.execute(sa.select(SchedRun))).scalars().all():
                runs.append((r.task_id, r.ok, r.err))
            for n in (await s.execute(sa.select(Notification))).scalars().all():
                titles.append(n.title)
            return tasks, runs, sorted(titles)
    return run_async(go())


_RULE = {"kind": "interval", "hours": 6}
_KBS = (("制度库", "towner"), ("财务库", "towner"), ("他人的库", "other"))


# ---------- 建任务 ----------

def test_create_task_accepts_multiple_kbs(clean_db):
    from hanhai_server.routers import sched
    _seed(kbs=_KBS)
    u = _user("towner")
    r = run_async(sched.create_task(
        sched.TaskIn(name="晨报", query="差旅标准", kb_ids=[2, 1, 1], rule=_RULE), u))
    assert r["id"] == 1
    rows = run_async(sched.list_tasks(u))
    assert len(rows) == 1 and rows[0]["kb_ids"] == [2, 1] and rows[0]["kb_id"] == 2   # 去重保序，首库进外键列
    assert rows[0]["kb_names"] == ["财务库", "制度库"] and rows[0]["kb_name"] == "财务库"
    assert rows[0]["model"] == ""


def test_create_task_legacy_single_kb_still_works(clean_db):
    from hanhai_server.routers import sched
    _seed(kbs=_KBS)
    u = _user("towner")
    run_async(sched.create_task(sched.TaskIn(name="单库", query="q", kb_id=1, rule=_RULE), u))
    rows = run_async(sched.list_tasks(u))
    assert rows[0]["kb_ids"] == [1] and rows[0]["kb_names"] == ["制度库"]


def test_create_task_rejects_unauthorized_kb_and_bad_input(clean_db):
    from fastapi import HTTPException
    from hanhai_server.routers import sched
    _seed(kbs=_KBS)
    u = _user("towner")

    def _err(**kw):
        try:
            run_async(sched.create_task(sched.TaskIn(name="x", query="y", rule=_RULE, **kw), u))
        except HTTPException as e:
            return e.status_code
        return 0

    assert _err(kb_ids=[1, 3]) == 403            # 含一个不可见的库：整单拒绝，不建任务
    assert _err(kb_ids=[]) == 400                # 没选库
    assert _err(kb_ids=[1], model="no-such-model-d158") == 400   # 模型不在该账号对话名单
    tasks, _runs, _notes = _sched_rows()
    assert tasks == []


def test_create_task_accepts_a_model_from_the_allowlist(clean_db):
    from hanhai_server import config as cfg
    from hanhai_server.routers import sched
    _seed(kbs=_KBS)
    u = _user("towner")
    allowed = cfg.user_model_names("towner", "chat")
    if not allowed:
        return                                   # 这份配置下没有对话模型：名单校验由上一条用例覆盖
    run_async(sched.create_task(
        sched.TaskIn(name="指定模型", query="q", kb_ids=[1], rule=_RULE, model=allowed[0]), u))
    tasks, _runs, _notes = _sched_rows()
    assert tasks[0][3] == allowed[0]


# ---------- 执行引擎 ----------

def _stub_engine(mp, chain_result=None):
    """检索与模型链打桩：记录检索覆盖的库与传入的模型名，不连向量化 / 对话端点。"""
    from hanhai_server import embedding
    from hanhai_server.routers import sched
    seen = {"kbs": [], "models": []}

    def fake_rank(query, rows, top_k, qvs=None):
        seen["kbs"].append(sorted({doc.kb_id for _ch, doc in rows}))
        return [{"doc_title": "制度", "page_no": 1, "content": "第一条", "score": 0.9}]

    async def fake_qvs(*a, **k):
        return {}

    def fake_chain(model, username=None):
        seen["models"].append(model)
        return chain_result

    mp.setattr(sched, "_rank", fake_rank)
    mp.setattr(embedding, "query_vecs_for", fake_qvs)
    mp.setattr(sched, "build_chain", fake_chain)
    return seen


def test_execute_runs_over_all_selected_kbs_with_the_account_default(clean_db):
    from hanhai_server import config as cfg
    from hanhai_server.routers import sched
    _seed(kbs=_KBS, docs=(("制度", 1), ("财务", 2), ("他人", 3)),
          tasks=[{"id": 1, "username": "towner", "name": "双库", "query": "标准",
                  "kb_id": 1, "kb_ids": [1, 2], "rule": _RULE, "enabled": True}])
    with pytest.MonkeyPatch.context() as mp:
        seen = _stub_engine(mp, None)
        run_async(sched._execute(1))
    _tasks, runs, _notes = _sched_rows()
    assert runs == [(1, True, "")]                # 没有模型端点 → 模拟模式也算成功
    assert seen["kbs"] == [[1, 2]]                # 两个所选库都进了检索；他人不可见的库没有
    assert seen["models"] == [cfg.user_default_model("towner")]


def test_execute_uses_the_task_model_and_skips_a_revoked_kb(clean_db):
    from hanhai_server.routers import sched
    _seed(kbs=_KBS, docs=(("制度", 1), ("他人", 3)),
          tasks=[{"id": 1, "username": "towner", "name": "指定模型", "query": "标准",
                  "kb_id": 1, "kb_ids": [1, 3], "rule": _RULE, "enabled": True, "model": "m-task"},
                 {"id": 2, "username": "towner", "name": "全部失效", "query": "标准",
                  "kb_id": 3, "kb_ids": [3], "rule": _RULE, "enabled": True}])
    with pytest.MonkeyPatch.context() as mp:
        seen = _stub_engine(mp, None)
        run_async(sched._execute(1))
        run_async(sched._execute(2))
    _tasks, runs, _notes = _sched_rows()
    assert seen["kbs"] == [[1]] and seen["models"] == ["m-task"]    # 只跑仍可见的库；模型用任务指定的
    assert [(r[0], r[1]) for r in runs] == [(1, True), (2, False)]
    assert "授权已变更" in runs[1][2]                               # 一个库都不剩：只留失败原因，不进检索


# ---------- 删库回收 ----------

def test_purge_tasks_for_kb_trims_multi_kb_task(clean_db):
    from hanhai_server.routers import sched
    _seed(kbs=_KBS[:2],
          tasks=[{"id": 1, "username": "towner", "name": "双库", "query": "q",
                  "kb_id": 1, "kb_ids": [1, 2], "rule": _RULE, "enabled": True},
                 {"id": 2, "username": "towner", "name": "只用财务库", "query": "q",
                  "kb_id": 2, "kb_ids": [2], "rule": _RULE, "enabled": True}])

    async def _runs():
        async with async_session() as s:
            s.add(SchedRun(task_id=1, ts="t", ok=True, answer="a", records=[]))
            s.add(SchedRun(task_id=2, ts="t", ok=True, answer="a", records=[]))
            await s.commit()
    run_async(_runs())

    async def go():          # 生产里由调用方在同一事务里提交（删库前回收），这里测完同样提交
        async with async_session() as s:
            n = await sched.purge_tasks_for_kb(s, 2, "财务库")
            await s.commit()
            return n
    assert run_async(go()) == 1                   # 只有「只用财务库」的那条被整条移除
    tasks, runs, notes = _sched_rows()
    assert tasks == [(1, 1, [1], "")]             # 双库任务留下：摘掉被删的库，外键仍指制度库
    assert [r[0] for r in runs] == [1]            # 留下任务的运行记录不动
    assert sorted(notes) == sorted(["定时任务已调整", "定时任务已移除"])   # 留下的那条告知已调整，移除的那条告知原因


def test_purge_tasks_for_kb_leaves_unrelated_tasks_alone(clean_db):
    from hanhai_server.routers import sched
    _seed(kbs=_KBS[:2],
          tasks=[{"id": 1, "username": "towner", "name": "制度库", "query": "q",
                  "kb_id": 1, "rule": _RULE, "enabled": True}])     # 只用了制度库的任务（kb_ids 为空）

    async def go():
        async with async_session() as s:
            n = await sched.purge_tasks_for_kb(s, 2, "财务库")
            await s.commit()
            return n
    assert run_async(go()) == 0
    tasks, _runs, notes = _sched_rows()
    assert tasks == [(1, 1, [], "")] and notes == []


# ---------- 智能任务 ----------

def test_agent_kb_scope_validates_visibility(clean_db):
    from fastapi import HTTPException
    from hanhai_server.routers import agent_tasks as at
    _seed(kbs=_KBS)
    u = _user("towner")
    assert run_async(at._kb_scope(u, [2, 1])) == [2, 1]
    assert run_async(at._kb_scope(u, [])) == []
    try:
        run_async(at._kb_scope(u, [1, 3]))
        raise AssertionError("不可见的库应当 403")
    except HTTPException as e:
        assert e.status_code == 403
    assert at._clean_kb_ids(["3", 3, 0, -1, "x", None, 2.0, 1]) == [3, 2, 1]
    assert at._clean_kb_ids(list(range(1, 60))) == list(range(1, at._MAX_KBS + 1))


def test_artifacts_list_carries_source_and_infers_old_steps():
    from hanhai_server.routers.agent_tasks import _artifacts
    steps = [
        {"round": 1, "tool": "kb_search", "label": "检索", "ok": True, "brief": "[]"},
        {"round": 1, "tool": "gen_doc", "label": "出稿", "ok": True, "brief": "{}"},
        {"round": 1, "tool": "artifact", "label": "通报", "ok": True, "brief": "docx", "art": 11, "src": "job"},
        {"round": 2, "tool": "attach_convert", "label": "转换附件", "ok": True, "brief": "{}"},
        {"round": 2, "tool": "artifact", "label": "附件.pdf", "ok": True, "brief": "pdf", "art": 12},
        {"round": 3, "tool": "gen_doc", "label": "出稿", "ok": True, "brief": "{}"},
        {"round": 3, "tool": "artifact", "label": "没有 id", "ok": True, "brief": "xlsx", "art": None},
        {"round": 3, "tool": "artifact", "label": "改过的", "ok": True, "brief": "PDF", "art": 13, "src": "file"},
    ]
    arts = _artifacts(steps)
    assert [(a["id"], a["src"], a["ext"]) for a in arts] == [(11, "job", "docx"), (12, "file", "pdf"), (13, "file", "pdf")]
    assert arts[0]["name"] == "通报" and arts[0]["round"] == 1
    assert _artifacts(None) == []


def test_list_kbs_only_shows_the_selected_kbs(clean_db):
    from hanhai_server.tools import kb_tools
    _seed(kbs=_KBS)
    u = _user("towner")

    def _names(kb_ids):
        out = run_async(kb_tools.list_kbs({}, SimpleNamespace(user=u, kb_ids=kb_ids)))
        return sorted(x["name"] for x in json.loads(out["result"]))

    assert _names([2]) == ["财务库"]               # 任务 / 本轮限定了库：只列所选
    assert _names(None) == ["制度库", "财务库"]     # 没限定：全部可见（他人的私有库仍不可见）


def test_task_kbs_falls_back_to_legacy_single_kb():
    from hanhai_server.routers.sched import _task_kbs
    t = SimpleNamespace(kb_ids=None, kb_id=7)
    assert _task_kbs(t) == [7]
    t = SimpleNamespace(kb_ids=[5, "5", 0, "x", 6], kb_id=5)
    assert _task_kbs(t) == [5, 6]
