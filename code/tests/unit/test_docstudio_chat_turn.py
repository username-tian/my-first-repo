# -*- coding: utf-8 -*-
"""对话里的新出稿路径（D164，routers/chat.py 的 _docstudio_turn）的单测与护栏。

- 护栏：chat.py 的 D164 段只做编排、不解析任何说法——出稿意图的说法只在 docstudio.intent 里有一份。
  钉住：这一段与 _docstudio_turn 里没有正则、没有拿字面量做包含 / 相等比较，顶层只新增五个显示用的名字表与三个纯函数；
- 开关：docstudio_enabled 没开（默认）时，像出稿的话照旧走原流程，意图判定一次都不调；开着时，不像出稿的普通问答也不去问意图；
- 接了这一轮的几种结果（意图判定与内容生产都换成替身，不调模型）：反问（文案 + 可点选项）、新稿（产物事件 + 摘要 + 分工）、
  换模板（不调内容生产）、只选了「修改内容」没给意见、上一份是旧路径出的；
- 都不调对话模型（替身模型一次都不该被调到），事件顺序与落库字段与出稿流水线那一轮同口径。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docstudio_chat_turn.py -p no:cacheprovider -q -W ignore
"""
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from conftest import run_async
from test_chat_turn import ask, conv_of, types
from test_chat_turn import env as chat_env  # noqa: F401 —— test_chat_turn 的对话夹具，以 chat_env 之名注册进本模块
from test_docgen_spec_turn import _pipeline, _result

from hanhai_server import db, sandbox
from hanhai_server.docstudio import composer, intent, settings
from hanhai_server.docstudio.intent import BY_ASK, BY_MODEL, BY_RULE, Intent, IntentResult


def legacy(monkeypatch):
    """旧出稿流水线的外部依赖换成记录器（与 test_docgen_spec_turn 同一套）：回退到原流程的用例里，产物事件是旧流水线的任务 8801。"""
    return _pipeline(monkeypatch, _result)

CHAT = Path(__file__).resolve().parents[2] / "server" / "hanhai_server" / "routers" / "chat.py"
MARK = "# ============================ D164：新出稿路径（对话编排）"
END = "_CN_H2_TITLE = re.compile("
ALLOWED = {"_DS_LABEL", "_DS_NAME", "_DS_EXPORT", "_DS_FMT_WORD", "_DS_DEFAULT", "_ds_outline", "_ds_pages", "_ds_summary"}
MD = "# 员工差旅管理制度\n\n## 一、总则\n\n为了规范出差审批，制定本制度。\n\n| 项目 | 标准 |\n|---|---|\n| 机票 | 经济舱 |\n\n## 二、附则\n\n本制度自发布之日起施行。"


# ---------- 护栏 ----------

FORMAT_IDS = {"docx", "pdf", "pptx", "xlsx"}     # 格式名是技术标识，不算「说法」


def _vocabulary(node):
    """拿字面量做比较的节点（相等 / 包含）——意图词表在对话编排里的典型形态。格式名不算。"""
    def bad(x):
        return isinstance(x, ast.Constant) and isinstance(x.value, str) and x.value not in FORMAT_IDS
    return [sub.lineno for sub in ast.walk(node) if isinstance(sub, ast.Compare)
            and any(bad(x) for x in [sub.left, *sub.comparators])]


def _regex_uses(node):
    return [sub.lineno for sub in ast.walk(node) if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
            and isinstance(sub.func.value, ast.Name) and sub.func.value.id == "re"
            and sub.func.attr in ("compile", "search", "match", "findall", "fullmatch")]   # re.sub 只用来去掉 Markdown 符号，不算]


