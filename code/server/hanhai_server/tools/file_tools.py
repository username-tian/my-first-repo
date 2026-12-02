"""文件编辑/格式转换工具插件（D106：「改任何文件 / 输出任何格式」Agent 能力补全；
D118：附件形态——对话上传的文件不经入库即可编辑/转格式）。

管线：KB 文档（可见性过滤）或对话附件（FileUpload，本人所有）→ 全文提取 →
（编辑：LLM 按 instruction 改写）→ 沙箱渲染为目标格式（水印/审计走
spawn_chatdoc 既有链）。

边界（诚实口径，写进工具描述让模型自知）：
- file_* 源 = 知识库已入库文档——库里只存切片文本、没有原件，file_edit / file_convert 都是「抽文本 → 重排」；
- attach_* 源 = 当前对话附件（本人所有）。D151 起附件有了保真转换与原地修改（经 fileops 在沙箱里跑）：
  attach_convert 保真转格式、doc_outline + apply_edits 原地改文字、run_file_script 模型脚本（仅完整隔离）；
  attach_edit 仍是「模型重写全文 → 平台版式重排」，适合整篇改写。
D135：一轮可带多份附件——attach_* 的可选参数 filename 指明是哪一份（只带了一份时不用给）。
"""
import asyncio
import json

from .registry import tool


async def _find_doc(s, ctx, title: str):
    """按标题模糊找当前用户可见的文档（query_data 同款可见性口径）。"""
    from sqlalchemy import select
    from ..db import Document
    from ..retrieval import _visible_ids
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
           "知识库里只存了切片文本、没有原件，所以是按平台版式重新排版（原版式、图片不保留）；"
           "要保真转换请用户把原文件作为附件上传后用 attach_convert。"
           "用户要「把库里某文档转成 PDF / 导出成 Excel / 提取为 Markdown」时调用。",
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
# D151：附件多了一类——本对话之前生成的「工作文件」（转换 / 修改 / 脚本处理的产物，同样登记为本人附件），
# chat 层在用户没带附件、但话里明显在说文件时把它当作本轮附件传进来，所以「改完再改」不用重新上传。


class _NoPick(Exception):
    """按文件名挑附件没挑出唯一的一份；args[0] 是回给模型的 error JSON。"""


def _pick_attach(ctx, name: str = ""):
    """按文件名片段挑附件。返回 (附件行, 回给模型的 error JSON)——没附件 / 挑不出时附件行为 None。
    恰好一份就用它；对上多份、或一份都没对上（且本轮不止一份）回 _NoPick 的说明；本轮只有一份时名字对不上也用这一份。"""
    files = list(getattr(ctx, "files", None) or ([ctx.file] if getattr(ctx, "file", None) else []))
    if not files:
        return None, _NO_ATTACH
    f = files[0]
    name = (name or "").strip()
    if name:
        hit = [x for x in files if name in x.filename]
        if len(hit) == 1:
            f = hit[0]
        elif len(hit) > 1:
            return None, json.dumps(
                {"error": f"有多份附件都对得上「{name}」，请用 filename 指明是哪一份："
                          + "、".join(x.filename for x in hit)}, ensure_ascii=False)
        elif len(files) > 1:
            return None, json.dumps(
                {"error": f"没有文件名含「{name}」的附件；本轮的附件是："
                          + "、".join(x.filename for x in files)}, ensure_ascii=False)
    return f, ""


async def _attach_src(ctx, name: str = "") -> tuple[str, str]:
    """当前对话的附件 → (全文, 文件名)；无附件返回 ("", "")。挑不出唯一的一份抛 _NoPick（说明回给模型）。"""
    f, err = _pick_attach(ctx, name)
    if not f:
        if err and err != _NO_ATTACH:       # 对不上 / 对上多份：把说明带给模型，而不是当作「没有附件」
            raise _NoPick(err)
        return "", ""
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


