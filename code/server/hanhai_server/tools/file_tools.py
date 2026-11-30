"""文件编辑/格式转换工具插件（D106：「改任何文件 / 输出任何格式」Agent 能力补全；
D118：附件形态——对话上传的文件不经入库即可编辑/转格式）。

管线：KB 文档（可见性过滤）或对话附件（FileUpload，本人所有）→ 全文提取 →
（编辑：LLM 按 instruction 改写）→ 沙箱渲染为目标格式（水印/审计走
spawn_chatdoc 既有链）。

边界（诚实口径，写进工具描述让模型自知）：
- 内容级编辑+重排版渲染，非字节级保真编辑（docx 样式按平台版式重排）；
- file_* 源 = 知识库已入库文档；attach_* 源 = 当前对话附件（本人所有）。
D135：一轮可带多份附件——attach_* 的可选参数 filename 指明是哪一份（只带了一份时不用给）。
"""
import asyncio
import json

from .registry import tool


async def _find_doc(s, ctx, title: str):
    """按标题模糊找当前用户可见的文档（query_data 同款可见性口径）。"""
    from sqlalchemy import select
    from ..db import Document
    from ..routers.kb import _visible_ids
    vis = await _visible_ids(s, ctx.user)
    return (await s.execute(
        select(Document).where(Document.status == "active",
                               Document.enabled == True,          # noqa: E712
                               Document.kb_id.in_(vis),
                               Document.title.like(f"%{title}%"))
        .order_by(Document.id).limit(1))).scalar_one_or_none()


async def _doc_markdown(s, doc) -> str:
    """文档全文 → markdown（chunks 按序拼接；docx 表格入库时已 markdown 化）。"""
    from sqlalchemy import select
    from ..db import Chunk
    # 只取正文列：不把每个切片的向量大字段（数千字符 base64）一并载入内存
    contents = (await s.execute(
        select(Chunk.content).where(Chunk.doc_id == doc.id)
        .order_by(Chunk.page_no, Chunk.id))).scalars().all()
    return "\n\n".join(c.strip() for c in contents if c)


@tool("file_edit",
      desc="编辑知识库里的文件：按指令修改内容后生成新文档（docx/pdf/xlsx）。"
           "例如改落款、调语气、替换条款、更新数据。只按指令做最小修改，"
           "保留原文结构与表格；编辑结果作为新文件交付（不改源文档）。",
      params={"type": "object", "properties": {
          "doc_title": {"type": "string",
                        "description": "要编辑的文档标题（模糊匹配；不确定时先 kb_search）"},
          "instruction": {"type": "string", "description": "编辑指令：改什么、怎么改"},
          "fmt": {"type": "string", "enum": ["docx", "pdf", "xlsx"],
                  "description": "产物格式（默认与源内容适配，表格类宜 xlsx）"}},
          "required": ["doc_title", "instruction"]},
      label="编辑文件", timeout=150)
async def file_edit(args: dict, ctx) -> dict:
    from ..db import async_session
    from ..llm_client import build_chain, complete
    title = str(args.get("doc_title", "")).strip()[:120]
    instruction = str(args.get("instruction", "")).strip()[:2000]
    fmt = args.get("fmt") if args.get("fmt") in ("docx", "pdf", "xlsx") else "docx"
    if not title or not instruction:
        return {"result": json.dumps({"error": "doc_title 与 instruction 必填"},
                                     ensure_ascii=False)}
    async with async_session() as s:
        doc = await _find_doc(s, ctx, title)
        if not doc:
            return {"result": json.dumps(
                {"error": f"没有找到标题含「{title}」的可见文档，可先 kb_search 确认标题"},
                ensure_ascii=False)}
        src = await _doc_markdown(s, doc)
    if len(src) < 10:
        return {"result": json.dumps({"error": "该文档内容为空或不可提取"},
                                     ensure_ascii=False)}
    # 改写：默认档纯文本完成（不带 tools，无递归）；要求最小修改保结构
    out_title = f"{doc.title}（修改稿）"
    prompt = [
        {"role": "system", "content":
            "你是文档编辑器。按编辑指令对原文做**最小修改**：保留原有结构与表格"
            "（Markdown 表格原样保留行列），只改指令涉及的部分，其余逐字保留。"
            "直接输出修改后的全文，不要任何解释、前后缀或差异说明。"},
        {"role": "user", "content": f"【编辑指令】{instruction}\n\n【原文】\n{src[:120_000]}"}]
    revised = await complete(prompt, build_chain(username=ctx.user.username),
                             temperature=0.1)
    revised = (revised or "").strip() or src
    from ..sandbox import spawn_chatdoc, spawn_chatxls
    if fmt == "xlsx":
        art = await spawn_chatxls(ctx.user.username, out_title, content=revised)
    else:
        art = await spawn_chatdoc(ctx.user.username, out_title, content=revised, fmt=fmt)
    return {"label": f"编辑《{doc.title}》→ {fmt}",
            "result": json.dumps({"ok": True, "source": doc.title, "name": art["name"],
                                  "fmt": fmt, "chars": len(revised)}, ensure_ascii=False),
            "artifact": {"id": art["id"], "name": art["name"], "ext": fmt}}


