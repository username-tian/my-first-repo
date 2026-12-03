# -*- coding: utf-8 -*-
"""文件能力（D151）：保真格式转换、结构清单、原地修改、模型脚本——全部在统一执行器（sbox）的受限子进程里跑。

为什么这样做（2026-12-02 摸底）：此前「转格式」是抽文本再按平台版式重排，原版式、图片、表格样式全丢；「改内容」只有
「模型重写全文再重排」一种。这里补上两条真正在文件上干活的路：
- 保真转换：LibreOffice 无头模式在 sbox 的 convert 类里跑（与预览转换同类、共用限额）；没装转换组件时退回重排并在产物上
  如实标「版式重排」。PDF 转 Word 依赖 LibreOffice 的 PDF 导入过滤器，转出来的是近似版式，标「近似」。
- 原地修改：fileops_worker（子进程，见该文件头）在原文件的副本上按操作清单改文字——替换 / 整段改写 / 删段 / 插段 / 填单元格，
  样式、图片、页眉页脚不动；返回应用了几处、跳过几处及原因。老格式与 PDF 先转成 docx / xlsx / pptx 再改。
- 模型脚本：模型写 python-docx / openpyxl / python-pptx 脚本在同一个子进程里跑。**只在完整隔离可用时开放**
  （Linux + bubblewrap，或开发机显式开关 HANHAI_FILE_SCRIPT_DEV=1）——受限模式下执行模型写的代码等于把服务账号交出去。
产物一律登记为对话附件（FileUpload，本人所有）：预览 / 下载 / 下一轮继续处理都走现成的附件接口。
"""
import asyncio
import datetime as dt
import json
import logging
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

from . import codesandbox, sbox
from .audit import write
from .db import FileUpload, async_session

log = logging.getLogger(__name__)

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPLOADS = os.path.join(BASE, "uploads")
MAX_OUTPUT_BYTES = 64 * 1024 * 1024        # 转换 / 修改后的产物上限（再大多半是坏的）

# 源扩展名 → 可转的目标格式。值里的 filt 是 LibreOffice 的导出过滤器名（空 = 让它按扩展名自己选）；
# infilt 是打开文件用的导入过滤器。approx=True 的目标只能得到近似版式。
_W = {"docx": "", "pdf": "", "html": "", "txt": ""}
_X = {"xlsx": "", "pdf": "", "csv": "", "html": ""}
_P = {"pptx": "", "pdf": ""}
CONVERTIBLE: dict[str, dict[str, dict]] = {}
for _src in ("docx", "doc", "rtf", "odt", "txt", "md", "htm", "html"):
    CONVERTIBLE[_src] = {k: {"filt": "", "approx": False} for k in _W}
for _src in ("xlsx", "xlsm", "xls", "ods", "csv", "tsv"):
    CONVERTIBLE[_src] = {k: {"filt": "", "approx": False} for k in _X}
for _src in ("pptx", "ppt", "odp"):
    CONVERTIBLE[_src] = {k: {"filt": "", "approx": False} for k in _P}
CONVERTIBLE["pdf"] = {"docx": {"filt": "MS Word 2007 XML", "infilt": "writer_pdf_import", "approx": True},
                      "pdf": {"filt": "", "approx": False}}
# 文本类做不了演示文稿；演示文稿也做不了表格——上面按源类型分开列，目标里自然没有
TARGET_LABEL = {"pdf": "PDF", "docx": "Word", "xlsx": "Excel", "pptx": "PPT", "html": "网页", "csv": "CSV", "txt": "文本"}

MODE_LABEL = {"faithful": "保真转换", "approx": "近似转换", "reflow": "版式重排", "edit": "原地修改", "script": "脚本处理",
              "style": "改格式"}
EDITABLE = {"docx": "docx", "xlsx": "xlsx", "xlsm": "xlsx", "pptx": "pptx",
            "txt": "text", "md": "text", "csv": "text", "html": "text", "htm": "text", "json": "text", "log": "text"}
# 老格式 / PDF 要先转成什么再改
TO_MODERN = {"doc": "docx", "rtf": "docx", "odt": "docx", "xls": "xlsx", "ods": "xlsx", "ppt": "pptx", "odp": "pptx",
             "pdf": "docx"}
MAX_EDITS = 60
MAX_CODE_CHARS = 20000


class FileOpsError(Exception):
    """文件操作没能完成。str(e) 是给用户看的原因；retry_after 非零表示是沙箱忙，稍后可重试。"""

    def __init__(self, msg: str, retry_after: int = 0):
        super().__init__(msg)
        self.retry_after = retry_after


def ext_of(name: str) -> str:
    return (os.path.splitext(name or "")[1] or "").lower().lstrip(".")


def can_convert(src_ext: str, target: str) -> bool:
    return target in CONVERTIBLE.get(src_ext, {})


def script_allowed() -> bool:
    """模型脚本是否开放：完整隔离可用（Linux + bubblewrap，看 codesandbox 的缓存状态），或开发机显式开关。"""
    if os.environ.get("HANHAI_FILE_SCRIPT_DEV") == "1":
        return True
    st = codesandbox._status or {}
    return st.get("level") == codesandbox.LEVEL_FULL


def _worker_command() -> list[str]:
    """fileops_worker 的启动命令行（与渲染 worker 同一机制：按路径执行并带 -P，子进程的 import 路径里没有平台包）。
    此前是 -c 传源码：Windows 命令行上限 32,767 字符，源码长过它就是 WinError 206、所有原地修改全挂（D153 在渲染
    worker 上实锤，这里一并改掉）。"""
    return [sys.executable, "-P", os.path.join(os.path.dirname(os.path.abspath(__file__)), "fileops_worker.py")]


