# -*- coding: utf-8 -*-
"""文件操作 worker（子进程执行体，D151）：读 stdin 的一行 JSON 指令，在当前工作目录里对输入文件做
「列结构 / 原地修改 / 跑脚本」，把结果文件的文件名与明细以一行 JSON 写到 stdout。

由 fileops._run_worker 以「python -P <本文件路径>」在统一执行器（sbox）的受限子进程里拉起：
- 用户上传的文档在这里解析（zip 解包、XML 解析都发生在沙箱里，不进服务进程）；
- 本文件只依赖标准库与文档库（python-docx / openpyxl / python-pptx），不得 import 平台其它模块；
- 文件只在当前目录里读写：输入文件由调用方拷进来，输出文件由调用方搬走。

指令（stdin）：
  {"op": "outline", "input": "in.docx"}
  {"op": "edit", "input": "in.docx", "output": "out.docx", "edits": [ {...}, ... ]}
  {"op": "script", "input": "in.docx", "output": "out.docx", "code": "<python 源码>"}
  {"op": "style", "input": "in.docx", "output": "out.docx", "opts": { "font_body": "仿宋", "sz_body": 16, ... }}   （D154 改格式）
输出（stdout 最后一行）：
  {"ok": true, ...} / {"ok": false, "error": "给用户看的原因"}

原地修改的口径：只动文字，不动样式——替换时把新文字写进匹配段的第一段 run（保留它的字体），其余匹配到的 run 清空；
整段改写沿用第一个 run 的格式；插图、页眉页脚、表格边框一概不碰。找不到匹配的修改跳过并说明原因，不猜。

改格式（D154）的口径：只动格式，不动内容——文字、图片、表格结构原样保留。opts 是「已经解析好的值」（版式包的值由
fileops 合并后下发，本文件不认注册表），见 _clean_opts 的白名单；不认识的键一律丢弃。全部用本地文档库实现，不联网。"""
import io
import json
import os
import re
import runpy
import sys

MAX_ITEMS = 400          # 结构清单最多列多少条
MAX_TEXT = 160           # 清单里每条文字截多长


def _cut(s, n=MAX_TEXT):
    s = (s or "").strip()
    return s if len(s) <= n else s[:n] + "…"


def _err(msg):
    return {"ok": False, "error": str(msg)[:300]}


# ---------- 通用：按 run 替换文字（docx 段落与 pptx 段落共用） ----------

def replace_runs(paragraph, find, repl):
    """在段落的 run 序列里把 find 全部换成 repl，返回换了几个。find 跨多个 run 也能对上。"""
    if not find:
        return 0
    n = 0
    while True:
        runs = paragraph.runs
        if not runs:
            break
        text = "".join(r.text or "" for r in runs)
        s = text.find(find)
        if s < 0:
            break
        e = s + len(find)
        bounds, pos = [], 0
        for r in runs:
            t = r.text or ""
            bounds.append((pos, pos + len(t)))
            pos += len(t)
        first = last = None
        for k, (a, b) in enumerate(bounds):
            if a < e and b > s:
                if first is None:
                    first = k
                last = k
        if first is None:
            break
        fa, la = bounds[first][0], bounds[last][0]
        if first == last:
            runs[first].text = (runs[first].text or "")[:s - fa] + repl + (runs[first].text or "")[e - fa:]
        else:
            runs[first].text = (runs[first].text or "")[:s - fa] + repl
            for k in range(first + 1, last):
                runs[k].text = ""
            runs[last].text = (runs[last].text or "")[e - la:]
        n += 1
        if not repl:               # 删除文字时 find 不会再次匹配到自己；有新文字时防止 repl 里含 find 造成死循环
            continue
        if find in repl:
            break
    return n


def set_paragraph_text(paragraph, text):
    """整段改写：沿用第一个 run 的格式，其余 run 清空；没有 run 就新加一个。"""
    runs = paragraph.runs
    if runs:
        runs[0].text = text
        for r in runs[1:]:
            r.text = ""
    else:
        paragraph.add_run(text)


# ---------- Word ----------

def _docx_scopes(doc):
    """正文段落、表格单元格段落、页眉页脚段落——按出现顺序，每项 (paragraph, 位置说明)。"""
    from docx.document import Document as _Doc
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    out = []

    def walk(parent, where):
        for child in (parent.element.body.iterchildren() if isinstance(parent, _Doc) else ()):
            if child.tag.endswith("}p"):
                out.append((Paragraph(child, parent), where))
            elif child.tag.endswith("}tbl"):
                tbl = Table(child, parent)
                for ri, row in enumerate(tbl.rows):
                    for ci, cell in enumerate(row.cells):
                        for p in cell.paragraphs:
                            out.append((p, f"{where} 表{ri + 1}行{ci + 1}列"))
    walk(doc, "正文")
    for si, sec in enumerate(doc.sections):
        for part, label in ((sec.header, "页眉"), (sec.footer, "页脚"),
                            (sec.first_page_header, "首页页眉"), (sec.first_page_footer, "首页页脚")):
            try:
                for p in part.paragraphs:
                    out.append((p, f"{label}{si + 1}"))
                for tbl in part.tables:
                    for row in tbl.rows:
                        for cell in row.cells:
                            for p in cell.paragraphs:
                                out.append((p, f"{label}{si + 1} 表"))
            except Exception:       # noqa: BLE001 —— 没有首页页眉的节读它会抛
                pass
    return out


def _textbox_replace(doc, find, repl):
    """文本框里的文字（python-docx 不暴露）：只处理整段落在同一个 w:t 里的匹配。"""
    n = 0
    for t in doc.element.body.iter():
        if t.tag.endswith("}t") and t.text and find in t.text:
            t.text = t.text.replace(find, repl)
            n += 1
    return n


def outline_docx(path):
    from docx import Document
    doc = Document(path)
    items, chars = [], 0
    for p in doc.paragraphs:
        if len(items) >= MAX_ITEMS:
            break
        items.append({"i": len(items), "style": p.style.name if p.style is not None else "",
                      "text": _cut(p.text)})
        chars += len(items[-1]["text"])
    tables = []
    for ti, tbl in enumerate(doc.tables):
        if ti >= 40:
            break
        head = [[_cut(c.text, 24) for c in row.cells][:8] for row in tbl.rows[:2]]
        tables.append({"t": ti, "rows": len(tbl.rows), "cols": len(tbl.columns), "head": head})
    hf = []
    for si, sec in enumerate(doc.sections):
        for part, label in ((sec.header, "页眉"), (sec.footer, "页脚")):
            try:
                t = " / ".join(_cut(p.text, 60) for p in part.paragraphs if p.text.strip())
                if t:
                    hf.append(f"{label}{si + 1}: {t}")
            except Exception:       # noqa: BLE001
                pass
    pics = len(doc.inline_shapes)
    return {"kind": "docx", "paragraphs": items, "tables": tables, "headers_footers": hf[:8],
            "inline_pictures": pics, "total_paragraphs": len(doc.paragraphs),
            "truncated": len(doc.paragraphs) > len(items) or len(doc.tables) > 40, "chars": chars}


