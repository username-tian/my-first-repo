"""文档产物工具插件（D66 迁出）：模型在对话里自主出稿（沙箱渲染 + 水印 + 审计）。"""
import json
import re

from .registry import tool


def _file_title(t: str) -> str:
    """产物文件名：去掉文件名里不能有的字符与首尾标点，最多 30 字；「请紧接上一条回答…」这类交代不是标题。"""
    t = re.sub(r"[\\/:*?\"<>|\r\n\t\x00-\x1f]+", " ", str(t or "")).strip(" 。．，,；;：:、")
    if "请紧接" in t or "继续输出" in t:
        return ""
    return t[:30].rstrip("，,、和与及的了")


@tool("gen_doc",
      desc="把完整内容渲染成文档产物（docx/pdf/xlsx/pptx）供用户下载。"
           "仅在用户要求成文/成档/导出且内容已完整生成后调用。"
           "content 只放文档本身（标题、正文、表格、落款）：不要放开场白、结束语、引用标记"
           "或对用户的说明——用户要的是能直接用的文件。用户已提供材料（附件 / 知识库摘录）时"
           "据其直接成稿，缺的个别信息留「____」，不要为补全信息反问用户。"
           "PPT 用 fmt=pptx：content 首行「# 演示标题」，每页「## 页标题」+3-5 条要点，"
           "讲者提示以「备注：」单独成行；不写配色 / 动画 / 视觉指令（版式由平台套用）。"
           "style 可选样式包：gov-red 公文红头（默认）/ tech-blue 科技蓝 / minimal-bw 极简黑白 / "
           "business-navy 商务深蓝 / tech-dark 炫彩科技——用户点名样式时选用。",
      params={"type": "object", "properties": {
          "title": {"type": "string", "description": "文档标题"},
          "content": {"type": "string", "description": "完整文档内容（Markdown，表格用 Markdown 表）"},
          "fmt": {"type": "string", "enum": ["docx", "pdf", "xlsx", "pptx"],
                  "description": "产物格式，默认 docx；演示文稿用 pptx"},
          "style": {"type": "string", "enum": ["gov-red", "tech-blue", "minimal-bw", "business-navy", "tech-dark"],
                    "description": "样式包（F-A），默认 gov-red"}},
          "required": ["title", "content"]},
      label="生成文档", timeout=60)
async def gen_doc(args: dict, ctx) -> dict:
    from ..sandbox import doc_wm_mode, resolve_wm, spawn_chatdoc, spawn_chatxls, spawn_chatppt
    from ..styles import STYLE_PACKS
    doc = getattr(ctx, "doc", None) or {}   # D139：对话流注入的本轮决策（水印 / 样式 / 继承的格式与文件名）；智能任务直调为空
    _fmts = ("docx", "pdf", "xlsx", "pptx")
    content = str(args.get("content", ""))[:200_000]
    # D159：文件名优先级 = 平台本轮决定（继承上一份）> 正文首行的一级标题 > 模型给的 title。
    # 12-03 线上实锤：模型把用户那句「请紧接上一条回答的末尾继续输出，」当成了 title，文件名就成了它
    _mt = re.search(r"^#\s+(.+)$", content.strip(), re.M)
    title = (doc.get("title") or _file_title(re.sub(r"[*#`]", "", _mt.group(1)) if _mt else "")
             or _file_title(args.get("title", "")) or "对话产物")
    fmt = next((f for f in (doc.get("fmt"), args.get("fmt")) if f in _fmts), "docx")
    style = doc.get("style") or (args.get("style") if args.get("style") in STYLE_PACKS else "")
    wm = doc["wm"] if doc.get("wm") is not None else resolve_wm(await doc_wm_mode(), None)   # 模型不决定水印
    if fmt == "xlsx":                 # F-A：表格类内容直出 Excel（同款式样包/水印/审计）
        art = await spawn_chatxls(ctx.user.username, title, content=content, style=style, wm=wm)
    elif fmt == "pptx":               # D153：演示文稿——此前工具不认识 pptx，PPT 对话里的修改追问只会出 docx
        art = await spawn_chatppt(ctx.user.username, title, content=content, style=style, wm=wm,
                                  animate=bool(doc.get("animate")))
    else:
        art = await spawn_chatdoc(ctx.user.username, title, content=content,
                                  fmt=fmt, style=style, wm=wm)
    _q = int(art.get("queue_pos") or 0)      # D150：沙箱排队位置（0 = 已在渲染）
    return {"label": f"生成{fmt.upper()}《{title}》",
            "result": json.dumps({"ok": True, "name": art["name"], "fmt": fmt,
                                  **({"style": style} if style else {}),
                                  **({"queue_pos": _q,
                                      "hint": f"文件已进入沙箱队列（排第 {_q} 位），渲染完成前下载会提示稍候；"
                                              "照常告诉用户文件正在生成即可"} if _q else {})},
                                 ensure_ascii=False),
            "artifact": {"id": art["id"], "name": art["name"], "ext": fmt, "style": style, "wm": wm,
                         **({"queue_pos": _q} if _q else {})}}
