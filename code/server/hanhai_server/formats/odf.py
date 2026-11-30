# -*- coding: utf-8 -*-
"""ODF 版式文档（.odt/.ods/.odp，OASIS OpenDocument，zip+XML）的文本提取——LibreOffice、
中标等信创办公套件的原生存盘格式。只读 content.xml：文字稿按段落取、演示按页取；
表格类返回「[(表名, 行列表)]」，与 xlsx 同口径。另负责判断 zip 容器里装的是哪种文档
（OOXML 按 [Content_Types].xml、ODF 按 mimetype）——改过扩展名的 Office 文件靠它认回来。"""
import re
import zipfile
import xml.etree.ElementTree as ET

from . import FormatError

_NS = {"text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
       "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
       "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
       "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
       "presentation": "urn:oasis:names:tc:opendocument:xmlns:presentation:1.0"}
_MAX_XML = 100 << 20       # 解压后的 content.xml 上限（防压缩炸弹）
_MAX_ROWS = 2001           # 与 xlsx 路径的 2001 行封顶同口径

# OOXML 主部件的内容类型片段 → 类型（宏启用/模板变体归到同一解析器）
_OOXML = {"wordprocessingml.document.main": "docx", "wordprocessingml.document.macroEnabled.document": "docx",
          "spreadsheetml.sheet.main": "xlsx", "excel.sheet.macroEnabled.main+xml": "xlsx",
          "presentationml.presentation.main": "pptx",
          "presentationml.presentation.macroEnabled.presentation": "pptx"}
_ODF = {"application/vnd.oasis.opendocument.text": "odt",
        "application/vnd.oasis.opendocument.spreadsheet": "ods",
        "application/vnd.oasis.opendocument.presentation": "odp"}


def _q(prefix: str, tag: str) -> str:
    return f"{{{_NS[prefix]}}}{tag}"


def _rep(el: ET.Element, attr: str, default: int = 1) -> int:
    """table:number-…-repeated 属性：非法值按 1。"""
    try:
        return max(1, int(el.get(attr, default)))
    except ValueError:
        return default


def zip_doc_kind(path: str) -> str:
    """zip 容器里装的是哪种文档：docx / xlsx / pptx / odt / ods / odp；加密的 OOXML
    抛 FormatError；认不出返回空串。"""
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        if "EncryptedPackage" in names:
            raise FormatError("文档带密码保护，读不出内容：请解除密码后再上传")
        # D129：先看解压前的声明大小——mimetype 本该只有几十字节，超大成员是压缩炸弹的常见载体，
        # read() 会先把它整个解压进内存（实测 600KB 的包峰值分配 1.4GB）
        if "mimetype" in names and z.getinfo("mimetype").file_size <= 256:
            mt = z.read("mimetype")[:200].decode("ascii", "replace").strip()
            if mt in _ODF:
                return _ODF[mt]
        if "[Content_Types].xml" in names and z.getinfo("[Content_Types].xml").file_size <= (4 << 20):
            types = z.read("[Content_Types].xml").decode("utf-8", "replace")
            for key, kind in _OOXML.items():
                if key in types:
                    return kind
    return ""


def _content(zf: zipfile.ZipFile) -> ET.Element:
    if zf.getinfo("content.xml").file_size > _MAX_XML:
        raise FormatError("文档的正文描述过大，超出可解析范围")
    data = zf.read("content.xml")
    if b"<!ENTITY" in data:
        raise FormatError("文档的 XML 带实体声明，为防实体膨胀攻击不予解析")
    return ET.fromstring(data)


def _num(v: float) -> str:
    if abs(v - round(v)) < 1e-9 * max(1.0, abs(v)):
        return str(int(round(v)))
    return f"{v:.12g}"


def _para_text(el: ET.Element) -> str:
    """段落文字：嵌套 span 递归；text:s 是空格数、text:tab 制表、text:line-break 换行。"""
    out: list[str] = []

    def walk(e: ET.Element) -> None:
        if e.text:
            out.append(e.text)
        for ch in e:
            tag = ch.tag
            if tag == _q("text", "s"):
                out.append(" " * min(_rep(ch, _q("text", "c")), 200))
            elif tag == _q("text", "tab"):
                out.append("\t")
            elif tag == _q("text", "line-break"):
                out.append("\n")
            elif tag not in (_q("text", "note"), _q("office", "annotation")):   # 脚注、批注不取
                walk(ch)
            if ch.tail:
                out.append(ch.tail)

    walk(el)
    return re.sub(r"[ \t]+", " ", "".join(out)).strip()