def _worker_env(workdir: str) -> dict:
    from .sandbox import worker_env
    return worker_env(workdir)


# ---------- 产物登记：一律成为本人名下的对话附件 ----------

def _magic_ok(path: str, ext: str) -> bool:
    try:
        with open(path, "rb") as f:
            head = f.read(8)
        size = os.path.getsize(path)
    except OSError:
        return False
    if size == 0 or size > MAX_OUTPUT_BYTES:
        return False
    if ext == "pdf":
        return head.startswith(b"%PDF")
    if ext in ("docx", "xlsx", "pptx"):
        return head.startswith(b"PK")
    return True                                  # 文本类：非空即可


async def _register(owner: str, filename: str, src: str, action: str, detail: str) -> dict:
    """把沙箱里生成的文件搬进 uploads/chat/<账号>/，登记为附件；写审计。返回 {id, name, ext}。"""
    ext = ext_of(filename)
    safe = re.sub(r"[^\w.\-]", "_", os.path.basename(filename))[:120] or f"out.{ext}"
    if ext_of(safe) != ext:
        safe = f"{safe.rsplit('.', 1)[0] if '.' in safe else safe}.{ext}"
    d = os.path.join(UPLOADS, "chat", owner)
    await asyncio.to_thread(os.makedirs, d, exist_ok=True)
    async with async_session() as s:
        row = FileUpload(owner=owner, filename=safe, path="", size=0,
                         ts=dt.datetime.now().strftime("%m-%d %H:%M"))
        s.add(row)
        await s.flush()
        dst = os.path.join(d, f"{row.id}_{safe}")
        await asyncio.to_thread(shutil.move, src, dst)
        row.path = dst
        row.size = os.path.getsize(dst)
        await write(s, owner, action, f"{safe}（{detail}）")
        await s.commit()
        return {"id": row.id, "name": safe, "ext": ext}


def _busy(e: sbox.SandboxBusy) -> FileOpsError:
    return FileOpsError(str(e), e.retry_after)


def _rm_quiet(path: str) -> None:
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


# ---------- 保真转换 ----------

async def soffice_convert(src: str, owner: str, target: str, infilt: str = "", filt: str = "",
                          out_name: str = "") -> str:
    """LibreOffice 无头转换（sbox 的 convert 类）。返回产物的临时文件路径（已搬出沙箱工作目录，调用方负责
    登记后搬走 / 失败时删掉）；工作目录由本函数清理。失败抛 FileOpsError（沙箱忙带 retry_after）。"""
    from .preview import soffice_path
    exe = soffice_path()
    if not exe:
        raise FileOpsError("未安装转换组件（LibreOffice）")
    job = await sbox.reserve("convert", owner, f"格式转换 → {target}")
    wd = sbox.workdir(job)
    try:
        ext = os.path.splitext(src)[1] or ".bin"
        infile = os.path.join(wd, "in" + ext)
        await asyncio.to_thread(shutil.copy2, os.path.abspath(src), infile)
        outdir = os.path.join(wd, "out")
        prof = os.path.join(wd, "prof")
        os.makedirs(outdir)
        os.makedirs(prof)
        cmd = [exe, "-env:UserInstallation=" + Path(prof).as_uri(), "--headless", "--norestore"]
        if infilt:
            cmd.append(f"--infilter={infilt}")
        cmd += ["--convert-to", (f"{target}:{filt}" if filt else target), "--outdir", outdir, infile]
        r = await sbox.run_reserved(job, cmd, wd)
        if r["killed"]:
            raise FileOpsError(f"转换超时（>{sbox._limits['ttl_s']['convert']} 秒），文件可能过大")
        cands = []
        if os.path.isdir(outdir):
            for f in os.listdir(outdir):
                p = os.path.join(outdir, f)
                if os.path.isfile(p) and f.lower().endswith("." + target) and os.path.getsize(p) > 0:
                    # 多工作表转 CSV 会生成 in-Sheet2.csv 之类：只要主文件 in.csv
                    if target != "csv" or f.lower() == f"in.{target}":
                        cands.append(p)
        if r["exit"] != 0 or not cands:
            err = r["stderr"].strip()[-200:] or f"退出码 {r['exit']}"
            log.info("soffice 转换未产出 %s → %s：%s", ext, target, err)
            raise FileOpsError(f"转换组件没能把它转成 {TARGET_LABEL.get(target, target)}（{err}）")
        if os.path.getsize(cands[0]) > MAX_OUTPUT_BYTES:
            raise FileOpsError("转换后的文件过大（超过 64MB）")
        # 工作目录马上要整个删掉（finally）：产物先搬到系统临时目录，调用方登记时再搬进 uploads
        fd, tmp = tempfile.mkstemp(prefix="hh_fops_", suffix="." + target)
        os.close(fd)
        await asyncio.to_thread(shutil.move, cands[0], tmp)
        return tmp
    except sbox.SandboxBusy as e:
        raise _busy(e) from None
    finally:
        await sbox.discard_workdir(wd)


