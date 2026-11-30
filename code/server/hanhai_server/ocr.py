# -*- coding: utf-8 -*-
"""文字识别（OCR）：rapidocr（PP-OCRv4 中文模型内置，CPU 离线）。两种来源——
- 直接上传的图片 / 多页 tif（textproc 按扩展名分流过来，file_text）；
- 文档里内嵌的图片（layer_text）：Word / PDF / PPT 的扫描件没有文字层，每页就是一张图。
  2026-11-26 起文字层读不出实质内容的文档自动走这里。此前这种情况只报一句
  「可能只有图片或扫描页」——同事把身份证扫描件 .docx 连传 5 次都读不出。

成本口径：识别是同步 CPU 活（每张约 1-3 秒），在上传请求的线程里跑，所以有上限——
张数（MAX_IMAGES）与总时长（MAX_SECONDS）双封顶，超出的部分不识别，并在文字末尾如实注明。"""
import os
import tempfile
import threading
import time

from .formats import images as _img

MAX_IMAGES = 150            # 单个文档最多识别的图片张数
MAX_SECONDS = 180.0         # 单个文档花在识别上的时间上限（前端单次上传 300 秒超时内留足余量）
THIN_CHARS = 2000           # 文字量达到它的文档不识别插图（正文已是文字，图片是配图）
CHARS_PER_IMAGE = 200       # 文字量低于「图片张数 × 这个数」也视为薄：封面是打字的、正文是扫描页

_OCR = None
_OCR_LOCK = threading.Lock()     # 提取已放线程池并发执行：OCR 实例的初始化与推理在此串行化


def _run(path: str) -> str:
    """对整理好的位图文件跑识别（实例懒加载，整段加锁串行）。"""
    global _OCR
    from rapidocr_onnxruntime import RapidOCR
    # OCR 实例的线程安全没有保证（模型懒加载 + 推理会话）：整段加锁串行——推理在
    # onnxruntime 内部本就多线程，串行化不损失吞吐，只保证不串结果
    with _OCR_LOCK:
        if _OCR is None:
            _OCR = RapidOCR()          # 模型加载约 3-5s，仅首次
        result, _ = _OCR(path)
    return "\n".join(t for _, t, _sc in (result or []))


def file_text(path: str) -> str:
    """直接上传的图片做 OCR，按行拼接返回。先经 formats.images.ocr_ready 整理成认得了的位图
    （透明底 / 调色板压成白底、EXIF 方向转正——带透明通道的 PNG 与手机竖拍照片不整理就认不出，
    D134）；图标级小图、损坏图、矢量图不是可识别的位图，返回空串。未安装组件会抛 ImportError
    （由调用方归为解析失败）。"""
    with open(path, "rb") as f:
        return _blob_text(f.read())


def _blob_text(blob: bytes) -> str:
    ready = _img.ocr_ready(blob)
    if ready is None:
        return ""
    with tempfile.NamedTemporaryFile(delete=False, suffix=".jpg" if ready[:3] == b"\xff\xd8\xff" else ".png") as t:
        t.write(ready)
    try:
        return _run(t.name)
    finally:
        os.unlink(t.name)


def is_thin(text: str, kind: str, path: str, data: bytes | None = None) -> bool:
    """文档的文字层是否薄到要把图片也读一遍：没有文字层返回 True（调用方先判，不进这里）；
    有文字但不足 THIN_CHARS 字、且文字量低于图片张数 × CHARS_PER_IMAGE → True。
    正文档（几千字配十几张插图）恒为 False——配图不值得花识别的工夫。"""
    n = len("".join(text.split()))
    if n >= THIN_CHARS:
        return False
    return n < CHARS_PER_IMAGE * _img.count(path, kind, data)


def layer_text(text: str, kind: str, path: str, data: bytes | None = None) -> tuple[str, int, int, bool]:
    """把文档里内嵌的图片逐张识别，接到文字层后面（「【图片 n】」标记每张的识别结果）。
    返回 (合并后的文字, 识别出文字的张数, 图片总张数, 是否有图片没识别完)。
    取图是补救路径：任何异常都当「没有图片」，不让本来读得出文字层的文件反过来报错。"""
    try:
        blobs = _img.embedded(path, kind, data)
    except Exception:
        blobs = []
    blocks, done, left, t0 = [], 0, 0, time.monotonic()
    for i, blob in enumerate(blobs):
        if i >= MAX_IMAGES or i and time.monotonic() - t0 > MAX_SECONDS:
            left = len(blobs) - i
            break
        found = _blob_text(blob)
        if found.strip():
            done += 1
            blocks.append(f"【图片{done}】\n{found}")
    if left:
        blocks.append(f"（本文档共 {len(blobs)} 张图片，只识别了前 {len(blobs) - left} 张；"
                      "请拆分成几个文件分次上传）")
    merged = "\n\n".join(p for p in (text.strip(), "\n\n".join(blocks)) if p)
    return merged, done, len(blobs), bool(left)
