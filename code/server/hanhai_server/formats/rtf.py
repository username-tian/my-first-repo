# -*- coding: utf-8 -*-
"""RTF（富文本格式）→ 纯文本。只认文字：段落/换行/制表/单元格，\\'hh 与 \\uN 转义，
按 \\ansicpg 的代码页解码中文（GBK 两个字节拼一个汉字）。字体表、颜色表、样式表、
图片、对象、页眉页脚、域代码等「目的地」整组丢弃——它们里面有大量字面参数
（字号、颜色值、属性名），不丢就成了垃圾文字。"""
import re

from . import FormatError

# 依次：控制字(可带数字参数，后随一个空格定界) | \'hh | 控制符 | 花括号 | 文字
_RTX = re.compile(r"\\([a-zA-Z]+)(-?\d+)? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|([^\\{}]+)")
_SKIP = frozenset("""fonttbl colortbl stylesheet info pict object objdata objclass listtable
    listoverridetable listtext listpicture rsidtbl generator datastore themedata colorschememapping
    latentstyles xmlnstable mmathpr pgdsctbl annotation footnote aftn header headerl headerr headerf
    footer footerl footerr footerf sp sn sv nesttableprops shppict pntext userprops""".split())
_EAT = frozenset("bkmkstart bkmkend atnid atnauthor".split())   # 其后一个词是名字/标识，不是正文
_BINLEN = re.compile(r"\s*(\d+)")        # \bin 的字节数：\bin123 与 \bin 123 两种写法都有
_SYMBOL = {"par": "\n", "line": "\n", "sect": "\n", "page": "\n\n", "row": "\n", "tab": "\t",
           "cell": " | ", "nestcell": " | ", "emdash": "\u2014", "endash": "\u2013",
           "lquote": "\u2018", "rquote": "\u2019", "ldblquote": "\u201c", "rdblquote": "\u201d",
           "bullet": "\u2022", "~": "\xa0", "_": "\xa0", "{": "{", "}": "}", "\\": "\\"}
_CP = {"936": "gbk", "950": "big5", "932": "cp932", "949": "cp949", "1252": "cp1252", "65001": "utf-8"}


def _codepage(data: bytes) -> str:
    m = re.search(rb"\\ansicpg(\d+)", data[:65536])
    num = m.group(1).decode() if m else "1252"
    cp = _CP.get(num, "cp" + num)
    try:
        "".encode(cp)
    except LookupError:
        cp = "cp1252"
    return cp


def _skip_bin(s: str, pos: int, param) -> int:
    """\\binN 之后紧跟着 N 字节二进制：返回跳过后的位置。长度非法按 0。"""
    if param is None:
        m = _BINLEN.match(s, pos)
        if not m:
            return pos
        param, pos = m.group(1), m.end()
    try:
        return min(len(s), pos + max(0, int(param)))
    except ValueError:
        return pos


def rtf_text(data: bytes) -> str:
    if not data[:16].lstrip().startswith(b"{"):
        raise FormatError("不是有效的 RTF 文件（文件可能已损坏）")
    s = data.decode("latin-1")           # 1 字节 = 1 字符：定位控制字与花括号不受代码页影响
    cp = _codepage(data)
    out: list[str] = []
    pend = bytearray()                   # \'hh 累积的原始字节：多字节代码页凑齐再解码

    def flush() -> None:
        if pend:
            out.append(pend.decode(cp, "replace"))
            pend.clear()

    stack: list[int] = []                # 每进一层 { 记住当时的 \ucN（出了组要还原）
    depth = skipchars = skip_to = instr = eat = 0
    ucskip = 1                           # \ucN 的规范默认值就是 1：多数文件根本不写 \uc
    pos, n = 0, len(s)
    while pos < n:
        m = _RTX.match(s, pos)
        if not m:                        # 落单的反斜杠或不完整转义：当普通字符
            pos += 1
            continue
        pos = m.end()
        word, param, hexb, sym, brace, text = m.groups()
        if brace == "{":
            depth += 1
            stack.append(ucskip)
            continue
        if brace == "}":
            if depth <= skip_to:
                skip_to = 0              # 被丢弃的组到此结束
            if depth <= instr:
                instr = 0                # 域代码没等到 \fldrslt 就随组结束
            ucskip = stack.pop() if stack else 1
            depth -= 1
            continue
        if skip_to:                      # 丢弃态：只跟 \\bin，防二进制里的括号骗过深度
            if word == "bin":
                pos = _skip_bin(s, pos, param)
            continue
        if word:
            if word == "bin":            # 二进制数据：整段跳过
                pos = _skip_bin(s, pos, param)
            elif word == "u" and param is not None:
                flush()
                code = int(param)
                out.append(chr(code + 65536 if code < 0 else code & 0xFFFF))
                skipchars = ucskip      # 其后 ucskip 个字节是旧式回退写法，丢
            elif word == "uc" and param is not None:
                ucskip = max(0, int(param))
            elif word in _SYMBOL:
                flush()
                out.append(_SYMBOL[word])
            elif word in _SKIP:
                flush()
                skip_to = depth         # 本组其余部分整组丢弃
            elif word == "fldinst":
                flush()
                instr = depth           # 域代码：丢到 \fldrslt 或本组结束
            elif word == "fldrslt":
                flush()
                instr = 0
            elif word in _EAT:
                eat = 1
            # 其余控制字是排版属性（字号、缩进、语言…），直接忽略。不搞「不认识的字后面跟
            # 花括号就整组丢弃」——像 \footery720{\header…} 这种「属性 + 相邻的组」会把
            # 正文整段吞掉；不认识的目的地靠 \* 前缀与上面的清单兜住
            continue
        if instr:
            continue
        if hexb is not None:
            if skipchars:
                skipchars -= 1
            else:
                pend.append(int(hexb, 16))
        elif sym is not None:
            if sym in "~_":
                flush()
                out.append("\xa0")
            elif sym in "{}\\":
                flush()
                out.append(sym)
            elif sym == "*":            # 可选目的地（\*\xxx）：整组丢弃
                flush()
                skip_to = depth
        elif text is not None:
            if eat:
                eat = 0
            else:
                text = text.replace("\r", "").replace("\n", "")    # 文件里的换行不是正文
                if skipchars:
                    cut = min(len(text), skipchars)
                    skipchars -= cut
                    text = text[cut:]
                for k, ch in enumerate(text):      # 未转义的高位字节按代码页累积
                    if ord(ch) < 128:
                        flush()
                        out.append(ch)
                    else:
                        pend.append(ord(ch))
    flush()
    text = "".join(out)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r" \|\s*\n", "\n", text)         # 表格行尾多余的单元格分隔符
    return re.sub(r"\n{3,}", "\n\n", text).strip()