def edit_docx(src, dst, edits):
    import copy
    from docx import Document
    doc = Document(src)
    body = doc.paragraphs
    applied, skipped, detail = 0, [], []
    for n, ed in enumerate(edits):
        op = str(ed.get("op") or "").strip()
        try:
            if op == "replace":
                find, repl = str(ed.get("find") or ""), str(ed.get("replace") if ed.get("replace") is not None else "")
                if not find.strip():
                    raise ValueError("find 为空")
                if find == repl:
                    raise ValueError("find 与 replace 相同")
                hits = sum(replace_runs(p, find, repl) for p, _w in _docx_scopes(doc))
                hits += _textbox_replace(doc, find, repl)
                if not hits:
                    raise ValueError("没有找到这段文字")
                applied += 1
                detail.append({"n": n, "op": op, "hits": hits})
            elif op in ("set_paragraph", "delete_paragraph", "insert_after"):
                i = int(ed.get("index"))
                if i < 0 or i >= len(body):
                    raise ValueError(f"段序号 {i} 超出范围（共 {len(body)} 段）")
                p = body[i]
                if op == "set_paragraph":
                    set_paragraph_text(p, str(ed.get("text") or ""))
                elif op == "delete_paragraph":
                    if len(body) <= 1:
                        raise ValueError("正文只有这一段，不能删")
                    p._p.getparent().remove(p._p)
                    body = doc.paragraphs
                else:
                    new_p = copy.deepcopy(p._p)
                    p._p.addnext(new_p)
                    from docx.text.paragraph import Paragraph
                    np = Paragraph(new_p, p._parent)
                    set_paragraph_text(np, str(ed.get("text") or ""))
                    body = doc.paragraphs
                applied += 1
                detail.append({"n": n, "op": op, "index": i})
            elif op == "set_cell":
                t, r, c = int(ed.get("table", 0)), int(ed.get("row", 0)), int(ed.get("col", 0))
                if t >= len(doc.tables):
                    raise ValueError(f"表序号 {t} 超出范围（共 {len(doc.tables)} 张表）")
                cell = doc.tables[t].cell(r, c)
                set_paragraph_text(cell.paragraphs[0], str(ed.get("text") or ""))
                for extra in cell.paragraphs[1:]:
                    set_paragraph_text(extra, "")
                applied += 1
                detail.append({"n": n, "op": op, "table": t, "row": r, "col": c})
            else:
                raise ValueError(f"Word 不支持的操作：{op or '(空)'}")
        except Exception as e:      # noqa: BLE001 —— 单条修改失败不影响其余
            skipped.append({"n": n, "op": op, "reason": str(e)[:120]})
    doc.save(dst)
    return {"applied": applied, "skipped": skipped, "detail": detail, "kind": "docx"}


# ---------- Excel ----------

def outline_xlsx(path):
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=False)
    sheets = []
    for ws in wb.worksheets[:20]:
        rows = []
        for row in ws.iter_rows(min_row=1, max_row=6, max_col=6, values_only=True):
            rows.append(["" if v is None else _cut(str(v), 20) for v in row])
        sheets.append({"sheet": ws.title, "rows": ws.max_row, "cols": ws.max_column, "preview": rows})
    wb.close()
    return {"kind": "xlsx", "sheets": sheets}


def _split_cell(ref):
    col, row = "", ""
    for ch in str(ref).strip().upper():
        if ch.isalpha():
            col += ch
        elif ch.isdigit():
            row += ch
    return col, int(row or 0)


def edit_xlsx(src, dst, edits):
    from openpyxl import load_workbook
    wb = load_workbook(src)
    applied, skipped, detail = 0, [], []
    for n, ed in enumerate(edits):
        op = str(ed.get("op") or "").strip()
        try:
            if op == "replace":
                find, repl = str(ed.get("find") or ""), str(ed.get("replace") or "")
                if not find.strip():
                    raise ValueError("find 为空")
                hits = 0
                for ws in wb.worksheets:
                    for row in ws.iter_rows():
                        for c in row:
                            v = c.value
                            if isinstance(v, str) and not v.startswith("=") and find in v:
                                c.value = v.replace(find, repl)
                                hits += 1
                if not hits:
                    raise ValueError("没有找到这段文字（公式与数字不参与替换）")
                applied += 1
                detail.append({"n": n, "op": op, "hits": hits})
            elif op == "set_cell":
                sheet = ed.get("sheet") or (wb.worksheets[0].title if ed.get("sheet") in (None, "") else None)
                if sheet not in wb.sheetnames:
                    raise ValueError(f"没有名为「{sheet}」的工作表（有：{'、'.join(wb.sheetnames[:6])}）")
                col, row = _split_cell(ed.get("cell", ""))
                if not col or row < 1:
                    raise ValueError(f"单元格写法不对：{ed.get('cell')}")
                wb[sheet][f"{col}{row}"] = _cell_value(ed.get("text"))
                applied += 1
                detail.append({"n": n, "op": op, "sheet": sheet, "cell": f"{col}{row}"})
            else:
                raise ValueError(f"Excel 不支持的操作：{op or '(空)'}")
        except Exception as e:      # noqa: BLE001
            skipped.append({"n": n, "op": op, "reason": str(e)[:120]})
    wb.save(dst)
    return {"applied": applied, "skipped": skipped, "detail": detail, "kind": "xlsx"}


def _cell_value(new):
    """数字仍写成数字（'8000' → 8000）：写成文本会让引用它的公式与求和失效、Excel 里冒绿三角。
    前导零的（工号 / 编号）与日期样式的保持文本。"""
    if isinstance(new, str):
        s = new.strip().replace(",", "")
        if re.fullmatch(r"-?\d+(\.\d+)?", s) and not re.fullmatch(r"0\d.*", s):
            try:
                return int(s) if re.fullmatch(r"-?\d+", s) else float(s)
            except ValueError:
                return new
    return new


# ---------- PowerPoint ----------

def outline_pptx(path):
    from pptx import Presentation
    prs = Presentation(path)
    slides = []
    for si, slide in enumerate(prs.slides):
        shapes = []
        for k, sh in enumerate(slide.shapes):
            txt = sh.text_frame.text if sh.has_text_frame else ""
            shapes.append({"k": k, "name": _cut(sh.name, 40), "type": str(sh.shape_type),
                           "text": _cut(txt, 200) if txt else ""})
        slides.append({"slide": si + 1, "shapes": shapes})
    return {"kind": "pptx", "slides": slides}