# ---------- D151：文件能力（保真转换 / 结构清单 / 原地修改 / 脚本）——都经 fileops 在沙箱里跑 ----------

def _fo_err(e) -> dict:
    """FileOpsError → 回给模型的结果（沙箱忙时带 retry_after）。"""
    from ..fileops import FileOpsError
    if isinstance(e, FileOpsError):
        d = {"error": str(e)[:300]}
        if e.retry_after:
            d["retry_after"] = e.retry_after
            d["hint"] = "沙箱正忙：请告诉用户稍等几秒再试，或等前面的任务完成"
        return {"result": json.dumps(d, ensure_ascii=False)}
    return {"result": json.dumps({"error": f"{type(e).__name__}: {str(e)[:200]}"}, ensure_ascii=False)}


def _fo_artifact(r: dict) -> dict:
    """fileops 的产物描述 → 对话流认识的 artifact：src=file（附件，预览 / 下载走 /api/files）或 src=job（出稿任务）。
    D154：改格式的产物带上 style / animate（之后还算哪套版式，下一轮继承用）。"""
    extra = {k: r[k] for k in ("style", "animate") if r.get(k) not in (None, "")}
    if r.get("file"):
        f = r["file"]
        return {"src": "file", "id": f["id"], "name": f["name"], "ext": f["ext"],
                "label": r.get("label", ""), "note": r.get("note") or "", **extra}
    j = r.get("job") or {}
    return {"src": "job", "id": j.get("id"), "name": j.get("name", ""), "ext": j.get("ext", "docx"),
            "label": r.get("label", ""), "note": r.get("note") or "", "queue_pos": j.get("queue_pos") or 0}


@tool("attach_convert",
      desc="转换当前对话附件的格式。pdf / docx / xlsx / pptx / html / csv / txt 是保真转换：保留原版式、图片与表格样式"
           "（需要服务器装了转换组件；没装会退回按平台版式重排，并在产物上标明）。md=直接返回附件全文文本。"
           "用户说「把这个转成 PDF / 导出 Excel / 另存为 Word」时调用。知识库文档用 file_convert。",
      params={"type": "object", "properties": {
          "fmt": {"type": "string", "enum": ["pdf", "docx", "xlsx", "pptx", "html", "csv", "txt", "md"],
                  "description": "目标格式；md=直接返回全文文本"},
          "filename": _filename_param()},
          "required": ["fmt"]},
      label="转换附件", timeout=150)
async def attach_convert(args: dict, ctx) -> dict:
    fmt = str(args.get("fmt") or "").lower().lstrip(".")
    f, err = _pick_attach(ctx, str(args.get("filename", "") or ""))
    if err:
        return {"result": err}
    if fmt == "md" or fmt not in ("pdf", "docx", "xlsx", "pptx", "html", "csv", "txt"):
        src, fname, err2 = await _attach_call(args, ctx)
        if err2:
            return {"result": err2}
        return {"label": f"提取附件《{fname}》为 Markdown", "result": src[:40_000]}
    from .. import fileops
    try:
        r = await fileops.convert(f.path, f.filename, ctx.user.username, fmt)
    except Exception as e:      # noqa: BLE001
        return {**_fo_err(e), "label": "转换附件"}
    return {"label": f"转换附件《{f.filename}》→ {fmt}",
            "result": json.dumps({"ok": True, "source": f.filename, "fmt": fmt, "mode": r["mode"],
                                  "label": r["label"], "note": r.get("note") or "",
                                  "name": (r.get("file") or r.get("job") or {}).get("name", "")},
                                 ensure_ascii=False),
            "artifact": _fo_artifact(r)}


def _script_allowed() -> bool:
    """模型脚本是否开放（完整隔离可用，或开发机显式开关）——不给开放的环境里这个工具根本不出现在工具表里。"""
    from ..fileops import script_allowed
    return script_allowed()


