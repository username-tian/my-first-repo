# -*- coding: utf-8 -*-
"""出稿子系统三个明确动作与系统开关的接口回归（D164：routers/docstudio.py + docstudio/service.py + settings.py）。

进程内直调接口（httpx ASGI：不起服务、不连真实库，conftest 的保险丝先于一切生效）。钉住：
- 换模板：所有者成功，且全程不调模型（llm_client.complete / stream_chat 换成一调就红的哨兵）；新源 = 旧源换模板，
  正文逐字不变、version 不动；响应的 job 与对话流的产物事件同形（带 queue_pos）；沙箱拒绝回 429 带 Retry-After；
- 导出：同一份源换格式，模板取新格式清单第一项（源里的模板也适用于新格式时沿用）；不支持的格式 / 相同格式 400，
  目标格式的引擎没就绪 503；
- 改内容：composer 用替身（sys.modules 里放一个假模块，另一条线在写真模块）——验证传参（正文 / 意见 / 格式 / 选项 /
  能力档 level）、新源写回（正文更新、version +1）、warnings 透传；替身不存在时 503「还没就绪」；替身抛错时 503 带原因；
- 越权与旧产物：非所有者一律 404（与不存在同一句，不泄露存在性）；旧产物（没有源）400；
- 审计：doc_restyle / doc_export / doc_revise 三条，只记任务号 / 格式 / 模板 / 意见字数与签名，不含正文、意见、标题；
- 系统开关：读写仅 sys（业务账号与 sec 都是 403；未登录 401），默认关，关着也不影响三个明确动作；
- 模板清单与产物详情：清单按格式；详情的 source_kind / can_* 如实（旧产物 legacy，三项 false）；
- 模型注册表的 docgen_level：保存时校验与归一、客户端没带这一项时沿用已存的值、读取接口带出来、
  config.model_docgen_level 对缺省 / 非法值一律 auto。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docstudio_api.py -p no:cacheprovider -q -W ignore
"""
import asyncio
import copy
import importlib
import json
import shutil
import sys
import types
from types import SimpleNamespace

import httpx
import pytest
import sqlalchemy as sa

import docstudio_fake_engine
import hh_client
from conftest import run_async
from hanhai_server import audit, config as cfg, db, llm_client, sandbox, sbox
from hanhai_server.docgen import models as docgen_models
from hanhai_server.docstudio import service, settings
from hanhai_server.docstudio.render import base as ds_base
from hanhai_server.main import app
from hanhai_server.textproc import content_sig
from hh_client import call as _call

# 渲染层子模块要经 importlib 取：docstudio/__init__ 把同名的 render 函数再导出到了包上，
# `from hanhai_server.docstudio import render` 拿到的是那个函数，不是子模块
ds_render = importlib.import_module("hanhai_server.docstudio.render")

OWNER, OTHER, SYS, SEC = "ds_owner", "ds_other", "ds_sys", "ds_sec"
TITLE = "员工差旅管理制度"
MD = "# 员工差旅管理制度\n\n## 一、总则\n\n为规范差旅管理，制定本制度。\n\n## 二、报销标准\n\n省会城市每人每天 450 元。\n"
NEW_MD = ("# 员工差旅管理制度\n\n## 一、总则\n\n为规范差旅管理，制定本制度。\n\n## 二、报销标准\n\n"
          "省会城市每人每天 450 元，报销时附发票与行程单。\n")
FEEDBACK = "报销一节补上要附哪些单据"
WARN = ["第二节偏短，已按能出的部分出稿"]
TPLS = {"docx": [{"id": "gongwen", "name": "公文", "note": "红头"}, {"id": "zhidu", "name": "制度", "note": ""}],
        "pdf": [{"id": "pdf-gongwen", "name": "公文（PDF）", "note": ""}]}
SWITCH = "/api/admin/docstudio-settings"
TABLES = (db.Notification, db.DocJob, db.SandboxJob, db.AuditLog, db.LoginSession, db.LoginFail)
SETTING_KEYS = (settings.KEY_ENABLED, "docgen_models", "llm_base_url", "llm_models_v2", "llm_model", "llm_models")
# 路由没挂进 main.py 时整文件跳过：D164 分批落盘的中间态不把单测套件刷红（挂上之后这条恒为假，用例照常跑；
# 路由是否在表里另由 test_route_guards / test_permission_matrix 钉着）。
pytestmark = pytest.mark.skipif(
    not any(p.startswith(("/api/docstudio/", "/api/docs/", "/api/admin/docstudio-settings"))
            for _m, p, _r in hh_client.iter_routes(app)),
    reason="routers/docstudio.py 还没挂进 main.py（D164 服务层尚未全部落盘）")