def edit_pptx(src, dst, edits):
    from pptx import Presentation
    prs = Presentation(src)
    applied, skipped, detail = 0, [], []

    def shape_at(si, k):
        if si < 1 or si > len(prs.slides):
            raise ValueError(f"页序号 {si} 超出范围（共 {len(prs.slides)} 页）")
        shapes = list(prs.slides[si - 1].shapes)
        if k < 0 or k >= len(shapes):
            raise ValueError(f"第 {si} 页没有第 {k} 个形状")
        return shapes[k]

    for n, ed in enumerate(edits):
        op = str(ed.get("op") or "").strip()
        try:
            if op == "replace":
                find, repl = str(ed.get("find") or ""), str(ed.get("replace") or "")
                if not find.strip():
                    raise ValueError("find 为空")
                hits = 0
                for slide in prs.slides:
                    for sh in slide.shapes:
                        if sh.has_text_frame:
                            for p in sh.text_frame.paragraphs:
                                hits += replace_runs(p, find, repl)
                if not hits:
                    raise ValueError("没有找到这段文字")
                applied += 1
                detail.append({"n": n, "op": op, "hits": hits})
            elif op == "set_shape":
                sh = shape_at(int(ed.get("slide", 0)), int(ed.get("shape", -1)))
                if not sh.has_text_frame:
                    raise ValueError("这个形状里没有文字")
                ps = sh.text_frame.paragraphs
                set_paragraph_text(ps[0], str(ed.get("text") or ""))
                for extra in ps[1:]:
                    set_paragraph_text(extra, "")
                applied += 1
                detail.append({"n": n, "op": op, "slide": int(ed.get("slide")), "shape": int(ed.get("shape"))})
            else:
                raise ValueError(f"PPT 不支持的操作：{op or '(空)'}")
        except Exception as e:      # noqa: BLE001
            skipped.append({"n": n, "op": op, "reason": str(e)[:120]})
    prs.save(dst)
    return {"applied": applied, "skipped": skipped, "detail": detail, "kind": "pptx"}


# ---------- 文本类（txt / md / csv / html）：替换 + 整行改 ----------

