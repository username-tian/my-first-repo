"""文档产物工具插件（D66 迁出）：模型在对话里自主出稿（沙箱渲染 + 水印 + 审计）。"""
import json

from .registry import tool


@tool("gen_doc",
      desc="把完整内容渲染成文档产物（docx/pdf/xlsx）供用户下载。"
           "仅在用户要求成文/成档/导出且内容已完整生成后调用。"
           "content 只放文档本身（标题、正文、表格、落款）：不要放开场白、结束语、引用标记"
           "或对用户的说明——用户要的是能直接用的文件。用户已提供材料（附件 / 知识库摘录）时"
           "据其直接成稿，缺的个别信息留「____」，不要为补全信息反问用户。"
           "style 可选样式包：gov-red 公文红头（默认）/ tech-blue 科技蓝 / "
           "minimal-bw 极简黑白 / business-navy 商务深蓝——用户点名样式时选用。",
      params={"type": "object", "properties": {
          "title": {"type": "string", "description": "文档标题"},
          "content": {"type": "string", "description": "完整文档内容（Markdown，表格用 Markdown 表）"},
          "fmt": {"type": "string", "enum": ["docx", "pdf", "xlsx"],
                  "description": "产物格式，默认 docx"},
          "style": {"type": "string", "enum": ["gov-red", "tech-blue", "minimal-bw", "business-navy"],
                    "description": "样式包（F-A），默认 gov-red"}},
          "required": ["title", "content"]},
      label="生成文档", timeout=60)
async def gen_doc(args: dict, ctx) -> dict:
    from ..sandbox import spawn_chatdoc, spawn_chatxls
    from ..styles import STYLE_PACKS
    title = str(args.get("title", ""))[:40].strip() or "对话产物"
    fmt = args.get("fmt") if args.get("fmt") in ("docx", "pdf", "xlsx") else "docx"
    style = args.get("style") if args.get("style") in STYLE_PACKS else ""
    content = str(args.get("content", ""))[:200_000]
    if fmt == "xlsx":                 # F-A：表格类内容直出 Excel（同款式样包/水印/审计）
        art = await spawn_chatxls(ctx.user.username, title, content=content, style=style)
    else:
        art = await spawn_chatdoc(ctx.user.username, title, content=content,
                                  fmt=fmt, style=style)
    return {"label": f"生成{fmt.upper()}《{title}》",
            "result": json.dumps({"ok": True, "name": art["name"], "fmt": fmt,
                                  **({"style": style} if style else {})},
                                 ensure_ascii=False),
            "artifact": {"id": art["id"], "name": art["name"], "ext": fmt}}