@tool("file_convert",
      desc="转换知识库文件的格式：把已入库文档转成 docx / pdf / xlsx / md 输出。"
           "内容不变，按平台版式重新排版渲染（非像素级保真）。"
           "用户要「转成 PDF / 导出成 Excel / 提取为 Markdown」时调用。",
      params={"type": "object", "properties": {
          "doc_title": {"type": "string", "description": "文档标题（模糊匹配）"},
          "fmt": {"type": "string", "enum": ["docx", "pdf", "xlsx", "md"],
                  "description": "目标格式；md=直接返回 Markdown 全文文本"}},
          "required": ["doc_title", "fmt"]},
      label="转换格式", timeout=60)
async def file_convert(args: dict, ctx) -> dict:
    from ..db import async_session
    title = str(args.get("doc_title", "")).strip()[:120]
    fmt = args.get("fmt") if args.get("fmt") in ("docx", "pdf", "xlsx", "md") else "docx"
    if not title:
        return {"result": json.dumps({"error": "doc_title 必填"}, ensure_ascii=False)}
    async with async_session() as s:
        doc = await _find_doc(s, ctx, title)
        if not doc:
            return {"result": json.dumps(
                {"error": f"没有找到标题含「{title}」的可见文档"}, ensure_ascii=False)}
        src = await _doc_markdown(s, doc)
    if fmt == "md":        # 提取即达：直接回文本（模型可续作他途，如 gen_doc 另渲染）
        return {"label": f"提取《{doc.title}》为 Markdown",
                "result": src[:40_000]}
    from ..sandbox import spawn_chatdoc, spawn_chatxls
    out_title = f"{doc.title}"
    if fmt == "xlsx":
        art = await spawn_chatxls(ctx.user.username, out_title, content=src)
    else:
        art = await spawn_chatdoc(ctx.user.username, out_title, content=src, fmt=fmt)
    return {"label": f"转换《{doc.title}》→ {fmt}",
            "result": json.dumps({"ok": True, "source": doc.title,
                                  "name": art["name"], "fmt": fmt}, ensure_ascii=False),
            "artifact": {"id": art["id"], "name": art["name"], "ext": fmt}}


# ---------- D118：对话附件形态（源=FileUpload，本人所有——chat 层已校验 owner） ----------
# D135：一轮可以带多份附件。ctx.files 是全部，ctx.file 是第一份（旧工具只认单个）；
# attach_* 工具的可选参数 filename 用来指明是哪一份（只带了一份时不用给）。


class _NoPick(Exception):
    """按文件名挑附件没挑出唯一的一份；args[0] 是回给模型的 error JSON。"""


async def _attach_src(ctx, name: str = "") -> tuple[str, str]:
    """当前对话的附件 → (全文, 文件名)；无附件返回 ("", "")。name 非空时按文件名片段挑：
    恰好一份就用它；对上多份、或一份都没对上（且本轮不止一份）抛 _NoPick；
    本轮只有一份时名字对不上也用这一份。"""
    files = list(getattr(ctx, "files", None) or ([ctx.file] if getattr(ctx, "file", None) else []))
    if not files:
        return "", ""
    f = files[0]
    name = (name or "").strip()
    if name:
        hit = [x for x in files if name in x.filename]
        if len(hit) == 1:
            f = hit[0]
        elif len(hit) > 1:
            raise _NoPick(json.dumps(
                {"error": f"有多份附件都对得上「{name}」，请用 filename 指明是哪一份："
                          + "、".join(x.filename for x in hit)}, ensure_ascii=False))
        elif len(files) > 1:
            raise _NoPick(json.dumps(
                {"error": f"没有文件名含「{name}」的附件；本轮的附件是："
                          + "、".join(x.filename for x in files)}, ensure_ascii=False))
    from ..textproc import extract_text
    try:
        # 提取/OCR 是 CPU 密集的同步调用：放线程池，工具在对话流里执行时不卡事件循环
        src = (await asyncio.to_thread(extract_text, f.path, f.filename) or "").strip()
    except Exception:
        src = ""
    return src, f.filename


_NO_ATTACH = '{"error": "本轮对话没有附件；请让用户先在输入框上传文件再编辑（知识库文档用 file_edit）"}'


