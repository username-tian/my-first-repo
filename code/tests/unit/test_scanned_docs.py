# -*- coding: utf-8 -*-
"""扫描件 / 纯图片稿的图片文字识别（2026-11-26）。

Word / PDF / PPT 里没有文字层、每页是一张图（身份证扫描件、盖章页、扫描的招标文件）：
此前一律报「读不出文字：可能只有图片或扫描页」。现在文字层读不出实质内容时，把文档里
内嵌的图片逐张 OCR、接在文字层后面（ocr.layer_text + formats/images）。钉住五件事：
- docx / 改了扩展名的 docx / 图片型 PDF / pptx 都能读出图里的字，每张图一块「【图片 n】」；
- 识别是补救：文字层够厚的文档不花识别的工夫（配图不是正文）；封面打字、正文扫描的补齐；
- 图里确实没字（空白页）时照旧「读不出」，原因说清试过识别、该怎么办；
- 对照：把识别这一步关掉，同一个文件回到「读不出」——断言盯的确实是识别结果；
- 从老格式二进制里切图：切得出完整原图、不切半截图。

样本图片用仓库自带的思源黑体现场渲染（portal/public/fonts 是入库文件），不依赖测试机字体。"""
import io
import os

import pytest

from hanhai_server import ocr
from hanhai_server import textproc as tp
from hanhai_server.formats import images as img

_FONT = os.path.join(os.path.dirname(tp.__file__), "..", "..", "portal", "public", "fonts", "NotoSansSC-VF.ttf")
CARD = ["中华人民共和国居民身份证", "签发机关 汉海市公安局", "有效期限 2026.01.01-2036.01.01"]


def _png(lines, size=(1000, 320), bg="white") -> bytes:
    """渲染一张「扫描页」：白底黑字。"""
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGB", size, bg)
    font = ImageFont.truetype(_FONT, 40)
    try:
        font.set_variation_by_axes([400])             # 可变字体默认是细体：调到常规字重，贴近印刷扫描件
    except Exception:
        pass
    d = ImageDraw.Draw(im)
    for i, line in enumerate(lines):
        d.text((40, 40 + i * 80), line, fill=(10, 10, 10), font=font)
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


def _docx(path, pictures=(), paragraphs=()) -> str:
    from docx import Document
    from docx.shared import Inches
    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    for i, blob in enumerate(pictures):
        doc.add_picture(io.BytesIO(blob), width=Inches(5))
        if i < len(pictures) - 1:
            doc.add_page_break()
    doc.save(str(path))
    return str(path)


@pytest.fixture(scope="module")
def warm_ocr():
    """模型加载只做一次（约 3-5 秒），免得每条用例各付一遍。"""
    ocr._blob_text(_png(["预热"]))
    return True


def test_scanned_docx_is_read_from_its_pictures(tmp_path, monkeypatch, warm_ocr):
    front = _png(CARD)
    back = _png(["姓名 张三", "住址 汉海市明微区瀚海路 1 号", "公民身份号码 110101199001011234"])
    path = _docx(tmp_path / "证件扫描件.docx", [front, back])
    text, why = tp.extract_text_detail(path, "证件扫描件.docx")
    assert why == "" and text.count("【图片") == 2, (why, text[:80])
    for word in ("居民身份证", "签发机关", "有效期限", "姓名", "住址", "公民身份号码"):
        assert word in text, word
    assert text.index("居民身份证") < text.index("公民身份号码")        # 按文档先后：正面在前

    monkeypatch.setattr(ocr, "layer_text", lambda text, kind, p, d: (text, 0, 2, False))   # 对照：关掉识别 ＝ 修复前
    tp._extract_cache.clear()                      # 提取结果按文件缓存（D134）：对照这一遍要真读
    old_text, old_why = tp.extract_text_detail(path, "证件扫描件.docx")
    assert old_text == "" and "读不出文字" in old_why


def test_renamed_docx_is_still_recognized(tmp_path, warm_ocr):
    """文件名是 .doc、内容其实是 docx（改扩展名过上传限制是常态）：按真实类型取图。"""
    path = _docx(tmp_path / "盖章页.doc", [_png(CARD)])
    text, why = tp.extract_text_detail(path, "盖章页.doc")
    assert why == "" and "签发机关" in text and "【图片1】" in text, why


def test_picture_only_pdf_is_read(tmp_path, warm_ocr):
    from PIL import Image
    page = Image.open(io.BytesIO(_png(["差旅费管理办法", "处级及以下人员住宿费每晚报销上限为五百元"])))
    path = tmp_path / "扫描件.pdf"
    page.save(str(path), "PDF")
    text, why = tp.extract_text_detail(str(path), "扫描件.pdf")
    assert why == "" and "差旅费管理办法" in text and "五百元" in text and "【图片1】" in text, why


