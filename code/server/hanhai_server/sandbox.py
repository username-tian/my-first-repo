"""沙箱执行器 v3：真子进程隔离（可强杀）+ 任务异常兜底 + 僵尸恢复 + 对话转文档（chatdoc）。

- 每个任务在独立 python 子进程内执行（与 Web 进程隔离，超时 kill 不留残余）
- 子进程在独立临时工作目录运行，产物经 .docx/.pdf 白名单校验后移入 uploads/
- chatdoc：把对话回答渲染成 docx / pdf（new），或在上传的原文档上追加“AI 修订建议”（anno，仅 docx）
  —— pdf 用 fpdf2 + 自托管思源黑体（SIL OFL），版式与 docx 同口径（页眉/标题/列表/表格 + 操作人水印）
  —— 模型从不接触命令行与真实文件系统，只在临时目录内读写
- 任务持引用防 GC，任何异常都落库为 failed，不留永挂 running
Docker 容器化版本为规划项，见 code/deploy/docker-compose.yml（规划稿）。
"""
import asyncio
import datetime as dt
import os
import shutil
import sys
import tempfile

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select

from .auth import current_user
from .audit import write
from .db import DocJob, FileUpload, async_session

router = APIRouter(prefix="/api", tags=["sandbox"])

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPLOADS = os.path.join(BASE, "uploads")
os.makedirs(UPLOADS, exist_ok=True)


def _pdf_font() -> str:
    """PDF 渲染字体：自托管思源黑体 NotoSansSC（SIL OFL，D19 商用素材清零口径）。
    交付包内在 static/fonts（前端构建产物随包）；开发树回退 portal/public 原件。"""
    for p in (os.path.join(BASE, "static", "fonts", "NotoSansSC-VF.ttf"),
              os.path.join(BASE, "..", "portal", "public", "fonts", "NotoSansSC-VF.ttf")):
        if os.path.isfile(p):
            return os.path.abspath(p)
    return ""

JOB_TYPES = {"fill": "模板填充", "annotate": "修订/批注", "watermark": "水印标",
             "convert": "格式转换", "bidcheck": "标书检查",
             "chatdoc": "对话生成文档"}
TTL_SEC = 120  # 任务超时：到点 kill 子进程