def outline_text(path):
    with io.open(path, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    return {"kind": "text", "lines": len(lines), "preview": [_cut(x) for x in lines[:60]],
            "truncated": len(lines) > 60}


def edit_text(src, dst, edits):
    with io.open(src, encoding="utf-8", errors="replace") as f:
        text = f.read()
    applied, skipped, detail = 0, [], []
    for n, ed in enumerate(edits):
        op = str(ed.get("op") or "").strip()
        try:
            if op == "replace":
                find, repl = str(ed.get("find") or ""), str(ed.get("replace") or "")
                if not find.strip():
                    raise ValueError("find 为空")
                hits = text.count(find)
                if not hits:
                    raise ValueError("没有找到这段文字")
                text = text.replace(find, repl)
                applied += 1
                detail.append({"n": n, "op": op, "hits": hits})
            elif op == "set_line":
                lines = text.split("\n")
                i = int(ed.get("index"))
                if i < 0 or i >= len(lines):
                    raise ValueError(f"行号 {i} 超出范围（共 {len(lines)} 行）")
                lines[i] = str(ed.get("text") or "")
                text = "\n".join(lines)
                applied += 1
                detail.append({"n": n, "op": op, "index": i})
            else:
                raise ValueError(f"文本文件不支持的操作：{op or '(空)'}")
        except Exception as e:      # noqa: BLE001
            skipped.append({"n": n, "op": op, "reason": str(e)[:120]})
    with io.open(dst, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    return {"applied": applied, "skipped": skipped, "detail": detail, "kind": "text"}


# ---------- 改格式（D154）：只动格式、不动内容 ----------
# opts 是已解析好的值（版式包由 fileops 合并后下发）；这里按白名单清洗，不认识的一律丢弃——它可能来自模型参数或正则解析。

_O_FONT = ("font_title", "font_h1", "font_h2", "font_h3", "font_body", "font_tbl", "font", "ascii_font")
_O_PT = {"sz_title": (4, 96), "sz_h1": (4, 72), "sz_h2": (4, 72), "sz_body": (4, 72), "sz_tbl": (4, 48),
         "line_pt": (6, 80), "title_pt": (6, 96), "body_pt": (6, 72)}
_O_COLOR = ("title_color", "accent", "body_color", "head_fill", "sub_color")
_O_BOOL = ("page_numbers", "borders", "autofit", "freeze", "animate")
_ALIGN = ("left", "center", "right", "justify")


def _hx(v):
    v = str(v or "").strip().lstrip("#").upper()
    return v if re.fullmatch(r"[0-9A-F]{6}", v) else ""


def _isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _clean_opts(o):
    o = o if isinstance(o, dict) else {}
    out = {}
    for k in _O_FONT:
        v = o.get(k)
        if isinstance(v, str) and 0 < len(v.strip()) <= 40 and not re.search(r"[\r\n<>]", v):
            out[k] = v.strip()
    for k, (lo, hi) in _O_PT.items():
        if _isnum(o.get(k)) and lo <= float(o[k]) <= hi:
            out[k] = float(o[k])
    for k in _O_COLOR:
        if _hx(o.get(k)):
            out[k] = _hx(o[k])
    for k in ("title_rule", "h1_fill"):          # 空串 = 去掉分隔线 / 底色
        if o.get(k) == "" or _hx(o.get(k)):
            out[k] = _hx(o.get(k))
    for k in _O_BOOL:
        if isinstance(o.get(k), bool):
            out[k] = o[k]
    if o.get("align") in _ALIGN:
        out["align"] = o["align"]
    if o.get("orientation") in ("portrait", "landscape"):
        out["orientation"] = o["orientation"]
    s = str(o.get("slide_size") or "").replace("：", ":").strip().lower()
    if s in ("16:9", "4:3", "16:10"):
        out["slide_size"] = s
    if _isnum(o.get("line_spacing")) and 0.5 <= float(o["line_spacing"]) <= 3:
        out["line_spacing"] = float(o["line_spacing"])
    if _isnum(o.get("indent")) and 0 <= float(o["indent"]) <= 4:
        out["indent"] = float(o["indent"])
    for k in ("title_pt_mul", "body_pt_mul"):          # 「标题再大一点」：倍数（0.5–2），按文件里现在的字号换算
        if _isnum(o.get(k)) and 0.5 <= float(o[k]) <= 2 and float(o[k]) != 1:
            out[k] = float(o[k])
    ft = o.get("from_theme")                           # 平台按版式包渲染过的演示原来的主题（只点名改字色时按角色改）
    if isinstance(ft, dict):
        t = {k: _hx(ft.get(k)) for k in ("title", "accent", "accent2", "body", "sub", "bg") if _hx(ft.get(k))}
        if t:
            out["from_theme"] = t
    m = o.get("margins")
    if isinstance(m, (list, tuple)) and len(m) == 4:
        try:
            vals = [float(x) for x in m]
        except (TypeError, ValueError):
            vals = []
        if all(0.5 <= x <= 5 for x in vals):
            out["margins"] = vals
    elif isinstance(m, dict):                  # 只点名了某几边：{"top": 2, "left": 3}，其余边不动
        sides = {k: float(m[k]) for k in ("top", "bottom", "left", "right")
                 if _isnum(m.get(k)) and 0.5 <= float(m[k]) <= 5}
        if sides:
            out["margins"] = sides
    for k in ("header", "footer"):
        v = o.get(k)
        if isinstance(v, str) and 0 < len(v.strip()) <= 80 and "\n" not in v:
            out[k] = v.strip()
    th = o.get("theme")
    if isinstance(th, dict):
        t = {}
        for k in ("bg", "title", "accent", "accent2", "body", "sub"):
            if _hx(th.get(k)):
                t[k] = _hx(th.get(k))
        if isinstance(th.get("font"), str) and 0 < len(th["font"].strip()) <= 40:
            t["font"] = th["font"].strip()
        if t:
            out["theme"] = t
    for key in ("remap", "tremap"):           # 旧色 → 新色（平台渲染的演示换版式包，见 fileops.style_remap；tremap 管文字）
        rm = o.get(key)
        if isinstance(rm, dict):
            pairs = {}
            for k, v in list(rm.items())[:24]:
                if _hx(k) and _hx(v) and _hx(k) != _hx(v):
                    pairs[_hx(k)] = _hx(v)
            if pairs:
                out[key] = pairs
    return out


def _pt_of(run):
    """run 的字号（磅）；没设返回 None。docx 的 run 用。"""
    sz = run.font.size
    return sz.pt if sz is not None else None


def _all_bold(p):
    rs = [r for r in p.runs if r.text.strip()]
    return bool(rs) and all(bool(r.bold) for r in rs)


def _centered(p):
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    return p.alignment == WD_ALIGN_PARAGRAPH.CENTER


def _docx_kind(p, first):
    """段落角色：title / h1 / h2 / h3 / body。先看样式名（Word 自带样式）；没有样式的按版式与编号形态判——
    平台生成的公文与多数单位文档的标题都是直接排版、不走样式。"""
    text = (p.text or "").strip()
    if not text:
        return ""
    sn = (p.style.name if p.style is not None else "") or ""
    low = sn.lower()
    if low in ("title", "subtitle") or sn in ("标题", "主标题", "副标题"):
        return "title"
    if low.startswith("heading") or sn.startswith("标题"):
        m = re.search(r"(\d)", sn)
        lv = int(m.group(1)) if m else 1
        return "h1" if lv <= 1 else "h2" if lv == 2 else "h3"
    if re.match(r"^[一二三四五六七八九十]{1,3}\s*、", text) and len(text) <= 60:
        return "h1"
    if re.match(r"^[（(][一二三四五六七八九十]{1,3}[)）]", text) and len(text) <= 80:
        return "h2"
    if first:
        big = max((_pt_of(r) or 0) for r in p.runs) if p.runs else 0
        if len(text) <= 60 and big >= 14 and (_centered(p) or _all_bold(p)):
            return "title"
    if re.match(r"^\d{1,2}[.、]\s*\S", text) and len(text) <= 40 and _all_bold(p):
        return "h3"
    return "body"


def _docx_fonts(run, name, ascii_name=""):
    from docx.oxml.ns import qn
    rF = run._element.get_or_add_rPr().get_or_add_rFonts()
    rF.set(qn("w:eastAsia"), name)
    if ascii_name:
        rF.set(qn("w:ascii"), ascii_name)
        rF.set(qn("w:hAnsi"), ascii_name)


def _docx_shade(pr, tag, fill, successors):
    """给段落 / 单元格属性铺底色；fill 为空 = 去掉。按 schema 顺序插入（Word 对顺序挑剔）。"""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    shd = pr.find(qn(tag))
    if not fill:
        if shd is not None:
            pr.remove(shd)
        return
    if shd is None:
        shd = OxmlElement(tag)
        pr.insert_element_before(shd, *successors)
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)


_PPR_AFTER_SHD = ("w:tabs", "w:suppressAutoHyphens", "w:kinsoku", "w:wordWrap", "w:overflowPunct", "w:topLinePunct",
                  "w:autoSpaceDE", "w:autoSpaceDN", "w:bidi", "w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind",
                  "w:contextualSpacing", "w:mirrorIndents", "w:suppressOverlap", "w:jc", "w:textDirection",
                  "w:textAlignment", "w:textboxTightWrap", "w:outlineLvl", "w:divId", "w:cnfStyle", "w:rPr",
                  "w:sectPr", "w:pPrChange")
_TCPR_AFTER_SHD = ("w:noWrap", "w:tcMar", "w:textDirection", "w:tcFitText", "w:vAlign", "w:hideMark")


def _docx_rule(p, color):
    """标题下的分隔线（文头线）；color 为空 = 去掉。"""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    pPr = p._p.get_or_add_pPr()
    old = pPr.find(qn("w:pBdr"))
    if old is not None:
        pPr.remove(old)
    if not color:
        return
    bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "8")
    bottom.set(qn("w:space"), "4")
    bottom.set(qn("w:color"), color)
    bdr.append(bottom)
    pPr.insert_element_before(bdr, "w:shd", *_PPR_AFTER_SHD)


def _docx_page_field(paragraph):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    run = paragraph.add_run()
    b = OxmlElement("w:fldChar")
    b.set(qn("w:fldCharType"), "begin")
    t = OxmlElement("w:instrText")
    t.set(qn("xml:space"), "preserve")
    t.text = " PAGE "
    e = OxmlElement("w:fldChar")
    e.set(qn("w:fldCharType"), "end")
    for el in (b, t, e):
        run._r.append(el)


def _docx_drop_page_fields(container):
    """去掉页脚 / 页眉里的页码域（PAGE / NUMPAGES）。"""
    from docx.oxml.ns import qn
    n = 0
    for instr in list(container._element.iter(qn("w:instrText"))):
        if "PAGE" in (instr.text or "").upper():
            run = instr.getparent()
            if run is not None and run.getparent() is not None:
                run.getparent().remove(run)
                n += 1
    return n


