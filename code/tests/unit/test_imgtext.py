# -*- coding: utf-8 -*-
"""对话图片附件转文字（D134，imgtext）与配套改动。

背景：图片附件此前只走视觉模型，它回什么都算图片全文（只要 ≥4 字）、不跑文字识别。视觉模型
偶发只回一句「无法识别」或一段概述——2026-11-26 conv 2972 两轮实锤，对话模型如实回答
「没收到图片」。这里钉住：
- 视觉结果过可用性检查才算读到了内容：一句托词不算、字太少不算；文字识别有字时，过不了关的
  视觉结果不并入；
- 两路都有时合并（视觉在前给版面，文字识别在后作对照），只有一路时照用那一路，都没有返回空；
- 按文件缓存：同一文件只跑一次视觉理解，并发请求共用一个任务；没读出的短时间内不反复重试；
- 图片先整理再识别：透明底 PNG 不整理时一个字都认不出；
- textproc 提取结果缓存：第二次不再解析，文件变了重新解析，条数封顶；
- 读附件期间的进度事件（兼作流心跳）：慢任务按时发、快任务不发、任务失败不往外抛；
- 读不出时的平台回复：图片与文档分开说。"""
import asyncio
import json
import os
import time
from pathlib import Path

import pytest

from hanhai_server import imgtext
from hanhai_server import llm_client
from hanhai_server import ocr
from hanhai_server import textproc as tp
from hanhai_server.routers import chat

LONG_VL = ("产品名称：中科可控W40P服务器\n单价：100000元\n数量：1台\n" * 4).strip()   # 够长的视觉结果
SHORT_REFUSAL = "抱歉，我无法识别这张图片中的文字。"
OCR_TEXT = "产品 中科可控W40P服务器\n单价 100000 元\n数量 1 台"
FONT = os.path.join(os.path.dirname(tp.__file__), "..", "..", "portal", "public", "fonts", "NotoSansSC-VF.ttf")


@pytest.fixture(autouse=True)
def _clean_caches():
    imgtext._vl_cache.clear()
    imgtext._vl_jobs.clear()
    tp._extract_cache.clear()
    yield
    imgtext._vl_cache.clear()
    imgtext._vl_jobs.clear()
    tp._extract_cache.clear()


def _stub(monkeypatch, *, vl=None, ocr="", vision=True, delay=0.0, calls=None):
    """替换视觉端点与文本提取：calls 记录调用次数。"""
    async def _vd(model, path, instr, username="", stats=None):
        if calls is not None:
            calls["vl"] = calls.get("vl", 0) + 1
        if delay:
            await asyncio.sleep(delay)
        return vl

    monkeypatch.setattr(llm_client, "vision_describe", _vd)
    monkeypatch.setattr(imgtext, "has_vision", lambda username: vision)
    monkeypatch.setattr(tp, "extract_text", lambda path, name: ocr)


def _png(tmp_path, name="报价单.png"):
    p = tmp_path / name
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    return str(p)


def _collect(agen):
    async def go():
        return [line async for line in agen]
    return asyncio.run(go())


# ---------- 可用性检查与合并 ----------

def test_vision_result_must_read_as_content():
    assert imgtext.vl_usable(LONG_VL, OCR_TEXT)                       # 正常提取：可用
    assert not imgtext.vl_usable(SHORT_REFUSAL, OCR_TEXT)             # 一句托词（conv 2972 的失败形态）
    assert not imgtext.vl_usable("", OCR_TEXT)
    assert not imgtext.vl_usable("。。。\n  \n", OCR_TEXT)              # 只有标点
    assert not imgtext.vl_usable("产品 W40P 单价 10 万", OCR_TEXT)     # 字太少：文字识别已有完整内容，不并入
    # 短但带着「看不清」的说明：文字识别有字时以文字识别为准
    assert not imgtext.vl_usable("左侧文字：产品中科可控W40P服务器；右侧表格因拍摄角度无法看清。", OCR_TEXT)
    # 汉字与 ASCII 字母数字算数，标点空白不算：产品(2) W40P(4) 单价(2) 100000(6) 元(1)
    assert imgtext.meaningful_chars("产品 W40P，单价 100000 元。\n") == 15


