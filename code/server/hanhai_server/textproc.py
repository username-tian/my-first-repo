# -*- coding: utf-8 -*-
"""文本处理共享模块（D73，遵 docs/开发规范.md import 规则：routers 之间禁止互
import 私有函数）。文件文本提取 / 段落切块 / 中文 BM25 分词——自 routers/kb.py
私有函数（_extract_text/_split_chunks/_bm25_tokens）转正迁出，chat/sandbox/bid
统一从这里引用；kb.py 内部经别名过渡（下次动 kb 时顺手转正调用点）。

文件提取是「先解析后定论」（2026-11-25 上传改造）：所有上传入口（知识库入库、对话
附件、标书/科研原件、agent 文件工具）都走 extract_text_detail——
- 先看文件头认真实类型，扩展名只作提示：.doc 改名 .docx、网页存成 .doc、WPS/Office
  老格式都按真实内容解析（老格式读取器在 formats 包，零依赖）；
- 读不出内容时给「原因」（可直接展示给用户），绝不把二进制当文本乱读进知识库；
- 扫描件 / 纯图片稿（Word、PDF、PPT 里每页是一张图、没有文字层）：自动把内嵌图片逐张
  做文字识别接在文字层后面（ocr.layer_text，2026-11-26）——此前只报「可能只有图片」。
提取结果按文件缓存在进程内（D134）：上传时解析过一次的附件，对话里不再重复解析。"""
import hashlib
import json
import os
import re
import threading
import zipfile
from collections import OrderedDict
from dataclasses import dataclass

from . import formats as _fmt
from . import ocr as _ocr

# 提取结果缓存（extract_text_detail）：键 = (绝对路径, 大小, 修改时间纳秒)，值 = (文本, 原因)。
# 上传件不可变（每次上传新文件名），所以键里没有内容哈希；调用方自己改写文件时修改时间会变。
_extract_lock = threading.Lock()        # 提取放线程池并发跑，字典操作加锁
_extract_cache: "OrderedDict[tuple, tuple[str, str]]" = OrderedDict()
_EXTRACT_CACHE_MAX = 48                 # 条数封顶（单条最长也就几十 KB 文本）

# 可提取文本的扩展名——路由白名单与前端选择框的单一来源（portal/src/upload.js 镜像本表，
# tests/upload_formats_e2e.py 校验两端一致）。改这里必须同步前端并跑该套件。
TEXT_EXTS = (".rtf", ".htm", ".html", ".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".log")
DOC_EXTS = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".xlsm", ".ppt", ".pptx", ".odt", ".ods", ".odp")
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff")
MAIL_CAD_EXTS = (".eml", ".dxf")
KB_EXTS = DOC_EXTS + TEXT_EXTS + IMAGE_EXTS + MAIL_CAD_EXTS + (".zip",)   # 知识库入库；顺序即选择框里的顺序
ATTACH_EXTS = DOC_EXTS + TEXT_EXTS + IMAGE_EXTS + MAIL_CAD_EXTS            # 对话/标书/科研附件（不收压缩包）
TENDER_EXTS = (".pdf", ".doc", ".docx", ".odt", ".xls", ".xlsx", ".ods", ".ppt", ".pptx", ".odp", ".rtf", ".txt", ".md")  # 标书/科研上传框
# 明知不支持但常见的类型：拒绝时给出能照做的提示（键=小写扩展名）
UNSUPPORTED_HINTS = {
    ".wps": "WPS 专用格式读不了，请用 WPS「另存为」.doc 或 .docx 后再传",
    ".et": "WPS 专用格式读不了，请用 WPS「另存为」.xlsx 或 .xls 后再传",
    ".dps": "WPS 专用格式读不了，请用 WPS「另存为」.pptx 或 .ppt 后再传",
    ".rar": "压缩包只支持 .zip，请解压后上传，或重新压缩成 .zip",
    ".7z": "压缩包只支持 .zip，请解压后上传，或重新压缩成 .zip",
    ".tar": "压缩包只支持 .zip，请解压后上传，或重新压缩成 .zip",
    ".gz": "压缩包只支持 .zip，请解压后上传，或重新压缩成 .zip",
    ".ofd": "OFD 版式文件暂不支持，请转成 PDF 后上传",
    ".xlsb": "Excel 二进制工作簿暂不支持，请在 Excel 里「另存为」.xlsx 后再传",
    ".docm": "带宏的 Word 文档暂不支持，请「另存为」.docx 后再传",
    ".pptm": "带宏的演示文稿暂不支持，请「另存为」.pptx 后再传",
    ".vsd": "Visio 图纸暂不支持，请导出成 PDF 或 PNG 后上传",
    ".one": "OneNote 笔记暂不支持，请导出成 PDF 后上传",
    ".msg": "Outlook 邮件暂不支持，请另存为 .eml 后上传",
    ".pages": "苹果 iWork 文稿暂不支持，请导出成 PDF 或 .docx 后上传",
    ".key": "苹果 iWork 文稿暂不支持，请导出成 PDF 或 .pptx 后上传",
    ".numbers": "苹果 iWork 表格暂不支持，请导出成 PDF 或 .xlsx 后上传",
}
_KIND_LABEL = ("PDF / Word / Excel / PPT / 图片 / 网页 / 纯文本 / 邮件 / 图纸")