_EDITS_DESC = ("操作清单，每项一个对象。Word：{op:'replace',find,replace}（全文替换，含表格与页眉页脚）、"
               "{op:'set_paragraph',index,text}、{op:'delete_paragraph',index}、{op:'insert_after',index,text}、"
               "{op:'set_cell',table,row,col,text}；Excel：{op:'replace',find,replace}（只改文字单元格）、"
               "{op:'set_cell',sheet,cell,text}（cell 如 B2）；PPT：{op:'replace',find,replace}、{op:'set_shape',slide,shape,text}。"
               "编号以 doc_outline 为准")


@tool("doc_outline",
      desc="列出当前对话附件的结构（带编号）：Word 的段落序号、样式与文字，表格的行列数与表头；Excel 的工作表名、"
           "行列数与前几行预览；PPT 的页码、形状序号与文字。要原地修改附件（改段落、填单元格、删段、插段）前先调用它拿编号。",
      params={"type": "object", "properties": {"filename": _filename_param()}},
      label="读取文件结构", timeout=90)
async def doc_outline(args: dict, ctx) -> dict:
    f, err = _pick_attach(ctx, str(args.get("filename", "") or ""))
    if err:
        return {"result": err}
    from .. import fileops
    try:
        out = await fileops.outline(f, ctx.user.username)
    except Exception as e:      # noqa: BLE001
        return {**_fo_err(e), "label": "读取文件结构"}
    txt = json.dumps(out, ensure_ascii=False)
    return {"label": f"读取《{f.filename}》的结构",
            "result": txt[:24000] + ("…（内容过长已截断；按已给出的编号修改）" if len(txt) > 24000 else "")}


@tool("apply_edits",
      desc="在当前对话附件的副本上原地修改文字——保留版式、图片、表格样式与页眉页脚（不改原件）。适合「把 X 改成 Y」"
           "「填某个单元格」「删掉第 N 段」「在第 N 段后插入一段」这类明确的修改；一次最多 60 条；"
           "没对上的修改会跳过并在结果里说明原因，如实转告用户。edits：" + _EDITS_DESC,
      params={"type": "object", "properties": {
          "edits": {"type": "array", "items": {"type": "object"}, "description": _EDITS_DESC},
          "filename": _filename_param()},
          "required": ["edits"]},
      label="原地修改附件", timeout=180)
async def apply_edits(args: dict, ctx) -> dict:
    f, err = _pick_attach(ctx, str(args.get("filename", "") or ""))
    if err:
        return {"result": err}
    from .. import fileops
    try:
        r = await fileops.edit(f, ctx.user.username, args.get("edits") or [])
    except Exception as e:      # noqa: BLE001
        return {**_fo_err(e), "label": "原地修改附件"}
    if r.get("file") and getattr(f, "pack", ""):
        r["style"] = f.pack           # D154：改过字的文件仍算原来那套版式（之后换版式 / 改字色按旧调色板映射）
    return {"label": f"原地修改《{f.filename}》",
            "result": json.dumps({"ok": True, "source": f.filename, "applied": r["applied"], "skipped": r["skipped"],
                                  "note": r.get("note") or "", "name": r["file"]["name"]}, ensure_ascii=False),
            "artifact": _fo_artifact(r)}