def test_merge_keeps_both_readings_or_whichever_exists():
    text, src = imgtext.merge(OCR_TEXT, LONG_VL)
    assert src == "视觉理解 + 文字识别"
    assert text.startswith(imgtext.VL_HEAD + LONG_VL) and text.endswith(imgtext.OCR_HEAD + OCR_TEXT)
    assert imgtext.merge(OCR_TEXT, SHORT_REFUSAL) == (OCR_TEXT, "文字识别")      # 托词不并入
    assert imgtext.merge(OCR_TEXT, "") == (OCR_TEXT, "文字识别")
    assert imgtext.merge("", "一张会议室的照片，桌上摆着十二把椅子。") == \
        ("一张会议室的照片，桌上摆着十二把椅子。", "视觉理解")                  # 纯照片：描述本身就是内容
    assert imgtext.merge("", "") == ("", "")


def test_image_text_merges_and_respects_the_i2t_switch(tmp_path, monkeypatch):
    calls = {}
    _stub(monkeypatch, vl=LONG_VL, ocr=OCR_TEXT, calls=calls)
    p = _png(tmp_path)
    text, src = asyncio.run(imgtext.image_text(p, "报价单.png", "gaolei"))
    assert src == "视觉理解 + 文字识别" and LONG_VL in text and OCR_TEXT in text
    text2, src2 = asyncio.run(imgtext.image_text(p, "报价单.png", "gaolei", use_vl=False))   # caps.i2t=false
    assert (text2, src2) == (OCR_TEXT, "文字识别")
    _stub(monkeypatch, vl=LONG_VL, ocr=OCR_TEXT, vision=False)        # 该账号没有视觉端点
    text3, src3 = asyncio.run(imgtext.image_text(p, "报价单.png", "gaolei"))
    assert (text3, src3) == (OCR_TEXT, "文字识别") and calls["vl"] == 1


def test_vision_refusal_never_replaces_ocr_text(tmp_path, monkeypatch):
    """2026-11-26 的失败形态：视觉只回一句托词。旧代码据此当成图片全文；现在文字识别的结果照带。"""
    _stub(monkeypatch, vl=SHORT_REFUSAL, ocr=OCR_TEXT)
    text, src = asyncio.run(imgtext.image_text(_png(tmp_path), "报价单.png", "gaolei"))
    assert (text, src) == (OCR_TEXT, "文字识别")


def test_rich_ocr_answers_first_turn_without_waiting_for_vision(tmp_path, monkeypatch):
    """文字识别已经读到足够多的字（整页扫描件）：首轮不等视觉理解（2 分钟级，用户干等到看门狗断开），
    按文字识别的结果直接回答；视觉理解在后台跑完进缓存，下一轮两路并用。"""
    calls = {}
    rich = "".join(f"第{i}条 出差住宿费实行城市分档管理，处级及以下每晚报销上限为五百元。\n" for i in range(6))
    _stub(monkeypatch, vl=LONG_VL, ocr=rich, calls=calls, delay=0.3)
    p = _png(tmp_path)

    async def scenario():       # 同一个事件循环里：服务进程的事件循环与进程同寿命，这里不能拆成多次 asyncio.run
        t0 = time.monotonic()
        text, src = await imgtext.image_text(p, "制度扫描件.png", "gaolei")
        fast = time.monotonic() - t0
        for job in list(imgtext._vl_jobs.values()):        # 等后台的视觉理解跑完
            await job
        await asyncio.sleep(0)
        text2, src2 = await imgtext.image_text(p, "制度扫描件.png", "gaolei")
        return fast, (text, src), (text2, src2)

    fast, first, second = asyncio.run(scenario())
    assert fast < 0.2 and first == (rich.strip(), "文字识别") and calls["vl"] == 1
    assert second[1] == "视觉理解 + 文字识别" and second[0].startswith(imgtext.VL_HEAD) and calls["vl"] == 1
    # 读到的字少（照片、图表）：视觉理解这一路值得等
    _stub(monkeypatch, vl=LONG_VL, ocr="一张图", calls=calls, delay=0.05)
    text3, src3 = asyncio.run(imgtext.image_text(_png(tmp_path, "照片.png"), "照片.png", "gaolei"))
    assert src3 == "视觉理解 + 文字识别" and text3.startswith(imgtext.VL_HEAD)