async def convert(src: str, name: str, owner: str, target: str) -> dict:
    """把文件转成目标格式。有 LibreOffice → 保真转换（产物登记为附件）；没有 → 退回平台重排（产物是对话出稿任务）。
    返回产物描述：{"file": {...}, "job": {...}, "mode", "label", "note"}——file 与 job 二选一。"""
    src_ext = ext_of(name)
    target = (target or "").lower().lstrip(".")
    from .preview import soffice_path
    if not can_convert(src_ext, target):
        raise FileOpsError(f"{src_ext or '该'} 文件不能转成 {TARGET_LABEL.get(target, target)}"
                           + (f"（可转：{'、'.join(TARGET_LABEL.get(t, t) for t in CONVERTIBLE.get(src_ext, {}))}）"
                              if src_ext in CONVERTIBLE else ""))
    stem = re.sub(r"[^\w.\-]", "_", os.path.basename(name).rsplit(".", 1)[0])[:80] or "文件"
    if soffice_path():
        cfg = CONVERTIBLE[src_ext][target]
        try:
            out = await soffice_convert(src, owner, target, cfg.get("infilt", ""), cfg.get("filt", ""))
        except FileOpsError as e:
            if e.retry_after:
                raise
            # PDF 导入过滤器等不在本机：如实说明，不悄悄退成重排
            if cfg.get("approx"):
                raise FileOpsError(f"转换组件不支持 {src_ext} 转 {TARGET_LABEL.get(target, target)}：{e}") from None
            raise
        try:
            file = await _register(owner, f"{stem}.{target}", out, "file_convert", f"{src_ext} → {target} 保真转换")
        except BaseException:
            _rm_quiet(out)                 # 没登记成功：临时文件别留在系统临时目录里
            raise
        mode = "approx" if cfg.get("approx") else "faithful"
        note = ""
        if mode == "approx":
            note = "PDF 转 Word 是近似版式：文字可编辑，复杂排版可能有出入"
        elif target == "csv":
            note = "CSV 只含第一个工作表"
        elif target == "html":
            note = "网页版不含原文档里的图片，需要带图请用 PDF"
        return {"file": file, "mode": mode, "label": MODE_LABEL[mode], "note": note}
    # 没装转换组件：退回平台重排，并在产物上如实标注
    from .textproc import extract_text
    from .sandbox import spawn_chatdoc, spawn_chatxls
    text = (await asyncio.to_thread(extract_text, src, name) or "").strip()
    if len(text) < 10:
        raise FileOpsError("本机未安装转换组件，且这个文件抽不出可重排的文字（扫描件请先做文字识别）")
    try:
        if target in ("docx", "pdf", "html"):
            job = await spawn_chatdoc(owner, stem, content=text, fmt="docx" if target == "html" else target)
        elif target in ("xlsx", "csv"):
            job = await spawn_chatxls(owner, stem, content=text)
        else:
            job = await spawn_chatdoc(owner, stem, content=text, fmt="docx")
    except sbox.SandboxBusy as e:
        raise _busy(e) from None
    return {"job": job, "mode": "reflow", "label": MODE_LABEL["reflow"],
            "note": "本机未安装转换组件，内容已按平台版式重新排版（原版式、图片未保留）"}


# ---------- 结构清单 / 原地修改 / 脚本（fileops_worker） ----------

async def _run_worker(op: str, params: dict, inputs: dict[str, str], owner: str, label: str) -> dict:
    """把输入文件拷进沙箱工作目录，起 fileops_worker，取回最后一行 JSON。
    成功时输出文件留在工作目录里（返回值带 _wd），**调用方用完必须 sbox.discard_workdir**；失败时这里就清。"""
    job = await sbox.reserve("script", owner, label)
    wd = sbox.workdir(job)
    try:
        for fname, src in inputs.items():
            await asyncio.to_thread(shutil.copy2, os.path.abspath(src), os.path.join(wd, fname))
        req = {**params, "op": op}
        # 完整隔离（Linux + bubblewrap）下 worker 才看得见自己。只挂 worker 脚本这一个文件，不挂它所在的包目录：
        # 这个 worker 会用 runpy 执行模型写的脚本，整包目录挂进去，模型写的脚本就读得到平台源码（见 codesandbox.worker_ro）
        r = await sbox.run_reserved(job, _worker_command(), wd, env=_worker_env(wd), stdin=json.dumps(req).encode(),
                                    extra_ro=codesandbox.worker_ro(_worker_command()[2],
                                                                   __import__("site").getusersitepackages()))
        if r["killed"]:
            raise FileOpsError("处理超时：文件可能过大，或脚本里有死循环")
        lines = [ln for ln in r["stdout"].splitlines() if ln.strip()]
        res = None
        for ln in reversed(lines):
            try:
                cand = json.loads(ln)
                if isinstance(cand, dict) and "ok" in cand:
                    res = cand
                    break
            except ValueError:
                continue
        if res is None:
            raise FileOpsError("处理进程没有返回结果：" + (r["stderr"].strip()[-200:] or f"退出码 {r['exit']}"))
        if not res.get("ok"):
            raise FileOpsError(res.get("error") or "处理失败")
        res["_wd"] = wd
        return res
    except sbox.SandboxBusy as e:
        await sbox.discard_workdir(wd)
        raise _busy(e) from None
    except BaseException:
        await sbox.discard_workdir(wd)          # 没成功：工作目录用不着了
        raise


def _validate_edits(edits) -> list:
    if not isinstance(edits, list) or not edits:
        raise FileOpsError("没有给出修改清单")
    if len(edits) > MAX_EDITS:
        raise FileOpsError(f"一次最多 {MAX_EDITS} 条修改")
    out = []
    for e in edits:
        if not isinstance(e, dict):
            continue
        op = str(e.get("op") or "").strip()
        if op not in ("replace", "set_paragraph", "delete_paragraph", "insert_after", "set_cell", "set_shape", "set_line"):
            continue
        item = {"op": op}
        for k in ("find", "replace", "text", "sheet", "cell"):
            if k in e and e[k] is not None:
                item[k] = str(e[k])[:20000]
        for k in ("index", "table", "row", "col", "slide", "shape"):
            if k in e and e[k] is not None:
                try:
                    item[k] = int(e[k])
                except (TypeError, ValueError):
                    pass
        out.append(item)
    if not out:
        raise FileOpsError("修改清单里没有可识别的操作")
    return out