class NoModel:
    """哨兵：替换 llm_client 的两个模型调用入口（complete / stream_chat）。换模板、导出全程不许调模型——
    调到就记一笔（用例据此断言「没有模型调用」）并让请求失败。"""

    def __init__(self):
        self.calls = []

    async def complete(self, *args, **kwargs):
        self.calls.append("complete")
        raise AssertionError("这次动作不应调模型")

    def stream_chat(self, *args, **kwargs):
        self.calls.append("stream_chat")
        return self._gen()

    async def _gen(self):
        raise AssertionError("这次动作不应调模型")
        yield ""  # pragma: no cover —— 让它成为异步生成器（永不执行到）


async def _wipe():
    async with db.async_session() as s:
        for model in TABLES:
            for row in (await s.execute(sa.select(model))).scalars().all():
                await s.delete(row)
        for key in SETTING_KEYS:
            row = await s.get(db.Setting, key)
            if row is not None:
                await s.delete(row)
        await s.commit()


@pytest.fixture
def env(monkeypatch, tmp_path, clean_db):
    """临时库 + 四个账号（所有者 / 另一个业务账号 / 系统管理员 / 保密管理员）+ 模板清单 + 假引擎 + 不起子进程的沙箱桩。
    开头结尾各清一次；渲染层登记表测完原样还原。"""
    run_async(_wipe())
    accounts = run_async(hh_client.seed_accounts([(OWNER, "user"), (OTHER, "user"), (SYS, "sys"), (SEC, "sec")]))
    monkeypatch.setattr(sandbox, "SOURCE_DIR", str(tmp_path / "sources"))
    monkeypatch.setattr(sandbox, "SPEC_DIR", str(tmp_path / "specs"))
    tdir = tmp_path / "templates"
    for fmt, items in TPLS.items():
        (tdir / fmt).mkdir(parents=True)
        (tdir / fmt / "templates.json").write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(ds_base, "TEMPLATES_DIR", tdir)
    reg, inst = dict(ds_base._REGISTRY), dict(ds_base._INSTANCES)
    ds_base._REGISTRY.clear()
    ds_base._INSTANCES.clear()
    ds_render.register("docx", f"{docstudio_fake_engine.__name__}:Fake")   # docx / pdf 引擎就绪；pptx / xlsx 当作没就绪
    ds_render.register("pdf", f"{docstudio_fake_engine.__name__}:Fake")
    no_model = NoModel()
    monkeypatch.setattr(llm_client, "complete", no_model.complete)
    monkeypatch.setattr(llm_client, "stream_chat", no_model.stream_chat)
    reserved, seen = [], {}

    async def _reserve(owner, label, kind="render"):
        reserved.append(kind)
        return SimpleNamespace(kind=kind, owner=owner)
    monkeypatch.setattr(sandbox, "_reserve_slot", _reserve)
    monkeypatch.setattr(sbox, "position", lambda sj: 0)

    async def _run(job_id, job_type, input_name, owner, extra=None, sjob=None):   # 替身：不起子进程，直接把任务标完成
        seen[job_id] = (job_type, extra)
        async with db.async_session() as s:
            j = await s.get(db.DocJob, job_id)
            j.status = "done"
            await s.commit()
    monkeypatch.setattr(sandbox, "_run_job", _run)
    sandbox._PENDING.clear()
    try:
        yield SimpleNamespace(app=app, accounts=accounts, owner=accounts[OWNER].token, other=accounts[OTHER].token,
                              sys=accounts[SYS].token, sec=accounts[SEC].token, no_model=no_model,
                              reserved=reserved, seen=seen)
    finally:
        sandbox._PENDING.clear()
        ds_base._REGISTRY.clear()
        ds_base._REGISTRY.update(reg)
        ds_base._INSTANCES.clear()
        ds_base._INSTANCES.update(inst)
        run_async(_wipe())


def call(method, path, token=None, json_body=None, params=None):
    """同 hh_client.call，但请求返回后先等沙箱后台任务收尾（同一个事件循环里）——真实服务的事件循环常驻；
    这里 asyncio.run 一返回就关循环，不等的话替身 _run_job 会被取消。"""
    async def go():
        audit._wlock = asyncio.Lock()          # 审计链锁绑本次事件循环（同 test_docgen_settings_api 的写法）
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.request(method, path, json=json_body, params=params,
                                headers={"Authorization": "Bearer " + token} if token else {})
        await asyncio.gather(*list(sandbox._bg_tasks), return_exceptions=True)
        body = r.json() if "json" in r.headers.get("content-type", "") else None
        return SimpleNamespace(status=r.status_code, json=body, headers=r.headers, text=r.text)
    return run_async(go())