# ---------- 缓存 ----------

def test_vision_runs_once_per_file_and_concurrent_requests_share_it(tmp_path, monkeypatch):
    calls = {}
    _stub(monkeypatch, vl=LONG_VL, ocr=OCR_TEXT, calls=calls, delay=0.05)
    p = _png(tmp_path)

    async def twice():
        return await asyncio.gather(imgtext.vision_text(p, "gaolei"), imgtext.vision_text(p, "gaolei"))

    a, b = asyncio.run(twice())
    assert a == b == LONG_VL and calls["vl"] == 1
    assert asyncio.run(imgtext.vision_text(p, "gaolei")) == LONG_VL and calls["vl"] == 1     # 再问：走缓存
    Path(p).write_bytes(b"\x89PNG\r\n\x1a\nchanged")             # 文件变了（大小 / 修改时间）
    assert asyncio.run(imgtext.vision_text(p, "gaolei")) == LONG_VL and calls["vl"] == 2     # 重做


def test_failed_vision_is_cached_briefly_then_retried(tmp_path, monkeypatch):
    calls = {}
    _stub(monkeypatch, vl="", ocr=OCR_TEXT, calls=calls)
    p = _png(tmp_path)
    assert asyncio.run(imgtext.vision_text(p, "gaolei")) == ""
    assert asyncio.run(imgtext.vision_text(p, "gaolei")) == ""
    assert calls["vl"] == 1                                   # 刚超时 / 没读出：紧接着的追问不再白等
    key = next(iter(imgtext._vl_cache))
    imgtext._vl_cache[key] = (imgtext._vl_cache[key][0], imgtext._vl_cache[key][1] - imgtext.VL_NEG_TTL - 1)
    asyncio.run(imgtext.vision_text(p, "gaolei"))
    assert calls["vl"] == 2                                   # 过了有效期可以再试


def test_warm_vl_runs_in_background_only_with_vision(tmp_path, monkeypatch):
    calls = {}
    p = _png(tmp_path)

    async def warm_and_wait():
        imgtext.warm_vl(p, "gaolei")
        for job in list(imgtext._vl_jobs.values()):
            await job
        await asyncio.sleep(0)                                # 让完成回调（登记缓存）跑完

    _stub(monkeypatch, vl=LONG_VL, vision=False, calls=calls)
    asyncio.run(warm_and_wait())
    assert calls.get("vl", 0) == 0 and not imgtext._vl_jobs       # 没有视觉端点：不派发
    _stub(monkeypatch, vl=LONG_VL, vision=True, calls=calls)
    asyncio.run(warm_and_wait())
    asyncio.run(warm_and_wait())                                 # 已有缓存：不重复派发
    assert calls["vl"] == 1 and p in (k[0] for k in imgtext._vl_cache)
    assert asyncio.run(imgtext.vision_text(p, "gaolei")) == LONG_VL and calls["vl"] == 1


# ---------- 图片先整理再识别（真识别引擎） ----------