async def outline(row, owner: str) -> dict:
    """带编号的结构清单（段落 / 表格单元格 / 工作表 / 幻灯片形状），给模型据此写修改清单。"""
    r = await _run_worker("outline", {"input": "in." + ext_of(row.filename)}, {"in." + ext_of(row.filename): row.path},
                          owner, f"读取结构 {row.filename[:40]}")
    await sbox.discard_workdir(r["_wd"])
    return r["outline"]


async def to_modern(row, owner: str) -> tuple:
    """老格式 / PDF 先转成 docx / xlsx / pptx（保真或近似），返回 (FileUpload 行, 说明)。已是可直接修改的格式返回 (row, "")。"""
    ext = ext_of(row.filename)
    if ext in EDITABLE:
        return row, ""
    want = TO_MODERN.get(ext)
    if not want:
        raise FileOpsError(f"{ext} 文件不支持原地修改")
    r = await convert(row.path, row.filename, owner, want)
    if "file" not in r:
        raise FileOpsError("本机未安装转换组件，没法在这个文件上原地修改")
    async with async_session() as s:
        new_row = await s.get(FileUpload, r["file"]["id"])
    note = ("PDF 已先转成 Word（近似版式）再修改" if ext == "pdf" else f"{ext} 已先转成 {want} 再修改")
    return new_row, note


async def edit(row, owner: str, edits, title: str = "") -> dict:
    """在原文件的副本上按清单改文字。返回 {"file", "applied", "skipped", "detail", "mode", "label", "note"}。"""
    items = _validate_edits(edits)
    row, note = await to_modern(row, owner)
    ext = ext_of(row.filename)
    if ext not in EDITABLE:
        raise FileOpsError(f"{ext} 文件不支持原地修改")
    stem = re.sub(r"[^\w.\-]", "_", (title or row.filename).rsplit(".", 1)[0])[:80] or "文件"
    out_name = f"out.{ext}"
    r = await _run_worker("edit", {"input": "in." + ext, "output": out_name, "edits": items},
                          {"in." + ext: row.path}, owner, f"原地修改 {row.filename[:40]}")
    wd = r["_wd"]
    try:
        outp = os.path.join(wd, out_name)
        if not os.path.isfile(outp) or not _magic_ok(outp, ext):
            raise FileOpsError("修改后的文件没有生成或格式不对")
        if r["applied"] == 0:
            raise FileOpsError("一处都没有改：" + "；".join(f"第 {s['n'] + 1} 条 {s.get('reason', '')}" for s in r["skipped"][:3]))
        file = await _register(owner, f"{stem}-修改稿.{ext}", outp, "file_edit",
                               f"应用 {r['applied']} 处、跳过 {len(r['skipped'])} 处")
    finally:
        await sbox.discard_workdir(wd)
    skipped = [{"n": s["n"] + 1, "op": s.get("op", ""), "reason": s.get("reason", "")} for s in r.get("skipped", [])]
    label = f"{MODE_LABEL['edit']} {r['applied']} 处" + (f"（跳过 {len(skipped)} 处）" if skipped else "")
    return {"file": file, "applied": r["applied"], "skipped": skipped, "detail": r.get("detail", []),
            "mode": "edit", "label": label, "note": note}


async def run_script(row, owner: str, code: str, out_ext: str = "", title: str = "") -> dict:
    """模型写的脚本在沙箱子进程里处理文件（只在完整隔离可用时开放；调用方先问 script_allowed()）。"""
    if not script_allowed():
        raise FileOpsError("本机未达到执行模型脚本的隔离要求，脚本处理未开放")
    code = (code or "").strip()
    if not code:
        raise FileOpsError("脚本为空")
    if len(code) > MAX_CODE_CHARS:
        raise FileOpsError(f"脚本过长（上限 {MAX_CODE_CHARS} 字符）")
    src_ext = ext_of(row.filename)
    out_ext = (out_ext or src_ext or "docx").lower().lstrip(".")
    if out_ext not in ("docx", "xlsx", "pptx", "pdf", "txt", "csv", "html", "json", "md"):
        raise FileOpsError(f"不支持输出 {out_ext} 格式")
    stem = re.sub(r"[^\w.\-]", "_", (title or row.filename).rsplit(".", 1)[0])[:80] or "文件"
    out_name = f"out.{out_ext}"
    r = await _run_worker("script", {"input": "in." + src_ext, "output": out_name, "code": code},
                          {"in." + src_ext: row.path}, owner, f"脚本处理 {row.filename[:40]}")
    wd = r["_wd"]
    try:
        outp = os.path.join(wd, r.get("output") or out_name)
        if not os.path.isfile(outp) or not _magic_ok(outp, out_ext):
            raise FileOpsError("脚本生成的文件不存在或格式不对")
        file = await _register(owner, f"{stem}-脚本处理.{out_ext}", outp, "file_script",
                               f"输入 {src_ext}，输出 {out_ext}")
    finally:
        await sbox.discard_workdir(wd)
    return {"file": file, "mode": "script", "label": MODE_LABEL["script"], "note": "",
            "stdout": (r.get("stdout") or "")[-1500:]}