def source(**over):
    return {"format": "docx", "title": TITLE, "template": "gongwen", "markdown": MD,
            "options": {"toc": True, "wm": True}, "meta": {"version": 1, "conv_id": 7}, **over}


def seed(owner=OWNER, source=None, job_type="docstudio", name=TITLE):
    """建一条产物任务；给了 source 就是新路径的产物（源随任务号落盘），不给 = 旧产物。返回任务号。"""
    async def go():
        async with db.async_session() as s:
            j = db.DocJob(job_type=job_type, input_name=name, owner=owner, status="done", created_at="t")
            s.add(j)
            await s.commit()
            jid = j.id
        if source is not None:
            sandbox.save_source(jid, source)
        return jid
    return run_async(go())


def jobs():
    async def go():
        async with db.async_session() as s:
            return (await s.execute(sa.select(db.DocJob).order_by(db.DocJob.id))).scalars().all()
    return [(j.id, j.job_type, j.owner, j.input_name) for j in run_async(go())]


def audits(*actions):
    async def go():
        async with db.async_session() as s:
            rows = (await s.execute(sa.select(db.AuditLog).order_by(db.AuditLog.id))).scalars().all()
        return [(r.user, r.action, r.object) for r in rows if not actions or r.action in actions]
    return run_async(go())


