# -*- coding: utf-8 -*-
"""对话记忆窗口（D136）：历史按模型实际窗口伸缩 + 小窗口自动滚动摘要。

此前两道限制写死、与模型无关：未压缩的会话只取最近 10 条消息（=5 轮），且历史一律按 7000 token 截断
（给本地 4B 的 8K 窗口写的）——选 100 万窗口的 glm-5.4 也只送 5～6 轮，用户体感「只能聊 6 轮」。
钉住：
- 历史预算按模型窗口算：4B 5120、30B 23076、glm-5.4 55844；输出预留本地按 max_tokens（小窗口最多 1/4
  窗口）、外联留 8192；余量小窗口按 1/8 收缩；
- 按预算最新优先装填，保持「最近一段连续原文」；单条截短随预算伸缩（2000～12000 字）；
- 装不下的早期对话并进已有摘要（滚动），摘要模型优先用快速档；摘要落库、与手动压缩同一组字段。"""
import types

import pytest
from conftest import run_async

from hanhai_server import db
from hanhai_server.routers import chat


def _m(mid, role, content):
    return types.SimpleNamespace(id=mid, role=role, content=content)


def _names(msgs):          # 装填结果里保留的消息是 dict、被挤出去的是原对象
    return [x["id"] if isinstance(x, dict) else x.id for x in msgs]


# ---------- 容量与预算 ----------

def test_history_budget_follows_the_model_window():
    b = chat._hist_budget_for
    # 本地 4B（8192 / 4096）：max_tokens 是窗口的一半 → 输出只留 1/4 窗口（2048），余量 1/8（1024）
    assert b(8192, 4096) == 5120 == 8192 - 8192 // 4 - 8192 // 8
    assert b(8192, 4096, 4000) == chat._HIST_BUDGET_MIN                       # 再减工具表就只剩底线
    assert b(16384, 4096) == 16384 - 4096 - chat._CTX_MARGIN                  # max_tokens 不超过 1/4 窗口：按 max_tokens 留
    assert b(32768, 8192) == 32768 - 8192 - chat._CTX_MARGIN == 23076         # 本地 30B（8192 正好是 1/4 窗口）
    assert b(32768, 16384) == 23076                                            # max_tokens 超过 1/4 窗口：也只留 1/4
    # glm-5.4：窗口 100 万但封顶 65536；外联输出只留 8192；减工具表
    assert b(1048576, 32768, 2840, local=False) == 65536 - 8192 - 2840 - chat._CTX_MARGIN
    assert b(200000, 8192, local=False) == chat._WINDOW_TOKEN_CAP - 8192 - chat._CTX_MARGIN   # 窗口再大也封顶
    assert b(2048, 4096) == chat._HIST_BUDGET_MIN                             # 窗口比输出还小：不出现负预算


def test_low_water_budget_leaves_room_for_the_new_summary():
    lw = chat._low_water_budget
    assert lw(5000) == 3000                       # 常规：让出四成（2000）远多于摘要体量
    assert lw(2000) == 1000                       # 让出的不够：按摘要体量让（2000 − 1000）
    assert lw(600) <= 0                           # 预算快用完：原文全部并进摘要


def test_model_capacity_slot_first_then_registry(monkeypatch):
    async def slot(base):
        return 32768 if base.endswith("8083/v1") else 0

    monkeypatch.setattr(chat, "_slot_ctx", slot)
    slow = ("qwen3-30b-a3b", "http://127.0.0.1:8083/v1", "", {})
    four = ("qwen3-4b", "http://127.0.0.1:8081/v1", "", {"context_len": 16384})
    big = ("glm-5.4", "https://example.com/v4", "", {"context_len": 1048576})
    unknown = ("glm-5.3", "https://example.com/v4", "", {"context_len": 0})
    assert run_async(chat._model_ctx([slow])) == (32768, True)                # 本地引擎：每槽实际大小
    assert run_async(chat._model_ctx([four])) == (16384, True)                # 引擎没应答 /slots：退到注册表
    assert run_async(chat._model_ctx([big])) == (1048576, False)              # 外联：注册表窗口
    assert run_async(chat._model_ctx([unknown])) == (chat._DEFAULT_CTX, False)   # 没填窗口的外联模型：按 32768
    assert run_async(chat._model_ctx([])) == (chat._DEFAULT_CTX, False)


# ---------- 装填 ----------