# ---------- 改格式（D154）：只动格式、不动内容 ----------
# 每种文件认哪些格式键（worker 的 _clean_opts 是最后一道白名单，这里先挡一道，别把无关键送进 worker）
STYLE_KEYS = {
    "docx": ("font_title", "font_h1", "font_h2", "font_h3", "font_body", "font_tbl", "font", "ascii_font",
             "sz_title", "sz_h1", "sz_h2", "sz_body", "sz_tbl", "title_color", "accent", "body_color", "head_fill",
             "title_rule", "h1_fill", "line_pt", "line_spacing", "indent", "align", "margins", "orientation",
             "page_numbers", "header", "footer"),
    "pptx": ("font", "theme", "slide_size", "animate", "title_pt", "body_pt", "title_pt_mul", "body_pt_mul"),
    "xlsx": ("font_tbl", "font_body", "font", "sz_tbl", "sz_body", "head_fill", "accent", "borders", "autofit",
             "freeze", "align", "orientation"),
}
# 相对改字号（「标题再大一点」）：倍数，由 worker 按文件里现在的字号算出新字号（见 fileops_worker.style_pptx / style_docx）
STYLE_KEYS["docx"] += ("title_pt_mul", "body_pt_mul")
# 模型按通用名给参数（工具说明里就是这么写的：sz_title / title_color / accent …），可各文件类型只认自己那几个键：
# PPT 的颜色都在 theme 里、字号只有标题 / 正文两个；Excel 只有表格字体 / 字号与表头底色。先换算成该类型认的键，
# 否则到了 PPT 上全被过滤掉，工具回「没有可应用的格式参数」（D154 隔离实例 E2E 实锤：模型照提示词填 sz_title /
# title_color / accent，两次都失败）
_KEY_ALIAS = {
    "pptx": {"sz_title": "title_pt", "sz_h1": "title_pt", "sz_body": "body_pt", "sz_h2": "body_pt",
             "font_title": "font", "font_h1": "font", "font_body": "font", "font_h2": "font", "font_tbl": "font",
             "title_color": ("theme", "title"), "accent": ("theme", "accent"), "accent2": ("theme", "accent2"),
             "body_color": ("theme", "body"), "sub_color": ("theme", "sub")},
    "xlsx": {"sz_title": "sz_tbl", "sz_h1": "sz_tbl", "sz_h2": "sz_tbl",
             "font_title": "font_tbl", "font_h1": "font_tbl", "font_h2": "font_tbl",
             "title_color": "head_fill", "accent": "head_fill"},
}
_STYLE_HELP = {
    "pptx": "PPT 认这些格式项：pack（版式包 id）、theme 里的 bg / title / accent / accent2 / body / sub / font、font、"
            "title_pt / body_pt（标题 / 正文字号，磅）、slide_size（16:9 / 4:3 / 16:10）、animate",
    "docx": "Word 认这些格式项：pack（版式包 id）、font_title / font_h1 / font_h2 / font_body / font_tbl、"
            "sz_title / sz_h1 / sz_h2 / sz_body、title_color / accent / body_color / head_fill、line_pt / line_spacing、"
            "indent、align、margins、orientation、page_numbers、header / footer",
    "xlsx": "Excel 认这些格式项：pack（版式包 id）、font_tbl / sz_tbl、head_fill（表头底色）、borders、autofit、freeze、"
            "align、orientation",
}
# 默认版式包（公文红头）的参数是空 dict = 渲染器的内置常量（GB/T 9704 口径）；改格式要落到已有文件上，得有具体值。
# 强调色 / 文头分隔线 / 一级标题底色在默认包里是「空 = 不用」，这里写成具体值（黑 / 不画）：换包时才能把上一套的
# 蓝标题、分隔线、底色**去掉**——只写「没给」的话，旧格式会留在文件里。
_GOV = {
    "docx": {"font_title": "宋体", "font_h1": "黑体", "font_h2": "楷体", "font_h3": "仿宋", "font_body": "仿宋",
             "font_tbl": "宋体", "sz_title": 22, "sz_h1": 16, "sz_h2": 16, "sz_body": 16, "sz_tbl": 10.5,
             "line_pt": 28, "indent": 2, "accent": "000000", "title_color": "000000", "title_rule": "", "h1_fill": "",
             "head_fill": "D9D9D9", "align": "justify"},
    "pptx": {"theme": {"bg": "FFFFFF", "title": "C00000", "accent": "C00000", "body": "262626", "sub": "6E6E6E",
                       "font": "微软雅黑"}},
    "xlsx": {"font_tbl": "宋体", "sz_tbl": 10.5, "head_fill": "D9D9D9", "borders": True},
}
_ALIGN_NAME = {"left": "左对齐", "center": "居中", "right": "右对齐", "justify": "两端对齐"}
_SIDE_NAME = {"top": "上", "bottom": "下", "left": "左", "right": "右"}
_THEME_KEYS = ("bg", "title", "accent", "accent2", "body", "sub", "font")
_THEME_NAME = {"bg": "背景色", "title": "标题色", "accent": "强调色", "accent2": "强调色 2",
               "body": "正文字色", "sub": "副文字色"}


