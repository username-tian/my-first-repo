# -*- coding: utf-8 -*-
"""图片转文字（D134）：对话里的图片附件 = 文字识别（OCR）+ 视觉理解，两路并行、合并、按文件缓存。

此前只走视觉模型，而且它回什么都算「图片全文」（只要 ≥4 字）、不跑 OCR：视觉模型偶发只回
一句「无法识别」或一段概述——2026-11-26 conv 2972 两轮实锤，附件文字几乎为零，对话模型如实
回答「没收到图片」。而且视觉理解一张整页图要 125–230 秒，期间流上没有字节，前端 120 秒空闲
看门狗直接断开（用户看到「连接空闲超时」）。现在：
- OCR（rapidocr，整页约 10 秒）始终执行，结果经 textproc 的进程内缓存按文件复用（上传时
  识别过一次，对话里不再重算）；
- 视觉理解（注册表 vision 端点；CPU 上单页 2 分钟上下）给出版面 / 表格 / 图表结构，结果过
  「可用性」检查才并入，放在 OCR 文字前面；超出时间预算或失败就只带 OCR 文字继续；
- 首轮不一定等视觉理解：OCR 已经读到足够多的文字（OCR_RICH）就直接按 OCR 文字回答，视觉理解
  在后台继续、结果进缓存，后续轮次自动带上；读到的字少（照片、手写、图表、稀疏表格）才等，
  上限 VL_BUDGET 秒；
- 两路结果按文件缓存：同一附件追问不再重算；上传后 warm_vl() 后台预跑。
缓存键 = 绝对路径 + 大小 + 修改时间（上传件不可变、按人分目录），条数封顶，只在进程内。
模型调用只经 llm_client.vision_describe；本模块不碰数据库。"""
import asyncio
import functools
import logging
import os
import re
import time

log = logging.getLogger("hanhai.imgtext")

IMG_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".webp")   # 走视觉理解的图片类型（D81 同款；多页 tif 仍只做 OCR）

VL_INSTR = ("请提取这张图片中的全部文字（逐字保留编号/数字），"
            "再用一两句话描述图表或图形内容（若没有就略过）。")      # D81 原指令，未改（改提示词须先做对照）
VL_BUDGET = 200.0       # 视觉理解一图的墙上时钟上限（秒）：实测单页 125–155 秒，引擎抢 CPU 时 230 秒+；超时只带 OCR 文字继续
VL_MIN_CHARS = 30       # 视觉结果至少要有这么多实义字符（汉字 / 字母 / 数字）才算读到了内容
VL_NEG_TTL = 120.0      # 视觉「没读出 / 超时」的缓存有效期（秒）：短时间内不反复白等，过会儿可以再试
OCR_RICH = 150          # OCR 读到这么多实义字符，首轮就不等视觉理解（见模块说明）
_VL_CACHE_MAX = 64
_VL_CAVEAT = re.compile(r"(?:无法|不能|没法|难以)(?:准确)?(?:识别|读取|看清|辨认|查看|看到|分辨)")

VL_HEAD = "【视觉理解】（按原图版面整理，含表格与图表）\n"
OCR_HEAD = "【文字识别】（逐行识别，与上文对照）\n"

_vl_cache: dict[tuple, tuple[str, float]] = {}     # 文件键 → (视觉文字, 记录时刻)；空串 = 这次没读出
_vl_jobs: dict[tuple, asyncio.Task] = {}           # 进行中的视觉理解：上传后的预跑与首轮对话共用


def _key(path: str) -> tuple:
    st = os.stat(path)
    return (os.path.abspath(path), st.st_size, st.st_mtime_ns)


def _cached_vl(key: tuple) -> str | None:
    """缓存里已有的视觉文字（「没读出」在有效期内也算有，值是空串）；没有返回 None。"""
    hit = _vl_cache.get(key)
    if hit and (hit[0] or time.monotonic() - hit[1] < VL_NEG_TTL):
        return hit[0]
    return None


def meaningful_chars(text: str) -> int:
    """实义字符数：汉字与 ASCII 字母数字（标点、空白、制表符不算）。"""
    return sum(1 for ch in text or "" if "\u4e00" <= ch <= "\u9fff" or ch.isascii() and ch.isalnum())


def vl_usable(vl: str, ocr: str = "") -> bool:
    """视觉结果算不算「读到了内容」：实义字符够数（或明显多于 OCR 读到的），且不是一句
    「无法识别」的托词。OCR 有字时，过不了这一关的视觉结果不并入。"""
    t = (vl or "").strip()
    m = meaningful_chars(t)
    if m < 4 or (len(t) < 120 and _VL_CAVEAT.search(t)):
        return False
    return m >= VL_MIN_CHARS or m >= 3 * max(meaningful_chars(ocr), 3)


def merge(ocr: str, vl: str) -> tuple[str, str]:
    """合成送给对话模型的附件文字，返回 (文字, 来源说明)；两路都没有内容时 ("", "")。
    OCR 没字时视觉结果照用（纯照片、图纸：描述本身就是内容，哪怕只有一句）。"""
    o, v = (ocr or "").strip(), (vl or "").strip()
    if not o:
        return (v, "视觉理解") if v else ("", "")
    if v and vl_usable(v, o):
        return VL_HEAD + v + "\n\n" + OCR_HEAD + o, "视觉理解 + 文字识别"
    return o, "文字识别"


