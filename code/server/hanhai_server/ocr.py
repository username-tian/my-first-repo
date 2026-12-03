# -*- coding: utf-8 -*-
"""文字识别（OCR）：rapidocr（PP-OCRv4 中文模型内置，CPU 离线）。两种来源——
- 直接上传的图片 / 多页 tif（textproc 按扩展名分流过来，file_text）；
- 文档里内嵌的图片（layer_text）：Word / PDF / PPT 的扫描件没有文字层，每页就是一张图。
  2026-11-26 起文字层读不出实质内容的文档自动走这里。此前这种情况只报一句
  「可能只有图片或扫描页」——同事把身份证扫描件 .docx 连传 5 次都读不出。

成本口径：识别是同步 CPU 活，在上传请求的线程里跑，所以有上限——张数（MAX_IMAGES）与总时长
（MAX_SECONDS）双封顶，超出的部分不识别，并在文字末尾如实注明。耗时与图上的文字量成正比：小图 /
截图条约 1-3 秒；A4 整页密排的扫描页（150 dpi、四五十行字）实测 12-15 秒 / 页，版面识别（kbparse_ocr）
另加约 0.1-0.2 秒 / 页——180 秒的上限大致够 12-14 页扫描件，更长的扫描件后面的页只取文字层。
入库时对话附件（textproc）与知识库（kbparse）各取一次结果，按文件内容在进程内记忆，只识别一遍。

D161（扫描件版面识别）：识别结果除了纯文本，还能带框给出（file_boxes / _run_boxes：每个框的
坐标与文字）。像一页纸的图（扫描页）交给 kbparse_ocr 做版面识别——分栏按阅读顺序、有线表格
还原成格、标题分级；layer_text 的输出口径随之变为：页面样的图给「按阅读顺序的纯文本」，
不再包「【图片 n】」（知识库入库据此再走一遍版面解析，见 routers/kb.py）；不像页面的图
（证件、截图条、小图）照旧「【图片 n】」接纯文本。"""
import io
import os
import tempfile
import threading

from PIL import Image

from .formats import images as _img

MAX_IMAGES = 150            # 单个文档最多识别的图片张数
MAX_SECONDS = 180.0         # 单个文档花在识别上的时间上限（前端单次上传 300 秒超时内留足余量）
THIN_CHARS = 2000           # 文字量达到它的文档不识别插图（正文已是文字，图片是配图）
CHARS_PER_IMAGE = 200       # 文字量低于「图片张数 × 这个数」也视为薄：封面是打字的、正文是扫描页

_OCR = None
_OCR_LOCK = threading.Lock()     # 提取已放线程池并发执行：OCR 实例的初始化与推理在此串行化


def _engine(path: str) -> list:
    """对整理好的位图文件跑识别，返回引擎的原始结果（实例懒加载，整段加锁串行）。"""
    global _OCR
    from rapidocr_onnxruntime import RapidOCR
    # OCR 实例的线程安全没有保证（模型懒加载 + 推理会话）：整段加锁串行——推理在
    # onnxruntime 内部本就多线程，串行化不损失吞吐，只保证不串结果
    with _OCR_LOCK:
        if _OCR is None:
            _OCR = RapidOCR()          # 模型加载约 3-5s，仅首次
        result, _ = _OCR(path)
    return result or []


def _run(path: str) -> str:
    """对整理好的位图文件跑识别，按行拼接返回（原接口不变）。"""
    return "\n".join(t for _b, t, _sc in _run_boxes(path))


def _run_boxes(path: str) -> list[tuple]:
    """带框的识别结果：[(x0, y0, x1, y1, 文本, 置信度)]，坐标是像素、原点在左上。
    引擎给的是四边形的四个角点，这里取它的外接矩形（印刷体的行基本是正的）。"""
    out = []
    for box, text, score in _engine(path):
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        out.append((float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys)), str(text), float(score)))
    return out