# 子进程执行体：stdin 传入任务参数 JSON，产物写到 cwd（临时目录），stdout 回传产物文件名
_WORKER_SRC = r'''
import json, os, re, sys
from docx import Document
from docx.shared import Pt

params = json.loads(sys.stdin.read())
job_id, job_type, input_name, owner = (
    params["job_id"], params["job_type"], params["input_name"],
    params["owner"])
job_names = params["job_names"]
extra = params.get("extra") or {}
_today = __import__("datetime").date.today()
safe_name = os.path.splitext(os.path.basename(input_name))[0] or "产物"


def _strip(s):
    return re.sub(r"\*\*(.+?)\*\*", r"\1", s)


def render(doc, text):
    """把（类）Markdown 文本渲染进 docx：标题/列表/表格/段落。"""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if not s:
            i += 1
            continue
        if s.startswith("|") and s.endswith("|"):          # 表格块
            block = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i].strip())
                i += 1
            rows = [[c.strip() for c in r.strip("|").split("|")] for r in block
                    if not set(r.replace("|", "")) <= set("-: ")]
            rows = [r for r in rows if any(c for c in r)]
            if rows:
                t = doc.add_table(rows=len(rows), cols=max(len(r) for r in rows))
                t.style = "Table Grid"
                for ri, r in enumerate(rows):
                    for ci, c in enumerate(r):
                        t.rows[ri].cells[ci].text = _strip(c)[:80]
                doc.add_paragraph()
            continue
        m = re.match(r"^(#{1,4})\s+(.*)$", s)
        if m:
            doc.add_heading(_strip(m.group(2))[:80], level=min(len(m.group(1)), 4))
        elif s.startswith(("- ", "* ")):
            doc.add_paragraph("• " + _strip(s[2:]), style="List Bullet")
        elif re.match(r"^\d+[.、]\s*", s):
            doc.add_paragraph(_strip(s), style="List Number")
        else:
            doc.add_paragraph(_strip(s))
        i += 1


def std_doc(title):
    doc = Document()
    h = doc.sections[0].header.paragraphs[0]
    h.text = "瀚海明微 · 自动生成"
    h.runs[0].font.size = Pt(9)
    wm = doc.add_paragraph()
    r = wm.add_run(f"水印：{owner} / {_today}（操作人水印，导出自动附加）")
    r.italic = True
    r.font.size = Pt(9)
    doc.add_heading(title, level=1)
    return doc


def render_pdf(title, content):
    """D42：把（类）Markdown 文本渲染成 PDF——fpdf2 + 自托管思源黑体（SIL OFL），
    与 docx 同口径：页眉、标题/列表/表格、逐页对角操作人水印 + 页脚水印行。"""
    from fpdf import FPDF

    class P(FPDF):
        def header(self):
            self.set_font("noto", "", 9)
            self.set_text_color(150)
            self.cell(0, 6, "瀚海明微 · 自动生成", align="C")
            self.ln(6)
            # 对角水印先画、正文后画：正文压在水印上，留白处可见
            with self.rotation(45, x=self.w / 2, y=self.h / 2):
                self.set_font_size(24)
                self.set_text_color(226, 226, 226)
                self.text(self.w / 2 - 70, self.h / 2 - 50, f"{owner} / {_today}")
                self.text(self.w / 2 - 70, self.h / 2 + 30, f"{owner} / {_today}")
            self.set_text_color(0)
            self.set_font_size(11)

        def footer(self):
            self.set_y(-13)
            self.set_font("noto", "", 8)
            self.set_text_color(150)
            self.cell(0, 5, f"水印：{owner} / {_today}（操作人水印，导出自动附加）", align="C")

    if not params.get("font"):
        raise RuntimeError("PDF 字体缺失：未找到 NotoSansSC-VF.ttf（static/fonts）")
    pdf = P(format="A4")
    pdf.set_margins(20, 16, 20)
    pdf.set_auto_page_break(True, margin=16)
    pdf.add_font("noto", "", params["font"])
    pdf.add_font("noto", "B", params["font"])   # 表头强调用同字体（无独立粗体，视觉同重）
    pdf.add_page()
    pdf.set_font_size(15)
    pdf.multi_cell(0, 9, title[:60])
    pdf.ln(2)
    pdf.set_font_size(11)
    lines = content.splitlines()
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if not s:
            pdf.ln(3)
            i += 1
            continue
        if s.startswith("|") and s.endswith("|"):          # 表格块（与 render 同解析）
            block = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i].strip())
                i += 1
            rows = [[_strip(c)[:80] for c in r.strip("|").split("|")] for r in block
                    if not set(r.replace("|", "")) <= set("-: ")]
            rows = [r for r in rows if any(c for c in r)]
            if rows:
                ncol = max(len(r) for r in rows)
                with pdf.table(line_height=6, padding=1) as tb:
                    for r in rows:
                        row = tb.row()
                        for ci in range(ncol):
                            row.cell(r[ci] if ci < len(r) else "")
            pdf.ln(3)
            continue
        m = re.match(r"^(#{1,4})\s+(.*)$", s)
        if m:
            pdf.set_font_size(15 - 2 * (min(len(m.group(1)), 3) - 1))
            pdf.multi_cell(0, 8, _strip(m.group(2))[:80])
            pdf.set_font_size(11)
        elif s.startswith(("- ", "* ")):
            pdf.multi_cell(0, 7, "• " + _strip(s[2:]))
        elif re.match(r"^\d+[.、]\s*", s):
            pdf.multi_cell(0, 7, _strip(s))
        else:
            pdf.multi_cell(0, 7, _strip(s))
        pdf.ln(2)
        i += 1
    out = f"job{job_id}_{safe_name}.pdf"
    pdf.output(out)
    return out


if job_type == "chatdoc":
    mode = extra.get("mode", "new")
    content = extra.get("content", "")
    doc = None
    if mode == "anno":
        try:
            doc = Document("src.docx")                     # 上传原件（沙箱内副本）
            for sec in doc.sections:
                fp = sec.footer.paragraphs[0]
                fp.text = f"水印：{owner} / {_today}"
                for rn in fp.runs:
                    rn.font.size = Pt(8)
            doc.add_page_break()
            doc.add_heading(f"AI 修订建议（{owner} / {_today}）", 1)
        except Exception:
            doc = None
    if doc is None:
        doc = std_doc(safe_name)
    render(doc, content)
else:
    doc = std_doc(f"{job_names[job_type]} · {safe_name}")
    body = {
        "fill": "模板填充产物：{{季度}}/{{部门}} 占位符已替换（演示数据）。",
        "annotate": "带批注稿：第 3 段“进一步落实”建议改为“按方案落实”；修订已记录。",
        "watermark": "水印标产物：打印与预览均携带操作人水印。",
        "convert": "格式转换产物（docx 源）；PDF 产物由对话「导出 PDF」直接生成（fpdf2）。",
        "bidcheck": "偏离表：要求 12 项 / 响应 11 项 / 偏离 1 项（演示）。",
    }[job_type]
    doc.add_paragraph(body)
    t = doc.add_table(rows=2, cols=3)
    for i, v in enumerate(["项目", "结果", "说明"]):
        t.rows[0].cells[i].text = v
    t.rows[1].cells[0].text = job_names[job_type]
    t.rows[1].cells[1].text = "完成"
    t.rows[1].cells[2].text = "沙箱内生成 · 已审计"
if job_type == "chatdoc" and extra.get("fmt") == "pdf":
    out = render_pdf(safe_name, extra.get("content", ""))
else:
    out = f"job{job_id}_{safe_name}.docx"
    doc.save(out)
print(out)  # stdout 回传产物文件名（父进程校验后搬走）
'''