def test_picture_only_pptx_is_read(tmp_path, warm_ocr):
    from pptx import Presentation
    from pptx.util import Inches
    png = tmp_path / "p.png"
    png.write_bytes(_png(["汇报要点：巡检正常"]))
    prs = Presentation()
    prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_picture(str(png), Inches(1), Inches(1))
    path = tmp_path / "图片稿.pptx"
    prs.save(str(path))
    text, why = tp.extract_text_detail(str(path), "图片稿.pptx")
    assert why == "" and "巡检正常" in text and "【图片1】" in text, why


def test_rich_text_layer_skips_picture_ocr(tmp_path, monkeypatch):
    """文字层够厚：图片是配图，不花识别的工夫（否则一份图文并茂的制度汇编要识别几分钟）。"""
    body = "".join(f"第{i}条 出差住宿费实行城市分档管理，处级及以下每晚报销上限为五百元。\n" for i in range(40))
    path = _docx(tmp_path / "制度.docx", [_png(CARD)], paragraphs=body.strip().splitlines())

    def _boom(_blob):
        raise AssertionError("文字层够厚的文档不该去识别图片")

    monkeypatch.setattr(ocr, "_blob_text", _boom)
    text, why = tp.extract_text_detail(path, "制度.docx")
    assert why == "" and "五百元" in text and "【图片" not in text


def test_typed_cover_with_scanned_body_is_completed(tmp_path, monkeypatch, warm_ocr):
    """封面是打字的、正文是扫描页：文字量相对图片张数太薄，正文要靠识别补齐。"""
    path = _docx(tmp_path / "招标文件.docx", [_png(["投标保证金为人民币拾万元整", "投标截止时间 2026 年 12 月 31 日"])],
                 paragraphs=["某单位综合管理系统招标文件"])
    text, why = tp.extract_text_detail(path, "招标文件.docx")
    assert why == "" and "招标文件" in text and "投标保证金" in text and "拾万元整" in text, why


@pytest.mark.parametrize("name,words", [
    ("空白页.docx", ("读不出文字", "图片的文字识别也没有结果", "扫描件")),      # 有图、图里没字
    ("无字稿.docx", ("读不出文字", "找不到可识别的图片")),                        # 既没文字也没有图
    ("扫描件.pdf", ("读不出文字层", "图片的文字识别也没有结果")),
])
def test_nothing_to_read_still_explains_why(tmp_path, warm_ocr, name, words):
    if name.endswith(".pdf"):
        from PIL import Image
        Image.new("RGB", (600, 800), "white").save(str(tmp_path / name), "PDF")
    else:
        _docx(tmp_path / name, [_png([], size=(600, 800))] if name.startswith("空白") else ())
    text, why = tp.extract_text_detail(str(tmp_path / name), name)
    assert text == "" and why and all(w in why for w in words), why


def test_carve_images_keeps_whole_pictures_only():
    """老格式（.doc / .ppt）取图：从二进制里按文件头切出完整的 JPEG / PNG，前后杂质与半截图不要。"""
    whole_jpeg = _png(["完整原图"], size=(400, 200))
    from PIL import Image
    buf = io.BytesIO()
    Image.open(io.BytesIO(whole_jpeg)).convert("RGB").save(buf, format="JPEG", quality=90)
    jpeg, png = buf.getvalue(), _png(["另一张"], size=(300, 200))
    junk = bytes(range(256)) * 4
    buf2 = io.BytesIO()                                    # 一张半截 JPEG（结尾被切掉）
    Image.open(io.BytesIO(whole_jpeg)).save(buf2, format="JPEG")
    truncated = buf2.getvalue()[:-40]
    carved = img.carve_images(junk + jpeg[:1] + junk + jpeg + junk + png + junk + truncated + junk)
    assert carved == [jpeg, png], [len(c) for c in carved]
    assert img.ocr_ready(jpeg) == jpeg and img.ocr_ready(png) == png


def test_ocr_ready_rejects_icons_vectors_and_broken_images():
    assert img.ocr_ready(_png(["图标"], size=(40, 40))) is None            # 图标级小图
    assert img.ocr_ready(b"\x01\x00\x00\x00" + bytes(64)) is None           # EMF/WMF 等矢量图头
    assert img.ocr_ready(_png(["坏图"])[:-30]) is None                      # 截断的 PNG
    assert img.embedded("不存在的文件", ".docx") == [] and img.count("不存在的文件", ".pdf") == 0   # 取不了当没有图片
