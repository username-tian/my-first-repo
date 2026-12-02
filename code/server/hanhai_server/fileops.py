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

MODE_LABEL = {"faithful": "保真转换", "approx": "近似转换", "reflow": "版式重排", "edit": "原地修改", "script": "脚本处理"}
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
        r = await sbox.run_reserved(job, _worker_command(), wd, env=_worker_env(wd), stdin=json.dumps(req).encode())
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