# 持引用：防止 asyncio.create_task 的任务被 GC，且便于进程退出前 await
_bg_tasks: set[asyncio.Task] = set()


async def _run_job(job_id: int, job_type: str, input_name: str,
                   owner: str, extra: dict | None = None):
    """子进程隔离执行：临时工作目录 → 独立 python 进程 → 超时 kill → 产物白名单校验入库。"""
    status, artifact_path, err = "done", "", ""
    workdir = tempfile.mkdtemp(prefix=f"hhjob{job_id}_")
    out_name = ""
    extra = dict(extra or {})
    try:
        # 上传原件复制进沙箱临时目录（原件不被任务触碰）
        src = extra.get("src") or ""
        try:
            _in_uploads = os.path.commonpath(
                [os.path.abspath(src), os.path.abspath(UPLOADS)]) == os.path.abspath(UPLOADS)
        except ValueError:              # Windows 跨盘符 commonpath 会抛错
            _in_uploads = False
        if src and os.path.isfile(src) and _in_uploads:
            shutil.copy(src, os.path.join(workdir, "src.docx"))
        extra["src"] = ""
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-c", _WORKER_SRC,
            cwd=workdir,                       # 独立临时工作目录
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        params = __import__("json").dumps({
            "job_id": job_id, "job_type": job_type, "input_name": input_name,
            "owner": owner,
            "job_names": JOB_TYPES, "extra": extra, "font": _pdf_font()})
        try:
            out, errb = await asyncio.wait_for(
                proc.communicate(params.encode()), timeout=TTL_SEC)
            if proc.returncode != 0:
                status, err = "failed", errb.decode(errors="replace")[:200]
            else:
                out_name = out.decode(errors="replace").strip().splitlines()[-1]
        except asyncio.TimeoutError:
            proc.kill()                        # 真强杀：子进程被 SIGKILL，不留残余
            await proc.wait()
            status, err = "failed", f"超时 {TTL_SEC}s 强杀"
    except Exception as e:                     # 全异常兜底：任何失败都落库，不永挂 running
        status, err = "failed", str(e)[:200]

    if status == "done" and out_name:
        # 产物安全校验：必须是无路径的 .docx/.pdf 文件名（防穿越/防非白名单扩展名）
        if (os.path.basename(out_name) == out_name
                and out_name.endswith((".docx", ".pdf")) and ".." not in out_name):
            src = os.path.join(workdir, out_name)
            if os.path.isfile(src):
                dst = os.path.join(UPLOADS, out_name)
                shutil.move(src, dst)
                artifact_path = dst
            else:
                status, err = "failed", "产物文件缺失"
        else:
            status, err = "failed", f"产物文件名非法：{out_name[:60]}"
    shutil.rmtree(workdir, ignore_errors=True)  # 清理临时目录

    async with async_session() as s:
        j = await s.get(DocJob, job_id)
        if j:
            j.status = status
            j.artifact = artifact_path
            await s.commit()
        from .db import Notification
        s.add(Notification(username=owner,
                           title="任务完成" if status == "done" else "任务失败",
                           body=f"{input_name} {JOB_TYPES[job_type]}"
                                f"{'，可下载产物' if status == 'done' else f'（{err}）'}",
                           ts="刚刚"))
        await s.commit()