def style_values(pack: str, ext: str) -> dict:
    """版式包 id → 该文件类型的具体格式值（worker 只认值、不认注册表）= 渲染器的内置常量 + 包里给的参数，
    与「按这个包重新渲染一份」得到的一致。空包 / 未知包返回 {}。"""
    from .styles import STYLE_PACKS, resolve
    if pack not in STYLE_PACKS or ext not in STYLE_KEYS:
        return {}
    p = resolve(pack)
    if ext == "pptx":
        th = dict(p.get("ppt") or {})
        return {"theme": {**_GOV["pptx"]["theme"],
                          **{k: v for k, v in th.items() if k in _THEME_KEYS and v not in (None, "")}}}
    if ext == "xlsx":
        return {**_GOV["xlsx"], **{k: p[k] for k in ("font_tbl", "sz_tbl", "head_fill") if p.get(k)}}
    over = {k: p[k] for k in STYLE_KEYS["docx"] if p.get(k) not in (None, "")}
    # 渲染器里文头标题与各级标题用的是同一个强调色（ACCENT，空 = 黑）
    return {**_GOV["docx"], **over,
            "accent": over.get("accent") or "000000", "title_color": over.get("accent") or "000000"}


def style_remap(from_pack: str, ext: str, theme: dict) -> tuple[dict, dict]:
    """平台按某个版式包渲染过的演示换配色（D154）：整套颜色就是旧包的调色板，把旧色逐个映射成新色——标题、
    正文、色块、渐变条、表头、强调条一并跟着换。比按「标题占位符 / 正文」猜角色可靠：平台画的标题是文本框，
    不是占位符，猜角色会把它当正文。只给了一两个颜色时也只映射这一两个。
    返回 (色块等用的映射, 文字用的映射)。两者只在「旧包的标题色 = 强调色、新包的两者又不同」时有差别：
    色块 / 渐变 / 表头跟强调色走，标题文字跟标题色走——与按新包原生渲染出来的那一版一致。"""
    if ext != "pptx" or not from_pack or not theme:
        return {}, {}
    old = (style_values(from_pack, "pptx") or {}).get("theme") or {}
    if not old:
        return {}, {}

    def pair(k):
        o = old.get(k) or (old.get("accent") if k == "accent2" else "")
        n = theme.get(k) or (theme.get("accent") if k == "accent2" else "")
        return o, n
    fill, text = {}, {}
    for k in ("title", "bg", "body", "sub", "accent2", "accent"):    # 同一个旧色身兼两职（标题色 = 强调色）以强调色为准
        o, n = pair(k)
        if o and n and o != n:
            fill[o] = n
    for k in ("accent", "bg", "body", "sub", "accent2", "title"):    # 文字：标题色最后写
        o, n = pair(k)
        if o and n and o != n:
            text[o] = n
    return fill, text


# 字号 / 颜色的口语说法 → 值（模型工具参数与对话里的「正文改成三号」「标题改成金色」都经这里归一）
_CN_PT = {"初号": 42, "小初": 36, "一号": 26, "小一": 24, "二号": 22, "小二": 18, "三号": 16, "小三": 15,
          "四号": 14, "小四": 12, "五号": 10.5, "小五": 9, "六号": 7.5, "七号": 5.5, "八号": 5}
COLORS = {
    "红": "C00000", "大红": "FF0000", "深红": "9C0006", "酒红": "7B1F1F", "粉红": "C00060",
    "橙": "ED7D31", "橘": "ED7D31", "橘红": "ED7D31",
    "金": "BF9000", "黄": "BF8F00", "深黄": "7F6000",
    "蓝": "1F5AA8", "深蓝": "17375E", "藏青": "17375E", "藏蓝": "17375E", "浅蓝": "2E75B6", "天蓝": "2E75B6",
    "淡蓝": "9DC3E6",
    "绿": "2E7D32", "深绿": "375623", "墨绿": "1E4620", "浅绿": "70AD47",
    "青": "00B0A0", "紫": "7030A0", "深紫": "5B2C87", "棕": "843C0C", "褐": "843C0C",
    "黑": "000000", "灰": "7F7F7F", "深灰": "595959", "浅灰": "A6A6A6", "银": "D9D9D9", "白": "FFFFFF",
}
_EN_COLORS = {"red": "C00000", "blue": "1F5AA8", "navy": "17375E", "green": "2E7D32", "orange": "ED7D31",
              "gold": "BF9000", "black": "000000", "gray": "7F7F7F", "grey": "7F7F7F", "purple": "7030A0",
              "white": "FFFFFF"}
_COLOR_KEYS = ("title_color", "accent", "accent2", "body_color", "sub_color", "head_fill", "title_rule", "h1_fill")
_PT_KEYS = ("sz_title", "sz_h1", "sz_h2", "sz_body", "sz_tbl", "title_pt", "body_pt", "line_pt")
_MUL_KEYS = ("title_pt_mul", "body_pt_mul")


def pt_of(v):
    """字号归一：16 / "16" / "16磅" / "16pt" / "三号" → 16.0；认不出返回 None。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v or "").strip().lower().replace("．", ".").replace(" ", "")
    if not s:
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(?:磅|pt|px|号字|号)?", s)
    return float(m.group(1)) if m else _CN_PT.get(s)


def color_hex(v):
    """颜色归一：#1F5AA8 / 1f5aa8 → "1F5AA8"；「深蓝」「金色」「红色」这类说法 → 内置色板里的十六进制；认不出返回 None。"""
    s = str(v or "").strip()
    if not s:
        return None
    h = s.lstrip("#").upper()
    if re.fullmatch(r"[0-9A-F]{6}", h):
        return h
    n = s.rstrip("色").replace(" ", "")
    return COLORS.get(n) or _EN_COLORS.get(n.lower())