def test_chat_d164_segment_only_orchestrates_and_parses_no_phrases():
    src = CHAT.read_text(encoding="utf-8")
    seg = src[src.index(MARK):src.index(END)]
    tree = ast.parse(seg)
    assert {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))} == {"_ds_outline", "_ds_pages", "_ds_summary"}
    assert {t.id for n in tree.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)} == {
        "_DS_LABEL", "_DS_NAME", "_DS_EXPORT", "_DS_FMT_WORD", "_DS_DEFAULT"}
    assert ALLOWED == {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))} | {
        t.id for n in tree.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
    whole = ast.parse(src)
    turn = next(n for n in ast.walk(whole) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_docstudio_turn")
    for node in (tree, turn):
        assert _vocabulary(node) == [], _vocabulary(node)                        # 没有「某说法 == / in 字面量」
        assert _regex_uses(node) == [], _regex_uses(node)                       # 没有正则
    literal_prefix = [sub.lineno for sub in ast.walk(turn) if isinstance(sub, ast.Call)
                      and isinstance(sub.func, ast.Attribute) and sub.func.attr in ("startswith", "endswith")
                      and sub.args and isinstance(sub.args[0], ast.Constant) and isinstance(sub.args[0].value, str)
                      and any("\u4e00" <= ch <= "\u9fff" for ch in sub.args[0].value)]
    assert literal_prefix == [], literal_prefix                                 # 没有「这句话以某某开头」（Markdown 结构标记不算）


# ---------- 纯函数 ----------

def test_ds_outline_and_summary_give_the_skeleton_not_the_whole_text():
    from hanhai_server.routers.chat import _ds_outline, _ds_summary
    o = _ds_outline("docx", MD)
    assert o["title"] == "员工差旅管理制度" and o["tables"] == 1 and [c["heading"] for c in o["chapters"]] == ["一、总则", "二、附则"]
    assert o["chars"] == 27 and sum(c["chars"] for c in o["chapters"]) == 27                 # 标题行与表格不算进正文字数
    deck = "# 2027 销售规划\n\n## 市场机会\n\n### 涉军客户是基本盘\n\n- 要点一\n\n### 科研单位是增量\n\n- 要点二\n## 销售策略\n\n### 先打山东\n\n- 要点"
    d = _ds_outline("pptx", deck)
    assert [c["pages"] for c in d["chapters"]] == [2, 1] and d["pages"] == 3
    text = _ds_summary("docx", MD, ["已自动修正 2 处"], "出稿分工：甲 规划大纲、乙 撰写正文，平台校验排版。", "公文")
    assert text.startswith("已生成《员工差旅管理制度》（Word 文档，正文 ")
    assert "2 章、1 张表，模板《公文》）。" in text and "**一、总则**（" in text and "**二、附则**（" in text
    assert "- 已自动修正 2 处" in text and "出稿分工：甲 规划大纲、乙 撰写正文，平台校验排版。" in text
    assert "换模板 / 导出为… / 修改" in text and "为了规范出差审批" not in text                  # 对话里不给正文
    assert _ds_summary("pptx", deck).startswith("已生成《2027 销售规划》（演示文稿，") and "**市场机会**（2 页）" in _ds_summary("pptx", deck)
    assert _ds_summary("xlsx", "# 台账\n\n| a | b |\n|---|---|\n| 1 | 2 |\n").startswith("已生成《台账》（Excel 工作簿，1 张表）。")


# ---------- 对话轮 ----------

@pytest.fixture
def ds_env(chat_env, monkeypatch):  # noqa: F811 —— chat_env 是上面注册的夹具，不是那个导入名
    """开关打开；意图判定、内容生产、沙箱提交都换成替身（不调模型、不起子进程）。源存在内存里，任务行是真的。
    返回的是对话夹具那一份（toks / calls 是同一个对象），多带 classify（替身意图的返回值）、ds_calls（替身被调到的记录）、sources。"""
    run_async(settings.set_enabled(True, by="u1"))
    env = dict(chat_env)
    env.update(classify=None, ds_calls=[], sources={}, draft=SimpleNamespace(
        markdown=MD, warnings=["已自动修正 2 处"], stats={"models": {"plan": "m-plan", "write": "m-write"}}))

    async def chain(role="fast", username=""):
        return [("m-" + role, "", "", {})]

    async def draft(brief, **kw):
        env["ds_calls"].append({"draft": kw})
        return env["draft"]

    async def classify(text, *, prev=None, complete=None, chain=None, explicit=None):
        env["ds_calls"].append({"classify": text, "prev": dict(prev or {})})
        res = env["classify"]
        return res(text, prev) if callable(res) else res

    async def save_source(job_id, source):
        env["sources"][int(job_id)] = source
        return "memory"

    def load_source(job_id):
        return env["sources"].get(int(job_id))

    async def spawn(owner, name, source, *, wm=True, **kw):
        async with db.async_session() as s:
            j = db.DocJob(job_type="docstudio", input_name=name, owner=owner, status="done", created_at="t",
                          artifact=f"job{len(env['sources']) + 1}_{name}.{source['format']}")
            s.add(j)
            await s.commit()
            jid = j.id
        env["sources"][jid] = dict(source)                     # 真 spawn_docstudio 建任务时就落盘源；替身记进内存
        env["ds_calls"].append({"spawn": (jid, name, source["format"], source["template"], wm)})
        return {"id": jid, "name": name, "ext": source["format"], "queue_pos": 0}

    monkeypatch.setattr(composer, "default_chain", chain)
    monkeypatch.setattr(composer, "draft", draft)
    monkeypatch.setattr(intent, "classify", classify)
    monkeypatch.setattr(sandbox, "save_source", save_source, raising=False)
    monkeypatch.setattr(sandbox, "load_source", load_source, raising=False)
    monkeypatch.setattr(sandbox, "spawn_docstudio", spawn, raising=False)
    yield env
    run_async(settings.set_enabled(False, by="u1"))


def _text(evs):
    return "".join(e.get("text", "") for e in evs if e.get("type") == "delta")


def test_switch_off_the_doc_turn_never_asks_the_intent(chat_env, monkeypatch):  # noqa: F811 —— 同上，夹具
    """开关没开（默认）：像出稿的话照旧走原流程（出稿流水线），意图判定一次都不调。"""
    async def never(*a, **k):
        raise AssertionError("开关关着时不该判意图")
    monkeypatch.setattr(intent, "classify", never)
    legacy(monkeypatch)
    st, _h, evs = ask(chat_env, {"query": "写一份员工差旅管理制度 Word 文档"})
    art = next(e for e in evs if e["type"] == "artifact")
    assert st == 200 and art["job_id"] == 8801 and art["ext"] == "docx" and "source_kind" not in art   # 旧流水线出的，产物事件不带新字段


def test_switch_on_a_plain_question_does_not_ask_the_intent(ds_env):
    st, _h, evs = ask(ds_env, {"query": "今天天气怎么样"})
    assert st == 200 and _text(evs) == "默认回答" and not [c for c in ds_env["ds_calls"] if "classify" in c]


def test_ask_replies_with_clickable_options_and_calls_no_chat_model(ds_env):
    ds_env["classify"] = IntentResult(Intent.NONE, by=BY_ASK, ask="你是想对上一份Word换模板、改内容，还是另做一份？",
                                      options=["换个模板", "修改内容", "另做一份"])
    st, _h, evs = ask(ds_env, {"query": "帮我把那份 Word 再弄一下"})     # 点名了格式才过闸门；具体要什么由意图判定说了算
    t = types(evs)
    assert st == 200 and t[0] == "meta" and t[-1] == "done" and "artifact" not in t
    assert _text(evs).startswith("你是想对上一份Word换模板、改内容，还是另做一份？") and "1. 换个模板" in _text(evs)
    assert next(e for e in evs if e["type"] == "suggest")["items"] == ["换个模板", "修改内容", "另做一份"]
    assert ds_env["calls"] == [] and [c["classify"] for c in ds_env["ds_calls"]] == ["帮我把那份 Word 再弄一下"]


def test_new_doc_emits_artifact_summary_and_roles(ds_env):
    ds_env["classify"] = IntentResult(Intent.NEW, format="docx", by=BY_RULE)
    st, _h, evs = ask(ds_env, {"query": "写一份员工差旅管理制度 Word 文档"})
    t = types(evs)
    art = next(e for e in evs if e["type"] == "artifact")
    assert st == 200 and t.index("tool") < t.index("artifact") < t.index("delta") and t[-1] == "done"
    assert (art["src"], art["ext"], art["style"], art["label"], art["source_kind"]) == ("job", "docx", "gongwen", "生成 Word 文档", "docstudio")
    text = _text(evs)
    assert text.startswith("已生成《员工差旅管理制度》（Word 文档，正文 ") and "模板《公文》" in text
    assert "出稿分工：m-plan 规划大纲、m-write 撰写正文，平台校验排版。" in text and "- 已自动修正 2 处" in text
    assert next(e for e in evs if e["type"] == "suggest")["items"] == ["导出成 PDF"]
    draft = next(c["draft"] for c in ds_env["ds_calls"] if "draft" in c)
    assert draft["format"] == "docx" and draft["level"] == "auto" and draft["extras"]["username"] == "u1"
    assert draft["options"]["toc"] is True and "wm" not in draft["options"]                 # 请求没指定水印：按系统策略
    spawn = next(c["spawn"] for c in ds_env["ds_calls"] if "spawn" in c)
    assert spawn[1:4] == ("员工差旅管理制度", "docx", "gongwen") and spawn[4] is True
    assert ds_env["calls"] == []                                                     # 对话模型一次都没调
    async def meta_of(cid):
        async with db.async_session() as s:
            return (await s.execute(sa.select(db.Message.meta).where(db.Message.conv_id == cid, db.Message.role == "assistant")
                                    .order_by(db.Message.id.desc()).limit(1))).scalar_one()
    m = run_async(meta_of(conv_of(evs)))
    assert m.get("artifact_job_id") == art["job_id"] and m.get("artifact_ext") == "docx" and m.get("artifact_style") == "gongwen"
    assert m.get("artifact_source_kind") == "docstudio"                    # 历史回放据此显示产物卡上的三个操作
    rows = run_async(_audit_rows("u1"))
    assert [r for r in rows if r[0] == "doc_create"] == [("doc_create", f"job{art['job_id']} · docx · 模板 gongwen")]


async def _audit_rows(user):
    async with db.async_session() as s:
        return [(r.action, r.object) for r in (await s.execute(
            sa.select(db.AuditLog).where(db.AuditLog.user == user).order_by(db.AuditLog.id))).scalars()]


def test_restyle_revise_ask_and_legacy_previous(ds_env):
    """第二轮起：换模板不调内容生产；只说「修改内容」没给意见要接着问；上一份是旧路径出的要说明。"""
    ds_env["classify"] = IntentResult(Intent.NEW, format="docx", by=BY_RULE)
    st, _h, evs = ask(ds_env, {"query": "写一份员工差旅管理制度 Word 文档"})
    cid, first = conv_of(evs), next(e for e in evs if e["type"] == "artifact")["job_id"]
    n_draft = len([c for c in ds_env["ds_calls"] if "draft" in c])

    ds_env["classify"] = IntentResult(Intent.RESTYLE, format="docx", template="zhidu", by=BY_RULE)
    st, _h, evs = ask(ds_env, {"query": "换个模板", "conv_id": cid})
    art = next(e for e in evs if e["type"] == "artifact")
    assert art["job_id"] != first and art["style"] == "zhidu" and art["ext"] == "docx"
    assert "换成《制度》模板重新排版，内容没变、没有调模型" in _text(evs)
    assert len([c for c in ds_env["ds_calls"] if "draft" in c]) == n_draft                    # 换模板不写稿
    assert ds_env["sources"][art["job_id"]]["template"] == "zhidu" and ds_env["sources"][art["job_id"]]["markdown"] == MD

    ds_env["classify"] = IntentResult(Intent.REVISE, format="docx", feedback="", by=BY_RULE)
    st, _h, evs = ask(ds_env, {"query": "修改内容", "conv_id": cid})
    assert "artifact" not in types(evs) and _text(evs).startswith("想改哪里？")

    prev_jobs = set(ds_env["sources"])
    ds_env["sources"].pop(art["job_id"])                                                  # 上一份的源没了 = 旧路径出的产物
    st, _h, evs = ask(ds_env, {"query": "换个模板", "conv_id": cid})
    assert "artifact" not in types(evs) and "旧版出的" in _text(evs) and set(ds_env["sources"]) == prev_jobs - {art["job_id"]}
    assert ds_env["calls"] == []


def test_unrelated_intents_fall_through_to_the_legacy_pipeline(ds_env, monkeypatch):
    """与出稿无关 / 续写：不接，照旧走原流程（护栏的另一侧：新路径不抢，也不让用户空手）。"""
    legacy(monkeypatch)
    for res in (IntentResult(Intent.NONE, by=BY_MODEL), IntentResult(Intent.CONTINUE, by=BY_RULE)):
        ds_env["classify"] = res
        st, _h, evs = ask(ds_env, {"query": "写一份员工差旅管理制度 Word 文档"})
        art = next(e for e in evs if e["type"] == "artifact")
        assert st == 200 and art["job_id"] == 8801 and "source_kind" not in art, res
    assert ds_env["calls"] == [] and not [c for c in ds_env["ds_calls"] if "draft" in c or "spawn" in c]
