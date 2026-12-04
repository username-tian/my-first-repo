# -*- coding: utf-8 -*-
"""Excel 公式的确定性检算（契约 §3.1 / §4）：引用合法性 + 一个够用的小算式器。

- 版面约定：第 1 行标题、第 2 行表头、数据从第 3 行起（FIRST_DATA_ROW），合计行紧接在数据之后。
- 占位符：模型写公式时用 {row} / {col:列键} / {first} / {last} / {totalrow} / {total:表名.列键} / {sum:表名.列键}
  代替自己数行号列号，resolve_formula() 在成稿前把它们换成真实单元格地址；成稿规格里的公式是普通的 A1 写法。
- parse_refs()：把公式里的单元格 / 区域引用摘出来（简单解析：去掉字符串字面量后按正则找 A1、A1:B2、表名!A1）。
- evaluate()：支持 + - * / ^、括号、比较、SUM / AVERAGE / MIN / MAX / ROUND / ABS / IF / COUNT 与单元格、区域，
  够核对合计与同比这类常见公式。算不了（别的函数……）返回原因、不算错误；算得出但有毛病（除零、拿文字或
  空格做算术、循环引用、引用不存在的表）返回毛病清单。

纯标准库，不依赖 openpyxl：审校在服务进程里跑，版式引擎在沙箱子进程里跑，两边都用得上。"""
from __future__ import annotations

import re
from typing import Any

__all__ = ["FIRST_DATA_ROW", "col_letter", "col_index", "resolve_formula", "parse_refs", "evaluate", "check_formula",
           "build_book", "is_formula", "PLACEHOLDER"]

FIRST_DATA_ROW = 3
PLACEHOLDER = re.compile(r"\{([a-z]+)(?::([^{}:.]+)(?:\.([A-Za-z0-9_]+))?)?\}")
_STR = re.compile(r'"(?:[^"]|"")*"')
_REF = re.compile(r"(?<![A-Za-z0-9_.!])"
                  r"(?:(?:'((?:[^']|'')+)'|([^\s!'()+\-*/^,%<>=&]+))!)?"
                  r"(\$?[A-Za-z]{1,3}\$?\d{1,6})"
                  r"(?::(\$?[A-Za-z]{1,3}\$?\d{1,6}))?"
                  r"(?![A-Za-z0-9_(])")
_NUM = re.compile(r"\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")
_FUNC = {"SUM", "AVERAGE", "MIN", "MAX", "ROUND", "ABS", "IF", "COUNT", "IFERROR"}


class _Unsupported(Exception):
    """检算不了的写法（不是错误）。"""


class _Fault(Exception):
    """公式本身有毛病。"""


def is_formula(v) -> bool:
    return isinstance(v, str) and v.startswith("=") and len(v) > 1


def col_letter(n: int) -> str:
    """列号（1 = A）→ 列字母。"""
    s = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def col_index(letters: str) -> int:
    n = 0
    for ch in str(letters).strip().upper():
        n = n * 26 + (ord(ch) - 64)
    return n


def _split_addr(s: str) -> tuple[int, int]:
    """A1 / $B$2 → (列号, 行号)。"""
    s = str(s).replace("$", "")
    letters = s.rstrip("0123456789")
    return col_index(letters), int(s[len(letters):])


def parse_refs(formula: str) -> list[tuple[str | None, int, int, int | None, int | None]]:
    """公式里的引用 → [(表名 | None, 列, 行, 列2 | None, 行2 | None), …]（字符串字面量里的不算）。
    没换掉的占位符（{col:q1}{row}）也不算：那不是单元格地址，由 evaluate 单独点名。"""
    out = []
    text = PLACEHOLDER.sub("", _STR.sub('""', str(formula or "")))
    for m in _REF.finditer(text):
        sheet = (m.group(1) or m.group(2) or "").replace("''", "'") or None
        c1, r1 = _split_addr(m.group(3))
        if m.group(4):
            c2, r2 = _split_addr(m.group(4))
            out.append((sheet, c1, r1, c2, r2))
        else:
            out.append((sheet, c1, r1, None, None))
    return out


# ============================ 占位符 ============================