def normalize_style(opts: dict) -> dict:
    """格式参数入口归一：颜色认说法与十六进制，字号认「三号 / 小四 / 16 磅」；认不出的值丢弃（worker 还有
    一道白名单）。title_rule / h1_fill 的空串 = 「去掉分隔线 / 底色」，要留着。"""
    out = {}
    for k, v in dict(opts or {}).items():
        if k in _COLOR_KEYS:
            v = "" if v in ("", None) else color_hex(v)
        elif k in _PT_KEYS:
            v = pt_of(v)
        elif k in _MUL_KEYS:
            try:
                v = float(v) if 0.5 <= float(v) <= 2 and float(v) != 1 else None
            except (TypeError, ValueError):
                v = None
        elif k == "theme" and isinstance(v, dict):
            th = {ck: color_hex(cv) for ck, cv in v.items() if ck in _THEME_KEYS and ck != "font"}
            if isinstance(v.get("font"), str) and v["font"].strip():
                th["font"] = v["font"].strip()
            v = {ck: cv for ck, cv in th.items() if cv}
        if v is not None and (v != "" or k in ("title_rule", "h1_fill")):
            out[k] = v
    return out


def adapt_style_keys(opts: dict, ext: str) -> dict:
    """通用参数名 → 该文件类型认的键（见 _KEY_ALIAS）。本来就认的键不动；换算出的键不覆盖模型自己给的（更具体）。"""
    alias, keys = _KEY_ALIAS.get(ext) or {}, STYLE_KEYS.get(ext, ())
    out = dict(opts or {})
    for k, v in list(out.items()):
        if k not in alias or k in keys or v in (None, ""):
            continue
        to = alias[k]
        if isinstance(to, tuple):                       # 进 theme 的某个角色（模型自己给了这个角色的值就不覆盖）
            th = dict(out.get("theme") or {})
            th.setdefault(to[1], v)
            out["theme"] = th
        elif to not in out:
            out[to] = v
        del out[k]
    return out


def style_desc(values: dict, ext: str) -> str:
    """给产物卡与对话看的一句说明：「正文仿宋 16 磅 · 行距 1.5 倍 · 加页码」。"""
    bits = []
    th = values.get("theme") or {}
    if th:
        if not any(th.get(k) for k in _THEME_KEYS if k != "font") or \
                all(th.get(k) for k in ("bg", "title", "accent", "body")):
            bits.append("主题配色" + (f"（{th['font']}）" if th.get("font") else ""))
        else:                                   # 只点名了一两个颜色：说清是哪几个
            bits.append("、".join(_THEME_NAME[k] for k in _THEME_KEYS if th.get(k) and k != "font"))
    if values.get("font"):
        bits.append(f"字体 {values['font']}")
    if values.get("font_body"):
        bits.append(f"正文 {values['font_body']}" + (f" {values['sz_body']:g} 磅" if values.get("sz_body") else ""))
    elif values.get("sz_body"):
        bits.append(f"正文 {values['sz_body']:g} 磅")
    if values.get("font_title"):
        bits.append(f"标题 {values['font_title']}" + (f" {values['sz_title']:g} 磅" if values.get("sz_title") else ""))
    elif values.get("sz_title"):
        bits.append(f"标题 {values['sz_title']:g} 磅")
    if values.get("font_tbl") and ext != "docx":
        bits.append(f"字体 {values['font_tbl']}" + (f" {values['sz_tbl']:g} 磅" if values.get("sz_tbl") else ""))
    for k, name in (("title_pt", "标题"), ("body_pt", "正文")):
        if values.get(k):
            bits.append(f"{name} {values[k]:g} 磅")
        elif values.get(k + "_mul"):
            bits.append(f"{name}字号 {'大' if values[k + '_mul'] > 1 else '小'}一点")
    if any(values.get(k) for k in ("title_color", "accent", "body_color")) and not values.get("theme"):
        bits.append("配色")
    if values.get("head_fill"):
        bits.append("表头底色")
    if values.get("line_pt"):
        bits.append(f"行距 {values['line_pt']:g} 磅")
    elif values.get("line_spacing"):
        bits.append(f"行距 {values['line_spacing']:g} 倍")
    if "indent" in values:
        bits.append("首行缩进 2 字" if values["indent"] else "去掉首行缩进")
    if values.get("align"):
        bits.append(_ALIGN_NAME.get(values["align"], "对齐"))
    if isinstance(values.get("margins"), dict):
        bits.append("页边距 " + "、".join(f"{_SIDE_NAME[k]} {v:g}" for k, v in values["margins"].items()
                                       if k in _SIDE_NAME) + " 厘米")
    elif values.get("margins"):
        bits.append("页边距 " + "/".join(f"{x:g}" for x in values["margins"]) + " 厘米")
    if values.get("orientation"):
        bits.append("横向" if values["orientation"] == "landscape" else "纵向")
    if values.get("page_numbers") is True:
        bits.append("加页码")
    elif values.get("page_numbers") is False:
        bits.append("去掉页码")
    if values.get("header"):
        bits.append(f"页眉「{values['header'][:20]}」")
    if values.get("footer"):
        bits.append(f"页脚「{values['footer'][:20]}」")
    if values.get("slide_size"):
        bits.append(f"比例 {values['slide_size']}")
    if values.get("animate") is True:
        bits.append("淡入切换")
    elif values.get("animate") is False:
        bits.append("去掉动效")
    if values.get("borders"):
        bits.append("加边框")
    if values.get("autofit"):
        bits.append("列宽自适应")
    if values.get("freeze") is not None:
        bits.append("冻结表头" if values["freeze"] else "取消冻结")
    return " · ".join(bits)