def has_vision(username: str) -> bool:
    """该账号有可用的视觉端点（注册表 vision 类型，D20 按人开放）才值得等视觉理解。"""
    from . import config as cfg
    return bool(cfg.user_model_names(username, "vision"))


async def _vl_run(path: str, username: str) -> str:
    from .llm_client import vision_describe
    try:
        return await asyncio.wait_for(
            vision_describe("", path, VL_INSTR, username=username), timeout=VL_BUDGET)
    except Exception as e:      # 超时 / 端点错误（vision_describe 自己吞异常回空串）：不冒充读出了内容
        log.info("视觉理解未取得结果：%s", type(e).__name__)
        return ""


def _vl_done(key: tuple, task: asyncio.Task) -> None:
    _vl_jobs.pop(key, None)
    if task.cancelled():
        return
    try:
        text = (task.result() or "").strip()
    except Exception:
        text = ""
    while len(_vl_cache) >= _VL_CACHE_MAX:
        _vl_cache.pop(next(iter(_vl_cache)))
    _vl_cache[key] = (text, time.monotonic())


def _vl_job(key: tuple, path: str, username: str) -> asyncio.Task:
    """取这个文件的视觉理解任务：有缓存的直接算完成，在跑的共用同一个，否则新派发（持引用，D75）。"""
    from .bgtask import spawn

    async def _cached() -> str:
        return _vl_cache[key][0]

    if _cached_vl(key) is not None:
        return spawn(_cached())
    job = _vl_jobs.get(key)
    if job is None:
        job = spawn(_vl_run(path, username))
        _vl_jobs[key] = job
        job.add_done_callback(functools.partial(_vl_done, key))
    return job


async def vision_text(path: str, username: str) -> str:
    """视觉理解文字（按文件缓存，必要时等它跑完）；没读出 / 超时 / 没有可用端点时为空串。"""
    job = _vl_job(_key(path), path, username)
    try:
        return await asyncio.shield(job)
    except asyncio.CancelledError:
        if job.cancelled():     # 被取消的是预跑任务本身，不是本轮对话
            return ""
        raise


def warm_vl(path: str, username: str) -> None:
    """上传后后台预跑视觉理解（持引用，D75）：用户还在组织问题时先把慢的这一路做掉。
    已有缓存或已在跑的不重复派发；没有可用视觉端点的账号不派发。"""
    try:
        if not has_vision(username):
            return
        _vl_job(_key(path), path, username)
    except OSError:
        return


async def _safe(job) -> str:
    try:
        return (await asyncio.shield(job) or "").strip()
    except Exception:
        return ""


async def image_text(path: str, filename: str, username: str, *, use_vl: bool = True) -> tuple[str, str]:
    """图片附件转文字，返回 (文字, 来源说明)——见 merge()。use_vl 对应能力开关 caps.i2t。

    视觉理解已经出结果的直接并入；没出结果的，OCR 读到的字够多（OCR_RICH）就不等——首轮按 OCR
    文字回答，视觉理解在后台继续、结果进缓存；OCR 读到的字少才等（上限 VL_BUDGET 秒）。"""
    from .bgtask import spawn
    from .textproc import extract_text

    t0 = time.monotonic()
    key = _key(path)
    ocr_job = spawn(asyncio.to_thread(extract_text, path, filename))
    vl_job = spawn(vision_text(path, username)) if use_vl and has_vision(username) else None
    ocr = await _safe(ocr_job)
    vl, waited, skipped, ready = "", False, False, None
    if vl_job is not None:
        ready = _cached_vl(key)
        if ready is not None:
            vl = ready                          # 已经出过结果：并入不等
        elif meaningful_chars(ocr) < OCR_RICH:
            waited = True
            vl = await _safe(vl_job)            # 读到的字少：这一路值得等
        else:
            skipped = True                      # 读到的字够多：首轮不等，视觉理解在后台继续
    text, src = merge(ocr, vl)
    # 识别结果留痕（D134）：此前这条链路一行日志都没有，出事后只能从 token 账反推。异常情况用
    # warning（服务日志默认只收 WARNING 及以上），正常完成是 info
    name = os.path.basename(filename)
    if vl_job is not None:
        if waited and not vl:
            log.warning("图片识别：视觉理解没有结果，只带文字识别 文件=%s 文字识别=%d字 耗时=%.1fs",
                        name, len(ocr), time.monotonic() - t0)
        elif vl and ocr and "+" not in src:
            log.warning("图片识别：视觉结果不可用（托词或过短），未并入 文件=%s 视觉=%d字 文字识别=%d字",
                        name, len(vl), len(ocr))
    log.info("图片识别 文件=%s 文字识别=%d字 视觉=%s 采用=%s%s 耗时=%.1fs",
             name, len(ocr), f"{len(vl)}字" if vl else "无", src or "无",
             "（文字已够，首轮未等视觉理解）" if skipped else "",
             time.monotonic() - t0)
    return text, src