def resolve_formula(formula: str, *, cols: dict[str, int], row: int | None = None, first: int = FIRST_DATA_ROW,
                    last: int = FIRST_DATA_ROW, totals_row: int | None = None,
                    book: dict | None = None) -> tuple[str, list[str]]:
    """公式里的占位符换成真实地址。cols = {列键: 列号}（当前表）；row = 这一行数据的行号（行公式）；
    first / last = 数据区首末行；totals_row = 本表合计行行号；book = build_book() 的结果（跨表引用要用）。
    {total:表名.列键} → '表名'!F8（那张表合计行里的格子）；{sum:表名.列键} → SUM('表名'!F3:F7)（那张表的数据区）。
    返回 (换好的公式, 没能换的占位符清单)。"""
    problems: list[str] = []

    def _one(m: re.Match) -> str:
        name, arg, key = m.group(1), (m.group(2) or "").strip(), m.group(3) or ""
        if name == "row" and row:
            return str(row)
        if name == "col" and arg in cols:
            return col_letter(cols[arg])
        if name == "first":
            return str(first)
        if name == "last":
            return str(last)
        if name == "totalrow" and totals_row:
            return str(totals_row)
        sh = (book or {}).get("sheets", {}).get(arg)
        if name in ("total", "sum") and sh and key in sh["cols"] and (name == "sum" or sh["totals_rows"]):
            ref = f"'{arg}'!{col_letter(sh['cols'][key])}"
            return ref + str(sh["totals_rows"][0]) if name == "total" else f"SUM({ref}{sh['first']}:{ref.split('!')[-1]}{sh['last']})"
        problems.append(m.group(0))
        return m.group(0)

    out = PLACEHOLDER.sub(_one, str(formula or ""))
    return ("=" + out if not out.startswith("=") else out), list(dict.fromkeys(problems))


def build_book(spec: dict) -> dict:
    """成稿规格 → 检算用的簿子 {sheets: {表名: {cols, cells, first, last, totals_rows, last_row, last_col}}, order: […]}。
    cells = {(列号, 行号): 值}，值是数字 / 文字 / 公式串；合计行里 sum 列的 SUM 公式按版面约定现生成。"""
    sheets: dict[str, dict] = {}
    for sh in spec.get("sheets") or []:
        name = str(sh.get("name") or "")
        cols = {str(c.get("key") or f"c{k + 1}"): k + 1 for k, c in enumerate(sh.get("columns") or [])}
        cells: dict[tuple[int, int], Any] = {}
        rows = sh.get("rows") or []
        for r, row in enumerate(rows, FIRST_DATA_ROW):
            if isinstance(row, dict):
                for key, v in row.items():
                    if key in cols and v not in (None, ""):
                        cells[(cols[key], r)] = v
        last = FIRST_DATA_ROW + len(rows) - 1 if rows else FIRST_DATA_ROW - 1
        totals = []
        for k, tot in enumerate(sh.get("totals") or []):
            tr = last + 1 + k
            totals.append(tr)
            for key in tot.get("sum") or []:
                if key in cols:
                    letter = col_letter(cols[key])
                    cells[(cols[key], tr)] = f"=SUM({letter}{FIRST_DATA_ROW}:{letter}{last})"
            for key, v in (tot.get("cells") or {}).items():
                if key in cols and v not in (None, ""):
                    cells[(cols[key], tr)] = v
            cells[(1, tr)] = str(tot.get("label") or "")
        sheets[name] = {"cols": cols, "cells": cells, "first": FIRST_DATA_ROW, "last": last, "totals_rows": totals,
                        "last_row": (totals[-1] if totals else last), "last_col": len(cols)}
    return {"sheets": sheets, "order": list(sheets)}


# ============================ 小算式器 ============================

def _tokenize(text: str) -> list[tuple]:
    out: list[tuple] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
        elif ch == '"':
            m = _STR.match(text, i)
            if not m:
                raise _Unsupported("字符串没有闭合")
            out.append(("str", m.group(0)[1:-1].replace('""', '"')))
            i = m.end()
        elif ch.isdigit() or (ch == "." and i + 1 < n and text[i + 1].isdigit()):
            m = _NUM.match(text, i)
            out.append(("num", float(m.group(0))))
            i = m.end()
        elif ch in "<>=":
            two = text[i:i + 2]
            if two in ("<=", ">=", "<>"):
                out.append(("op", two))
                i += 2
            else:
                out.append(("op", ch))
                i += 1
        elif ch in "+-*/^%(),":
            out.append(("op", ch))
            i += 1
        else:
            m = _REF.match(text, i)
            if m:
                sheet = (m.group(1) or m.group(2) or "").replace("''", "'") or None
                c1, r1 = _split_addr(m.group(3))
                if m.group(4):
                    c2, r2 = _split_addr(m.group(4))
                    out.append(("range", sheet, c1, r1, c2, r2))
                else:
                    out.append(("cell", sheet, c1, r1))
                i = m.end()
                continue
            m = _IDENT.match(text, i)
            if m:
                name = m.group(0)
                if name.upper() in ("TRUE", "FALSE"):
                    out.append(("num", 1.0 if name.upper() == "TRUE" else 0.0))
                    i = m.end()
                    continue
                if text[m.end():m.end() + 1] == "(" and name.upper() in _FUNC:
                    out.append(("func", name.upper()))
                    i = m.end()
                    continue
                raise _Unsupported(f"不认识的名称 {name}")
            raise _Unsupported(f"符号 {ch}")
    return out