def _cell_value(cell: ET.Element) -> str:
    t = cell.get(_q("office", "value-type"))
    if t in ("float", "percentage", "currency"):
        try:
            v = float(cell.get(_q("office", "value"), ""))
        except ValueError:
            return ""
        return _num(v)
    if t == "date":                                 # ISO 日期（可带时间）：与 xlsx 路径同口径
        v = cell.get(_q("office", "date-value"), "")
        return v.replace("T", " ") if "T" in v else (v + " 00:00:00" if v else "")
    if t == "time":
        return cell.get(_q("office", "time-value"), "")
    if t == "boolean":
        return "TRUE" if cell.get(_q("office", "boolean-value")) == "true" else "FALSE"
    return "\n".join(p for p in (_para_text(x) for x in cell.iter(_q("text", "p"))) if p)


def _rows(table: ET.Element) -> list[list[str]]:
    """表格 → 行列表。空白单元格常带很大的重复数（整行整列空白），只留一个。"""
    rows: list[list[str]] = []
    for row in table.iter(_q("table", "table-row")):
        vals: list[str] = []
        for cell in row:
            if cell.tag not in (_q("table", "table-cell"), _q("table", "covered-table-cell")):
                continue
            v = _cell_value(cell)
            vals.extend([v] * min(_rep(cell, _q("table", "number-columns-repeated")), 50 if v else 1))
        while vals and not vals[-1]:
            vals.pop()
        if vals:
            rows.extend([vals] * min(_rep(row, _q("table", "number-rows-repeated")), 50 if any(vals) else 1))
        if len(rows) >= _MAX_ROWS:
            break
    return [r for r in rows[:_MAX_ROWS] if any(r)]


def _sheets(body: ET.Element) -> list:
    blocks = []
    for table in body.iter(_q("table", "table")):
        rows = _rows(table)
        if rows:
            blocks.append(("sheet", table.get(_q("table", "name"), ""), rows))
    return blocks


# 文字稿正文里不是内容的子树：声明类、表单、修订记录（里面是被删除的文字）
_NOT_CONTENT = {_q("text", "sequence-decls"), _q("text", "variable-decls"), _q("text", "user-field-decls"),
                _q("office", "forms"), _q("text", "tracked-changes")}


def _text_blocks(body: ET.Element) -> list:
    """文字稿：正文段落与表格，按出现顺序；列表、分节里的段落一并取。"""
    blocks: list = []

    def walk(el: ET.Element) -> None:
        for ch in el:
            if ch.tag == _q("table", "table"):
                if rows := _rows(ch):
                    blocks.append(("table", rows))
            elif ch.tag in (_q("text", "p"), _q("text", "h")):
                if text := _para_text(ch):
                    blocks.append(("p", text))
            elif ch.tag not in _NOT_CONTENT:
                walk(ch)

    walk(body)
    return blocks


def _pages(body: ET.Element) -> list:
    """演示文稿：每页的文字段落与备注；表格按行拼成「a | b | c」。页码占位框不要
    （里面是「<编号>」这类字段显示文字，不是内容）。"""
    pages: list = []
    for page in body.findall(_q("draw", "page")):
        paras: list[str] = []
        notes: list[str] = []
        for el in page:
            if el.tag == _q("presentation", "notes"):
                notes += [p for p in (_para_text(x) for fr in el.iter(_q("draw", "frame"))
                                      if fr.get(_q("presentation", "class")) == "notes"
                                      for x in fr.iter(_q("text", "p"))) if p]
                continue
            if el.get(_q("presentation", "class")) == "page-number":
                continue
            tables = list(el.iter(_q("table", "table")))
            if tables:
                for table in tables:
                    paras += [" | ".join(row).rstrip(" |") for row in _rows(table)]
            else:
                paras += [p for p in (_para_text(x) for x in el.iter()
                                      if x.tag in (_q("text", "p"), _q("text", "h"))) if p]
        pages.append(("page", paras, "\n".join(notes)))
    return pages


def odf_blocks(zf: zipfile.ZipFile, kind: str) -> list:
    """ODF 正文 → 「块」列表，由 textproc 排版（与各格式的既有输出口径对齐）：
    ("sheet", 表名, 行) / ("p", 段落) / ("table", 行) / ("page", 段落列表, 备注)。"""
    body = _content(zf).find(_q("office", "body"))
    if body is None or not len(body):
        raise FormatError("文档里没有正文（文件可能已损坏或不是 ODF 格式）")
    inner = body[0]
    if kind == "ods":
        return _sheets(inner)
    if kind == "odp":
        return _pages(inner)
    return _text_blocks(inner)
