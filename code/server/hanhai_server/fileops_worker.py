# -*- coding: utf-8 -*-
"""文件操作 worker（子进程执行体，D151）：读 stdin 的一行 JSON 指令，在当前工作目录里对输入文件做
「列结构 / 原地修改 / 跑脚本」，把结果文件的文件名与明细以一行 JSON 写到 stdout。

由 fileops._run_worker 以「python -c <本文件源码>」在统一执行器（sbox）的受限子进程里拉起：
- 用户上传的文档在这里解析（zip 解包、XML 解析都发生在沙箱里，不进服务进程）；
- 本文件只依赖标准库与文档库（python-docx / openpyxl / python-pptx），不得 import 平台其它模块；
- 文件只在当前目录里读写：输入文件由调用方拷进来，输出文件由调用方搬走。

指令（stdin）：
  {"op": "outline", "input": "in.docx"}
  {"op": "edit", "input": "in.docx", "output": "out.docx", "edits": [ {...}, ... ]}
  {"op": "script", "input": "in.docx", "output": "out.docx", "code": "<python 源码>"}
输出（stdout 最后一行）：
  {"ok": true, ...} / {"ok": false, "error": "给用户看的原因"}

原地修改的口径：只动文字，不动样式——替换时把新文字写进匹配段的第一段 run（保留它的字体），其余匹配到的 run 清空；
整段改写沿用第一个 run 的格式；插图、页眉页脚、表格边框一概不碰。找不到匹配的修改跳过并说明原因，不猜。"""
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
