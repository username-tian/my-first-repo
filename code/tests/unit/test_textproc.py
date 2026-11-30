# -*- coding: utf-8 -*-
"""textproc 纯函数单元测试（分块 / 分词 / 宽松 JSON / 重叠取证）与 llm_client.strip_think。"""
import json
import os
import sys

from hanhai_server import llm_client
from hanhai_server import textproc as tp

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_split_chunks_aggregates_blank_line_paragraphs():
    """现行口径：按空行段落聚合到 chunk_size 附近。
    已知局限（D129 登记、待专项轮）：没有空行的长段落不会被再切——Word 文档段落间是单换行，
    整篇会落成 1 个切片。这里不断言该局限，避免把它锁成「期望行为」。"""
    paras = [f"第{i}条 " + "内容" * 60 for i in range(12)]          # 每段 123 字
    doc = "\n\n".join(paras)
    chunks = tp.split_chunks(doc, chunk_size=300)
    assert len(chunks) > 3 and all(len(c) < 300 + 130 for c in chunks)
    assert "".join(c.replace("\n", "") for c in chunks) == doc.replace("\n", "")   # 不丢字


def test_bm25_tokens_handles_chinese_and_ascii():
    toks = tp.bm25_tokens("差旅住宿标准 Travel-Expense 450元")
    assert "travel" in toks and "expense" in toks and "450" in toks
    assert len([t for t in toks if "差旅" in t or "住宿" in t]) >= 2


def test_json_loose_repairs_trailing_comma_and_fences():
    assert tp.json_loose('```json\n{"a": 1, "b": [1, 2,],}\n```') == {"a": 1, "b": [1, 2]}
    assert tp.json_loose('前言 {"k": "v"} 后记') == {"k": "v"}
    assert tp.json_loose("前言 {'k': 'v'} 后记") is None       # 单引号不是 JSON：不猜，交调用方重试
    assert tp.json_loose("完全不是 JSON") is None           # 解析不了返回 None，不抛（调用方重试/兜底）


def test_json_loose_returns_the_outermost_value():
    """D129：对象里带数组时必须返回对象（原先先截 [..]，返回内层数组）。"""
    obj = '{"title":"项目名称","items":["考核目标一","成果承诺二"],"budget":"100万","cycle":"3年"}'
    assert tp.json_loose(obj) == json.loads(obj)
    assert tp.json_loose('```json\n{"type":"项目申请书","points":["要点1","要点2"]}\n```')["type"] == "项目申请书"
    arr = '[{"no":1,"status":"达标","findings":["a"]},{"no":2,"status":"需补充"}]'      # 顶层数组：行为不变
    assert tp.json_loose(f"结果如下：{arr}") == json.loads(arr)
    assert tp.json_loose('说明 [备注] {"a": 1}') == {"a": 1}                           # 外层截取失败会退到下一个


def test_overlap_chunks_prefers_matching_parts():
    chunks = [f"第{i}段：内容{i}" for i in range(50)]
    picked = tp.overlap_chunks("第7段", chunks, k=3)
    assert picked[0].startswith("第7段") and len(picked) <= 3


def test_extract_detail_rejects_binary_as_text(tmp_path):
    p = tmp_path / "x.txt"
    p.write_bytes(bytes(range(256)) * 20)
    text, reason = tp.extract_text_detail(str(p), "x.txt")
    assert text == "" and "二进制" in reason


def test_strip_think():
    assert llm_client.strip_think("<think>推理</think>答案") == ("答案", 2)        # 思考字数不含标签
    assert llm_client.strip_think("无思考") == ("无思考", 0)
    assert llm_client.strip_think("<think>只有开标签") == ("", 5)
    assert llm_client.strip_think(None) == ("", 0)


def test_payload_has_no_think_dialect_for_local():
    body = llm_client._payload("m", {}, [{"role": "user", "content": "hi"}], base="http://127.0.0.1:8081/v1",
                               stream=False, temperature=0.1, think=False, max_tokens=None)
    assert body["max_tokens"] == llm_client.DEFAULT_MAX_TOKENS
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert "tools" not in body