def _docx_styles(doc, o, done):
    """Word 样式一并同步（Normal / Title / Heading 1–3）：平台生成的文稿走的是样式，格式只在 run 上改的话，
    样式里的旧字体、字号、颜色、底色还在——用户接着在文档里打字，新敲出来的又是旧版式。只动这次给了参数的项。"""
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor
    gen, ascii_name = o.get("font"), o.get("ascii_font") or ""
    pts = {"body": o.get("sz_body"), "title": o.get("sz_title"), "h1": o.get("sz_h1"), "h2": o.get("sz_h2")}
    cols = {"body": o.get("body_color"), "title": o.get("title_color")}
    for name, kind, fill_key in (("Normal", "body", None), ("Title", "title", None), ("Heading 1", "h1", "h1_fill"),
                                 ("Heading 2", "h2", None), ("Heading 3", "h3", None)):
        try:
            st = doc.styles[name]
        except KeyError:
            continue
        fname = o.get("font_" + kind) or gen
        if fname:
            rF = st.element.get_or_add_rPr().get_or_add_rFonts()
            rF.set(qn("w:eastAsia"), fname)
            if ascii_name:
                rF.set(qn("w:ascii"), ascii_name)
                rF.set(qn("w:hAnsi"), ascii_name)
            done.add("style")
        if pts.get(kind):
            st.font.size = Pt(pts[kind])
            done.add("style")
        col = cols.get(kind) or (o.get("accent") if kind in ("h1", "h2", "h3") else None)
        if col:
            st.font.color.rgb = RGBColor.from_string(col)
            done.add("style")
        if fill_key and fill_key in o:         # 一级标题底色：样式上的也去掉 / 换掉
            _docx_shade(st.element.get_or_add_pPr(), "w:shd", o[fill_key], _PPR_AFTER_SHD)
            done.add("h1fill")


def _docx_cur_pt(doc, want, style_name, default):
    """这一类文字现在的字号（磅）：先看正文里第一个设了字号的 run，再看它的样式，都没有按 default。"""
    first = True
    for p in doc.paragraphs:
        kind = _docx_kind(p, first)
        if not kind:
            continue
        if kind == want:
            for r in p.runs:
                if r.text.strip() and r.font.size is not None:
                    return r.font.size.pt
        first = False
    try:
        sz = doc.styles[style_name].font.size
        if sz is not None:
            return sz.pt
    except KeyError:
        pass
    return default


def style_docx(src, dst, o):
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor
    doc = Document(src)
    o, sizes = dict(o), {}
    for kind, style_name, default, hi in (("title", "Title", 22, 96), ("body", "Normal", 16, 72)):
        mul = o.get(kind + "_pt_mul")
        if mul and not o.get("sz_" + kind):      # 「标题再大一点」：按文件里现在的字号换算成具体字号，之后与「标题 28 磅」同一条路
            cur = _docx_cur_pt(doc, kind, style_name, default)
            o["sz_" + kind] = _scaled(cur, mul, hi)
            sizes[kind] = [cur, o["sz_" + kind]]
    gen = o.get("font")
    kind_font = {"title": o.get("font_title") or gen, "h1": o.get("font_h1") or gen, "h2": o.get("font_h2") or gen,
                 "h3": o.get("font_h3") or gen, "body": o.get("font_body") or gen, "tbl": o.get("font_tbl") or gen}
    kind_pt = {"title": o.get("sz_title"), "h1": o.get("sz_h1"), "h2": o.get("sz_h2"), "h3": None,
               "body": o.get("sz_body"), "tbl": o.get("sz_tbl")}
    kind_color = {"title": o.get("title_color"), "h1": o.get("accent"), "h2": o.get("accent"), "h3": o.get("accent"),
                  "body": o.get("body_color"), "tbl": o.get("body_color")}
    align = {"left": WD_ALIGN_PARAGRAPH.LEFT, "center": WD_ALIGN_PARAGRAPH.CENTER,
             "right": WD_ALIGN_PARAGRAPH.RIGHT, "justify": WD_ALIGN_PARAGRAPH.JUSTIFY}.get(o.get("align"))
    ascii_name = o.get("ascii_font") or ""
    done, first = set(), True

    def do_par(p, kind, header=False):
        fname, pt = kind_font.get(kind), kind_pt.get(kind)
        col = o.get("accent") if (header and o.get("accent")) else kind_color.get(kind)
        for r in p.runs:
            if not r.text:
                continue
            if fname:
                _docx_fonts(r, fname, ascii_name)
                done.add("font")
            if pt:
                r.font.size = Pt(pt)
                done.add("size")
            if col:
                r.font.color.rgb = RGBColor.from_string(col)
                done.add("color")
        if kind == "body":
            pf = p.paragraph_format
            if align is not None:
                pf.alignment = align
                done.add("align")
            if o.get("line_pt"):
                pf.line_spacing_rule = WD_LINE_SPACING.EXACTLY
                pf.line_spacing = Pt(o["line_pt"])
                done.add("line")
            elif o.get("line_spacing"):
                pf.line_spacing = o["line_spacing"]
                done.add("line")
            if "indent" in o:
                ind = p._p.get_or_add_pPr().get_or_add_ind()
                if o["indent"] > 0:
                    body_pt = kind_pt.get("body") or 16
                    ind.set(qn("w:firstLineChars"), str(int(o["indent"] * 100)))
                    ind.set(qn("w:firstLine"), str(int(o["indent"] * body_pt * 20)))
                else:
                    for a in ("w:firstLine", "w:firstLineChars", "w:hanging", "w:hangingChars"):
                        if ind.get(qn(a)) is not None:
                            ind.attrib.pop(qn(a))
                done.add("indent")
        elif kind == "title" and "title_rule" in o:
            _docx_rule(p, o["title_rule"])
            done.add("rule")
        elif kind == "h1" and "h1_fill" in o:
            _docx_shade(p._p.get_or_add_pPr(), "w:shd", o["h1_fill"], _PPR_AFTER_SHD)
            done.add("h1fill")

    for p in doc.paragraphs:
        kind = _docx_kind(p, first)
        if not kind:
            continue
        first = False
        do_par(p, kind)
    for tbl in doc.tables:                 # 表格文字用表格那套字体字号；首行是表头（铺底色 + 强调色）
        for ri, row in enumerate(tbl.rows):
            for cell in row.cells:
                if ri == 0 and o.get("head_fill"):
                    _docx_shade(cell._tc.get_or_add_tcPr(), "w:shd", o["head_fill"], _TCPR_AFTER_SHD)
                    done.add("headfill")
                for p in cell.paragraphs:
                    do_par(p, "tbl", header=(ri == 0))
    _docx_styles(doc, o, done)
    for sec in doc.sections:
        if isinstance(o.get("margins"), dict):     # 只点名了某几边：其余边不动
            for side, attr in zip(("top", "bottom", "left", "right"),
                                  ("top_margin", "bottom_margin", "left_margin", "right_margin")):
                if side in o["margins"]:
                    setattr(sec, attr, Cm(o["margins"][side]))
            done.add("margins")
        elif o.get("margins"):
            sec.top_margin, sec.bottom_margin, sec.left_margin, sec.right_margin = (Cm(x) for x in o["margins"])
            done.add("margins")
        if o.get("orientation"):
            want_land = o["orientation"] == "landscape"
            if want_land and sec.page_width < sec.page_height:
                sec.page_width, sec.page_height = sec.page_height, sec.page_width
            if not want_land and sec.page_width > sec.page_height:
                sec.page_width, sec.page_height = sec.page_height, sec.page_width
            sec.orientation = WD_ORIENT.LANDSCAPE if want_land else WD_ORIENT.PORTRAIT
            done.add("orientation")
        if o.get("page_numbers") is True:
            # 页码单独占一段：页脚已有文字时不清不占，之后写页脚文字也不会盖掉页码域
            fp = sec.footer.add_paragraph()
            fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            _docx_page_field(fp)
            done.add("pageno")
        elif o.get("page_numbers") is False:
            _docx_drop_page_fields(sec.footer)
            done.add("pageno")
        for part, key in ((sec.header, "header"), (sec.footer, "footer")):
            if o.get(key):
                hp = part.paragraphs[0] if part.paragraphs else part.add_paragraph()
                if not _docx_has_field(hp):
                    for r in list(hp.runs)[1:]:
                        r._r.getparent().remove(r._r)
                    if hp.runs:
                        hp.runs[0].text = o[key]
                    else:
                        hp.add_run(o[key])
                    done.add(key)
    if not done:
        return _err("没有可应用的格式参数")
    doc.save(dst)
    return {"output": os.path.basename(dst), "applied": len(done), "applied_keys": sorted(done), "kind": "docx",
            **({"sizes": sizes} if sizes else {})}