def _style_values(opts: dict, ext: str) -> tuple[dict, str, dict]:
    """合并版式包与显式参数（显式优先），只留该文件类型认的键。返回 (值, 版式包名, 显式参数)。"""
    o = adapt_style_keys(dict(opts or {}), ext)
    pack = str(o.pop("pack", "") or "")
    values = style_values(pack, ext) if pack else {}
    from .styles import STYLE_PACKS
    pack_name = (STYLE_PACKS.get(pack) or {}).get("name", "") if pack else ""
    explicit = {k: v for k, v in o.items() if k in STYLE_KEYS[ext] and v not in (None, "")}
    values.update(explicit)
    return values, pack_name, explicit


async def style(row, owner: str, opts: dict, title: str = "", desc: str = "") -> dict:
    """改格式（D154）：在原文件的副本上改字体 / 字号 / 配色 / 行距 / 页边距 / 纸张方向 / 页码 / 幻灯片比例，
    文字、图片、表格结构原样保留。opts 里 pack = 版式包 id（这里展开成值），其余键见 STYLE_KEYS；
    from_pack = 这份文件当前是按哪个版式包渲染的（平台出稿的演示换配色时按旧调色板映射，见 style_remap）；
    颜色 / 字号可以给口语说法（normalize_style）。desc 是产物卡上的一句话说明，没给按显式参数生成。
    返回 {"file", "mode", "label", "note", "applied", "style"}。"""
    row, note = await to_modern(row, owner)
    ext = ext_of(row.filename)
    if ext not in STYLE_KEYS:
        raise FileOpsError(f"{ext} 文件不支持改格式（支持 docx / xlsx / pptx；老格式与 PDF 先转成这几种再改）")
    o = normalize_style(opts)
    from_pack = str(o.pop("from_pack", "") or "")
    pack = str(o.get("pack") or "")
    values, pack_name, explicit = _style_values(o, ext)
    from .styles import STYLE_PACKS
    if ext == "pptx" and from_pack in STYLE_PACKS and values.get("theme"):
        th = values["theme"]
        full = all(th.get(k) for k in ("bg", "title", "accent", "body"))
        # 换整套（版式包）：所有颜色按旧调色板映射——色块、色条、表头、文字一并跟着换。
        # 只点名了几项：底色 / 强调色照旧按旧色映射；标题 / 正文 / 副文字的**字色**改成按角色改（worker 认标题形状）——
        # 按旧色映射的话，与标题同色的强调条、项目符号、表头也跟着变（科技蓝 / 公文红头 / 商务深蓝的标题色 = 强调色）
        roles = th if full else {k: v for k, v in th.items() if k in ("bg", "accent", "accent2")}
        fill, text = style_remap(from_pack, "pptx", roles)
        if fill:
            values["remap"] = fill
        if text and text != fill:
            values["tremap"] = text
        if not full:
            values["from_theme"] = (style_values(from_pack, "pptx") or {}).get("theme") or {}
    if not values:
        got = "、".join(sorted(set(o) - {"from_pack"})) or "（空）"
        raise FileOpsError(f"没有可应用的格式参数：{ext} 不认 {got}。" + _STYLE_HELP.get(ext, ""))
    # 改过一次的再改：文件名不叠加「-排版-排版」
    stem = re.sub(r"(-排版)+$", "", re.sub(r"[^\w.\-]", "_", (title or row.filename).rsplit(".", 1)[0])[:80]) or "文件"
    out_name = f"out.{ext}"
    r = await _run_worker("style", {"input": "in." + ext, "output": out_name, "opts": values},
                          {"in." + ext: row.path}, owner, f"改格式 {row.filename[:40]}")
    wd = r["_wd"]
    sizes = r.get("sizes") if isinstance(r.get("sizes"), dict) else {}
    if sizes:                                  # 「标题再大一点」：产物卡与回复里写明实际改成了多少磅
        name = {"title": "标题", "body": "正文", "h1": "小标题"}
        note = "；".join(x for x in (note, "；".join(f"{name.get(k, k)}字号 {a:g} → {b:g} 磅"
                                                   for k, (a, b) in sizes.items())) if x)
        explicit = {**{k: v for k, v in explicit.items() if k not in _MUL_KEYS},
                    **{"title_pt" if k in ("title", "h1") else "body_pt": v[1] for k, v in sizes.items()}}
    d = desc or style_desc(explicit, ext)     # 产物卡只说用户这次点名的改动；整套版式包只报名字
    label = (f"套用版式：{pack_name}" + (f" · {d}" if d and d != pack_name else "") if pack_name
             else f"改格式：{d or '已按版式包调整'}")
    try:
        outp = os.path.join(wd, out_name)
        if not os.path.isfile(outp) or not _magic_ok(outp, ext):
            raise FileOpsError("改格式后的文件没有生成或格式不对")
        file = await _register(owner, f"{stem}-排版.{ext}", outp, "file_style", label)
    finally:
        await sbox.discard_workdir(wd)
    # 产物之后还算哪套版式：点了包就是新包；没点包、只改了几项（字体字号比例，或某几个颜色）的仍是原来那套——
    # 之后整包切换时按旧包调色板映射，用户点名改过的颜色不在调色板里、原样保留
    out = {"file": file, "mode": "style", "label": label, "note": note, "applied": r.get("applied_keys") or [],
           "style": pack or from_pack}
    if ext == "pptx" and isinstance(values.get("animate"), bool):
        out["animate"] = values["animate"]
    return out