def unsupported_reason(name: str, zip_ok: bool = False) -> str:
    """白名单之外的文件被拒时给用户看的原因：常见类型给可照做的提示，其余给清单。"""
    ext = os.path.splitext(name)[1].lower()
    hint = UNSUPPORTED_HINTS.get(ext)
    if hint:
        return f"不支持的文件类型（{ext}）：{hint}"
    kinds = _KIND_LABEL + (" / zip" if zip_ok else "")
    return f"不支持的文件类型{ext or '（无扩展名）'}，可上传：{kinds}"


def content_hash8(text: str) -> str:
    """content_sig 的哈希部分单独取用：8 位 sha256 指纹（detail 里要 len / h 分键时用）。"""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:8]


def content_sig(text: str) -> str:
    """业务内容进审计链 / 大屏的统一脱敏说法（三员分立红线：审计与大屏不带原文）：
    返回 "len=<字数> h=<sha256 前 8 位>"。无密钥 sha256——只为了同一串输入能对上号
    （排查时拿可疑问题串本地算一遍比对审计里的 h=），不是为了防篡改；链的完整性由
    audit.py 的哈希链 + 签名负责。空串按 0 字处理。"""
    t = text or ""
    return f"len={len(t)} h={content_hash8(t)}"


def _md_table(header: list, rows: list, group: int = 40) -> list[str]:
    """行组化 markdown 表（F7，D97）：每 group 行重复表头并空行分组——配合
    split_chunks 的空行切段，得到「表头随行走」的行组切片：大表检索能命中行、
    query_data 能按行组拼回全表。"""
    n = max(1, len(header))
    header = list(header) + [""] * (n - len(header))
    out = []
    for i in range(0, len(rows), group):
        out.append("| " + " | ".join(header) + " |")
        out.append("|" + " --- |" * n)
        for r in rows[i:i + group]:
            r = (list(r) + [""] * n)[:n]
            out.append("| " + " | ".join(str(c).replace("|", "\\|")[:120] for c in r) + " |")
        out.append("")
    return out


def _sheets_to_md(sheets: list) -> str:
    """[(sheet 名, 行列表)] → markdown 文本；2001 行/表封顶（防爆内存，更大表先拆分上传）。"""
    parts = []
    for name, rows in sheets:
        rows = [[("" if c is None else str(c)).strip() for c in r] for r in rows]
        rows = [r for r in rows if any(r)]
        if not rows:
            continue
        parts.append(f"## {name}")
        parts += _md_table(rows[0], rows[1:2001])
    return "\n".join(parts)