def _docx_has_field(paragraph):
    from docx.oxml.ns import qn
    return any("PAGE" in (t.text or "").upper() for t in paragraph._p.iter(qn("w:instrText")))


def _ppt_walk(shapes):
    for sh in shapes:
        if sh.shape_type == 6 and hasattr(sh, "shapes"):       # 组合
            yield from _ppt_walk(sh.shapes)
        else:
            yield sh


def _ppt_ea(run, name):
    from pptx.oxml.ns import qn
    rPr = run._r.get_or_add_rPr()
    ea = rPr.find(qn("a:ea"))
    if ea is None:
        ea = rPr.makeelement(qn("a:ea"), {})
        rPr.append(ea)
    ea.set("typeface", name)


_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent"


def _ppt_drop_transition(slide):
    for old in slide._element.findall(_MC):
        slide._element.remove(old)


def _ppt_transition(slide):
    """页面切换动效（淡入）：python-pptx 没有转场 API，按 PowerPoint 2010+ 自己写出的结构插入
    （与渲染器 sandbox_worker._ppt_transition 同一结构；两个 worker 互不 import，各留一份）。"""
    from pptx.oxml import parse_xml
    from pptx.oxml.ns import qn
    sld = slide._element
    _ppt_drop_transition(slide)
    el = parse_xml(
        '<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
        '<mc:Choice xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main" Requires="p14">'
        '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'spd="slow" p14:dur="700"><p:fade/></p:transition></mc:Choice><mc:Fallback>'
        '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" spd="slow">'
        '<p:fade/></p:transition></mc:Fallback></mc:AlternateContent>')
    anchor = sld.find(qn("p:clrMapOvr")) or sld.find(qn("p:cSld"))
    anchor.addnext(el)


_PPT_MARKS = {"▍", "•", "▪", "►", "➢", "●", "■", "◆", "➤", "➥", "·", "-", "*", "–"}


def _ppt_remap(slide, remap, light, tremap=None, keep_runs=frozenset()):
    """幻灯片里的旧调色板色逐个换成新色：文字、色块、渐变条、表头、强调条一并（都是 a:srgbClr）。
    tremap 是文字专用的映射（旧包标题色 = 强调色而新包两者不同时，标题文字跟标题色、色块跟强调色）；
    项目符号那一个字跟强调色走。keep_runs 里的 a:r 不动（用户只点了强调色时标题文字不跟着变）。
    light = 目标是浅色底：带透明度的装饰色块（深色版式的辉光）去掉——浅底上留着一团脏印；None = 不知道，不动。"""
    from pptx.oxml.ns import qn
    srgb = qn("a:srgbClr")
    rpr = f"{qn('a:rPr')}/{qn('a:solidFill')}/{srgb}"
    done = set()
    tm = tremap or (remap if keep_runs else None)
    if tm:
        for r in slide._element.iter(qn("a:r")):
            clr = r.find(rpr)
            if clr is None:
                continue
            if r in keep_runs:
                done.add(clr)
                continue
            t = r.find(qn("a:t"))
            m = remap if (t is not None and (t.text or "").strip() in _PPT_MARKS) else tm
            new = m.get((clr.get("val") or "").upper())
            if new:
                clr.set("val", new)
            done.add(clr)
    for el in slide._element.iter(srgb):
        if el in done:
            continue
        new = remap.get((el.get("val") or "").upper())
        if new:
            el.set("val", new)
    if light:
        for sp in list(slide._element.iter(qn("p:sp"))):
            clr = sp.find(f"{qn('p:spPr')}/{qn('a:solidFill')}/{srgb}")
            if clr is not None and clr.find(qn("a:alpha")) is not None and sp.getparent() is not None:
                sp.getparent().remove(sp)


def _scaled(pt, mul, hi):
    """「再大一点」：按倍数换算，取整到半磅，限制在 6–hi 磅。"""
    return min(float(hi), max(6.0, round(pt * mul * 2) / 2))


def _run_hex(run):
    """run 的字色（大写十六进制）；没设或不是 RGB 色返回 None。"""
    from pptx.dml.color import MSO_COLOR_TYPE
    try:
        c = run.font.color
        return str(c.rgb) if c.type == MSO_COLOR_TYPE.RGB else None
    except Exception:      # noqa: BLE001
        return None


def _ppt_titles(slide, prs):
    """这一页的标题形状。有标题占位符就用占位符；没有的（平台出的演示，标题是文本框）按版面认：上半页里字号最大、
    且不小于页上其它文字字号的那个文本框。认不出返回 []——有比它还大的字（数据大字、口号）就不猜。"""
    from pptx.enum.shapes import PP_PLACEHOLDER
    tfs = []
    for sh in _ppt_walk(slide.shapes):
        try:
            if sh.has_text_frame and sh.text_frame.text.strip():
                tfs.append(sh)
        except Exception:      # noqa: BLE001 —— 异常形状跳过
            continue

    def is_ph_title(sh):
        try:
            return sh.is_placeholder and sh.placeholder_format.type in (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE)
        except Exception:      # noqa: BLE001
            return False

    ph = [sh for sh in tfs if is_ph_title(sh)]
    if ph:
        return ph

    def pt(sh):
        return max((r.font.size.pt for p in sh.text_frame.paragraphs for r in p.runs
                    if r.font.size is not None and (r.text or "").strip()), default=0.0)

    h = prs.slide_height or 1
    top = [sh for sh in tfs if sh.top is not None and sh.top <= h * 0.45 and (sh.height or 0) <= h * 0.35]
    if not top:
        return []
    best = max(pt(sh) for sh in top)
    return [sh for sh in top if pt(sh) == best] if best and best >= max(pt(sh) for sh in tfs) else []


