# -*- coding: utf-8 -*-
"""Excel 97-2003 工作簿（.xls，MS-XLS BIFF8）的文本提取：共享字符串表 + 单元格记录 →
「[(表名, 行列表)]」。只读单元格已有的值（数字/日期/布尔/公式缓存值/错误码），不算公式。
日期靠单元格格式的日期判定（内置日期格式号 + 自定义格式串）——否则 Excel 里的日期
读出来是一串序列数（45123），进知识库就是错数据。"""
import datetime
import re
import struct

from . import FormatError

_BOF, _EOF, _FILEPASS, _DATEMODE, _COUNTRY = 0x0809, 0x000A, 0x002F, 0x0022, 0x008C
_BOUNDSHEET, _SST, _CONTINUE, _XF, _FORMAT = 0x0085, 0x00FC, 0x003C, 0x00E0, 0x041E
_SST_CELL, _LABEL, _NUMBER, _BOOLERR = 0x00FD, 0x0204, 0x0203, 0x0205
_FORMULA, _STRING, _RK, _MULRK = 0x0006, 0x0207, 0x027E, 0x00BD
_DATE_FMTS = frozenset(range(14, 23)) | {45, 46, 47}     # 各语言通用的内置日期/时间格式号
_CN_COUNTRIES = frozenset({86, 852, 853, 886})            # 中国大陆/香港/澳门/台湾
_ERRORS = {0x00: "#NULL!", 0x07: "#DIV/0!", 0x0F: "#VALUE!", 0x17: "#REF!",
           0x1D: "#NAME?", 0x24: "#NUM!", 0x2A: "#N/A"}
_MAX_ROWS, _MAX_COLS = 2001, 512                          # 与 xlsx 路径的 2001 行封顶同口径


def _u16(buf: bytes, off: int) -> int:
    return struct.unpack_from("<H", buf, off)[0]


def _u32(buf: bytes, off: int) -> int:
    return struct.unpack_from("<I", buf, off)[0]


def _records(data: bytes):
    """BIFF 记录流：逐条给出 (记录偏移, 类型, 数据)。越界（截断/损坏）即停。"""
    pos = 0
    while pos + 4 <= len(data):
        rt, ln = struct.unpack_from("<HH", data, pos)
        if pos + 4 + ln > len(data):
            break
        yield pos, rt, data[pos + 4:pos + 4 + ln]
        pos += 4 + ln


def _biff_str(pl: bytes, off: int) -> str:
    """定长字符串（XLUnicodeString）：字符数(2) + 高字节标志(1) + 字符。"""
    cch, wide = _u16(pl, off), pl[off + 2] & 1
    raw = pl[off + 3:off + 3 + cch * (2 if wide else 1)]
    return raw.decode("utf-16-le" if wide else "latin-1", "replace")