class _Eval:
    def __init__(self, book: dict, sheet: str, seen: set | None = None) -> None:
        self.book, self.sheet = book, sheet
        self.seen: set[tuple] = seen if seen is not None else set()     # 正在算的公式格；沿调用链共用，查循环引用
        self.toks: list[tuple] = []
        self.i = 0

    # ---- 取值 ----
    def cell(self, sheet, c: int, r: int, *, strict: bool = True):
        name = sheet or self.sheet
        sh = self.book["sheets"].get(name)
        if sh is None:
            raise _Fault(f"引用了不存在的工作表「{name}」")
        if c > sh["last_col"] or r > sh["last_row"]:
            raise _Fault(f"引用 {col_letter(c)}{r} 超出「{name}」的表格范围")
        where = col_letter(c) + str(r) + (f"（{name}）" if name != self.sheet else "")
        v = sh["cells"].get((c, r))
        if is_formula(v):
            key = (name, c, r)
            if key in self.seen:
                raise _Fault(f"{where} 循环引用")
            self.seen.add(key)
            try:
                v, problems = evaluate(v, name, self.book, _seen=self.seen)
            finally:
                self.seen.discard(key)
            if problems:
                raise _Fault(f"{where} 里的公式有问题：{problems[0]}")
        if v is None or v == "":
            if strict:
                raise _Fault(f"引用了空单元格 {where}")
            return None
        if isinstance(v, str):
            try:
                return float(v.replace(",", ""))
            except ValueError:
                if strict:
                    raise _Fault(f"引用了文字单元格 {where}：「{v[:16]}」") from None
                return None
        return float(v)

    def values(self, tok) -> list[float]:
        _, sheet, c1, r1, c2, r2 = tok
        out = []
        for r in range(min(r1, r2), max(r1, r2) + 1):
            for c in range(min(c1, c2), max(c1, c2) + 1):
                v = self.cell(sheet, c, r, strict=False)
                if v is not None:
                    out.append(v)
        return out

    # ---- 语法分析（比较 < 加减 < 乘除 < 乘方 < 一元正负 < 原子） ----
    def run(self, toks: list[tuple]):
        self.toks, self.i = toks, 0
        if not toks:
            raise _Unsupported("空公式")
        v = self.compare()
        if self.i != len(toks):
            raise _Unsupported("多余的符号")
        return v

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self, kind=None, val=None) -> tuple | None:
        t = self.peek()
        if t is None or (kind and t[0] != kind) or (val and t[1] != val):
            return None
        self.i += 1
        return t

    def compare(self):
        left = self.addsub()
        while (t := self.peek()) and t[0] == "op" and t[1] in ("=", "<>", "<", ">", "<=", ">="):
            self.i += 1
            right = self.addsub()
            left = {"=": float(left == right), "<>": float(left != right), "<": float(left < right),
                    ">": float(left > right), "<=": float(left <= right), ">=": float(left >= right)}[t[1]]
        return left

    def addsub(self):
        left = self.muldiv()
        while (t := self.peek()) and t[0] == "op" and t[1] in "+-":
            self.i += 1
            right = self.muldiv()
            left = left + right if t[1] == "+" else left - right
        return left

    def muldiv(self):
        left = self.unary()
        while (t := self.peek()) and t[0] == "op" and t[1] in "*/":
            self.i += 1
            right = self.unary()
            if t[1] == "/" and right == 0:
                raise _Fault("除数为 0")
            left = left * right if t[1] == "*" else left / right
        return left

    def unary(self):
        if self.take("op", "-"):
            return -self.unary()
        if self.take("op", "+"):
            return self.unary()
        base = self.atom()
        while self.take("op", "^"):                     # 乘方右结合这里不做：常见公式用不到
            exp = self.unary()
            try:
                base = base ** exp
            except (OverflowError, ZeroDivisionError, ValueError):
                raise _Fault("乘方算不出来") from None
        return base

    def atom(self):
        if self.take("op", "("):
            v = self.compare()
            if not self.take("op", ")"):
                raise _Unsupported("括号不配对")
            return self._percent(v)
        t = self.peek()
        if t is None:
            raise _Unsupported("公式不完整")
        if t[0] == "num":
            self.i += 1
            return self._percent(t[1])
        if t[0] == "cell":
            self.i += 1
            return self._percent(self.cell(t[1], t[2], t[3]))
        if t[0] == "func":
            self.i += 1
            if not self.take("op", "("):
                raise _Unsupported("函数缺左括号")
            args: list = []
            if not self.take("op", ")"):
                while True:
                    n = self.peek()
                    if n and n[0] == "range":
                        self.i += 1
                        args.append(self.values(n))
                    elif n and n[0] == "str":
                        self.i += 1
                        args.append(n[1])
                    else:
                        args.append(self.compare())
                    if not self.take("op", ","):
                        break
                if not self.take("op", ")"):
                    raise _Unsupported("括号不配对")
            return self.call(t[1], args)
        if t[0] in ("range", "str"):
            raise _Unsupported("区域或字符串出现在算式里")
        raise _Unsupported(f"符号 {t[1] if len(t) > 1 else t[0]}")

    def _percent(self, v):
        """后置百分号：12% → 0.12（可连写，按 Excel 从左到右）。"""
        while self.take("op", "%"):
            v /= 100
        return v

    def call(self, name: str, args: list):
        flat = [x for a in args for x in (a if isinstance(a, list) else [a])]
        nums = [x for x in flat if isinstance(x, float)]
        if name == "SUM":
            return sum(nums)
        if name == "COUNT":
            return float(len(nums))
        if not nums:
            raise _Fault(f"{name} 的参数里没有数字")
        if name == "AVERAGE":
            return sum(nums) / len(nums)
        if name == "MIN":
            return min(nums)
        if name == "MAX":
            return max(nums)
        if name == "ROUND":
            return round(nums[0], int(nums[1]) if len(nums) > 1 else 0)
        if name == "ABS":
            return abs(nums[0])
        if name == "IF":
            if len(args) < 3:
                raise _Unsupported("IF 少参数")
            cond = args[0]
            truthy = (cond != 0) if isinstance(cond, float) else bool(cond)
            return args[1] if truthy else args[2]
        if name == "IFERROR":
            return args[0]
        raise _Unsupported(f"函数 {name}")


