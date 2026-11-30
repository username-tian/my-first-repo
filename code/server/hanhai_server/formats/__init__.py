# -*- coding: utf-8 -*-
"""老版/版式类文件的识别与文本提取（零依赖；textproc.extract_text 的「先解析」底座）。

覆盖：Word 97-2003（.doc）/ Excel 97-2003（.xls）/ PowerPoint 97-2003（.ppt）三种 OLE
复合文档（ole.py / xls.py），以及 RTF、HTML/MHTML、ODF 版式（rtf.py / html.py / odf.py）。

- 为什么自己写：交付形态是涉密内网离线包，olefile/xlrd/LibreOffice 都不在依赖清单里；
  按「模式吸收优先、零依赖重实现」的选型口径落地，格式规范全部公开（MS-CFB / MS-DOC /
  MS-XLS / MS-PPT / RTF 1.9 / ODF 1.2）。
- 只取文本层，不还原版式；表格返回「[(表名, 行列表)]」，由 textproc 按既有口径表化。
- 识别以文件内容为准，不看扩展名——改过扩展名的文件（.doc 改名 .docx 过上传限制
  是常态）照常按真实内容解析；读不了抛 FormatError（参数是可直接展示的中文原因），
  绝不把二进制当文本乱读。"""

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


class FormatError(Exception):
    """解析不了：参数是给用户看的原因（含下一步怎么办）。"""


def sniff(data: bytes) -> str:
    """按文件头判断真实容器：ole / zip / pdf / rtf / html / mhtml，认不出返回空串。
    HTML 类只在「像网页」时才认——纯文本文件以 < 开头的情况交给扩展名分支。"""
    if data[:8] == OLE_MAGIC:
        return "ole"
    if data[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        return "zip"
    if b"%PDF-" in data[:1024]:
        return "pdf"
    if data[:5] == b"{\\rtf":
        return "rtf"
    head = data[:4096].lstrip().lower()
    if head.startswith((b"<!doctype html", b"<html")) or b"<html" in head:
        return "html"
    if b"mime-version:" in head and b"multipart" in head:
        return "mhtml"
    return ""


# 子模块要用上面定义的 FormatError，故在其后导入（E402）
from .ole import CompoundFile, doc_text, ole_kind, ppt_text      # noqa: E402
from .xls import xls_sheets                                            # noqa: E402
from .rtf import rtf_text                                              # noqa: E402
from .html import html_text                                            # noqa: E402
from .odf import odf_blocks, zip_doc_kind                              # noqa: E402

__all__ = ["FormatError", "OLE_MAGIC", "CompoundFile", "doc_text", "ole_kind", "ppt_text",
           "xls_sheets", "rtf_text", "html_text", "odf_blocks", "zip_doc_kind", "sniff"]