async def spawn_chatdoc(owner: str, title: str, mode: str,
                        content: str, src_path: str = "", fmt: str = "docx") -> dict:
    """对话回答 → 沙箱 chatdoc 任务（chat.py 调用）。失败向上抛，由调用方决定是否提示。"""
    async with async_session() as s:
        j = DocJob(job_type="chatdoc", input_name=title, owner=owner,
                   status="running", created_at=dt.datetime.now().strftime("%H:%M"))
        s.add(j)
        await write(s, owner, "chat_doc",
                    f"{title}（{'修订批注' if mode == 'anno' else '生成新文档·' + fmt.upper()}）")
        await s.commit()
        t = asyncio.create_task(_run_job(j.id, "chatdoc", title, owner,
                                         extra={"mode": mode, "content": content,
                                                "src": src_path, "fmt": fmt}))
        _bg_tasks.add(t)               # 持引用防 GC
        t.add_done_callback(_bg_tasks.discard)
        return {"id": j.id, "name": title, "ext": fmt}


async def recover_zombie_jobs() -> int:
    """启动时把 running 状态的僵尸任务（进程重启遗留）重置为 failed。"""
    async with async_session() as s:
        rows = (await s.execute(
            select(DocJob).where(DocJob.status == "running"))).scalars().all()
        for j in rows:
            j.status = "failed"
            j.artifact = ""
        await s.commit()
        return len(rows)


# 手动文档任务入口（POST/GET /jobs）已随「文档任务」页下线；
# 对话转文档产物下载仍走下方 /jobs/{id}/artifact。


@router.get("/jobs/{job_id}/artifact")
async def download(job_id: int, u=Depends(current_user)):
    async with async_session() as s:
        j = await s.get(DocJob, job_id)
        # 沙箱任务是异步渲染的：刚创建的产物还没落盘，409 让前端稍候重试（而非误报“不存在”）
        if j and j.status == "running":
            raise HTTPException(409, "产物仍在生成中，请稍候再试")
        if not j or not j.artifact:
            raise HTTPException(404, "产物不存在或生成失败")
        if j.owner != u.username:
            # sec 监督下载（登记制下的保密员回查通道）
            if u.role != "sec":
                raise HTTPException(403, "仅任务所有者可下载")
            await write(s, u.username, "sec_artifact_inspect",
                        f"job{job_id} {j.input_name}（监督下载，owner={j.owner}）")
        else:
            await write(s, u.username, "export", f"job{job_id} {j.input_name}")
        await s.commit()
        _mt = ("application/pdf" if j.artifact.lower().endswith(".pdf")
               else "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        return FileResponse(j.artifact, filename=os.path.basename(j.artifact), media_type=_mt)


# ---------- 对话附件（沙箱改文件的输入原件）----------
@router.post("/files")
async def upload_file(file: UploadFile, u=Depends(current_user)):
    import re as _re
    name = os.path.basename(file.filename or "")
    if not name or not name.lower().endswith((".docx", ".txt", ".md", ".pdf")):
        raise HTTPException(400, "仅支持 .docx / .pdf / .txt / .md 附件")
    data = await file.read()
    if len(data) > 10 * 1024 * 1024:
        raise HTTPException(400, "附件超过 10MB 上限")
    safe = _re.sub(r"[^\w.\-]", "_", name)[:120]
    d = os.path.join(UPLOADS, "chat", u.username)
    os.makedirs(d, exist_ok=True)
    async with async_session() as s:
        row = FileUpload(owner=u.username, filename=safe, path="", size=len(data),
                         ts=dt.datetime.now().strftime("%m-%d %H:%M"))
        s.add(row)
        await s.flush()
        path = os.path.join(d, f"{row.id}_{safe}")
        with open(path, "wb") as f:
            f.write(data)
        row.path = path
        await write(s, u.username, "file_upload", f"{safe} {len(data)}B")
        await s.commit()
        # 上传即检文字层：扫描件/图片型 PDF 提取为 0 字，前端据此提示（防"模型读不到却静默"）
        from .routers.kb import _extract_text
        text_chars = len(_extract_text(path, safe).strip())
        return {"id": row.id, "filename": safe, "text_chars": text_chars}
