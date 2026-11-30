# -*- coding: utf-8 -*-
"""OLE 复合文档（MS-CFB）只读 + Word 97-2003（.doc，MS-DOC 片段表）与 PowerPoint 97-2003
（.ppt，MS-PPT 记录流）的文本提取。Excel（BIFF）体量大，单独在 xls.py。"""
import re
import struct

from . import FormatError

_END = 0xFFFFFFFE            # 扇区链结束标记（≥ 此值的都是链表特殊标记）
# cp1252 里与 Latin-1 不同的 27 个码位（压缩片单字节解码用；5 个未定义码位按原值保留）
_CP1252 = str.maketrans({b: bytes((b,)).decode("cp1252") for b in range(0x80, 0xA0)
                         if b not in (0x81, 0x8D, 0x8F, 0x90, 0x9D)})


def _u16(buf: bytes, off: int) -> int:
    return struct.unpack_from("<H", buf, off)[0]


def _u32(buf: bytes, off: int) -> int:
    return struct.unpack_from("<I", buf, off)[0]


class CompoundFile:
    """OLE2 复合文档的最小只读实现：DIFAT/FAT/目录/迷你流，只做「按流名取流」。"""

    def __init__(self, data: bytes):
        if len(data) < 512 or data[:8] != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            raise FormatError("文件头不是有效的 Office 复合文档（文件可能已损坏）")
        self._d = data
        shift = _u16(data, 30)
        if not 7 <= shift <= 12:
            raise FormatError("Office 复合文档的扇区大小异常（文件可能已损坏）")
        self._shift = shift
        self.mini_cut = _u32(data, 56) or 4096          # 小于此长度的流放在迷你流里
        difat = list(struct.unpack_from("<109I", data, 76))
        sid, left = _u32(data, 68), min(_u32(data, 72), 65536)
        per = (1 << shift) // 4 - 1
        while sid < _END and left > 0:                  # FAT 扇区超过 109 个的大文件才有 DIFAT 扇区链
            vals = self._ints(self._sector(sid))
            if len(vals) <= per:
                break
            difat += vals[:per]
            sid, left = vals[per], left - 1
        fat: list[int] = []
        for fs in difat[:_u32(data, 44)]:
            if fs < _END:
                fat += self._ints(self._sector(fs))
        self._fat = fat
        self._mfat: list[int] = []
        for s in self._chain(_u32(data, 60), fat):
            self._mfat += self._ints(self._sector(s))
        directory = b"".join(self._sector(s) for s in self._chain(_u32(data, 48), fat))
        self.streams: dict[str, tuple[int, int, int]] = {}       # 流名 → (对象类型, 起始扇区, 长度)
        root = (0, 0)
        for off in range(0, len(directory) - 127, 128):
            e = directory[off:off + 128]
            nlen, typ = _u16(e, 64), e[66]
            if typ == 0 or not 2 <= nlen <= 64:
                continue
            start, size = struct.unpack_from("<II", e, 116)
            self.streams[e[:nlen - 2].decode("utf-16-le", "replace")] = (typ, start, size)
            if typ == 5:                                # 根目录项：其流即迷你流容器
                root = (start, size)
        self._mini = self._read_chain(*root)

    def _sector(self, sid: int) -> bytes:
        off = (sid + 1) << self._shift
        return self._d[off:off + (1 << self._shift)]

    @staticmethod
    def _ints(sec: bytes) -> list[int]:
        return list(struct.unpack(f"<{len(sec) // 4}I", sec[:len(sec) // 4 * 4]))

    def _chain(self, sid: int, table: list[int]):
        """沿 FAT 走扇区链；防环（坏文件）——同一扇区只走一次。"""
        seen: set[int] = set()
        while sid < _END and sid < len(table) and sid not in seen:
            seen.add(sid)
            yield sid
            sid = table[sid]

    def _read_chain(self, start: int, size: int) -> bytes:
        out = bytearray()
        for s in self._chain(start, self._fat):
            if len(out) >= size:
                break
            out += self._sector(s)
        return bytes(out[:size])

    def stream(self, name: str) -> bytes:
        if name not in self.streams:
            raise FormatError(f"文档结构异常：缺少「{name}」数据流（文件可能已损坏）")
        _typ, start, size = self.streams[name]
        if size <= 0:
            return b""
        if size >= self.mini_cut:
            return self._read_chain(start, size)
        out = bytearray()                               # 短流：迷你扇区（64 字节）
        for s in self._chain(start, self._mfat):
            if len(out) >= size:
                break
            out += self._mini[s * 64:(s + 1) * 64]
        return bytes(out[:size])


def ole_kind(ole: CompoundFile) -> str:
    """按流名判断 OLE 容器里装的是哪种文档：doc / xls / ppt，认不出返回空串。"""
    s = ole.streams
    if "WordDocument" in s:
        return "doc"
    if "Workbook" in s or "Book" in s:
        return "xls"
    if "PowerPoint Document" in s:
        return "ppt"
    return ""


# ---------- Word 97-2003（.doc）----------
def doc_text(ole: CompoundFile) -> str:
    """正文按「片段表」取：FIB 给出 Table 流里的 CLX，逐片判断单字节压缩还是 UTF-16。
    取正文、脚注、批注、尾注；页眉页脚单独取（奇偶页各存一份会重复，按段落去重）。"""
    wd = ole.stream("WordDocument")
    if len(wd) < 0x1AA or _u16(wd, 0) != 0xA5EC:
        raise FormatError("Word 文档结构不完整（文件可能已损坏）")
    flags = _u16(wd, 10)
    if _u16(wd, 2) < 193:
        raise FormatError("Word 6.0/95 格式的老文档读不了：请用 Word 或 WPS 打开后另存为 .docx 再上传")
    if flags & 0x8100 or _u32(wd, 14):                  # fEncrypted / fObfuscated / lKey
        raise FormatError("Word 文档带密码保护，读不出内容：请解除密码后再上传")
    table = ole.stream("1Table" if flags & 0x0200 else "0Table")
    fc_clx, lcb_clx = struct.unpack_from("<II", wd, 0x01A2)
    if not lcb_clx or fc_clx + lcb_clx > len(table):
        raise FormatError("Word 文档结构异常：找不到正文索引（文件可能已损坏）")
    # 各子文档字数，顺序即正文流里的排列：正文 | 脚注 | 页眉页脚 | 宏 | 批注 | 尾注 | 文本框…
    ccp = struct.unpack_from("<8I", wd, 0x4C)
    limit = sum(ccp[:6])                # 文本框子文档不要：图形对象里全是重复占位文字
    clx = table[fc_clx:fc_clx + lcb_clx]
    i = 0
    while i + 3 <= len(clx) and clx[i] == 1:           # Prc：属性修正块，跳过
        i += 3 + _u16(clx, i + 1)
    if i + 5 > len(clx) or clx[i] != 2:
        raise FormatError("Word 文档结构异常：片段表缺失（文件可能已损坏）")
    plc = clx[i + 5:i + 5 + _u32(clx, i + 1)]
    n = (len(plc) - 4) // 12
    if n <= 0:
        raise FormatError("Word 文档结构异常：片段表为空（文件可能已损坏）")
    cps = struct.unpack_from(f"<{n + 1}I", plc, 0)
    parts: list[str] = []
    for k in range(n):
        if cps[k] >= limit:
            break
        ncp = min(cps[k + 1], limit) - cps[k]
        fc = _u32(plc, 4 * (n + 1) + 8 * k + 2)
        if fc & 0x40000000:                            # 压缩片：单字节 cp1252，真实偏移要除 2
            off = (fc & 0x3FFFFFFF) // 2
            parts.append(wd[off:off + ncp].decode("latin-1").translate(_CP1252))
        else:                                          # Unicode 片：UTF-16LE
            off = fc & 0x3FFFFFFF
            parts.append(wd[off:off + 2 * ncp].decode("utf-16-le", "replace"))
    raw = "".join(parts)                # 1 个字符 = 1 个 CP，可按下标切子文档
    body_end, hf_end = ccp[0] + ccp[1], ccp[0] + ccp[1] + ccp[2]
    tail = raw[hf_end + ccp[3]:]        # 宏子文档（ccpMcr）不要
    body = _word_chars(raw[:body_end] + tail)
    seen: set[str] = set()              # 页眉页脚：奇偶页/首页各存一份，按段落去重
    hf = []
    for p in _word_chars(raw[body_end:hf_end]).split("\n"):
        if p.strip() and p not in seen:
            seen.add(p)
            hf.append(p)
    return body + ("\n\n" + "\n".join(hf) if hf else "")


def _word_chars(text: str) -> str:
    """正文控制符 → 文本：段落/换行/分页、单元格与行结束符；域只留结果（丢域代码）；
    图片、脚注引用等对象占位符丢弃。"""
    out: list[str] = []
    stack: list[bool] = []         # 域嵌套：每层 True=正在读域代码（丢），False=在读域结果（留）
    for ch in text:
        if ch == "\x13":
            stack.append(True)
        elif ch == "\x14":
            if stack:
                stack[-1] = False
        elif ch == "\x15":
            if stack:
                stack.pop()
        elif True in stack:
            continue
        elif ch in "\r\x0b\x0c":
            out.append("\n")
        elif ch == "\x07":
            out.append("\x07")                       # 单元格结束符，下面统一处理
        elif ch == "\x1e":
            out.append("-")                         # 不间断连字符
        elif ch == "\xa0":
            out.append(" ")
        elif ch >= " " and ch != "\x7f":
            out.append(ch)
    s = "".join(out).replace("\x07\x07", "\n").replace("\x07", " | ")   # 两个相连=表格行结束
    s = re.sub(r"[ \t]+\n", "\n", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


# ---------- PowerPoint 97-2003（.ppt）----------
# 记录头 8 字节：低 4 位 ver（0xF=容器）、高 12 位 instance、类型 2 字节、长度 4 字节。
# MS-PPT 记录与 OfficeArt 绘图记录头同构，一套递归通吃。
_PPT_LIST, _PPT_PERSIST = 0x0FF0, 0x1772       # SlideListWithText / PersistPtrIncrementalBlock
_PPT_PERSIST_ATOM = 0x03F3                     # SlidePersistAtom
_PPT_TEXTBOX = 0xF00D                          # OfficeArtClientTextbox：内部是一段 MS-PPT 记录流
_PPT_TEXT_HDR, _PPT_TEXT_W, _PPT_TEXT_B = 0x0F9F, 0x0FA0, 0x0FA8   # TextHeader / TextChars / TextBytes


def _recs(buf: bytes, start: int, end: int):
    """逐条给出 (ver|instance, 类型, 数据起, 数据长)。ver=低 4 位（0xF=容器），
    instance=高 12 位；记录越界（截断/损坏）即停。"""
    pos = start
    while pos + 8 <= end:
        vi, rt, ln = struct.unpack_from("<HHI", buf, pos)
        if pos + 8 + ln > end:
            break
        yield vi, rt, pos + 8, ln
        pos += 8 + ln


def _paragraphs(raw: str) -> list[str]:
    lines = raw.replace("\x00", "").replace("\x0b", "\n").replace("\r", "\n").split("\n")
    return [p.strip() for p in lines if p.strip()]


def _persist_dir(data: bytes) -> dict[int, int]:
    """持久目录：持久对象 id → 流内偏移。增量存盘会有多个块，后块覆盖前块。
    每条目 = (起始 id 占低 20 位 | 个数占高 12 位) + 依次对应的偏移。"""
    out: dict[int, int] = {}
    for _vi, rt, s, ln in _recs(data, 0, len(data)):
        if rt != _PPT_PERSIST:
            continue
        p = s
        while p + 8 <= s + ln:
            head = _u32(data, p)
            cnt = head >> 20
            if not cnt or p + 4 + 4 * cnt > s + ln:
                break
            for k in range(cnt):
                out[(head & 0xFFFFF) + k] = _u32(data, p + 4 + 4 * k)
            p += 4 + 4 * cnt
    return out


def _slide_lists(data: bytes) -> tuple[list[dict], list[dict]]:
    """Document 容器里的两张页清单：幻灯片（instance 0）与备注页（instance 2），顺序即
    演示顺序（第 k 张备注页对应第 k 张幻灯片）。每项 = {pid: 持久对象 id,
    inline: 清单里内联的文字（老存盘形态才有，一般不在）}。"""
    slides: list[dict] = []
    notes: list[dict] = []
    for _vi, rt, s, ln in _recs(data, 0, len(data)):
        if rt != 0x03E8:                            # Document 容器（流里第一个就是当前文稿）
            continue
        for vi2, lst, s2, ln2 in _recs(data, s, s + ln):
            which = vi2 >> 4
            if lst != _PPT_LIST or which not in (0, 2):
                continue
            cur = None
            for _v3, t, s3, ln3 in _recs(data, s2, s2 + ln2):
                if t == _PPT_PERSIST_ATOM and ln3 >= 20:
                    cur = {"pid": _u32(data, s3) & 0xFFFFF, "inline": []}
                    (slides if which == 0 else notes).append(cur)
                elif cur is not None and t in (_PPT_TEXT_W, _PPT_TEXT_B):
                    cur["inline"] += _paragraphs(data[s3:s3 + ln3].decode(
                        "utf-16-le" if t == _PPT_TEXT_W else "latin-1", "replace"))
        break
    return slides, notes


def _textboxes_text(data: bytes, off: int, notes_page: bool = False) -> list[str]:
    """持久对象（Slide/Notes 容器）里的全部文本框文字 → 段落列表：递归进所有容器记录，
    取 ClientTextbox（内部是一段 MS-PPT 记录流：TextHeaderAtom 给文本类型——0 标题、
    1 正文、2 备注、4 其它、5–7 页眉日期页脚页码——其后 TextChars/TextBytes 是正文；
    超 255 字时先单字节后 UTF-16 分段给）。备注页上还有页码等占位符，只要备注正文。"""
    paras: list[str] = []
    _vi, _rt, ln = struct.unpack_from("<HHI", data, off)
    end = min(off + 8 + ln, len(data))

    def walk(s: int, e: int, depth: int) -> None:
        for vi, t, rs, rl in _recs(data, s, e):
            if t == _PPT_TEXTBOX:
                buf: list[str] = []
                ttype = 4
                for _v2, t2, rs2, rl2 in _recs(data, rs, rs + rl):
                    if t2 == _PPT_TEXT_HDR and rl2 >= 4:
                        ttype = _u32(data, rs2)
                    elif t2 in (_PPT_TEXT_W, _PPT_TEXT_B):
                        buf.append(data[rs2:rs2 + rl2].decode(
                            "utf-16-le" if t2 == _PPT_TEXT_W else "latin-1", "replace"))
                if not notes_page or ttype == 2:
                    paras.extend(_paragraphs("".join(buf)))
            elif vi & 0x0F == 0x0F and rl and depth < 8:
                walk(rs, min(rs + rl, e), depth + 1)

    walk(off + 8, end, 0)
    return paras


def _ppt_slides(data: bytes) -> list[tuple[list[str], str]]:
    """返回 [(该页文字段落, 该页备注)]。页序以 SlideListWithText 为准；逐页经持久目录
    找到 Slide/Notes 容器后取文本框。清单缺失的存盘形态回落到流里的 Slide 容器顺序。"""
    slides, notes = _slide_lists(data)
    directory = _persist_dir(data)

    def texts_of(item: dict, notes_page: bool = False) -> list[str]:
        off = directory.get(item["pid"])
        got = _textboxes_text(data, off, notes_page) if off is not None else []
        return got or item["inline"]

    out = []
    for k, sl in enumerate(slides):
        note = "\n".join(texts_of(notes[k], True)) if k < len(notes) else ""
        out.append((texts_of(sl), note))
    if out:
        return out
    for _vi, rt, s, ln in _recs(data, 0, len(data)):
        if rt == 0x03EE:                             # Slide 容器
            out.append((_textboxes_text(data, s - 8), ""))
        elif rt == 0x03F0 and out:                   # Notes 容器：跟在对应幻灯片后面
            out[-1] = (out[-1][0], "\n".join(_textboxes_text(data, s - 8, True)))
    return out


def ppt_text(ole: CompoundFile) -> str:
    slides = _ppt_slides(ole.stream("PowerPoint Document"))
    out = []
    for i, (texts, notes) in enumerate(slides, 1):
        body = "\n".join(texts)
        if body or notes:
            out.append(f"【第{i}页】\n" + body + (f"\n（备注）{notes}" if notes else ""))
    return "\n\n".join(out)
