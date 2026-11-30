# -*- coding: utf-8 -*-
"""标书工作台的容错件（D132，多文件上传轮）：判定序号解析、批处理 JSON 重试、按句取证据、
多份原件拼接与「读不出文字」的说明。

背景：隔离实例（4B 档）上同一份夹具昨天 27 项全过、今天判定全部落到默认值。离线重放确认
不是文件名行挤掉了证据，而是小模型回的判定时对时错——这里把「错了也能看懂、能补救」钉住。"""
import asyncio
from types import SimpleNamespace

from hanhai_server import textproc as tp
from hanhai_server.routers import bid


def test_req_no_tolerates_model_variants():
    assert [bid._req_no(v) for v in (1, "7", "R7", "7.", 7.0, "第7条", "I7")] == [1, 7, 7, 7, 7, 7, 7]
    assert bid._req_no(None) == 0 and bid._req_no("") == 0 and bid._req_no("无") == 0


def test_llm_json_retries_once_then_gives_up(monkeypatch):
    calls = []

    async def prose_then_json(messages, chain, **kw):
        calls.append(kw.get("temperature"))
        return "我认为第一条符合要求。" if len(calls) == 1 else '[{"no": 1, "status": "响应"}]'

    monkeypatch.setattr(bid, "complete", prose_then_json)
    assert asyncio.run(bid._llm_json("提示", [])) == [{"no": 1, "status": "响应"}]
    assert calls == [0.15, 0.0]                                   # 重试一次，且改成贪心解码

    async def always_prose(messages, chain, **kw):
        return "抱歉，我无法判断。"

    monkeypatch.setattr(bid, "complete", always_prose)
    assert asyncio.run(bid._llm_json("提示", [])) is None         # 仍失败：交给调用方按「无判定」处理，不抛


def test_evidence_by_sentence_drops_header_and_unrelated_lines():
    filler = "\n".join("公司概况介绍，此处为与要求无关的说明文字。" for _ in range(12))     # 不带数字：免得与「3年」撞上
    text = "【文件】投标文件-商务标.docx\n" + filler + "\n质保承诺：我公司提供自验收合格起2年的免费质保与升级维护服务。"
    chunks = tp.split_chunks(text, 500)
    assert len(chunks) == 1                                       # 整份落在同一块里：差别只来自取法
    whole = tp.overlap_chunks("质保期不少于3年，含免费升级维护", chunks)[0]
    by_sentence = tp.overlap_chunks("质保期不少于3年，含免费升级维护", chunks, sentences=True)[0]
    assert "质保承诺" in whole and "【文件】" in whole             # 整段截断：文件名行与无关内容一并带上
    assert by_sentence.startswith("质保承诺") and "2年" in by_sentence and "【文件】" not in by_sentence
    assert tp.overlap_chunks("设备巡检值班安排表", chunks, sentences=True) == []       # 块级不命中：行为不变


def test_read_files_merges_in_order_and_reports_unreadable(tmp_path):
    (tmp_path / "正文.txt").write_text("第一条 投标保证金拾万元。", encoding="utf-8")
    (tmp_path / "澄清.txt").write_text("补充要求：不接受联合体投标。", encoding="utf-8")
    (tmp_path / "空稿.txt").write_text("", encoding="utf-8")
    files = [SimpleNamespace(path=str(tmp_path / n), filename=n) for n in ("正文.txt", "空稿.txt", "澄清.txt")]
    text, skipped = asyncio.run(bid._read_files(files))
    assert text == "【文件】正文.txt\n第一条 投标保证金拾万元。\n\n【文件】澄清.txt\n补充要求：不接受联合体投标。"
    assert [s["name"] for s in skipped] == ["空稿.txt"] and skipped[0]["reason"]   # 读不出的那份被点名，不拖垮其余
    assert bid._label(files[:1]) == "正文.txt" and bid._label(files) == "正文.txt 等 3 份"
    why = bid._too_little("招标文件", skipped)
    assert "招标文件文字层过少" in why and "空稿.txt：" in why     # 说清是哪一份、为什么