class _SstCursor:
    """共享字符串表的游标。字符串可能跨 CONTINUE 记录：**字符数据**续到下一记录时，
    新记录首字节是编码标志（0 单字节 / 1 UTF-16）；富文本串与扩展块续过去时没有标志。"""

    def __init__(self, chunks: list[bytes]):
        self.c, self.i, self.p = chunks, 0, 0

    def _left(self) -> int:
        return len(self.c[self.i]) - self.p

    def _next(self) -> bool:
        self.i, self.p = self.i + 1, 0
        return self.i < len(self.c)

    def read(self, n: int) -> bytes:
        """定长字段：直接跨记录续读。"""
        out = bytearray()
        while n > 0:
            if self._left() == 0 and not self._next():
                break
            take = min(n, self._left())
            out += self.c[self.i][self.p:self.p + take]
            self.p, n = self.p + take, n - take
        return bytes(out)

    def chars(self, cch: int, wide: bool) -> str:
        out: list[str] = []
        while cch > 0:
            if self._left() == 0:
                if not self._next():
                    break
                wide = self.c[self.i][self.p] == 1      # 续接的字符数据：首字节是编码标志
                self.p = 1
            width = 2 if wide else 1
            take = min(cch, self._left() // width)
            if not take:
                break
            raw = self.c[self.i][self.p:self.p + take * width]
            self.p, cch = self.p + take * width, cch - take
            out.append(raw.decode("utf-16-le" if wide else "latin-1", "replace"))
        return "".join(out)


def _parse_sst(chunks: list[bytes]) -> list[str]:
    cur = _SstCursor(chunks)
    total, unique = struct.unpack("<II", cur.read(8))
    out: list[str] = []
    for _ in range(min(unique, total or unique)):
        head = cur.read(3)
        if len(head) < 3:
            break
        cch, flags = struct.unpack_from("<HB", head, 0)
        run = _u16(cur.read(2), 0) if flags & 0x08 else 0          # 富文本：格式串字节数
        ext = _u32(cur.read(4), 0) if flags & 0x04 else 0          # 扩展块字节数
        out.append(cur.chars(cch, bool(flags & 0x01)))
        cur.read(run * 4 + ext)
    return out


def _rk(rk: int) -> float:
    """RK 编码：整数只存高 30 位；浮点只存 double 的高 32 位（低 32 位为 0）；末位 ×0.01。"""
    if rk & 0x02:
        v = rk >> 2
        if rk & 0x80000000:
            v -= 1 << 30
    else:
        v = struct.unpack("<d", struct.pack("<II", 0, rk & 0xFFFFFFFC))[0]
    return v / 100 if rk & 0x01 else float(v)


def _num_str(v: float) -> str:
    if v != v:
        return ""
    if abs(v - round(v)) < 1e-9 * max(1.0, abs(v)):
        return str(int(round(v)))
    return f"{v:.12g}"


def _date_str(v: float, mode1904: bool) -> str:
    if not mode1904 and v < 61:          # 1900 日期系统的闰年 bug：60 号是不存在的 1900-02-29
        v += 1
    try:
        base = datetime.datetime(1904, 1, 1) if mode1904 else datetime.datetime(1899, 12, 30)
        return str(base + datetime.timedelta(days=v))      # 与 xlsx 路径（datetime）同口径
    except (OverflowError, ValueError, OSError):
        return _num_str(v)


def _is_date_fmt(fmt: str) -> bool:
    """自定义格式串像不像日期：去掉引号字面量与方括号段，只看正数节里的 y/m/d/h/s。"""
    s = re.sub(r'"[^"]*"', "", fmt)
    s = re.sub(r"\[[^\]]*\]", "", s).split(";")[0]
    return bool(re.search(r"[yYmMdDhHsS]", s)) and "General" not in s


def xls_sheets(ole) -> list[tuple[str, list[list[str]]]]:
    """工作簿 → [(表名, 行列表)]，按标签顺序；空表与图表页不要。"""
    name = "Workbook" if "Workbook" in ole.streams else "Book" if "Book" in ole.streams else ""
    if not name:
        raise FormatError("不是可识别的 Excel 工作簿（文件可能已损坏）")
    recs = list(_records(ole.stream(name)))
    xf_fmt: dict[int, int] = {}         # XF 序号 → 数字格式号（XF 记录按序号依次出现）
    custom: dict[int, str] = {}         # 自定义数字格式号 → 格式串
    sst: list[str] = []
    order: list[tuple[int, str, int]] = []                       # (子流偏移, 表名, 表类型)
    sheets: dict[int, dict[int, dict[int, tuple[str, int]]]] = {}  # 子流偏移 → 行 → 列 → (值, XF)
    date1904, cn = False, False
    stack: list = []                   # 嵌套子流（表内嵌图表等）：EOF 后回到外层
    cur, pending = None, None          # pending：等下一条 STRING 记录补值的公式单元格

    def put(cells: dict, r: int, c: int, val: str, xf: int) -> None:
        cells.setdefault(r, {})[c] = (val, xf)

    def is_date(xf: int) -> bool:
        f = xf_fmt.get(xf, 0)
        if f in _DATE_FMTS or (cn and (27 <= f <= 36 or 50 <= f <= 58)):
            return True                 # 27–36/50–58 是随语言的内置号，中文环境下是日期
        return f >= 164 and _is_date_fmt(custom.get(f, ""))

    def num(v: float, xf: int) -> str:
        return _date_str(v, date1904) if is_date(xf) else _num_str(v)

    i = 0
    while i < len(recs):
        pos, rt, pl = recs[i]
        i += 1
        if rt == _SST:
            chunks = [pl]
            while i < len(recs) and recs[i][1] == _CONTINUE:      # 紧随其后的 CONTINUE 属于同一张表
                chunks.append(recs[i][2])
                i += 1
            sst = _parse_sst(chunks)
            continue
        if rt == _BOF:
            ver, dt = struct.unpack_from("<HH", pl, 0) if len(pl) >= 4 else (0x0600, 0)
            if ver != 0x0600:
                raise FormatError("Excel 5.0/95 格式的老工作簿读不了：请另存为 .xlsx 或 97-2003 格式再上传")
            stack.append(cur)
            cur = "globals" if dt == 0x0005 else pos if dt in (0x0010, 0x0040) else None
            pending = None
            continue
        if rt == _EOF:
            cur, pending = (stack.pop() if stack else None), None
            continue
        if cur == "globals":
            if rt == _FILEPASS:
                raise FormatError("工作簿带密码保护，读不出内容：请解除密码后再上传")
            if rt == _BOUNDSHEET and len(pl) >= 8:
                cch, fl = pl[6], pl[7]              # 偏移(4) grbit(1) 保留(1) 字符数(1) 标志(1)
                raw = pl[8:8 + (cch | ((fl >> 2 & 3) << 8)) * (2 if fl & 1 else 1)]
                order.append((_u32(pl, 0), raw.decode("utf-16-le" if fl & 1 else "latin-1", "replace"), pl[4] & 0x0F))
            elif rt == _XF and len(pl) >= 4:
                xf_fmt[len(xf_fmt)] = _u16(pl, 2)
            elif rt == _FORMAT and len(pl) >= 5:
                custom[_u16(pl, 0)] = _biff_str(pl, 2)
            elif rt == _DATEMODE and len(pl) >= 2:
                date1904 = _u16(pl, 0) == 1
            elif rt == _COUNTRY and len(pl) >= 4:
                cn = _u16(pl, 0) in _CN_COUNTRIES or _u16(pl, 2) in _CN_COUNTRIES
            continue
        if cur is None:
            continue
        cells = sheets.setdefault(cur, {})
        try:
            if rt == _SST_CELL and len(pl) >= 10:
                r, c, xf, idx = struct.unpack_from("<HHHI", pl, 0)
                put(cells, r, c, sst[idx] if idx < len(sst) else "", xf)
            elif rt == _LABEL and len(pl) >= 9:
                r, c, xf = struct.unpack_from("<HHH", pl, 0)
                put(cells, r, c, _biff_str(pl, 6), xf)
            elif rt == _NUMBER and len(pl) >= 14:
                r, c, xf = struct.unpack_from("<HHH", pl, 0)
                put(cells, r, c, num(struct.unpack_from("<d", pl, 6)[0], xf), xf)
            elif rt == _RK and len(pl) >= 10:
                r, c, xf = struct.unpack_from("<HHH", pl, 0)
                put(cells, r, c, num(_rk(_u32(pl, 6)), xf), xf)
            elif rt == _MULRK and len(pl) >= 6:
                r, c0 = struct.unpack_from("<HH", pl, 0)
                for k, off in enumerate(range(4, len(pl) - 2, 6)):
                    put(cells, r, c0 + k, num(_rk(_u32(pl, off + 2)), _u16(pl, off)), _u16(pl, off))
            elif rt == _FORMULA and len(pl) >= 14:
                r, c, xf = struct.unpack_from("<HHH", pl, 0)
                res = pl[6:14]              # 公式的缓存值：末两字节 FF FF 表示特殊类型
                pending = None
                if res[6:8] == b"\xff\xff":
                    kind = res[0]
                    if kind == 0:
                        pending = (r, c, xf)          # 字符串结果在下一条 STRING 记录里
                    elif kind == 1:
                        put(cells, r, c, "FALSE" if res[2] == 0 else "TRUE", xf)
                    elif kind == 2:
                        put(cells, r, c, _ERRORS.get(res[2], "#ERR"), xf)
                    else:
                        put(cells, r, c, "", xf)
                else:
                    put(cells, r, c, num(struct.unpack_from("<d", res, 0)[0], xf), xf)
            elif rt == _STRING and pending is not None and len(pl) >= 3:
                put(cells, pending[0], pending[1], _biff_str(pl, 0), pending[2])
                pending = None
            elif rt == _BOOLERR and len(pl) >= 8:
                r, c, xf = struct.unpack_from("<HHH", pl, 0)
                put(cells, r, c, _ERRORS.get(pl[6], "#ERR") if pl[7] else ("FALSE" if pl[6] == 0 else "TRUE"), xf)
        except (struct.error, IndexError):
            continue                        # 单条记录损坏不影响其余单元格
    out: list[tuple[str, list[list[str]]]] = []
    for pos, title, typ in order:
        cells = sheets.get(pos)
        if typ != 0 or not cells:           # 图表页/Visual Basic 页/空表没有单元格
            continue
        rows = [[cells[r].get(c, ("", 0))[0] for c in range(min(_MAX_COLS, max(cells[r]) + 1))]
                for r in sorted(cells)[:_MAX_ROWS]]
        if any(any(row) for row in rows):
            out.append((title, rows))
    return out