def style_pptx(src, dst, o):
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import PP_PLACEHOLDER
    from pptx.oxml.ns import qn
    from pptx.util import Pt
    prs = Presentation(src)
    done = set()
    th = o.get("theme") or {}
    remap = o.get("remap") or {}
    tremap = o.get("tremap") or {}
    old = o.get("from_theme") or {}      # 平台按版式包渲染过的演示原来的主题：只点名改字色时按角色改，不按旧色映射
    # 整套主题（底色 / 标题 / 强调 / 正文齐全）→ 按角色铺色；只点名了一两个颜色（「标题改成金色」）→ 只动点名的角色
    full = bool(th) and all(th.get(k) for k in ("bg", "title", "accent", "body"))
    partial = bool(th) and not full
    keep_title = bool(old) and not th.get("title")    # 没点标题字色：旧色映射不碰标题文字（浅色版式里标题色 = 强调色）
    size = o.get("slide_size")
    if size:
        w, h = {"16:9": (12192000, 6858000), "4:3": (9144000, 6858000), "16:10": (12192000, 7560000)}[size]
        if (prs.slide_width, prs.slide_height) != (w, h):
            sx, sy = w / prs.slide_width, h / prs.slide_height
            k = min(sx, sy)
            for slide in prs.slides:
                for sh in _ppt_walk(slide.shapes):
                    try:
                        sh.left, sh.top = int(sh.left * sx), int(sh.top * sy)
                        sh.width, sh.height = int(sh.width * sx), int(sh.height * sy)
                    except Exception:      # noqa: BLE001 —— 占位符继承版式的位置改不了，跳过
                        pass
                    if k < 1 and sh.has_text_frame:
                        for p in sh.text_frame.paragraphs:
                            for r in p.runs:
                                if r.font.size is not None:
                                    r.font.size = Pt(r.font.size.pt * k)
            prs.slide_width, prs.slide_height = w, h
            done.add("slide_size")
    font = th.get("font") or o.get("font")
    muls = {"title": o.get("title_pt_mul"), "body": o.get("body_pt_mul")}      # 「标题再大一点」
    seen = {"title": {}, "body": {}}                  # 相对改字号：各档原字号出现的次数（回报里取最常见的那档）
    sizes = {}

    def role(sh, titles):
        if sh._element in titles:                 # 按底层 XML 元素比对：shapes 每次迭代都是新的代理对象，id() 对不上
            return "title"
        if sh.is_placeholder:
            t = sh.placeholder_format.type
            if t in (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE):
                return "title"
            if t == PP_PLACEHOLDER.SUBTITLE:
                return "sub"
        return "body"

    def do_runs(tf, rl, modal=None):
        # 带色的文字已按旧色 → 新色映射过的，不再按角色盖（只点名了某个角色的除外：映射把同色的别的元素也换了，它要按角色改回来）
        col = None if (partial and rl not in th) else th.get(rl)
        pt = o.get("title_pt") if rl == "title" else o.get("body_pt")
        mul = muls.get(rl)
        for p in tf.paragraphs:
            for r in p.runs:
                if font:
                    r.font.name = font
                    _ppt_ea(r, font)
                    done.add("font")
                cur = _run_hex(r) if (remap or old) else None
                if col and not (remap and cur and not (partial and rl in th)) \
                        and not (old and cur and rl != "title" and cur != old.get(rl)):
                    # 平台出的演示：只动原来就是这个角色的字（项目符号的强调色、页码、表头字不跟着变）
                    r.font.color.rgb = RGBColor.from_string(col)
                    done.add("color")
                if r.text.strip() and r.font.size is not None:
                    cur_pt = r.font.size.pt
                    if pt:
                        r.font.size = Pt(pt)
                        done.add("size")
                    elif mul and (rl == "title" or cur_pt == modal):
                        r.font.size = Pt(_scaled(cur_pt, mul, 96 if rl == "title" else 72))
                        cnt = seen["title" if rl == "title" else "body"]
                        cnt[cur_pt] = cnt.get(cur_pt, 0) + 1
                        done.add("size")

    for slide in prs.slides:
        light = (not _dark(th["bg"])) if th.get("bg") else None
        titles = _ppt_titles(slide, prs) if (partial or keep_title or muls["title"] or muls["body"]) else []
        tids = [sh._element for sh in titles]
        if remap:
            keep = frozenset(r for sh in titles for r in sh._element.iter(qn("a:r"))) if keep_title else frozenset()
            _ppt_remap(slide, remap, light, tremap, keep)
            done.add("color")
        if th.get("bg"):
            slide.background.fill.solid()
            slide.background.fill.fore_color.rgb = RGBColor.from_string(th["bg"])
            done.add("bg")
        frames = []
        for sh in _ppt_walk(slide.shapes):
            if sh.has_text_frame:
                frames.append((sh.text_frame, role(sh, tids)))
            if getattr(sh, "has_table", False) and sh.has_table:
                for row in sh.table.rows:
                    for cell in row.cells:
                        frames.append((cell.text_frame, "body"))
        modal = None
        if muls["body"]:        # 正文相对放大 / 缩小：只动这一页正文里最常见的那一档字号（页码、水印那几个小字不跟着变）
            w = {}
            for tf, rl in frames:
                if rl == "body":
                    for p in tf.paragraphs:
                        for r in p.runs:
                            if r.text.strip() and r.font.size is not None:
                                w[r.font.size.pt] = w.get(r.font.size.pt, 0) + len(r.text)
            modal = max(w, key=w.get) if w else None
        for tf, rl in frames:
            do_runs(tf, rl, modal)
        if o.get("animate") is True:
            _ppt_transition(slide)
            done.add("animate")
        elif o.get("animate") is False:
            _ppt_drop_transition(slide)
            done.add("animate")
    for k, cnt in seen.items():
        if cnt:
            a = max(cnt, key=cnt.get)
            sizes[k] = [a, _scaled(a, muls[k], 96 if k == "title" else 72)]
    if not done:
        return _err("没有找到可以套用这些格式项的对象（这份演示里认不出标题文字，或要改的颜色 / 字号它本来就没有设置）"
                    if partial or muls["title"] or muls["body"] else "没有可应用的格式参数")
    prs.save(dst)
    return {"output": os.path.basename(dst), "applied": len(done), "applied_keys": sorted(done), "kind": "pptx",
            **({"sizes": sizes} if sizes else {})}