def test_fit_history_keeps_the_newest_continuous_run():
    msgs = [_m(i, "user" if i % 2 else "assistant", f"消息{i}" * 40) for i in range(1, 11)]   # 每条约 90 token（估）
    kept, evicted, cut = chat._fit_history(msgs, 10 ** 6)
    assert _names(kept) == list(range(1, 11)) and evicted == [] and cut == 0
    tok = [chat._est_tokens(m.content) for m in msgs]                          # 第 10 条 120 token，其余 90
    kept, evicted, cut = chat._fit_history(msgs, sum(tok[6:]) + 10)            # 只装得下最新 4 条
    assert _names(kept) == [7, 8, 9, 10] and _names(evicted) == [1, 2, 3, 4, 5, 6] and cut == 0
    kept, evicted, _ = chat._fit_history(msgs, tok[0] // 2)                     # 最新一条都装不下：全部留给摘要
    assert kept == [] and _names(evicted) == list(range(1, 11))
    kept, evicted, _ = chat._fit_history(msgs, sum(tok[7:]) + 10)              # 装得下 3 条：最新 3 条是「回答/问/回答」
    assert _names(kept) == [9, 10] and _names(evicted) == list(range(1, 9))    # 原文不从一条回答说起：那条回答也归摘要
    assert kept[0]["role"] == "user" and set(kept[0]) == {"id", "role", "content"}


def test_fit_history_truncates_a_single_message_by_budget():
    long = _m(1, "assistant", "长" * 30000)
    small = _m(2, "user", "问")
    t2000 = chat._est_tokens("长" * 2000)
    kept, _, cut = chat._fit_history([long, small], t2000 + chat._est_tokens("问") + 10)   # 小窗口：单条仍按 2000 字截
    assert _names(kept) == [1, 2] and cut == 1
    kept, _, cut = chat._fit_history([long, small], 30000)                      # 大窗口：长回答至多带 12000 字
    assert _names(kept) == [1, 2] and cut == 1
    kept, evicted, cut = chat._fit_history([long, small], 1000)                 # 截到 2000 字还装不下：整条留给摘要
    assert _names(kept) == [2] and _names(evicted) == [1] and cut == 0          # 没保留的消息不计入「被截短」


def test_transcript_truncates_head_and_tail():
    short = [_m(1, "user", "第一句"), _m(2, "assistant", "第二句")]
    assert chat._ctx_transcript(short) == "用户：第一句\n助手：第二句"
    msgs = [_m(i, "user", f"第{i}句" + "字" * 1500) for i in range(1, 6)]       # 每条截到 1200 字
    t = chat._ctx_transcript(msgs)
    assert t.startswith("用户：第1句" + "字" * 1197) and t.endswith("用户：第5句" + "字" * 1197)   # 头 40% + 尾 60%
    assert "（中段省略 " in t and len(t) <= chat._CTX_TRANSCRIPT_CHARS + 40


# ---------- 摘要 ----------

def test_summary_prefers_the_fast_local_model(monkeypatch):
    local_slow = ("qwen3-30b-a3b", "http://127.0.0.1:8083/v1", "", {})
    local_fast = ("qwen3-4b", "http://127.0.0.1:8081/v1", "", {})
    remote = ("glm-5.4", "https://example.com/v4", "", {})
    monkeypatch.setattr(chat.cfg, "user_model_names", lambda username, kind="chat": ["qwen3-4b", "qwen3-30b-a3b"])
    monkeypatch.setattr(chat, "build_chain", lambda want="", username="": [local_fast if want == "qwen3-4b" else local_slow])
    assert chat._summary_chain([local_slow], "u")[0][0] == "qwen3-4b"          # 主模型是慢的本地 30B → 用 4B
    assert chat._summary_chain([local_fast], "u")[0][0] == "qwen3-4b"          # 主模型就是快速档
    assert chat._summary_chain([remote], "u")[0][0] == "glm-5.4"               # 外联主模型：外联快，自己压
    assert chat._summary_chain([], "u") == []


def test_auto_summary_merges_previous_summary(monkeypatch):
    seen = {}

    async def fake_complete(messages, chain, **kw):
        seen["prompt"], seen["kw"] = messages[0]["content"], kw
        return "  - 用户约定的暗号是 蓝鲸-42\n- 助手已确认  "

    monkeypatch.setattr(chat, "complete", fake_complete)
    out = run_async(chat._auto_summarize([_m(1, "user", "暗号是 蓝鲸-42")], "此前：讨论了报销", [("m", "b", "", {})]))
    assert out == "- 用户约定的暗号是 蓝鲸-42\n- 助手已确认"
    assert "[此前已有摘要" in seen["prompt"] and "此前：讨论了报销" in seen["prompt"]
    assert "用户：暗号是 蓝鲸-42" in seen["prompt"] and seen["kw"].get("think") is False

    async def too_short(messages, chain, **kw):
        return "好的"

    monkeypatch.setattr(chat, "complete", too_short)
    with pytest.raises(RuntimeError):
        run_async(chat._auto_summarize([_m(1, "user", "x")], "", [("m", "b", "", {})]))


def test_auto_summary_is_saved_like_a_manual_one(clean_db):
    async def seed():
        async with db.async_session() as s:
            s.add(db.Conversation(id=7, username="gaolei", title="长对话", created_at="11-27 10:00"))
            for i in range(1, 13):
                s.add(db.Message(id=i, conv_id=7, role="user" if i % 2 else "assistant", content=f"第{i}条"))
            await s.commit()

    run_async(seed())
    assert run_async(chat._save_auto_summary(7, "gaolei", 8, "要点：暗号 蓝鲸-42", 8, 400)) is True

    async def read():
        async with db.async_session() as s:
            c = await s.get(db.Conversation, 7)
            return c.ctx_summary, c.ctx_upto

    assert run_async(read()) == ("要点：暗号 蓝鲸-42", 8)
    assert run_async(chat._save_auto_summary(7, "lisi", 10, "x", 2, 10)) is False     # 不是本人的会话：不写
    assert run_async(read())[1] == 8
