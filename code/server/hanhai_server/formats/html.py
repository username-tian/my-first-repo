# -*- coding: utf-8 -*-
"""HTML / MHTML → 纯文本。业务系统「导出 Word 文档」大量其实是网页（扩展名 .doc，
内容是 HTML 或 MHTML 单文件网页）——按扩展名走 Word 解析必失败，所以 textproc 先看
文件头。块级标签断行、表格单元格用「 | 」分隔；script/style/head 整段丢弃；
MHTML 取出其中的 HTML 部件再解析。"""
import email
import email.policy
import re
from html.parser import HTMLParser

from . import FormatError

_BLOCK = frozenset("""address article aside blockquote caption dd details dialog div dl dt fieldset
    figcaption figure footer form h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre section summary
    table thead tbody tfoot tr ul""".split())
_SKIP = frozenset({"script", "style", "head", "template", "noscript", "svg", "iframe", "select", "object"})
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_WS = re.compile(r"[ \t\r\n\f\u00a0]+")


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0                   # >0：在 script/style/head 里面
        self.stack: list[bool] = []     # 每层标签是否开启了跳过（配对闭合时还原）
        self.in_title = False

    def _nl(self) -> None:
        if self.out and not self.out[-1].endswith("\n"):
            self.out.append("\n")

    def handle_starttag(self, tag, attrs):
        if tag in _VOID:
            if tag == "br" and not self.skip:
                self._nl()
            return
        self.stack.append(tag in _SKIP)  # 本标签自己是否开启了跳过（配对闭合时还原）
        if tag in _SKIP:
            self.skip += 1
        if self.skip:
            return
        if tag == "title":
            self.in_title = True
            self._nl()
        if tag in _BLOCK:
            self._nl()
        elif tag in ("td", "th"):
            line = "".join(self.out).rpartition("\n")[2]
            if line.strip():
                self.out.append(" | ")   # 同一行的下一个单元格

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        if self.stack and self.stack.pop():
            self.skip -= 1
        if tag == "title":
            self.in_title = False
        if self.skip:
            return
        if tag in _BLOCK or tag == "title":
            self._nl()

    def handle_data(self, data):
        if self.skip or not data:
            return
        text = _WS.sub(" ", data)
        if text.strip() or self.in_title:
            self.out.append(text)


def _decode(data: bytes) -> str:
    """网页编码：BOM 优先，再看 meta charset，然后 UTF-8 严格，回落 GBK。"""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    m = re.search(rb"""charset\s*=\s*["']?\s*([a-zA-Z0-9_\-]+)""", data[:4096], re.I)
    for enc in ([m.group(1).decode("ascii", "replace")] if m else []) + ["utf-8"]:
        try:
            return data.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("gbk", "replace")


def html_text(data: bytes) -> str:
    head = data[:1024].lstrip().lower()
    if head.startswith(b"mime-version:") or (b"content-type:" in head and b"multipart" in data[:4096]):
        try:                              # MHTML：只取 text/html 部件的原始字节，编码仍交给 _decode 判
            parts = [p.get_payload(decode=True) or b"" for p in email.message_from_bytes(
                data, policy=email.policy.default).walk() if p.get_content_type() == "text/html"]
        except Exception:
            parts = []
        if not parts:
            raise FormatError("网页归档（MHTML）里没有找到正文")
        data = b"\n".join(parts)
    parser = _Text()
    parser.feed(_decode(data))
    parser.close()
    text = "".join(parser.out)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r" \|\s*\n", "\n", text)         # 表格行尾多余的单元格分隔符
    return re.sub(r"\n{3,}", "\n\n", text).strip()