async def _attach_call(args: dict, ctx) -> tuple[str, str, str]:
    """attach_* 工具共用：挑附件、取全文。返回 (全文, 文件名, 回给模型的 error JSON)——
    没附件 / 挑不出是哪一份 / 没有可提取的文字时 error 非空。"""
    try:
        src, fname = await _attach_src(ctx, str(args.get("filename", "") or ""))
    except _NoPick as e:
        return "", "", str(e.args[0])
    if not fname:
        return "", "", _NO_ATTACH
    if len(src) < 10:
        return src, fname, json.dumps(
            {"error": f"附件《{fname}》没有可提取的文字层（图片请直接在对话里询问，由视觉模型读图）"},
            ensure_ascii=False)
    return src, fname, ""


def _filename_param() -> dict:
    return {"type": "string",
            "description": "要操作的附件文件名（写其中一段文字即可）。本轮传了多份附件时用来指明是哪一份；"
                           "只传了一份可省略"}


@tool("attach_edit",
      desc="编辑当前对话上传的附件：按指令修改后生成新文档（docx/pdf/xlsx）。"
           "用户上传了文件并要求「改一下这个文件/帮我修订/调整附件」时调用；"
           "编辑知识库已入库的文档用 file_edit。",
      params={"type": "object", "properties": {
          "instruction": {"type": "string", "description": "编辑指令：改什么、怎么改"},
          "filename": _filename_param(),
          "fmt": {"type": "string", "enum": ["docx", "pdf", "xlsx"],
                  "description": "产物格式（默认 docx，表格类宜 xlsx）"}},
          "required": ["instruction"]},
      label="编辑附件", timeout=150)
async def attach_edit(args: dict, ctx) -> dict:
    from ..llm_client import build_chain, complete
    instruction = str(args.get("instruction", "")).strip()[:2000]
    fmt = args.get("fmt") if args.get("fmt") in ("docx", "pdf", "xlsx") else "docx"
    if not instruction:
        return {"result": json.dumps({"error": "instruction 必填"}, ensure_ascii=False)}
    src, fname, err = await _attach_call(args, ctx)
    if err:
        return {"result": err}
    out_title = f"{fname.rsplit('.', 1)[0]}（修改稿）"
    prompt = [
        {"role": "system", "content":
            "你是文档编辑器。按编辑指令对原文做**最小修改**：保留原有结构与表格"
            "（Markdown 表格原样保留行列），只改指令涉及的部分，其余逐字保留。"
            "直接输出修改后的全文，不要任何解释、前后缀或差异说明。"},
        {"role": "user", "content": f"【编辑指令】{instruction}\n\n【原文】\n{src[:120_000]}"}]
    revised = await complete(prompt, build_chain(username=ctx.user.username),
                             temperature=0.1)
    revised = (revised or "").strip() or src
    from ..sandbox import spawn_chatdoc, spawn_chatxls
    if fmt == "xlsx":
        art = await spawn_chatxls(ctx.user.username, out_title, content=revised)
    else:
        art = await spawn_chatdoc(ctx.user.username, out_title, content=revised, fmt=fmt)
    return {"label": f"编辑附件《{fname}》→ {fmt}",
            "result": json.dumps({"ok": True, "source": fname, "name": art["name"],
                                  "fmt": fmt, "chars": len(revised)}, ensure_ascii=False),
            "artifact": {"id": art["id"], "name": art["name"], "ext": fmt}}


@tool("attach_convert",
      desc="转换当前对话附件的格式：转成 docx / pdf / xlsx / md 输出，内容不变"
           "（按平台版式重排，非像素级保真）。用户说「把这个转成 PDF / 导出 Excel /"
           "提取为 Markdown」时调用；需要逐字读取附件原文时也可用（fmt=md 返回全文）。"
           "知识库文档用 file_convert。",
      params={"type": "object", "properties": {
          "fmt": {"type": "string", "enum": ["docx", "pdf", "xlsx", "md"],
                  "description": "目标格式；md=直接返回全文文本"},
          "filename": _filename_param()},
          "required": ["fmt"]},
      label="转换附件", timeout=60)
async def attach_convert(args: dict, ctx) -> dict:
    src, fname, err = await _attach_call(args, ctx)
    if err:
        return {"result": err}
    fmt = args.get("fmt") if args.get("fmt") in ("docx", "pdf", "xlsx", "md") else "docx"
    if fmt == "md":
        return {"label": f"提取附件《{fname}》为 Markdown", "result": src[:40_000]}
    from ..sandbox import spawn_chatdoc, spawn_chatxls
    out_title = fname.rsplit(".", 1)[0] if "." in fname else fname
    if fmt == "xlsx":
        art = await spawn_chatxls(ctx.user.username, out_title, content=src)
    else:
        art = await spawn_chatdoc(ctx.user.username, out_title, content=src, fmt=fmt)
    return {"label": f"转换附件《{fname}》→ {fmt}",
            "result": json.dumps({"ok": True, "source": fname,
                                  "name": art["name"], "fmt": fmt}, ensure_ascii=False),
            "artifact": {"id": art["id"], "name": art["name"], "ext": fmt}}