def registry(monkeypatch, entries):
    """注册表桩 + 本机统一端点（选链只认端点可用的条目；本机 / 回环端点不被离线基线阻断）。"""
    monkeypatch.setattr(cfg, "LLM_MODEL_ENTRIES", entries)
    monkeypatch.setattr(cfg, "LLM_MODEL", next((e["name"] for e in entries if e.get("is_default")), ""))
    monkeypatch.setattr(cfg, "LLM_MODELS", [e["name"] for e in entries])
    monkeypatch.setattr(cfg, "LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(cfg, "model_blocked_offline", lambda m: False)


def stub_composer(monkeypatch, result=(NEW_MD, list(WARN)), error=None):
    """往 sys.modules 里放一个假的内容生产模块（真模块由另一条线写）：revise 按预设返回 / 抛错，并记下调用参数。"""
    import hanhai_server.docstudio as pkg
    calls = []
    mod = types.ModuleType("hanhai_server.docstudio.composer")

    async def revise(markdown, feedback, *, format="", options=None, level="auto", progress=None):
        calls.append({"markdown": markdown, "feedback": feedback, "format": format, "options": options,
                      "level": level, "progress": progress})
        if error is not None:
            raise error
        return result
    mod.revise = revise
    monkeypatch.setitem(sys.modules, "hanhai_server.docstudio.composer", mod)
    monkeypatch.setattr(pkg, "composer", mod, raising=False)
    return calls


def no_composer(monkeypatch):
    """让「内容生产模块」处于没就绪：包上没有这个属性，且 import 它一律 ImportError（None in sys.modules）。"""
    import hanhai_server.docstudio as pkg
    monkeypatch.delattr(pkg, "composer", raising=False)
    monkeypatch.setitem(sys.modules, "hanhai_server.docstudio.composer", None)


# ============================ 换模板 ============================

def test_owner_restyles_without_calling_the_model(env):
    old = seed(source=source())
    r = call("POST", "/api/docstudio/restyle", env.owner, {"job_id": old, "template": "zhidu"})
    assert r.status == 200, r.text
    job = r.json["job"]
    assert set(job) == {"id", "name", "ext", "label", "style", "queue_pos"}
    assert job["id"] != old and job["name"] == TITLE and job["ext"] == "docx"
    assert job["label"] == "换模板：制度" and job["style"] == "zhidu" and job["queue_pos"] == 0
    new = sandbox.load_source(job["id"])
    assert new["template"] == "zhidu" and new["format"] == "docx"
    assert new["markdown"] == MD and new["title"] == TITLE and new["options"] == {"toc": True, "wm": True}
    assert new["meta"] == {"version": 1, "conv_id": 7, "derived_from": old, "action": "restyle"}   # 内容没变：version 不动
    assert sandbox.load_source(old) == source()                 # 旧产物的源原样还在，下一轮还能从它换别的模板
    assert jobs() == [(old, "docstudio", OWNER, TITLE), (job["id"], "docstudio", OWNER, TITLE)]
    assert env.seen[job["id"]] == ("docstudio", {"source": new, "wm": True})   # 渲染任务拿到的 = 新源 + 按策略解析的水印
    assert env.no_model.calls == []                              # 没有模型调用
    assert audits("doc_restyle") == [(OWNER, "doc_restyle", f"job{old}→job{job['id']} · docx · 模板 zhidu")]
    everything = " ".join(o for _u, _a, o in audits())
    assert TITLE not in everything and "报销" not in everything   # 审计里没有产物标题与正文


def test_restyle_rejects_foreign_missing_legacy_bad_template_and_unready_engine(env):
    mine = seed(source=source())
    legacy = seed(job_type="chatdoc")                            # 旧产物：没有源
    r_foreign = call("POST", "/api/docstudio/restyle", env.other, {"job_id": mine, "template": "zhidu"})
    r_missing = call("POST", "/api/docstudio/restyle", env.owner, {"job_id": 999999, "template": "zhidu"})
    assert r_foreign.status == r_missing.status == 404            # 别人的产物与不存在同一句：不泄露存在性
    assert r_foreign.json == r_missing.json == {"detail": "产物不存在"}
    r = call("POST", "/api/docstudio/restyle", env.owner, {"job_id": legacy, "template": "zhidu"})
    assert r.status == 400 and "旧版" in r.json["detail"], r.text
    r = call("POST", "/api/docstudio/restyle", env.owner, {"job_id": mine, "template": "nope"})
    assert r.status == 400 and "不适用于" in r.json["detail"] and "公文、制度" in r.json["detail"], r.text
    r = call("POST", "/api/docstudio/restyle", env.owner, {"job_id": mine, "template": ""})
    assert r.status == 400 and r.json["detail"] == "请选择一套模板"
    ds_base._REGISTRY.pop("docx")                                # 该格式的渲染引擎没登记：503
    r = call("POST", "/api/docstudio/restyle", env.owner, {"job_id": mine, "template": "zhidu"})
    assert r.status == 503 and "还没就绪" in r.json["detail"], r.text
    assert len(jobs()) == 2 and env.reserved == [] and env.no_model.calls == []   # 都没排队、没建任务
    assert audits("doc_restyle") == []


def test_restyle_maps_sandbox_busy_to_429(env, monkeypatch):
    old = seed(source=source())

    async def _busy(owner, label, kind="render"):
        raise sbox.SandboxBusy("沙箱正忙，请稍后再试", retry_after=12)
    monkeypatch.setattr(sandbox, "_reserve_slot", _busy)
    r = call("POST", "/api/docstudio/restyle", env.owner, {"job_id": old, "template": "zhidu"})
    assert r.status == 429 and r.headers["retry-after"] == "12" and "沙箱正忙" in r.json["detail"], r.text
    assert len(jobs()) == 1 and audits("doc_restyle") == []      # 没提交成功：不落审计


# ============================ 导出 ============================

def test_export_renders_the_same_source_in_another_format(env):
    old = seed(source=source())
    r = call("POST", "/api/docstudio/export", env.owner, {"job_id": old, "format": "PDF "})
    assert r.status == 200, r.text
    job = r.json["job"]
    assert job["id"] != old and job["name"] == TITLE and job["ext"] == "pdf"
    assert job["label"] == "导出 PDF" and job["style"] == "pdf-gongwen" and job["queue_pos"] == 0   # 源里的模板不属于 PDF：取 PDF 清单第一项
    new = sandbox.load_source(job["id"])
    assert new["format"] == "pdf" and new["template"] == "pdf-gongwen" and new["markdown"] == MD
    assert new["title"] == TITLE and new["options"] == source()["options"]
    assert new["meta"] == {"version": 1, "conv_id": 7, "derived_from": old, "action": "export"}
    assert sandbox.load_source(old) == source()
    assert audits("doc_export") == [(OWNER, "doc_export", f"job{old}→job{job['id']} · docx→pdf")]
    assert env.no_model.calls == []


def test_export_keeps_a_template_that_also_fits_the_new_format(env):
    old = seed(source=source(format="pdf", template="gongwen"))  # 同一个模板 id 两边清单里都有：沿用
    r = call("POST", "/api/docstudio/export", env.owner, {"job_id": old, "format": "docx"})
    assert r.status == 200, r.text
    assert r.json["job"]["style"] == "gongwen" and sandbox.load_source(r.json["job"]["id"])["template"] == "gongwen"


def test_export_rejects_unsupported_same_format_and_unready_engine(env):
    old = seed(source=source())
    for fmt, word in (("rtf", "不认识"), ("docx", "已经是"), ("", "请选择导出格式")):
        r = call("POST", "/api/docstudio/export", env.owner, {"job_id": old, "format": fmt})
        assert r.status == 400 and word in r.json["detail"], (fmt, r.text)
    assert call("POST", "/api/docstudio/export", env.other, {"job_id": old, "format": "pdf"}).status == 404
    ds_base._REGISTRY.pop("pdf")                                 # 目标格式的引擎没登记：503
    r = call("POST", "/api/docstudio/export", env.owner, {"job_id": old, "format": "pdf"})
    assert r.status == 503 and "还没就绪" in r.json["detail"], r.text
    assert len(jobs()) == 1 and env.reserved == [] and audits("doc_export") == []


# ============================ 改内容 ============================

def test_revise_uses_the_composer_and_writes_the_new_source_back(env, monkeypatch):
    # 出稿分工的快速任务模型在注册表里标了 weak → 传给内容生产层的 level 是 weak
    registry(monkeypatch, [{"name": "ds-fast", "type": "chat", "enabled": True, "is_default": True, "docgen_level": "weak"}])
    run_async(docgen_models.set_stage_models({"fast": "ds-fast"}, {"ds-fast"}))
    old = seed(source=source())
    calls = stub_composer(monkeypatch)
    r = call("POST", "/api/docstudio/revise", env.owner, {"job_id": old, "feedback": "  " + FEEDBACK + "  "})
    assert r.status == 200, r.text
    job = r.json["job"]
    assert set(r.json) == {"job", "warnings"} and r.json["warnings"] == WARN   # 内容生产层的提示只回给所有者
    assert job["id"] != old and job["name"] == TITLE and job["ext"] == "docx"
    assert job["label"] == "按意见修改" and job["style"] == "gongwen" and job["queue_pos"] == 0
    assert calls == [{"markdown": MD, "feedback": FEEDBACK, "format": "docx",
                      "options": {"toc": True, "wm": True, "username": OWNER},   # 源的选项 + 账号（内容生产层按它的名单选模型）
                      "level": "weak", "progress": None}]         # 源正文 / 去空白后的意见 / 格式 / 选项 / 能力档
    new = sandbox.load_source(job["id"])
    assert new["markdown"] == NEW_MD and new["template"] == "gongwen" and new["title"] == TITLE
    assert new["options"] == source()["options"]                  # 落盘的新源不带 username
    assert new["meta"] == {"version": 2, "conv_id": 7, "derived_from": old, "action": "revise"}   # 正文变了：version +1
    assert sandbox.load_source(old)["markdown"] == MD             # 旧版本原样还在
    assert env.seen[job["id"]] == ("docstudio", {"source": new, "wm": True})
    assert audits("doc_revise") == [(OWNER, "doc_revise", f"job{old}→job{job['id']} · docx · 意见 {content_sig(FEEDBACK)} · v1→v2")]
    everything = " ".join(o for _u, _a, o in audits())
    assert FEEDBACK not in everything and "附发票与行程单" not in everything and "制定本制度" not in everything
    assert TITLE not in everything and WARN[0] not in everything  # 意见原文 / 新旧正文 / 标题 / 提示都不进审计
    assert env.no_model.calls == []                               # 模型调用发生在内容生产层里面（这里是替身）


def test_revise_follows_a_renamed_heading_but_not_an_explicit_title(env, monkeypatch):
    """源的标题取自正文第一个一级标题时，模型按意见改了标题就跟着改；标题是单独指定的（与一级标题不同）则不动。"""
    old = seed(source=source())
    stub_composer(monkeypatch, result=(NEW_MD.replace("# 员工差旅管理制度", "# 员工差旅报销管理制度", 1), []))
    job = call("POST", "/api/docstudio/revise", env.owner, {"job_id": old, "feedback": FEEDBACK}).json["job"]
    assert sandbox.load_source(job["id"])["title"] == "员工差旅报销管理制度"
    fixed = seed(source=source(title="公司制度汇编"))              # 标题单独指定：正文一级标题是「员工差旅管理制度」
    job = call("POST", "/api/docstudio/revise", env.owner, {"job_id": fixed, "feedback": FEEDBACK}).json["job"]
    assert sandbox.load_source(job["id"])["title"] == "公司制度汇编"


def test_revise_level_falls_back_to_the_account_default_model(env, monkeypatch):
    registry(monkeypatch, [{"name": "ds-a", "type": "chat", "enabled": True, "docgen_level": "strong"},
                           {"name": "ds-b", "type": "chat", "enabled": True, "is_default": True}])
    old = seed(source=source())
    calls = stub_composer(monkeypatch)                             # 没配出稿分工：按账号默认模型 ds-b 查表 → auto
    assert call("POST", "/api/docstudio/revise", env.owner, {"job_id": old, "feedback": FEEDBACK}).status == 200
    assert calls[0]["level"] == "auto"


def test_revise_level_follows_the_fallback_model_when_the_fast_one_is_unavailable(env, monkeypatch):
    """选链口径与内容生产层一致（快速任务模型 → 它的备用模型 → 账号默认模型，只在端点可用的里挑）：
    快速任务模型没有端点 → 落到备用模型，能力档按备用模型的查。"""
    registry(monkeypatch, [{"name": "ds-fast", "type": "chat", "enabled": True, "docgen_level": "weak", "fallback": "ds-spare"},
                           {"name": "ds-spare", "type": "chat", "enabled": True, "docgen_level": "strong"},
                           {"name": "ds-main", "type": "chat", "enabled": True, "is_default": True}])
    monkeypatch.setattr(cfg, "llm_target", lambda name: ("", "") if name == "ds-fast" else ("http://127.0.0.1:9/v1", ""))
    run_async(docgen_models.set_stage_models({"fast": "ds-fast"}, {"ds-fast"}))
    old = seed(source=source())
    calls = stub_composer(monkeypatch)
    assert call("POST", "/api/docstudio/revise", env.owner, {"job_id": old, "feedback": FEEDBACK}).status == 200
    assert calls[0]["level"] == "strong"


def test_revise_rejects_foreign_legacy_blank_feedback_and_reports_composer_failures(env, monkeypatch):
    mine = seed(source=source())
    legacy = seed(job_type="chatdoc")
    path = "/api/docstudio/revise"
    assert call("POST", path, env.other, {"job_id": mine, "feedback": FEEDBACK}).status == 404
    r = call("POST", path, env.owner, {"job_id": legacy, "feedback": FEEDBACK})
    assert r.status == 400 and "旧版" in r.json["detail"]
    r = call("POST", path, env.owner, {"job_id": mine, "feedback": "   "})
    assert r.status == 400 and "请先填写修改意见" in r.json["detail"]
    r = call("POST", path, env.owner, {"job_id": mine, "feedback": "长" * 4001})
    assert r.status == 400 and "太长" in r.json["detail"]
    no_composer(monkeypatch)                                      # 内容生产模块还没就绪：503
    r = call("POST", path, env.owner, {"job_id": mine, "feedback": FEEDBACK})
    assert r.status == 503 and r.json["detail"] == "改内容功能还没就绪，请稍后再试", r.text
    stub_composer(monkeypatch, error=RuntimeError("模型暂时不可用，请稍后再试"))   # 内容生产层失败：带它给的原因
    r = call("POST", path, env.owner, {"job_id": mine, "feedback": FEEDBACK})
    assert r.status == 503 and r.json["detail"] == "模型暂时不可用，请稍后再试", r.text
    stub_composer(monkeypatch, error=ConnectionError("connection refused: http://10.0.0.9:9/v1 internal-detail"))
    r = call("POST", path, env.owner, {"job_id": mine, "feedback": FEEDBACK})
    assert r.status == 503 and r.json["detail"] == "改内容没能完成，请稍后再试", r.text   # 英文报错原文（带内部细节）不往外露
    stub_composer(monkeypatch, error=PermissionError("这一稿不允许这样改"))
    r = call("POST", path, env.owner, {"job_id": mine, "feedback": FEEDBACK})
    assert r.status == 503 and r.json["detail"] == "这一稿不允许这样改"
    stub_composer(monkeypatch, result=("   ", []))                # 没改出内容：503
    r = call("POST", path, env.owner, {"job_id": mine, "feedback": FEEDBACK})
    assert r.status == 503 and "没能改出" in r.json["detail"], r.text
    stub_composer(monkeypatch, error=ValueError("意见涉及的内容不在这一稿里"))
    r = call("POST", path, env.owner, {"job_id": mine, "feedback": FEEDBACK})
    assert r.status == 503 and r.json["detail"] == "意见涉及的内容不在这一稿里"
    bare = seed(source=source(format="xlsx", markdown="", template=""))   # 没有正文可改（表格类产物）
    stub_composer(monkeypatch)
    r = call("POST", path, env.owner, {"job_id": bare, "feedback": FEEDBACK})
    assert r.status == 400 and "没有可修改的正文" in r.json["detail"], r.text
    assert len(jobs()) == 3 and env.reserved == [] and audits("doc_revise") == []


# ============================ 模板清单 / 产物详情 ============================

def test_templates_are_listed_per_format(env):
    r = call("GET", "/api/docstudio/templates", env.owner, params={"format": "docx"})
    assert r.status == 200 and r.json == {"templates": TPLS["docx"]}, r.text
    r = call("GET", "/api/docstudio/templates", env.owner, params={"format": "rtf"})
    assert r.status == 400 and "格式「rtf」不认识" in r.json["detail"]
    assert call("GET", "/api/docstudio/templates", env.owner).status == 400          # 没给格式


def test_templates_fall_back_to_the_word_directory_until_it_is_renamed(env, tmp_path):
    """接缝兜底：Word 线的模板在 templates/word/，骨架按格式名找 templates/docx/——docx 下没有清单时读 word 目录。"""
    word = tmp_path / "templates" / "word"
    word.mkdir()
    shutil.rmtree(tmp_path / "templates" / "docx")
    items = [{"id": "gongwen", "name": "公文", "note": ""}, {"id": "zhidu", "name": "制度", "note": ""}]
    (word / "templates.json").write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    r = call("GET", "/api/docstudio/templates", env.owner, params={"format": "docx"})
    assert r.status == 200 and r.json == {"templates": items}, r.text
    old = seed(source=source())
    r = call("POST", "/api/docstudio/restyle", env.owner, {"job_id": old, "template": "zhidu"})
    assert r.status == 200 and r.json["job"]["style"] == "zhidu", r.text
    assert call("GET", "/api/docstudio/templates", None).status == 401               # 未登录


def test_describe_reports_what_the_product_can_do(env, monkeypatch):
    stub_composer(monkeypatch)
    mine = seed(source=source())
    r = call("GET", f"/api/docs/{mine}", env.owner)
    assert r.status == 200, r.text
    assert r.json == {"job_id": mine, "format": "docx", "title": TITLE, "template": "gongwen",
                      "source_kind": "docstudio", "can_restyle": True, "can_revise": True,
                      "can_export": True, "export_formats": ["pdf"]}               # pptx / xlsx 的引擎没登记：不在可导出清单里
    no_composer(monkeypatch)                                       # 内容生产模块没就绪：can_revise 如实为 false
    ds_base._REGISTRY.pop("pdf")                                   # 可导出的格式一个都没有：can_export false
    r = call("GET", f"/api/docs/{mine}", env.owner)
    assert r.json["can_revise"] is False and r.json["export_formats"] == [] and r.json["can_export"] is False
    legacy = seed(job_type="chatppt", name="季度汇报")               # 旧产物：source_kind = legacy，三项都是 false
    r = call("GET", f"/api/docs/{legacy}", env.owner)
    assert r.json == {"job_id": legacy, "format": "pptx", "title": "季度汇报", "template": "",
                      "source_kind": "legacy", "can_restyle": False, "can_revise": False,
                      "can_export": False, "export_formats": []}
    assert call("GET", f"/api/docs/{mine}", env.other).status == 404       # 别人的产物：404
    assert call("GET", "/api/docs/999999", env.owner).status == 404      # 不存在：同一句
    assert call("GET", f"/api/docs/{mine}", None).status == 401


# ============================ 系统开关 ============================

def test_switch_defaults_off_and_only_sys_can_read_or_write(env):
    assert call("GET", SWITCH, None).status == 401
    for tok in (env.owner, env.other, env.sec):                   # 业务账号与保密管理员：读写都是 403
        assert call("GET", SWITCH, tok).status == 403, tok
        assert call("POST", SWITCH, tok, {"enabled": True}).status == 403, tok
    assert run_async(settings.enabled()) is False                # 默认关
    r = call("GET", SWITCH, env.sys)
    assert r.status == 200 and r.json == {"enabled": False}
    assert call("POST", SWITCH, env.sys, {"enabled": "not-a-bool"}).status == 422   # 开关只认真假值
    assert run_async(settings.enabled()) is False                # 被拒的请求不改开关
    r = call("POST", SWITCH, env.sys, {"enabled": True})
    assert r.status == 200 and r.json == {"enabled": True}
    assert run_async(settings.enabled()) is True and call("GET", SWITCH, env.sys).json == {"enabled": True}
    assert audits("docstudio_settings_set") == [(SYS, "docstudio_settings_set", "新出稿=开")]
    assert call("POST", SWITCH, env.sys, {"enabled": False}).json == {"enabled": False}
    assert run_async(settings.enabled()) is False
    assert audits("docstudio_settings_set")[-1] == (SYS, "docstudio_settings_set", "新出稿=关")


def test_switch_does_not_gate_the_explicit_actions(env):
    """开关只管对话里的出稿走不走新路径；换模板 / 导出 / 改内容本身就是新路径——关着（默认）也照常。"""
    old = seed(source=source())
    assert run_async(settings.enabled()) is False
    assert call("POST", "/api/docstudio/restyle", env.owner, {"job_id": old, "template": "zhidu"}).status == 200


def test_enabled_reads_fail_closed(monkeypatch):
    def _boom():
        raise RuntimeError("库不可用")
    monkeypatch.setattr(settings, "async_session", _boom)
    assert run_async(settings.enabled()) is False                # 读不到按关：新路径必须有人明确打开才走


# ============================ 模型注册表：出稿能力 docgen_level ============================

def test_model_docgen_level_defaults_to_auto(monkeypatch):
    assert cfg.DOCGEN_LEVELS == ("auto", "strong", "weak")
    monkeypatch.setattr(cfg, "LLM_MODEL_ENTRIES", [
        {"name": "w", "type": "chat", "docgen_level": "weak"}, {"name": "s", "type": "chat", "docgen_level": " Strong "},
        {"name": "u", "type": "chat"}, {"name": "b", "type": "chat", "docgen_level": "huge"},
        {"name": "n", "type": "chat", "docgen_level": None}])
    got = [cfg.model_docgen_level(n) for n in ("w", "s", "u", "b", "n", "nope", "")]
    assert got == ["weak", "strong", "auto", "auto", "auto", "auto", "auto"]   # 归一；缺省 / 非法 / 没这个条目一律 auto


def test_registry_docgen_level_is_validated_kept_and_returned(env, monkeypatch):
    for name, empty in (("LLM_MODEL_ENTRIES", []), ("LLM_MODELS", []), ("LLM_MODEL", ""), ("LLM_BASE_URL", "")):
        monkeypatch.setattr(cfg, name, empty)                     # 注册表快照由 monkeypatch 还原
    base = "http://127.0.0.1:9/v1"

    def post(models, tok=env.sys):
        return call("POST", "/api/llm/config", tok, {"base_url": base, "models": models})

    def levels():
        return {e["name"]: e["docgen_level"] for e in cfg.LLM_MODEL_ENTRIES}

    r = post([{"name": "ds-fast", "type": "chat", "is_default": True, "docgen_level": " Weak "},
              {"name": "ds-main", "type": "chat"}])
    assert r.status == 200, r.text
    assert levels() == {"ds-fast": "weak", "ds-main": "auto"}     # 归一；新条目默认 auto
    r = call("GET", "/api/llm/config", env.sys)
    assert r.status == 200 and {m["name"]: m["docgen_level"] for m in r.json["models"]} == levels()   # 管理端读取带出来
    r = post([{"name": "ds-fast", "type": "chat", "is_default": True, "tier": "strong"},   # 旧版设置页回传：没带 docgen_level
              {"name": "ds-main", "type": "chat"}])
    assert r.status == 200, r.text
    assert levels() == {"ds-fast": "weak", "ds-main": "auto"}     # 沿用已存的值，不被一次保存悄悄改回 auto
    assert cfg.model_tier("ds-fast") == "strong"                  # 原有能力档不受影响
    before = copy.deepcopy(cfg.LLM_MODEL_ENTRIES)
    r = post([{"name": "ds-fast", "type": "chat", "is_default": True, "docgen_level": "huge"},
              {"name": "ds-main", "type": "chat"}])
    assert r.status == 400 and "出稿能力非法" in r.json["detail"], r.text
    assert cfg.LLM_MODEL_ENTRIES == before                        # 被拒的请求不改注册表
    r = post([{"name": "ds-fast", "type": "chat", "is_default": True, "docgen_level": "auto"},
              {"name": "ds-main", "type": "chat"}])
    assert levels()["ds-fast"] == "auto"                          # 显式改回 auto 照存
    assert post([{"name": "x", "type": "chat"}], tok=env.owner).status == 403   # 业务账号不能改注册表
    assert _call(app, "GET", "/api/llm/config", None).status == 401


def test_read_side_fills_docgen_level_for_entries_saved_before_it_existed(env, monkeypatch):
    """整库迁移带来的老条目没有这个键：读取接口按 auto 带出来，不报 KeyError。"""
    monkeypatch.setattr(cfg, "LLM_MODEL_ENTRIES",
                        [{"name": "old", "type": "chat", "enabled": True, "is_default": True, "note": ""}])
    r = call("GET", "/api/llm/config", env.sys)
    assert r.status == 200 and r.json["models"][0]["docgen_level"] == "auto", r.text
    assert "docgen_level" not in cfg.LLM_MODEL_ENTRIES[0]         # 读取不改内存里的注册表


def test_service_error_is_a_business_error_with_a_status():
    e = service.DocstudioError("给用户看的一句话", status=404)
    assert (e.message, e.status, str(e)) == ("给用户看的一句话", 404, "给用户看的一句话")
    assert service.DocstudioError("默认 400").status == 400