def file_text(path: str) -> str:
    """直接上传的图片做 OCR，按行拼接返回。先经 formats.images.ocr_ready 整理成认得了的位图
    （透明底 / 调色板压成白底、EXIF 方向转正——带透明通道的 PNG 与手机竖拍照片不整理就认不出，
    D134）；图标级小图、损坏图、矢量图不是可识别的位图，返回空串。未安装组件会抛 ImportError
    （由调用方归为解析失败）。"""
    with open(path, "rb") as f:
        return _blob_text(f.read())


def file_boxes(path: str) -> tuple[int, int, list, bytes] | None:
    """直接上传的图片：带框识别，返回 (宽, 高, 框, 整理后的位图字节)。不是可识别的位图返回 None。"""
    with open(path, "rb") as f:
        return _blob_boxes(f.read())


def _blob_text(blob: bytes) -> str:
    got = _blob_boxes(blob)
    return "\n".join(b[4] for b in got[2]) if got else ""


def _blob_boxes(blob: bytes) -> tuple[int, int, list, bytes] | None:
    """图片字节 → (宽, 高, 识别框, 整理后的位图字节)；不是可识别的位图（图标级小图 / 矢量图 / 损坏）返回 None。"""
    ready = _img.ocr_ready(blob)
    if ready is None:
        return None
    with tempfile.NamedTemporaryFile(delete=False, suffix=".jpg" if ready[:3] == b"\xff\xd8\xff" else ".png") as t:
        t.write(ready)
    try:
        boxes = _run_boxes(t.name)
    finally:
        os.unlink(t.name)
    with Image.open(io.BytesIO(ready)) as im:
        width, height = im.size
    return width, height, boxes, ready


def is_thin(text: str, kind: str, path: str, data: bytes | None = None) -> bool:
    """文档的文字层是否薄到要把图片也读一遍：没有文字层返回 True（调用方先判，不进这里）；
    有文字但不足 THIN_CHARS 字、且文字量低于图片张数 × CHARS_PER_IMAGE → True。
    正文档（几千字配十几张插图）恒为 False——配图不值得花识别的工夫。"""
    n = len("".join(text.split()))
    if n >= THIN_CHARS:
        return False
    return n < CHARS_PER_IMAGE * _img.count(path, kind, data)


def layer_text(text: str, kind: str, path: str, data: bytes | None = None) -> tuple[str, int, int, bool]:
    """把文档里内嵌的图片逐张识别，接到文字层后面。
    返回 (合并后的文字, 识别出文字的张数, 图片总张数, 是否有图片没识别完)。
    D161：像一页纸的图先做版面识别（kbparse_ocr），给「按阅读顺序的纯文本」——分栏不串行、
    表格按行给；其余的图照旧「【图片 n】」+ 纯文本。取图是补救路径：任何异常都当「没有图片」，
    不让本来读得出文字层的文件反过来报错。"""
    try:
        from . import kbparse_ocr           # 延迟导入：kbparse_ocr 反过来依赖这里的识别
        pages, left = kbparse_ocr.pages(path, kind, data)
    except Exception:  # noqa: BLE001
        pages, left = [], 0
    blocks, done = [], 0
    for p in pages:
        if p is None or not p.plain.strip():
            continue
        if p.marked:
            blocks.append(p.plain)          # 页面样的图：阅读顺序的纯文本，不带标记（对话附件要原样给模型）
        else:
            done += 1
            blocks.append(f"【图片{done}】\n{p.plain}")
    if left:
        blocks.append(f"（本文档共 {len(pages) + left} 张图片，只识别了前 {len(pages)} 张；"
                      "请拆分成几个文件分次上传）")
    merged = "\n\n".join(p for p in (text.strip(), "\n\n".join(blocks)) if p)
    n_done = sum(1 for p in pages if p is not None and p.plain.strip())
    return merged, n_done, len(pages) + left, bool(left)