def decode_text(data: bytes) -> str:
    """文本解码：BOM 优先（UTF-8 / UTF-16）；无 BOM 的 UTF-16 按零字节分布判断；
    再 UTF-8 严格，回落 GBK（Windows 记事本中文默认）。"""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    sample = data[:4096]
    odd = sample[1::2].count(0)
    even = sample[0::2].count(0)
    if odd > 16 and odd > 8 * max(1, even):
        return data.decode("utf-16-le", "replace")
    if even > 16 and even > 8 * max(1, odd):
        return data.decode("utf-16-be", "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("gbk", errors="ignore")


_HTMLISH = re.compile(rb"<(table|tr|td|th|br|p|div|span|body|html|meta)\b", re.I)


def _plain_text(data: bytes, ext: str) -> str:
    """兜底的文本直读。非文本扩展名但内容像网页的（业务系统「导出 Excel」常是网页表格
    存成 .xls）按网页解析；二进制内容拒绝，不乱读。"""
    if ext not in TEXT_EXTS and _HTMLISH.search(data[:8192]):
        return _fmt.html_text(data)
    text = decode_text(data)
    sample = text[:8192]
    ctl = sum(1 for c in sample if ord(c) < 32 and c not in "\t\n\r\f\x1b")
    if "\x00" in sample or (sample and ctl / len(sample) > 0.05):
        raise _fmt.FormatError("文件是二进制内容，不是可读文本：请确认文件没有损坏，或换用导出的原始格式上传")
    return text


def _ole_text(data: bytes) -> str:
    """OLE 复合文档（Word/Excel/PowerPoint 97-2003）：按流名分流到 formats 的读取器。"""
    ole = _fmt.CompoundFile(data)
    kind = _fmt.ole_kind(ole)
    if kind == "doc":
        return _fmt.doc_text(ole)
    if kind == "xls":
        return _sheets_to_md(_fmt.xls_sheets(ole))
    if kind == "ppt":
        return _fmt.ppt_text(ole)
    raise _fmt.FormatError("无法识别的老版 Office 文档（可能是 WPS 专用格式、Visio、Word 6.0 等少见类型）："
                           "请用办公软件打开后另存为 .docx / .xlsx / .pptx 或 PDF 再上传")


def _odf_text(zf: zipfile.ZipFile, kind: str) -> str:
    """ODF（.odt/.ods/.odp）排版成与 docx/xlsx/pptx 路径同口径的文本。"""
    blocks = _fmt.odf_blocks(zf, kind)
    if kind == "ods":
        return _sheets_to_md([(b[1], b[2]) for b in blocks])
    if kind == "odp":
        return "\n\n".join(f"【第{i}页】\n" + "\n".join(paras) + (f"\n（备注）{notes}" if notes else "")
                           for i, (_k, paras, notes) in enumerate(blocks, 1) if paras or notes)
    out = []
    for b in blocks:
        if b[0] == "p":
            out.append(b[1])
        elif b[0] == "table":            # 文字稿里的表格：一行一条，单元格竖线分隔
            out += [" | ".join(row).rstrip(" |") for row in b[1]]
    return "\n".join(out)


def _by_extension(path: str, low: str, data: bytes) -> str:
    """按扩展名取文本（文件头已经排除了 OLE / zip / RTF / 网页类容器）。失败抛异常，
    由 extract_text_detail 统一转成原因。"""
    ext = os.path.splitext(low)[1]
    if low.endswith((".jpg", ".jpeg", ".png", ".bmp", ".webp")):
        return _ocr.file_text(path)
    if low.endswith((".tif", ".tiff")):
        # D108：多页 tif（工程扫描图常见）——Pillow 逐页转 png 走 OCR
        import os as _os
        import tempfile as _tf
        from PIL import Image
        out = []
        with Image.open(path) as im:
            for i in range(getattr(im, "n_frames", 1)):
                im.seek(i)
                with _tf.NamedTemporaryFile(delete=False, suffix=".png") as t:
                    im.save(t, format="PNG")
                try:
                    page_txt = _ocr.file_text(t.name)
                finally:
                    _os.unlink(t.name)
                if page_txt.strip():
                    out.append(f"【第{i + 1}页】\n{page_txt}")
        return "\n\n".join(out)
    if low.endswith(".pptx"):
        # D108：演示文稿——每页文本框/表格/备注
        from pptx import Presentation
        prs = Presentation(path)
        out = []
        for i, slide in enumerate(prs.slides, 1):
            parts = []
            for shp in slide.shapes:
                if shp.has_text_frame:
                    t = shp.text_frame.text.strip()
                    if t:
                        parts.append(t)
                if getattr(shp, "has_table", False):
                    rows = [[c.text.strip() for c in row.cells]
                            for row in shp.table.rows]
                    if any(any(r) for r in rows):
                        parts.append(_sheets_to_md([("表", rows)]))   # 返回的是整段文本，逐字符 extend 会碎成一字一行
            if slide.has_notes_slide:
                nt = (slide.notes_slide.notes_text_frame.text or "").strip()
                if nt:
                    parts.append(f"（备注）{nt}")
            if parts:
                out.append(f"【第{i}页】\n" + "\n".join(parts))
        return "\n\n".join(out)
    if low.endswith(".eml"):
        # D108：邮件归档——头信息+正文（纯文本优先，HTML 剥标签）+附件名
        import email
        import email.policy
        with open(path, "rb") as f:
            msg = email.message_from_binary_file(f, policy=email.policy.default)
        heads = [f"{h}: {msg.get(h, '')}" for h in ("Subject", "From", "To", "Date")
                 if msg.get(h)]
        body, atts = "", []
        if msg.is_multipart():
            for part in msg.walk():
                fn = part.get_filename()
                if fn:
                    atts.append(fn)
                elif part.get_content_type() == "text/plain":
                    body += part.get_content()
        else:
            body = msg.get_content()
        body = re.sub(r"<[^>]+>", " ", body)      # html 剥标签
        return "\n".join(heads) + f"\n\n{body.strip()}" + (
            f"\n\n（附件：{'、'.join(atts)}）" if atts else "")
    if low.endswith(".dxf"):
        # D108：CAD 图纸（ASCII DXF 子集）——TEXT/MTEXT/ATTRIB 实体的文本值
        # （标题栏/文字标注/明细表文字；图形几何不做——检索价值在文字层）。
        # DXF=组码/值行对：实体头组码 0，文本值组码 1
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.read().splitlines()
        ents, cur = [], None
        for i in range(0, len(lines) - 1, 2):
            code, val = lines[i].strip(), lines[i + 1].strip()
            if code == "0":
                cur = val.upper()
            elif code == "1" and cur in ("TEXT", "MTEXT", "ATTRIB") and val:
                ents.append(val)
        uniq = list(dict.fromkeys(ents))          # 去重保序（图框重复标注多）
        return "\n".join(uniq[:2000]) if uniq else ""
    if low.endswith((".xlsx", ".xlsm")):
        # F7（D97）：Excel → markdown 表（行组切块，表头随行走）——此前 xlsx
        # 落到文本直读分支返回空（zip 二进制），上传成功但检索永久命不中
        from openpyxl import load_workbook
        # 传文件对象而不是路径：openpyxl 按扩展名拒绝 .xls，而这里是按内容认出的 xlsx（可能改过名）。
        # 只读模式是边读边取，取数必须在文件关闭之前做完
        with open(path, "rb") as f:
            wb = load_workbook(f, read_only=True, data_only=True)
            try:
                sheets = [(ws.title, [list(r) for r in ws.iter_rows(values_only=True)])
                          for ws in wb.worksheets]
            finally:
                wb.close()
        return _sheets_to_md(sheets)
    if low.endswith((".csv", ".tsv")):
        # F7：CSV 同口径 markdown 表化（此前裸文本直读——无表头结构，检索/查询都差）
        import csv as _csv
        rows = [[c.strip() for c in r] for r in
                _csv.reader(decode_text(data).splitlines(), delimiter="\t" if ext == ".tsv" else ",")]
        return _sheets_to_md([("数据表", rows[:2002])])
    if low.endswith(".pdf"):
        from pypdf import PdfReader
        reader = PdfReader(path)
        if reader.is_encrypted and not reader.decrypt(""):
            raise _fmt.FormatError("PDF 带密码保护，读不出内容：请解除密码后再上传")
        return "\n".join((p.extract_text() or "") for p in reader.pages)
    if low.endswith(".docx"):
        # D55：表格类 docx（调查表/台账）正文段落几乎为空——必须连表格、页眉页脚一起取，
        # 否则"上传成功但模型读不到内容"（用户实测：市场调查表附件被答「引用为无」）
        from docx import Document
        doc = Document(path)
        parts = [p.text for p in doc.paragraphs if p.text.strip()]
        for sec in doc.sections:
            for hf in (sec.header, sec.footer):
                parts += [p.text for p in hf.paragraphs if p.text.strip()]
        for t in doc.tables:
            for row in t.rows:
                cells = [c.text.strip() for c in row.cells]
                if any(cells):
                    parts.append(" | ".join(cells))
        return "\n".join(parts)
    return _plain_text(data, ext)


def _zip_text(path: str, kind: str, ext: str) -> str:
    """zip 容器：ODF 走 formats；OOXML 按 [Content_Types].xml 认出来的真实类型分流
    （改过扩展名的照常解析）；认不出结构就明说。"""
    if kind in ("odt", "ods", "odp"):
        with zipfile.ZipFile(path) as zf:
            return _odf_text(zf, kind)
    low = {"docx": "x.docx", "xlsx": "x.xlsx", "pptx": "x.pptx"}.get(kind)
    if low is None:                    # 认不出：按扩展名再试一次（损坏文件由各解析器报错）
        low = "x" + ext if ext in (".docx", ".xlsx", ".xlsm", ".pptx") else ""
    if not low:
        raise _fmt.FormatError("不是可识别的文档（压缩包结构里没有 Word/Excel/PPT/ODF 的内容），"
                               "文件可能已损坏或改过扩展名")
    return _by_extension(path, low, b"")


# 解析器没吐出文字时按类型给原因
_EMPTY_REASON = {
    ".xls": "表格里没有数据", ".xlsx": "表格里没有数据", ".xlsm": "表格里没有数据", ".ods": "表格里没有数据",
}
# 这些类型常见「扫描件」：文字层为空或只剩页码数字，不算读到了正文——去识别文档里的图片
_IMAGE_DOCS = (".pdf", ".docx", ".doc", ".pptx", ".ppt", ".odt", ".odp")
_NO_TEXT = {
    ".pdf": "PDF 里读不出文字层", ".docx": "Word 文档里读不出文字", ".doc": "Word 文档里读不出文字",
    ".pptx": "演示文稿里读不出文字", ".ppt": "演示文稿里读不出文字", ".odt": "文档里读不出文字",
    ".odp": "演示文稿里读不出文字",
}
_NO_PICTURE = {
    ".doc": "也取不到可识别的图片：请用 Word / WPS 打开后另存为 .docx 再上传（.docx 里的图片会自动做文字识别）",
    ".pdf": "页面里也没有可识别的图片（文字可能是曲线轮廓）：请换文字版 PDF，或把页面另存为图片后上传",
}


def _scanned_reason(kind: str, pictures: int) -> str:
    """扫描件读不出时的话：说清「试过识别图片」与下一步怎么办（此前只说「可能只有图片」）。"""
    head = _NO_TEXT.get(kind, "文档里读不出文字")
    if not pictures:
        return head + "，" + _NO_PICTURE.get(
            kind, "也找不到可识别的图片（可能只有图标或矢量图）：请把内容另存为图片或转成文字版")
    return head + f"，{pictures} 张图片的文字识别也没有结果（图片可能是矢量图或图标，也可能模糊、" \
        "手写、分辨率过低）：请换更清晰的扫描件或文字版"


def extract_text_detail(path: str, name: str) -> tuple[str, str]:
    """文件文本提取（先解析后定论）：返回 (文本, 原因)。读到内容时原因为空串；读不出
    时文本为空串、原因是可直接展示给用户的说明（含怎么办）。
    支持范围：PDF · Word（docx/doc/odt/rtf）· Excel（xlsx/xlsm/xls/ods/csv/tsv）·
    PPT（pptx/ppt/odp）· 图片 OCR（jpg/png/bmp/webp/tif）· 网页（html/MHTML）· 文本型直读 ·
    eml · dxf。文件头与扩展名不符时以文件头为准。
    扫描件 / 纯图片稿（Word、PDF、PPT 里没有文字层、每页是一张图）：自动识别内嵌图片里的文字，
    每张图的结果以「【图片 n】」开头接在文字层后面。
    结果按文件缓存（进程内，D134）：键 = 绝对路径 + 大小 + 修改时间，条数封顶。同一个附件
    「上传时读一遍、对话每轮再读一遍」不再重复解析——整页文字识别约 10 秒 / 页，扫描件尤其明显。"""
    try:
        st = os.stat(path)
        key = (os.path.abspath(path), st.st_size, st.st_mtime_ns)
    except OSError:
        key = None
    if key is not None:
        with _extract_lock:
            hit = _extract_cache.get(key)
            if hit is not None:
                _extract_cache.move_to_end(key)
                return hit
    out = _extract_text_uncached(path, name)
    if key is not None:
        with _extract_lock:
            _extract_cache[key] = out
            _extract_cache.move_to_end(key)
            while len(_extract_cache) > _EXTRACT_CACHE_MAX:
                _extract_cache.popitem(last=False)
    return out


def _extract_text_uncached(path: str, name: str) -> tuple[str, str]:
    """extract_text_detail 的解析本体（不带缓存）。"""
    ext = os.path.splitext(name)[1].lower()
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        return "", f"读取文件失败：{getattr(e, 'strerror', '') or e}"
    real = _fmt.sniff(data)
    inner = ext                 # 真实文档类型（zip / OLE 容器按内容认，其余同扩展名）
    try:
        if real == "ole":
            inner = "." + _fmt.ole_kind(_fmt.CompoundFile(data))
            text = _ole_text(data)
        elif real == "zip":
            inner = "." + _fmt.zip_doc_kind(path)
            text = _zip_text(path, inner[1:], ext)
        elif real == "rtf":
            text = _fmt.rtf_text(data)
        elif real in ("html", "mhtml"):
            text = _fmt.html_text(data)
        else:
            text = _by_extension(path, "x.pdf" if real == "pdf" else name.lower(), data)
    except _fmt.FormatError as e:
        return "", str(e)
    except Exception as e:
        return "", f"文件解析失败（{type(e).__name__}）：文件可能已损坏、带密码保护，或不是标准格式"
    kind = {"pdf": ".pdf", "html": ".html", "mhtml": ".html", "rtf": ".rtf"}.get(real, ext)
    text, pictures = text or "", 0
    if kind in _IMAGE_DOCS and inner in _IMAGE_DOCS:
        # 文字层读不出实质内容（空白，或整篇没有一个汉字 / 字母——只剩页码数字），或者文字量相对
        # 图片张数太薄（封面是打字的、正文是扫描页）：把文档里的图片逐张做文字识别，接在文字层后面
        if (not text.strip() or not re.search(r"[\u4e00-\u9fffA-Za-z]", text)
                or _ocr.is_thin(text, inner, path, data)):
            text, _done, pictures, _left = _ocr.layer_text(text, inner, path, data)
    if text and text.strip():
        if kind in _IMAGE_DOCS and not re.search(r"[\u4e00-\u9fffA-Za-z]", text):
            return "", _scanned_reason(inner, pictures)
        return text, ""
    if kind in IMAGE_EXTS:
        return "", "图片里没有识别出文字"
    if kind in _IMAGE_DOCS:
        return "", _scanned_reason(inner, pictures)
    return "", _EMPTY_REASON.get(kind, "没有解析出文字")


def extract_text(path: str, name: str) -> str:
    """文件文本提取（兼容入口）：读不到返回空串；需要知道「为什么读不到」用
    extract_text_detail。"""
    return extract_text_detail(path, name)[0]


KB_CHUNK_SIZE = 700        # 知识库入库默认分块字符数（D152 起；此前 500）
KB_CHUNK_OVERLAP = 50       # 相邻块重叠字数（D152）


def split_chunks(content: str, chunk_size: int = 500, overlap: int = 0) -> list[str]:
    """按空行段落聚合切块（与批量入库同一算法，重解析时复用）。

    D152：① 超过 chunk_size 的长段落先按句子边界（。；！？换行）切成不超过 chunk_size 的段片再聚合——此前长段落
    整段成一块，几千字的条款一篇就是一片，检索送进模型的也是整段；② overlap>0 时相邻块带重叠：新块开头重复上一块
    结尾约 overlap 字（在句界处取），落在两块交界上的句子在任一块里都读得全。知识库入库默认 700 / 50；
    研究 / 标书 / 智能体自己切块时 overlap=0，行为不变。"""
    chunk_size = max(50, int(chunk_size or 500))
    overlap = max(0, min(int(overlap or 0), chunk_size // 3))
    paras = [p.strip() for p in re.split(r"\n\s*\n", content) if p.strip()]
    pieces: list[str] = []
    for p in paras:
        if len(p) <= chunk_size:
            pieces.append(p)
        else:
            pieces.extend(_split_long_paragraph(p, chunk_size))
    chunks, buf = [], ""
    for pc in pieces:
        if buf and len(buf) + len(pc) + 1 > chunk_size:
            chunks.append(buf)
            tail = _tail_at_sentence(buf, overlap)
            buf = f"{tail}\n{pc}".strip() if tail else pc
        else:
            buf = f"{buf}\n{pc}".strip()
    if buf:
        chunks.append(buf)
    return chunks


_SENT_END = "。；！？!?;\n"


def _split_long_paragraph(p: str, size: int) -> list[str]:
    """长段落按句子边界切成不超过 size 的段片；单个句子仍超长的按 size 硬切（无标点的条文 / 表格行）。"""
    sents = [x for x in re.split(r"(?<=[。；！？!?;\n])", p) if x]
    out, buf = [], ""
    for s_ in sents:
        if len(s_) > size:
            if buf:
                out.append(buf)
                buf = ""
            out += [s_[i:i + size] for i in range(0, len(s_), size)]
        elif buf and len(buf) + len(s_) > size:
            out.append(buf)
            buf = s_
        else:
            buf += s_
    if buf:
        out.append(buf)
    return out


def _tail_at_sentence(buf: str, overlap: int) -> str:
    """上一块结尾约 overlap 字，作为下一块开头的重叠：优先取结尾的整句（合计 overlap/2 ～ 1.5 倍），
    没有合适的句界就硬取最后 overlap 字。"""
    if overlap <= 0 or len(buf) <= overlap:
        return ""
    window = buf[max(0, len(buf) - 2 * overlap):]
    best = -1
    for i, c in enumerate(window):
        if c in "。；！？!?;" and overlap // 2 <= len(window) - (i + 1) <= overlap * 1.5:
            best = i + 1                      # 取最靠后的句界：重叠尽量短
    tail = window[best:] if best >= 0 else buf[len(buf) - overlap:]
    return tail.strip()


# ---------- D157 结构化切块（带标记的正文：kbparse 的输出；xlsx / csv 的 markdown 表也是这种写法） ----------
# 思路借的是「上下文切片头」：每片带「文档 › 章节」一行，正文本身保持干净（重解析时把切片拼回全文
# 不受影响）。上下文行存在 chunks.ctx，向量化 / 词法索引 / 送给模型时拼在正文前面，引用卡片上也能看到出处。

_HEAD_LINE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_PAGE_LINE = re.compile(r"^【第(\d+)页】$")
_TABLE_SEP = re.compile(r"^\|(?:\s*:?-{2,}:?\s*\|)+$")
_QA_START = re.compile(r"^\s*(?:Q\d{0,2}|问|提问)\s*[:：．.]")


@dataclass
class Piece:
    """结构化切块的一片：正文、上下文行、页码（PDF 才有）。"""
    content: str
    ctx: str = ""
    pages: tuple = ()


def has_markers(content: str) -> bool:
    """正文里有没有结构标记（标题 / 页码 / pipe 表）。没有的走原来的 split_chunks，一个字都不变。"""
    for ln in (content or "").split("\n"):
        s = ln.strip()
        if s and (_HEAD_LINE.match(s) or _PAGE_LINE.match(s) or s.startswith("|")):
            return True
    return False


def indexed_text(ctx: str, content: str) -> str:
    """切片进向量 / 词法索引、送给模型时用的文本：有上下文行就拼在正文前面。"""
    ctx = (ctx or "").strip()
    return f"{ctx}\n{content}" if ctx else (content or "")


def _parse_units(content: str, size: int) -> tuple[list[tuple], str]:
    """带标记的正文 → 单元序列 (文字, 标题路径, 页码, 种类, 层级, 是否续片)，并带标题路径与页码。
    种类：heading / para / table。返回 (单元, 文档标题)。"""
    units: list[tuple] = []
    path: list[tuple[int, str]] = []
    page: int | None = None
    title = ""
    lines = content.split("\n")
    i, n = 0, len(lines)
    while i < n:
        s = lines[i].strip()
        if not s:
            i += 1
            continue
        m = _PAGE_LINE.match(s)
        if m:
            page = int(m.group(1))
            # 页标记留在正文里（重解析把切片拼回全文时页码不丢；对话里读原文也看得到翻页）
            units.append((s, tuple(t for _l, t in path), page, "page", 0, False))
            i += 1
            continue
        m = _HEAD_LINE.match(s)
        if m:
            lvl, text = len(m.group(1)), m.group(2).strip()
            if lvl == 1:                              # 「#」只留给文档标题；第二个「#」当章级标题
                if not title:
                    title = text
                else:
                    lvl = 2
                    path = [p for p in path if p[0] < lvl] + [(lvl, text)]
            else:
                path = [p for p in path if p[0] < lvl] + [(lvl, text)]   # 同级替换、下级保留
            # 标题行本身留在正文里（拼回再切时标题路径不变）；路径不含自己这一行
            units.append((f"{'#' * lvl} {text}", tuple(t for _l, t in path), page, "heading", lvl, False))
            i += 1
            continue
        if s.startswith("|"):
            rows = []
            while i < n and lines[i].strip().startswith("|"):
                rows.append(lines[i].strip())
                i += 1
            sep = next((k for k, r in enumerate(rows) if _TABLE_SEP.match(r)), None)
            ppath = tuple(t for _l, t in path)
            if sep is None:                           # 没有分隔行：不是表，逐行当文字（一行都不丢）
                units += [(r, ppath, page, "para", 0, False) for r in rows]
                continue
            header = "\n".join(rows[:sep] + [rows[sep]])   # 表头 + 分隔行（每组行都带，拼回再切仍是表）
            body = rows[sep + 1:]
            cur: list[str] = []
            base = len(header) + 2
            for r in body:                            # 表格按行组切片：每组都带表头
                if cur and base + sum(len(x) + 1 for x in cur) + len(r) > size:
                    units.append(("\n".join([header] + cur), ppath, page, "table", 0, False))
                    cur = []
                cur.append(r)
            if cur:
                units.append(("\n".join([header] + cur), ppath, page, "table", 0, False))
            continue
        ppath = tuple(t for _l, t in path)
        if _QA_START.match(s):
            # 问答块：问题与它的回答（到下一个问题 / 标题 / 页标记 / 表格为止）是同一个单元，切片时不拆开
            block = [s]
            while i + 1 < n:
                nx = lines[i + 1].strip()
                if not nx:
                    i += 1
                    continue
                if _HEAD_LINE.match(nx) or _PAGE_LINE.match(nx) or nx.startswith("|") \
                        or _QA_START.match(nx) or sum(len(b) for b in block) + len(nx) > size:
                    break
                block.append(nx)
                i += 1
            s = "\n".join(block)
        pieces = [s] if len(s) <= size else _split_long_paragraph(s, size)
        for k, pc in enumerate(pieces):
            units.append((pc, ppath, page, "para", 0, k > 0))
        i += 1
    return units, title


def split_marked(content: str, size: int, overlap: int, doc_title: str = "") -> list[Piece]:
    """带标记的正文 → 切片。与 split_chunks 的差别：
    ① 标题带路径：每片记「›」连起来的章节路径，正文里保留标题行；
    ② 一二级标题另起一片（当前片还很短时不另起），三四级标题只在当前片过四成时另起；
    ③ 表格按行组切片，每组都带表头与分隔行（拼回再切仍是表）；④ 「问：/Q:」与它的回答是同一个单元（问答不拆开）；
    ⑤ 只有同一段被切开时相邻片才带重叠（结构已经把边界划清，段与段之间不重复）；
    ⑥ 页标记【第N页】留在正文里（拼回全文、读原文时页码不丢），上下文行只记「文档 › 章节」。"""
    units, title = _parse_units(content or "", size)
    root = title or (doc_title or "").strip()
    out: list[Piece] = []
    cur: list[tuple] = []

    def cur_len() -> int:
        return sum(len(u[0]) for u in cur) + max(0, len(cur) - 1)

    def flush() -> None:
        if not cur:
            return
        # 路径取「片里最后一个一二级标题之后的第一段」的（没有就取第一段）：标题前带进来的零碎不决定路径
        last_h = max((k for k, u in enumerate(cur) if u[3] == "heading" and u[4] <= 2), default=-1)
        first = next((u for u in cur[last_h + 1:] if u[3] in ("para", "table")), None) \
            or next((u for u in cur if u[3] in ("para", "table")), cur[-1])
        ppath = first[1] or cur[-1][1]
        parts = ([root] if (root and ppath) else []) + list(ppath)
        out.append(Piece("\n".join(u[0] for u in cur), " › ".join(parts),
                         tuple(sorted({u[2] for u in cur if u[2]}))))

    for u in units:
        if u[3] == "heading":
            if cur and cur_len() >= size * 0.15 and (u[4] <= 2 or cur_len() >= size * 0.4):
                flush()
                cur = []
            cur.append(u)
            continue
        if u[3] == "page":                            # 页标记不另起一片，跟着当前片走（当前片放不下才另起）
            if cur and cur_len() + 1 + len(u[0]) > size:
                flush()
                cur = []
            cur.append(u)
            continue
        if cur and cur_len() + 1 + len(u[0]) > size:
            if not all(x[3] in ("heading", "page") for x in cur):
                flush()                            # 片里只有标题 / 页标记时不单独成片：带着它们开新片（允许略超）
                cur = []
            if u[5] and out:                          # 同一段被切开：新片开头重复上一片结尾（句界处）
                tail = _tail_at_sentence(out[-1].content, overlap)
                if tail:
                    cur.append((tail, u[1], u[2], "para", 0, True))
        cur.append(u)
    flush()
    return out


def json_loose(s: str):
    """容错 JSON 解析（D123 自 bid 转正共享）：截取最外层的 [..] 或 {..} 再 loads；
    尾逗号兜底；失败返回 None。LLM 回传 JSON 的统一入口。

    D129：原先固定先截 [..]——对象里只要带数组（科研提示词要的 {"title":…,"items":[…]}），
    截出来的就是内层数组，调用方按「不是字典」把整个结果丢弃（立项信息卡 / 材料摘要卡
    因此一直是空的）。改为起点靠前者先试：最外层是对象就取对象，是数组就取数组。"""
    s = (s or "").strip()
    starts = sorted(i for i, _a, _b in ((s.find(a), a, b) for a, b in (("[", "]"), ("{", "}"))) if i >= 0)
    for i in starts:
        a = s[i]
        j = s.rfind("]" if a == "[" else "}")
        if j <= i:
            continue
        frag = s[i:j + 1]
        for cand in (frag, re.sub(r",\s*([\]}])", r"\1", frag)):
            try:
                return json.loads(cand)
            except Exception:
                continue
    return None


def overlap_chunks(query: str, chunks: list[str], k: int = 3, cap: int = 420,
                   sentences: bool = False) -> list[str]:
    """字符二元组重叠度选证据片段（D123 自 bid._overlap_evidence 转正共享；
    零依赖，向量嵌入版留作演进）。
    sentences=True：选中的片段不再从头截断 cap 字，而是取其中与问题最相关的句子（到 cap 字为止）。
    从头截断会把整段里大量无关内容一并交给模型（多份文件拼接后每段开头还多一行文件名），
    提示词更长、证据更稀；按句取则每条证据都落在要点上。"""
    toks = set(bm25_tokens(query))
    scored = []
    for i, c in enumerate(chunks):
        inter = len(toks & set(bm25_tokens(c)))
        if inter >= 2:
            scored.append((inter, i))
    scored.sort(reverse=True)
    if not sentences:
        return [chunks[i][:cap].replace("\n", " ") for _, i in scored[:k]]
    out = []
    for _, i in scored[:k]:
        parts = [s for s in (x.strip() for x in re.split(r"(?<=[。；！？\n])", chunks[i])) if s]
        hits = [(j, len(toks & set(bm25_tokens(s)))) for j, s in enumerate(parts)]
        hits = sorted((h for h in hits if h[1]), key=lambda h: -h[1])     # 只留与问题有重叠的句子，重叠多的先要
        if not hits:
            out.append(chunks[i][:cap].replace("\n", " "))
            continue
        picked, used = [], 0
        for j, _n in hits:
            if used + len(parts[j]) <= cap:
                picked.append(j)
                used += len(parts[j])
        out.append(" ".join(parts[j] for j in sorted(picked)))              # 按原文顺序交给模型
    return out


def bm25_tokens(text: str) -> list[str]:
    """无分词中文 BM25 口径：CJK 相邻二元组 + 连续 ASCII 字母数字词（小写）。"""
    out, cur = [], ""
    n = len(text)
    for i, c in enumerate(text):
        if c.isascii() and c.isalnum():
            cur += c
            continue
        if cur:
            out.append(cur.lower())
            cur = ""
        if "\u4e00" <= c <= "\u9fff":
            nxt = text[i + 1] if i + 1 < n else ""
            out.append(c + nxt if "\u4e00" <= nxt <= "\u9fff" else c)
    if cur:
        out.append(cur.lower())
    return out