def evaluate(formula: str, sheet: str, book: dict, _seen: set | None = None) -> tuple[float | None, list[str]]:
    """算一个公式。返回 (结果, 毛病清单)：检算不了 → (None, ["检算不了（…）])；有毛病 → (None, [毛病…])；
    算出来是文字 / 空串 → (None, [])。_seen 是调用链上正在算的公式格（查循环引用），外部不用给。"""
    text = str(formula or "")
    if text.startswith("="):
        text = text[1:]
    if PLACEHOLDER.search(text):
        return None, [f"占位符 {PLACEHOLDER.search(text).group(0)} 没有换成单元格地址"]
    if text.count("(") != text.count(")"):
        return None, ["括号不配对"]
    try:
        v = _Eval(book, sheet, _seen).run(_tokenize(text))
    except _Fault as e:
        return None, [str(e)]
    except _Unsupported as e:
        return None, [f"检算不了（{e}）"]
    except (TypeError, ValueError, ArithmeticError, RecursionError) as e:      # 文字参与比较这类算不了：不算错
        return None, [f"检算不了（{type(e).__name__}）"]
    if isinstance(v, str):
        return None, []                       # 结果是文字 / 空串（=IF(B3=0,"",B3) 这类）：算过了，没有毛病
    if v != v:
        return None, ["结果不是数"]
    return float(v), []


def check_formula(formula: str, sheet: str, book: dict) -> tuple[list[str], bool]:
    """公式的问题清单（空 = 没问题）与「是否检算不了」。问题：占位符没换、括号不配对、引用了不存在的表 /
    越出表格范围、除零、引用空单元格或文字、循环引用。检算不了的写法（别的函数等）不算错，由第二项说明。"""
    problems: list[str] = []
    for ref_sheet, c1, r1, c2, r2 in parse_refs(formula):
        name = ref_sheet or sheet
        if name not in book["sheets"]:
            problems.append(f"引用了不存在的工作表「{name}」")
            continue
        target = book["sheets"][name]
        if max(c1, c2 or c1) > target["last_col"] or max(r1, r2 or r1) > target["last_row"]:
            problems.append(f"引用 {col_letter(max(c1, c2 or c1))}{max(r1, r2 or r1)} 超出「{name}」的表格范围"
                            f"（共 {target['last_col']} 列、到第 {target['last_row']} 行）")
    _, ev = evaluate(formula, sheet, book)
    unverifiable = bool(ev) and ev[0].startswith("检算不了")
    # 同一处毛病摘引用时一遍、算的时候又一遍：同一个说法只留一条
    out, seen = [], set()
    for msg in problems + ev:
        k = re.sub(r"（共.*?）|超出「.*?」的表格范围|超出表格范围", "", msg)
        if k in seen:
            continue
        seen.add(k)
        out.append(msg)
    return out, unverifiable