def test_transparent_png_is_flattened_before_ocr(tmp_path):
    """透明底 PNG：不整理时识别引擎把透明处当黑底，黑字一个都认不出（旧路径实测 0 字）。"""
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGBA", (1000, 200), (0, 0, 0, 0))
    font = ImageFont.truetype(FONT, 46)
    try:
        font.set_variation_by_axes([400])
    except Exception:  # noqa: BLE001
        pass
    ImageDraw.Draw(im).text((40, 60), "报价单编号 BJ-2026-1108", fill=(10, 10, 10), font=font)
    p = tmp_path / "透明底.png"
    im.save(str(p), format="PNG")
    assert ocr._run(str(p)).strip() == ""                     # 对照：不整理确实认不出（前提变了这条要跟着看）
    assert "BJ-2026-1108" in ocr.file_text(str(p))
    tiny = tmp_path / "图标.png"                              # 图标级小图不是可识别的位图：空串，不抛
    Image.new("RGB", (40, 40), "white").save(str(tiny), format="PNG")
    assert ocr.file_text(str(tiny)) == ""


# ---------- textproc 提取结果缓存 ----------

def test_extract_cache_reuses_result_until_file_changes(tmp_path, monkeypatch):
    calls = {"n": 0}

    def _fake(path, name):
        calls["n"] += 1
        return f"内容{calls['n']}", ""

    monkeypatch.setattr(tp, "_extract_text_uncached", _fake)
    p = tmp_path / "合同样本.docx"
    p.write_bytes(b"x")
    assert tp.extract_text_detail(str(p), "合同样本.docx") == ("内容1", "")
    assert tp.extract_text_detail(str(p), "合同样本.docx") == ("内容1", "") and calls["n"] == 1
    p.write_bytes(b"xy")                                       # 文件变了（大小 / 修改时间）
    assert tp.extract_text_detail(str(p), "合同样本.docx") == ("内容2", "") and calls["n"] == 2
    for i in range(tp._EXTRACT_CACHE_MAX + 5):                 # 条数封顶：最老的先出
        q = tmp_path / f"t{i}.txt"
        q.write_text("x", encoding="utf-8")
        tp.extract_text_detail(str(q), "t.txt")
    assert len(tp._extract_cache) == tp._EXTRACT_CACHE_MAX
    assert not any(k[0] == os.path.abspath(str(p)) for k in tp._extract_cache)


# ---------- 读附件期间的进度事件 ----------

def test_progress_events_while_reading_and_never_mask_failures(monkeypatch):
    monkeypatch.setattr(chat, "_PROGRESS_FIRST", 0.01)
    monkeypatch.setattr(chat, "_PROGRESS_EVERY", 0.02)

    async def slow():
        await asyncio.sleep(0.09)
        return ("图片文字", "视觉理解 + 文字识别")

    out: list = []
    lines = _collect(chat._read_with_progress(slow(), "正在识别图片文字", out, "t"))
    evs = [json.loads(line[len("data: "):]) for line in lines]
    assert len(evs) >= 2 and all(e["type"] == "progress" for e in evs)      # 慢任务：按时发（流心跳）
    assert all(e["text"].startswith("正在识别图片文字 · 已等待 ") for e in evs)
    assert out == [("图片文字", "视觉理解 + 文字识别")]

    async def boom():
        raise RuntimeError("disk error")

    out2: list = []
    assert _collect(chat._read_with_progress(boom(), "x", out2, "t")) == [] and out2 == []   # 失败不往外抛

    async def fast():
        return ("正文", "")

    out3: list = []
    assert _collect(chat._read_with_progress(fast(), "正在读取附件", out3, "t")) == []        # 快任务：不发进度
    assert out3 == [("正文", "")]


# ---------- 读不出时的平台回复 ----------

def test_unreadable_text_differs_for_images_and_documents():
    img = chat._unreadable_text("报价单.png", True, True)
    assert "无法读取图片《报价单.png》" in img and "视觉理解也没有给出结果" in img
    assert "更清晰的图片" in img and "文字版 PDF" not in img
    assert "视觉理解" not in chat._unreadable_text("报价单.png", True, False)
    doc = chat._unreadable_text("扫描件.pdf", False, False)
    assert "无法读取附件《扫描件.pdf》" in doc and "文字版 PDF" in doc and "视觉理解" not in doc