# D154：改格式（用户反馈「改了很多次格式还是没改；希望内置能改文件的工具，离线可用」）——只动格式、不动内容，
# 经 fileops 在沙箱里用 python-docx / python-pptx / openpyxl 做，不联网、不依赖 Office。
_STYLE_PROPS = {
    "pack": {"type": "string", "enum": ["gov-red", "tech-blue", "minimal-bw", "business-navy", "tech-dark"],
             "description": "整套版式包：gov-red=公文红头（仿宋三号正文、黑体一级标题、28 磅行距）；tech-blue=科技蓝；"
                            "minimal-bw=极简黑白；business-navy=商务深蓝；tech-dark=炫彩科技（深色 PPT）。用户说"
                            "「换成商务风 / 公文格式 / 深色 / 更炫」这类整套风格时给"},
    "font_body": {"type": "string", "description": "正文字体（Word / Excel），如 仿宋_GB2312、宋体、黑体、微软雅黑、楷体_GB2312"},
    "font_title": {"type": "string", "description": "标题字体（Word）"},
    "font_h1": {"type": "string", "description": "一级标题字体（Word）"},
    "font_h2": {"type": "string", "description": "二级标题字体（Word）"},
    "font_tbl": {"type": "string", "description": "表格文字字体"},
    "font": {"type": "string", "description": "全部文字的字体（PPT / Excel 用这个；Word 用 font_body / font_title）"},
    "sz_body": {"type": "number", "description": "正文字号（磅）：三号=16，小三=15，四号=14，小四=12，五号=10.5"},
    "sz_title": {"type": "number", "description": "标题字号（磅）：二号=22，小二=18，三号=16"},
    "sz_h1": {"type": "number", "description": "一级标题字号（磅，Word）"},
    "sz_h2": {"type": "number", "description": "二级标题字号（磅，Word）"},
    "sz_tbl": {"type": "number", "description": "表格文字字号（磅）"},
    "title_pt": {"type": "number", "description": "标题字号（磅，PPT）"},
    "body_pt": {"type": "number", "description": "正文字号（磅，PPT）"},
    "title_color": {"type": "string", "description": "标题颜色：深蓝 / 蓝 / 红 / 金 / 黑 / 灰 / 绿 等，或 6 位十六进制（不带 #）"},
    "accent": {"type": "string", "description": "各级小标题 / 强调色"},
    "body_color": {"type": "string", "description": "正文字色"},
    "head_fill": {"type": "string", "description": "表头底色"},
    "line_pt": {"type": "number", "description": "固定行距（磅，如 28）"},
    "line_spacing": {"type": "number", "description": "行距倍数（如 1.5）；与 line_pt 二选一"},
    "indent": {"type": "number", "description": "正文首行缩进字数（2 = 缩进 2 字，0 = 取消缩进）"},
    "align": {"type": "string", "enum": ["left", "center", "right", "justify"], "description": "正文对齐：justify=两端对齐"},
    "margins": {"type": "array", "items": {"type": "number"},
                "description": "页边距（厘米）[上, 下, 左, 右]；只改某几边时其余边填原值"},
    "orientation": {"type": "string", "enum": ["portrait", "landscape"], "description": "纸张方向：portrait=竖版，landscape=横版"},
    "page_numbers": {"type": "boolean", "description": "true=页脚居中加页码；false=去掉页码"},
    "header": {"type": "string", "description": "页眉文字（Word）"},
    "footer": {"type": "string", "description": "页脚文字（Word）"},
    "slide_size": {"type": "string", "enum": ["16:9", "4:3", "16:10"], "description": "幻灯片比例（PPT）"},
    "animate": {"type": "boolean", "description": "PPT 每页淡入切换：true=加，false=去掉"},
    "borders": {"type": "boolean", "description": "Excel 加边框"},
    "autofit": {"type": "boolean", "description": "Excel 列宽自适应"},
    "freeze": {"type": "boolean", "description": "Excel 冻结表头"},
    "filename": _filename_param()}


@tool("apply_style",
      desc="在当前对话文件的副本上**只改格式**——文字、图片、表格内容不动，原件不动。用户对已有文件或刚生成的文稿提"
           "格式要求时调用：整套风格（公文红头 / 科技蓝 / 极简黑白 / 商务深蓝 / 炫彩科技）、字体、字号、颜色、行距、对齐、"
           "页边距、横竖版、页码、页眉页脚（Word）；主题配色、幻灯片比例 16:9 / 4:3、淡入切换（PPT）；表头底色、边框、"
           "列宽自适应、冻结表头（Excel）。**不要让用户自己去 Office 里改，也不要为了换格式重新生成内容**；"
           "只改几处字用 apply_edits；这里做不了的（逐个元素的动画、艺术字、图表样式）如实告诉用户。",
      params={"type": "object", "properties": _STYLE_PROPS, "required": []},
      label="改格式", timeout=150)