def style_xlsx(src, dst, o):
    from openpyxl import load_workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    wb = load_workbook(src)
    done = set()
    font = o.get("font_tbl") or o.get("font_body") or o.get("font")
    size = o.get("sz_tbl") or o.get("sz_body")
    fill_hex = o.get("head_fill") or ""
    dark_fill = bool(fill_hex) and _dark(fill_hex)
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    align = {"left": "left", "center": "center", "right": "right", "justify": "justify"}.get(o.get("align"))
    for ws in wb.worksheets:
        if o.get("freeze") is not None:
            ws.freeze_panes = "A2" if o["freeze"] else None
            done.add("freeze")
        if o.get("orientation"):
            ws.page_setup.orientation = "landscape" if o["orientation"] == "landscape" else "portrait"
            done.add("orientation")
        head_row = next((r for r in range(1, min(ws.max_row, 50) + 1)
                         if any(ws.cell(row=r, column=c).value is not None for c in range(1, ws.max_column + 1))), 0)
        for row in ws.iter_rows(min_row=1, max_row=ws.max_row, max_col=ws.max_column):
            for c in row:
                if c.value is None:
                    continue
                f = c.font
                c.font = Font(name=font or f.name, size=size or f.sz, bold=True if (c.row == head_row and fill_hex) else f.bold,
                              italic=f.italic, color="FFFFFF" if (c.row == head_row and dark_fill) else f.color)
                if font or size:
                    done.add("font")
                if o.get("borders"):
                    c.border = border
                if align:
                    c.alignment = Alignment(horizontal=align, vertical="center", wrap_text=c.alignment.wrap_text)
                    done.add("align")
                if c.row == head_row and fill_hex:
                    c.fill = PatternFill("solid", fgColor=fill_hex)
                    done.add("headfill")
        if o.get("borders"):
            done.add("borders")
        if o.get("autofit"):
            for col in range(1, ws.max_column + 1):
                w = 0
                for r in range(1, min(ws.max_row, 2000) + 1):
                    v = ws.cell(row=r, column=col).value
                    if v is not None:
                        w = max(w, sum(2 if ord(ch) > 255 else 1 for ch in str(v)))
                letter = ws.cell(row=1, column=col).column_letter
                ws.column_dimensions[letter].width = min(max(w + 2, 8), 60)
            done.add("autofit")
    if not done:
        return _err("没有可应用的格式参数")
    wb.save(dst)
    return {"output": os.path.basename(dst), "applied": len(done), "applied_keys": sorted(done), "kind": "xlsx"}


def _dark(hex6):
    r, g, b = (int(hex6[i:i + 2], 16) for i in (0, 2, 4))
    return (0.299 * r + 0.587 * g + 0.114 * b) < 128


KIND_BY_EXT = {"docx": "docx", "xlsx": "xlsx", "xlsm": "xlsx", "pptx": "pptx",
               "txt": "text", "md": "text", "csv": "text", "html": "text", "htm": "text", "json": "text", "log": "text"}


def main():
    req = json.loads(sys.stdin.read() or "{}")
    op = req.get("op")
    src = req.get("input") or ""
    ext = os.path.splitext(src)[1].lower().lstrip(".")
    kind = KIND_BY_EXT.get(ext)
    if not src or not os.path.isfile(src):
        return _err("输入文件不存在")
    if op == "outline":
        if kind is None:
            return _err(f"不支持列出 {ext} 文件的结构（支持 docx / xlsx / pptx / 文本类）")
        out = {"docx": outline_docx, "xlsx": outline_xlsx, "pptx": outline_pptx, "text": outline_text}[kind](src)
        return {"ok": True, "outline": out}
    if op == "style":
        if kind not in ("docx", "xlsx", "pptx"):
            return _err(f"{ext} 文件不支持改格式（支持 docx / xlsx / pptx；老格式与 PDF 请先转成这几种）")
        o = _clean_opts(req.get("opts"))
        if not o:
            return _err("没有给出可识别的格式参数（字体 / 字号 / 颜色 / 行距 / 页边距 / 纸张方向 / 页码 / 幻灯片比例 …）")
        out = {"docx": style_docx, "xlsx": style_xlsx, "pptx": style_pptx}[kind](
            src, req.get("output") or "out." + ext, o)
        if out.get("ok") is False:
            return out
        return {"ok": True, "output": req.get("output") or "out." + ext, **out}
    if op == "edit":
        if kind is None:
            return _err(f"不支持在 {ext} 文件上原地修改（支持 docx / xlsx / pptx / 文本类）")
        out = {"docx": edit_docx, "xlsx": edit_xlsx, "pptx": edit_pptx, "text": edit_text}[kind](
            src, req.get("output") or "out." + ext, req.get("edits") or [])
        return {"ok": True, "output": req.get("output") or "out." + ext, **out}
    if op == "script":
        code = str(req.get("code") or "")
        if not code.strip():
            return _err("脚本为空")
        with io.open("user_script.py", "w", encoding="utf-8") as f:
            f.write(code)
        import contextlib
        buf = io.StringIO()
        g = {"__name__": "__main__", "INPUT": os.path.abspath(src),
             "OUTPUT": os.path.abspath(req.get("output") or "out." + ext), "__file__": os.path.abspath("user_script.py")}
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            try:
                ns = runpy.run_path("user_script.py", init_globals=g, run_name="__main__")
            except SystemExit as e:            # 脚本里的 sys.exit(0)
                if e.code not in (None, 0):
                    return {"ok": False, "error": "脚本以非零状态退出", "stdout": buf.getvalue()[-2000:]}
        outp = ns.get("OUTPUT") or g["OUTPUT"]        # 脚本可以自己改 OUTPUT
        if not os.path.isfile(outp) or os.path.getsize(outp) == 0:
            return {"ok": False, "error": "脚本没有生成输出文件（请把结果写到 OUTPUT 路径）", "stdout": buf.getvalue()[-2000:]}
        return {"ok": True, "output": os.path.basename(outp), "stdout": buf.getvalue()[-2000:]}
    return _err(f"未知操作：{op}")


if __name__ == "__main__":
    try:
        res = main() or _err("没有结果")
    except Exception as e:      # noqa: BLE001 —— 任何异常都变成一行结果，不把 traceback 交给调用方解析
        res = _err(f"{type(e).__name__}: {str(e)[:200]}")
    sys.stdout.write("\n" + json.dumps(res, ensure_ascii=False) + "\n")