async def apply_style(args: dict, ctx) -> dict:
    f, err = _pick_attach(ctx, str(args.get("filename", "") or ""))
    if err:
        return {"result": err}
    from .. import fileops
    opts = {k: v for k, v in args.items() if k != "filename"}
    fp = getattr(f, "pack", "") or ""
    if fp and not opts.get("from_pack"):
        # 平台按版式包出的文件：记下它现在是哪套（换配色 / 只改某个字色时按旧调色板映射或按角色改，见 fileops.style）
        opts["from_pack"] = fp
    try:
        r = await fileops.style(f, ctx.user.username, opts)
    except Exception as e:      # noqa: BLE001
        return {**_fo_err(e), "label": "改格式"}
    return {"label": f"改格式《{f.filename}》",
            "result": json.dumps({"ok": True, "source": f.filename, "label": r["label"], "applied": r.get("applied") or [],
                                  "note": r.get("note") or "", "name": r["file"]["name"]}, ensure_ascii=False),
            "artifact": _fo_artifact(r)}


@tool("run_file_script",
      desc="用 python 脚本批量处理当前对话附件（复杂修改、批量填表、数据加工）。脚本里用变量 INPUT（输入文件路径）"
           "和 OUTPUT（必须把结果写到这个路径）；可用库：python-docx / openpyxl / python-pptx。"
           "只在服务器的完整隔离环境可用。小改动优先用 apply_edits。",
      params={"type": "object", "properties": {
          "code": {"type": "string", "description": "完整的 python 脚本"},
          "out_ext": {"type": "string", "description": "输出文件扩展名（默认与输入相同），如 docx / xlsx / pdf"},
          "filename": _filename_param()},
          "required": ["code"]},
      label="脚本处理附件", timeout=150,
      available=_script_allowed)
async def run_file_script(args: dict, ctx) -> dict:
    f, err = _pick_attach(ctx, str(args.get("filename", "") or ""))
    if err:
        return {"result": err}
    from .. import fileops
    try:
        r = await fileops.run_script(f, ctx.user.username, str(args.get("code") or ""), str(args.get("out_ext") or ""))
    except Exception as e:      # noqa: BLE001
        return {**_fo_err(e), "label": "脚本处理附件"}
    return {"label": f"脚本处理《{f.filename}》",
            "result": json.dumps({"ok": True, "source": f.filename, "name": r["file"]["name"],
                                  "stdout": r.get("stdout", "")[-800:]}, ensure_ascii=False),
            "artifact": _fo_artifact(r)}


@tool("attach_edit",
      desc="按指令重写当前对话附件的内容后生成新文档（docx/pdf/xlsx，按平台版式重排，原版式不保留）。"
           "适合整篇改写、调语气、大幅修订；只改几处字又要保留原版式时用 apply_edits。"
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
    from ..sbox import SandboxBusy
    try:
        if fmt == "xlsx":
            art = await spawn_chatxls(ctx.user.username, out_title, content=revised)
        else:
            art = await spawn_chatdoc(ctx.user.username, out_title, content=revised, fmt=fmt)
    except SandboxBusy as e:
        return {"result": json.dumps({"error": str(e)[:200], "retry_after": e.retry_after}, ensure_ascii=False)}
    return {"label": f"编辑附件《{fname}》→ {fmt}",
            "result": json.dumps({"ok": True, "source": fname, "name": art["name"],
                                  "fmt": fmt, "chars": len(revised)}, ensure_ascii=False),
            "artifact": {"src": "job", "id": art["id"], "name": art["name"], "ext": fmt,
                         "label": "整篇重写", "note": "内容已按平台版式重新排版，原版式未保留",
                         "queue_pos": art.get("queue_pos") or 0}}

