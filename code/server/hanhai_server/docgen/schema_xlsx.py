# -*- coding: utf-8 -*-
"""表格规格（契约 §3：xlsx）的 pydantic 模型、确定性校修、公式占位符换算与统计。

- 严格模型 XlsxSpec / XlsxPlan / SheetSpec / SheetPlan / SheetColumn / SheetTotals / SheetChart。
- coerce_xlsx() / coerce_xlsx_plan()：自动修并记「已自动修」——工作表名去非法字符 / 截到 31 字 / 重名加序号、
  列键规范化（字母开头、去重、没给按 c1、c2… 补）、数字格式非法回默认、数字列里的「1,200」「12%」「900 万」
  解析成数字、空值（— / 待填 / 暂无）留空、行数据里多出的键去掉缺的键留空、行数列数越界截掉；
  修不了的（列少于 2、行数据不是对象、数字列里放了文字）记「需回炉」/ 提示。
- 公式：以 = 开头的值原样保留（不预先算值）；模型用 {row} / {col:列键} / {first} / {last} / {totalrow} /
  {total:表名.列键} 这些占位符代替自己数行号，finalize_sheets() 在成稿前换成真实地址，再由 formulas.check_formula
  检算。版面约定见 formulas.FIRST_DATA_ROW（第 1 行标题、第 2 行表头、数据从第 3 行起）。
注意：本模块里 fm 是 formulas 模块，fx 是校修器实例（_Fx）——两者别混。

纯标准库 + pydantic，不碰数据库。"""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from . import formulas as fm
from .schema import FIXED_PREFIX, REWORK_PREFIX, _construct, _fmt_err, clip_text
from .schema_doc import DocMeta, META_MAX, TITLE_MAX, SUBTITLE_MAX, LIST_MAX, TODO_CAP_DOC, SOURCES_MAX

__all__ = [
    "SheetColumn", "SheetTotals", "SheetChart", "SheetSpec", "SheetPlan", "XlsxSpec", "XlsxPlan",
    "coerce_xlsx", "coerce_xlsx_plan", "coerce_sheet", "coerce_rows", "finalize_sheets", "xlsx_stats", "xlsx_spec_dict",
    "clean_sheet_name", "clean_key", "number_value", "check_fmt", "DEFAULT_FMT",
    "SHEETS_MAX", "COLS_MIN", "COLS_MAX", "ROWS_MAX", "TITLE_ROW", "HEADER_ROW",
]

TITLE_ROW, HEADER_ROW = 1, 2                      # 版面约定：标题行 / 表头行；数据从 formulas.FIRST_DATA_ROW 起
SHEETS_MAX = 8
COLS_MIN, COLS_MAX = 2, 12
ROWS_MAX = 80
ASSUMPTIONS_MAX = 12
KEY_MAX = 24
FMT_MAX = 40
DEFAULT_FMT = "#,##0.##"
PLACEHOLDER_SEARCH = fm.PLACEHOLDER
CHART_TYPES = ("bar", "line", "pie")
EMPTY_WORDS = ("", "—", "-", "–", "／", "/", "待填", "（待填）", "(待填)", "n/a", "na", "暂无", "无", "tbd", "待定")


def _T(n: int) -> Field:
    return Field(min_length=1, max_length=n)


def _S(n: int):
    from typing import Annotated
    return Annotated[str, Field(min_length=1, max_length=n)]


# ============================ 1. 严格模型（契约 §3） ============================

class SheetColumn(BaseModel):
    key: str = _T(KEY_MAX)                              # 行数据里的键
    title: str = _T(30)                                 # 列标题（单位写在这里）
    type: Literal["text", "number"] = "text"
    fmt: str = Field("", max_length=FMT_MAX)            # 数字格式（number 列）
    width: int = Field(0, ge=0, le=40)                  # 列宽（字符）；0 = 按内容估

    @field_validator("key")
    @classmethod
    def _key_ok(cls, v: str) -> str:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", v):
            raise ValueError("列键应以字母开头，只含字母 / 数字 / 下划线")
        return v


class SheetTotals(BaseModel):
    label: str = _T(20)
    sum: list[_S(KEY_MAX)] = Field(default_factory=list, max_length=12)     # 要写 =SUM(数据区) 的列键
    cells: dict[str, str] = Field(default_factory=dict)                     # 其余列的公式（列键 → 公式）


class SheetChart(BaseModel):
    type: Literal["bar", "line", "pie"] = "bar"
    title: str = _T(40)
    categories: str = _T(KEY_MAX)                       # 分类轴用的列键
    series: list[_S(KEY_MAX)] = Field(min_length=1, max_length=4)           # 数据列键
    anchor: str = Field("", max_length=10)              # 放置位置（如 H3），空 = 表格右侧


class SheetSpec(BaseModel):
    name: str = _T(31)
    purpose: str = Field("", max_length=120)
    columns: list[SheetColumn] = Field(min_length=COLS_MIN, max_length=COLS_MAX)
    rows: list[dict[str, Any]] = Field(default_factory=list, max_length=ROWS_MAX)
    totals: list[SheetTotals] = Field(default_factory=list, max_length=2)
    chart: SheetChart | None = None
    note: str = Field("", max_length=200)

    @model_validator(mode="after")
    def _keys_unique(self):
        keys = [c.key for c in self.columns]
        if len(set(keys)) != len(keys):
            raise ValueError("列键重复")
        for tot in self.totals:
            for k in [*tot.sum, *tot.cells]:
                if k not in keys:
                    raise ValueError(f"合计行引用了不存在的列键 {k}")
        if self.chart and (self.chart.categories not in keys or any(s not in keys for s in self.chart.series)):
            raise ValueError("图表引用了不存在的列键")
        return self


class SheetPlan(BaseModel):
    """规划阶段的一张表：列定义 + 要有哪些行 + 公式设计；没有数据。
    按 keep 沿用上一版整张表的表可以不写列（列 / 合计 / 图表都取上一版的）。"""
    name: str = _T(31)
    purpose: str = Field("", max_length=120)
    columns: list[SheetColumn] = Field(default_factory=list, max_length=COLS_MAX)
    row_spec: str = Field("", max_length=300)           # 要有哪些行（如「5 条产品线各一行」）
    points: list[_S(200)] = Field(default_factory=list, max_length=12)      # 要用的事实 / 数字（带来源记号）
    formulas: dict[str, str] = Field(default_factory=dict)                  # 行公式：列键 → 公式模板
    totals: list[SheetTotals] = Field(default_factory=list, max_length=2)
    chart: SheetChart | None = None
    note: str = Field("", max_length=200)
    todo: list[_S(LIST_MAX)] = Field(default_factory=list, max_length=6)
    keep: str = Field("", max_length=31)                # 按意见重出：沿用上一版同名表（表名最长 31 字）

    @model_validator(mode="after")
    def _keys_unique(self):
        if len(self.columns) < COLS_MIN and not self.keep:
            raise ValueError(f"列少于下限 {COLS_MIN}（只有写 keep 沿用上一版整张表的表可以不写列）")
        keys = [c.key for c in self.columns]
        if len(set(keys)) != len(keys):
            raise ValueError("列键重复")
        bad = [k for k in self.formulas if k not in keys]
        if bad:
            raise ValueError(f"行公式引用了不存在的列键 {bad[0]}")
        return self


class _XlsxTop(BaseModel):
    version: Literal[1] = 1
    kind: Literal["xlsx"] = "xlsx"
    title: str = _T(TITLE_MAX)
    subtitle: str = Field("", max_length=SUBTITLE_MAX)
    meta: DocMeta = Field(default_factory=DocMeta)
    assumptions: list[_S(100)] = Field(default_factory=list, max_length=ASSUMPTIONS_MAX)   # 测算假设（说明页）
    todo: list[_S(LIST_MAX)] = Field(default_factory=list, max_length=TODO_CAP_DOC)
    sources: list[_S(LIST_MAX)] = Field(default_factory=list, max_length=SOURCES_MAX)


class XlsxSpec(_XlsxTop):
    """成稿规格：工作表 + 数据 + 公式 + 合计 + 图表。"""
    sheets: list[SheetSpec] = Field(min_length=1, max_length=SHEETS_MAX)

    @model_validator(mode="after")
    def _names_unique(self):
        names = [s.name for s in self.sheets]
        if len({n.lower() for n in names}) != len(names):
            raise ValueError("工作表名重复")
        return self


class XlsxPlan(_XlsxTop):
    sheets: list[SheetPlan] = Field(min_length=1, max_length=SHEETS_MAX)

    @model_validator(mode="after")
    def _names_unique(self):
        names = [s.name for s in self.sheets]
        if len({n.lower() for n in names}) != len(names):
            raise ValueError("工作表名重复")
        return self


# ============================ 2. 规范化小件 ============================

_NAME_BAD = re.compile(r"[\[\]:*?/\\]")
_FW = str.maketrans("０１２３４５６７８９％．，", "0123456789%.,")
_NUM_HEAD = re.compile(r"^\s*[约≈]?\s*(-?\d[\d,，]*(?:\.\d+)?)\s*(万|亿|千)?\s*(%|％)?\s*(?:万元|亿元|元|万|亿)?\s*$")
_FMT_CHARS = re.compile(r"""^[#0,.%\s\[\]()\-_+*"“”'€¥￥£@a-zA-Z\u4e00-\u9fa5/:;\\]+$""")


def clean_sheet_name(raw, used: set[str] | None = None) -> tuple[str, str]:
    """工作表名 → (规范名, 说明)：去 Excel 不允许的字符、压空白、截到 31 字、去首尾单引号、空名给「表N」、重名加序号。
    used 里是小写名。"""
    note = ""
    name = _NAME_BAD.sub("", str(raw or "")).replace("\u3000", " ")
    name = re.sub(r"\s+", " ", name).strip().strip("'").strip()
    if not name:
        name, note = f"表{(len(used or ()) + 1)}", "工作表名为空"
    if len(name) > 31:
        name, note = name[:31], (note + "；" if note else "") + "工作表名超过 31 字，已截短"
    if name.lower() == "history":
        name, note = name + "表", (note + "；" if note else "") + "History 是 Excel 保留名，已改名"
    base, n = name, 2
    while used is not None and name.lower() in used:
        name = f"{base[:28]}_{n}"
        n += 1
        note = (note + "；" if note else "") + f"工作表名与前面的表重名，已改为 {name}"
    return name, note


def clean_key(raw, n: int, used: list[str]) -> tuple[str, bool]:
    """列键规范化：只留字母 / 数字 / 下划线、字母开头、≤24 字符；空键给 cN；重键加序号。返回 (键, 是否自动起的)。"""
    key = re.sub(r"[^A-Za-z0-9_]", "_", str(raw or "").strip())[:KEY_MAX]
    if not key:
        key, auto = f"c{n}", True
    elif not re.match(r"[A-Za-z]", key):
        key, auto = f"c{key}", False
    else:
        auto = False
    base, k = key, 2
    while key in used:
        key = f"{base[:KEY_MAX - 3]}_{k}"
        k += 1
    return key, auto


def check_fmt(fmt) -> tuple[str, bool]:
    """Excel 数字格式串 → (格式, 是否合法)：长度 ≤40、只含常见格式字符、引号 / 方括号 / 圆括号配对、
    至多 3 个分节。不合法的由调用方回默认并记问题。"""
    s = str(fmt or "").strip()
    if not s:
        return DEFAULT_FMT, True
    if len(s) > FMT_MAX or not _FMT_CHARS.match(s) or s.count(";") > 2:
        return DEFAULT_FMT, False
    for a, b in (('"', '"'), ("[", "]"), ("(", ")")):
        if s.count(a) != s.count(b) and not (a == b and s.count(a) % 2 == 0):
            return DEFAULT_FMT, False
    if re.search(r"[_*](?=$|\s)", s):
        return DEFAULT_FMT, False
    return s, True


def number_value(v, unit: str = "") -> tuple[float | int | None, str]:
    """一个单元格的值按数字列解析 → (数字 | None, 说明)。None = 留空（空值词）；说明以「不是数字」起头 = 解析不了的文字。
    「1,200」→ 1200；「12%」→ 0.12（列格式要写 0.0%）；纯数字就是列标题单位下的数；
    带了「万 / 亿 / 千」字样的换算到列标题的单位（标题是「（万元）」时「1.2 亿」→ 12000，「300 万」→ 300）。"""
    if isinstance(v, bool):
        return int(v), ""
    if isinstance(v, (int, float)):
        return v, ""
    s = str(v if v is not None else "").translate(_FW).strip()
    if s.lower() in EMPTY_WORDS:
        return None, ""
    m = _NUM_HEAD.match(s)
    if not m:
        return None, f"不是数字「{s[:16]}」"
    num = float(m.group(1).replace(",", "").replace("，", ""))
    if m.group(3):                                      # 12% → 0.12
        num /= 100
        return (int(num) if num.is_integer() else num), ("带 % 的写法已按小数录入" if "%" not in (unit or "") else "")
    scale = {"万": 1e4, "亿": 1e8, "千": 1e3}.get(m.group(2) or "", 0)
    if not scale:
        return (int(num) if num.is_integer() else num), ""
    unit = unit or ""
    if "万元" in unit:
        num = num * scale / 1e4
    elif "亿元" in unit:
        num = num * scale / 1e8
    else:
        num = num * scale
    return (int(num) if float(num).is_integer() else round(float(num), 6)), "带「万 / 亿」的写法已按列标题的单位换算"


class _Fx:
    def __init__(self) -> None:
        self.issues: list[str] = []

    def fixed(self, msg: str) -> None:
        self.issues.append(FIXED_PREFIX + msg)

    def rework(self, msg: str) -> None:
        self.issues.append(REWORK_PREFIX + msg)

    def text(self, val, path: str, limit: int, *, required: bool = False, default: str = "") -> str:
        empty = val is None or val == [] or val == {} or (isinstance(val, str) and not val.strip())
        if empty:
            if required:
                self.rework(f"{path}缺失（必填）")
            return default
        if isinstance(val, (list, dict)):
            val = " ".join(str(x) for x in (val if isinstance(val, list) else val.values()))
            self.fixed(f"{path}不是文字，已拼接成一句")
        elif not isinstance(val, str):
            val = str(val)
        text = re.sub(r"\s+", " ", val).replace("\u00a0", " ").strip()
        if not text:
            if required:
                self.rework(f"{path}缺失（必填）")
            return default
        if len(text) > limit:
            n0 = len(text)
            text = clip_text(text, limit)
            self.fixed(f"{path}超过 {limit} 字（原 {n0} 字），已截断")
        return text

    def str_list(self, val, path: str, item_max: int, *, hi: int | None = None) -> list[str]:
        if isinstance(val, str):
            val = [x for x in re.split(r"[\n；;]", val) if x.strip()]
        if val is None:
            val = []
        if not isinstance(val, list):
            self.rework(f"{path}不是数组（收到 {type(val).__name__}）")
            return []
        out = []
        for i, it in enumerate(val, 1):
            t = self.text(it, f"{path}第{i}条", item_max)
            if t and t not in out:
                out.append(t)
        if hi is not None and len(out) > hi:
            n0 = len(out)
            out = out[:hi]
            self.fixed(f"{path}有 {n0} 条，超过上限 {hi}，已截掉 {n0 - hi} 条")
        return out


# ============================ 3. 校修 ============================

def _columns(raw_cols, pos: str, fx: _Fx) -> list[dict]:
    """列定义原稿（数组：对象 / 字符串；字符串按「标题」认）→ 规范列定义列表。"""
    if isinstance(raw_cols, dict):
        raw_cols = [{"key": k, "title": v if isinstance(v, str) else (v or {}).get("title", "")} for k, v in raw_cols.items()]
        fx.fixed(f"{pos}.columns 是对象，已按「键 = 列键、值 = 列名」转成数组")
    if isinstance(raw_cols, str):
        raw_cols = [c for c in re.split(r"[|｜,，\n]", raw_cols) if c.strip()]
        fx.fixed(f"{pos}.columns 是文字，已按分隔符拆成列")
    if not isinstance(raw_cols, list):
        fx.rework(f"{pos}缺少列定义（columns）")
        return []
    cols: list[dict] = []
    used: list[str] = []
    for i, c in enumerate(raw_cols, 1):
        cpos = f"{pos}第{i}列"
        if isinstance(c, str):
            c = {"title": c}
        elif isinstance(c, list) and c and all(isinstance(x, str) for x in c):
            c = {"title": c[0], **({"key": c[1]} if len(c) > 1 else {})}
        if not isinstance(c, dict):
            fx.fixed(f"{cpos}不是对象，已跳过")
            continue
        title = fx.text(c.get("title") or c.get("name") or c.get("label") or c.get("header"), f"{cpos}.title", 30, required=True)
        if not title:
            continue
        key, auto = clean_key(c.get("key") or c.get("id") or c.get("field"), i, used)
        if auto and (c.get("key") or c.get("id")):
            fx.fixed(f"{cpos}的列键不合规，已改为 {key}")
        elif auto:
            fx.fixed(f"{cpos}没给列键，已按 {key}")
        used.append(key)
        typ = str(c.get("type") or "").strip().lower()
        if typ in ("int", "integer", "float", "num", "金额", "数字", "数值", "number"):
            typ = "number"
        elif typ in ("str", "string", "text", "文字", "文本", ""):
            typ = "text"
        else:
            fx.fixed(f"{cpos}.type「{typ}」不认识，已按 text")
            typ = "text"
        fmt, ok = check_fmt(c.get("fmt") or c.get("format") or c.get("num_fmt"))
        if not ok:
            fx.fixed(f"{cpos}的数字格式「{str(c.get('fmt') or c.get('format') or '')[:20]}」不合规，已回默认 {DEFAULT_FMT}")
        width = c.get("width")
        try:
            width = int(float(width))
        except (TypeError, ValueError):
            width = 0
        if width and not 6 <= width <= 40:
            width = max(6, min(40, width))
        cols.append({"key": key, "title": title, "type": typ, "fmt": fmt if typ == "number" else "", "width": width})
    if len(cols) > COLS_MAX:
        n0 = len(cols)
        fx.fixed(f"{pos}有 {n0} 列，超过上限 {COLS_MAX}，已截掉 {n0 - COLS_MAX} 列")
        cols = cols[:COLS_MAX]
    if len(cols) < COLS_MIN:
        fx.rework(f"{pos}只有 {len(cols)} 列，少于下限 {COLS_MIN}")
        return cols
    return cols


def coerce_rows(raw_rows, columns: list[dict], pos: str, fx: _Fx) -> list[dict]:
    """行数据原稿 → [{列键: 值}]：对象按列键取（也认列名 / 列字母 / 位置序号），数组按位置；多出的键去掉、缺的留空；
    数字列解析成数字（空值词留空；解析不了的文字原样保留并记问题，审校再点名）。"""
    if raw_rows is None or raw_rows == "":
        return []
    if isinstance(raw_rows, dict):
        raw_rows = [{"key": k, "value": v} for k, v in raw_rows.items()] if not all(isinstance(v, dict) for v in raw_rows.values()) \
            else list(raw_rows.values())
        fx.fixed(f"{pos}是对象，已按字段顺序转成数组")
    if not isinstance(raw_rows, list):
        fx.rework(f"{pos}不是数组（收到 {type(raw_rows).__name__}）")
        return []
    if len(raw_rows) > ROWS_MAX:
        fx.fixed(f"{pos}有 {len(raw_rows)} 行，超过上限 {ROWS_MAX}，已截掉 {len(raw_rows) - ROWS_MAX} 行")
        raw_rows = raw_rows[:ROWS_MAX]
    by_title = {c["title"]: c["key"] for c in columns}
    by_letter = {fm.col_letter(i + 1): c["key"] for i, c in enumerate(columns)}
    out = []
    for i, row in enumerate(raw_rows, 1):
        rpos = f"{pos}第{i}行"
        if isinstance(row, list):
            row = {c["key"]: (row[k] if k < len(row) else None) for k, c in enumerate(columns)}
        elif isinstance(row, dict):
            src = row
            if isinstance(src.get("cells"), list):
                src = {c["key"]: (src["cells"][k] if k < len(src["cells"]) else None) for k, c in enumerate(columns)}
            elif isinstance(src.get("cells"), dict):
                src = src["cells"]
            row = {}
            for k, v in src.items():
                key = k if k in by_letter.values() else by_title.get(k) or by_letter.get(str(k).strip().upper())
                if key is None and str(k).strip().isdigit() and 1 <= int(str(k).strip()) <= len(columns):
                    key = columns[int(str(k).strip()) - 1]["key"]
                if key is None:
                    fx.fixed(f"{rpos}的键「{str(k)[:16]}」不是本表的列，已去掉")
                    continue
                row[key] = v
        else:
            fx.rework(f"{rpos}不是对象（收到 {type(row).__name__}）")
            continue
        new: dict[str, Any] = {}
        for c in columns:
            v = row.get(c["key"])
            if v is None or (isinstance(v, str) and not v.strip()):
                continue
            if isinstance(v, str) and v.startswith("="):
                new[c["key"]] = v
            elif c["type"] == "number":
                num, why = number_value(v, c["title"])
                if why.startswith("不是数字"):
                    fx.fixed(f"{rpos}的「{c['title']}」是文字「{str(v)[:16]}」，数字列里保留了文字")
                    new[c["key"]] = fx.text(v, f"{rpos}.{c['key']}", 80)
                else:
                    if why:
                        fx.fixed(f"{rpos}的「{c['title']}」{why}")
                    if num is not None:
                        new[c["key"]] = num
            else:
                new[c["key"]] = v if isinstance(v, (int, float)) and not isinstance(v, bool) else fx.text(v, f"{rpos}.{c['key']}", 120)
        if any(x not in (None, "") for x in new.values()):
            out.append(new)
    return out


def _totals(raw_totals, columns: list[dict], pos: str, fx: _Fx) -> list[dict]:
    keys = {c["key"] for c in columns}
    by_title = {c["title"]: c["key"] for c in columns}
    if isinstance(raw_totals, dict):
        raw_totals = [raw_totals]
    if isinstance(raw_totals, str):
        raw_totals = [{"label": raw_totals, "sum": [c["key"] for c in columns if c["type"] == "number"]}]
    if not raw_totals:
        return []
    if not isinstance(raw_totals, list):
        fx.rework(f"{pos}不是数组")
        return []
    out = []
    for i, t in enumerate(raw_totals[:2], 1):
        tpos = f"{pos}第{i}行"
        if isinstance(t, str):
            t = {"label": t}
        if not isinstance(t, dict):
            fx.fixed(f"{tpos}不是对象，已跳过")
            continue
        label = fx.text(t.get("label") or t.get("title") or t.get("name"), f"{tpos}.label", 20, default="合计")
        sm = t.get("sum") or []
        if isinstance(sm, str):
            sm = [sm]
        sm = [by_title.get(str(x), x) for x in sm if str(x) in keys or str(x) in by_title]
        cells: dict[str, str] = {}
        for k, v in (t.get("cells") or t.get("formulas") or {}).items():
            key = by_title.get(str(k), k)
            if key in keys and isinstance(v, str) and v.strip():
                cells[key] = v.strip()
            elif key not in keys:
                fx.fixed(f"{tpos}的公式列「{str(k)[:16]}」不是本表的列，已去掉")
        if isinstance(t.get("formulas"), list):       # 写成了 [{key, formula}]
            for item in t["formulas"]:
                if isinstance(item, dict):
                    key = by_title.get(str(item.get("key") or item.get("col")), item.get("key") or item.get("col"))
                    if key in keys and str(item.get("formula") or "").strip():
                        cells[key] = str(item["formula"]).strip()
        out.append({"label": label or "合计", "sum": list(dict.fromkeys(sm)), "cells": cells})
    return out


def _chart(raw, columns: list[dict], pos: str, fx: _Fx) -> dict | None:
    if not raw or not isinstance(raw, dict):
        return None
    by_title = {c["title"]: c["key"] for c in columns}
    keys = {c["key"] for c in columns}
    typ = str(raw.get("type") or "bar").strip().lower()
    if typ in ("column", "柱状", "柱形"):
        typ = "bar"
    if typ not in CHART_TYPES:
        fx.fixed(f"{pos}.type「{typ}」不认识，已按 bar")
        typ = "bar"
    cats = by_title.get(str(raw.get("categories") or raw.get("category")), raw.get("categories") or raw.get("category"))
    series = raw.get("series") or raw.get("values")
    if isinstance(series, str):
        series = [series]
    series = [by_title.get(str(s), s) for s in (series or []) if str(s) in keys or str(s) in by_title]
    if cats not in keys or not series:
        fx.fixed(f"{pos}的分类列或数据列不是本表的列，已去掉图表")
        return None
    return {"type": typ, "title": fx.text(raw.get("title"), f"{pos}.title", 40, default="图表"),
            "categories": cats, "series": series[:4],
            "anchor": re.sub(r"[^A-Za-z0-9]", "", str(raw.get("anchor") or raw.get("pos") or ""))[:10]}


def coerce_sheet(raw, pos: str = "", *, plan: bool = False, used: set[str] | None = None) -> tuple[dict, list[str]]:
    """一张表的原稿 → (规范表 dict, issues)。used 是已用过的工作表名（小写），会被本表的名字更新。"""
    fx = _Fx()
    if isinstance(raw, dict) and isinstance(raw.get("sheet"), dict):
        raw = raw["sheet"]
    if not isinstance(raw, dict):
        fx.rework(f"{pos or '工作表'}不是 JSON 对象")
        return {}, fx.issues
    pos = pos or "工作表"
    name, note = clean_sheet_name(raw.get("name") or raw.get("title"), used)
    if note:
        fx.fixed(f"{pos}：{note}")
    if used is not None:
        used.add(name.lower())
    title_key = str(raw.get("title") or "").strip()
    cols_raw = raw.get("columns") or raw.get("headers") or raw.get("fields")
    if not cols_raw and title_key and not raw.get("name"):
        cols_raw = None
    keep = str(raw.get("keep") or "").strip()[:31] if plan else ""
    carried = bool(keep)                                # 沿用上一版整张表的表：规划里可以不写列
    row_src = None if plan else raw.get("rows") or raw.get("data") or raw.get("items")
    columns = _columns(cols_raw, pos, fx) if (cols_raw or not carried) else []
    if len(columns) < COLS_MIN and not carried:
        return {"name": name}, [s for s in fx.issues if s.startswith(REWORK_PREFIX)]     # 这张表没成：它的「已自动修」不留在账上
    sheet: dict[str, Any] = {"name": name, "purpose": fx.text(raw.get("purpose") or raw.get("desc"), f"{pos}.purpose", 120)}
    if plan:
        sheet.update(columns=columns,
                     row_spec=fx.text(raw.get("row_spec") or raw.get("rows_hint") or raw.get("rows"), f"{pos}.row_spec", 300),
                     points=fx.str_list(raw.get("points") or raw.get("facts"), f"{pos}.points", 200, hi=12),
                     todo=fx.str_list(raw.get("todo"), f"{pos}.todo", LIST_MAX, hi=6), keep=keep)
        keys = {c["key"] for c in columns}
        by_title = {c["title"]: c["key"] for c in columns}
        formulas: dict[str, str] = {}
        f_raw = raw.get("formulas") or raw.get("formula_cols") or raw.get("computed")
        if isinstance(f_raw, list):
            f_raw = {str(it.get("key") or it.get("col") or ""): it.get("formula") for it in f_raw if isinstance(it, dict)}
        if isinstance(f_raw, dict):
            for k, v in f_raw.items():
                key = by_title.get(str(k), k)
                if key in keys and isinstance(v, str) and v.strip():
                    formulas[key] = v.strip()
                elif key not in keys:
                    fx.fixed(f"{pos}的行公式列「{str(k)[:16]}」不是本表的列，已去掉")
        sheet["formulas"] = formulas
    else:
        rows = coerce_rows(row_src, columns, f"{pos}.rows", fx)
        sheet.update(columns=columns, rows=rows)
    sheet["note"] = fx.text(raw.get("note") or raw.get("comment"), f"{pos}.note", 200)   # 口径说明：规划里写的要带到成稿
    sheet["totals"] = _totals(raw.get("totals") or raw.get("total_rows"), columns, f"{pos}.totals", fx)
    chart = _chart(raw.get("chart") or raw.get("charts"), columns, f"{pos}.chart", fx)
    if chart:
        sheet["chart"] = chart
    return sheet, fx.issues


def _xlsx_top(raw: dict, fx: _Fx) -> dict:
    meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
    return {"version": 1, "kind": "xlsx",
            "title": fx.text(raw.get("title") or raw.get("name"), "title", TITLE_MAX, required=True),
            "subtitle": fx.text(raw.get("subtitle"), "subtitle", SUBTITLE_MAX),
            "meta": {"author": fx.text(meta.get("author"), "meta.author", META_MAX),
                     "org": fx.text(meta.get("org"), "meta.org", META_MAX), "date": fx.text(meta.get("date"), "meta.date", 24)},
            "assumptions": fx.str_list(raw.get("assumptions"), "assumptions", 100, hi=ASSUMPTIONS_MAX),
            "todo": fx.str_list(raw.get("todo"), "todo", LIST_MAX, hi=TODO_CAP_DOC),
            "sources": fx.str_list(raw.get("sources"), "sources", LIST_MAX, hi=SOURCES_MAX)}


def coerce_xlsx(raw: dict, *, plan: bool = False) -> tuple[Any, list[str]]:
    """一份表格规格 JSON（或规划 JSON）→ (XlsxSpec | XlsxPlan, issues)。没有「需回炉」⇒ 严格合法。"""
    fx = _Fx()
    if not isinstance(raw, dict):
        fx.rework("顶层不是 JSON 对象")
        raw = {}
    sheets_raw = raw.get("sheets") or raw.get("tables") or raw.get("worksheets")
    if isinstance(sheets_raw, dict):
        sheets_raw = [{"name": k, **(v if isinstance(v, dict) else {"rows": v})} for k, v in sheets_raw.items()]
        fx.fixed("sheets 是对象，已按「键 = 表名」转成数组")
    if not isinstance(sheets_raw, list):
        fx.rework("缺少工作表列表（sheets）")
        sheets_raw = []
    if len(sheets_raw) > SHEETS_MAX:
        fx.fixed(f"工作表有 {len(sheets_raw)} 张，超过上限 {SHEETS_MAX}，已截掉 {len(sheets_raw) - SHEETS_MAX} 张")
        sheets_raw = sheets_raw[:SHEETS_MAX]
    used: set[str] = set()
    sheets: list[dict] = []
    for i, sh in enumerate(sheets_raw, 1):
        d, iss = coerce_sheet(sh, f"第{i}张表", plan=plan, used=used)
        fx.issues += iss
        if d.get("columns") or d.get("keep"):
            sheets.append(d)
    if not sheets:
        fx.rework("没有可用的工作表")
    norm = _xlsx_top(raw, fx)
    cls = XlsxPlan if plan else XlsxSpec
    try:
        obj = cls.model_validate({**norm, "sheets": sheets})
    except ValidationError as e:
        for err in e.errors():
            fx.rework(_fmt_err(err))
        obj = _construct(cls, {**norm, "sheets": sheets})
    return obj, fx.issues


def coerce_xlsx_plan(raw: dict) -> tuple[Any, list[str]]:
    return coerce_xlsx(raw, plan=True)


# ============================ 4. 公式占位符换算 ============================

def finalize_sheets(sheets: list[dict], formulas_by_sheet: dict[str, dict[str, str]] | None = None) -> tuple[list[dict], list[str]]:
    """成稿前的最后一步：按规划把行公式逐行套到数据上，再把所有公式里的占位符换成真实地址。
    sheets = 各表成稿 dict（columns / rows / totals / chart）；formulas_by_sheet = {表名: {列键: 行公式模板}}（规划给的）。
    两遍：先换本表就能定的（{row} {col} {first} {last} {totalrow}），拿换完的表建簿子，再换跨表的（{total:表.列} {sum:表.列}）；
    两遍之后还留着占位符的记进 issues（公式原样保留，检算会点名）。"""
    issues: list[str] = []
    out: list[dict] = []
    for sh in sheets:
        sh = dict(sh)
        cols = {c["key"]: i + 1 for i, c in enumerate(sh["columns"])}
        rows = [dict(r) if isinstance(r, dict) else {} for r in (sh.get("rows") or [])]
        if not rows and sh.get("totals"):                     # 没有数据行：合计行的求和范围无从谈起，不出合计行
            sh = {**sh, "totals": []}
            issues.append(f"{FIXED_PREFIX}「{sh['name']}」没有数据行，合计行没有出")
        templates = (formulas_by_sheet or {}).get(sh["name"], {})
        first = fm.FIRST_DATA_ROW
        last = first + len(rows) - 1 if rows else first - 1
        totals_row = last + 1 if sh.get("totals") else None

        def _res(f, row=None):
            return fm.resolve_formula(f, cols=cols, row=row, first=first, last=last, totals_row=totals_row)

        for i, row in enumerate(rows):
            for key, tpl in templates.items():         # 规划的行公式：平台逐行套用，不靠模型数行号
                row[key], _ = _res(tpl, row=first + i)  # 跨表的占位符这一遍换不掉也不要紧，第二遍再换
            for key, v in list(row.items()):
                if fm.is_formula(v) and "{" in v:
                    row[key], _ = _res(v, row=first + i)
        sh["rows"] = rows
        for tot in sh.get("totals") or []:
            for key, f in list((tot.get("cells") or {}).items()):
                if "{" in f:
                    tot["cells"][key], _ = _res(f)
        out.append(sh)
    book = fm.build_book({"sheets": out})
    for sh in out:                                      # 第二遍：跨表引用要等各表的行数都定了才换得了
        cols = {c["key"]: i + 1 for i, c in enumerate(sh["columns"])}
        for row in sh["rows"]:
            for key, v in list(row.items()):
                if fm.is_formula(v) and "{" in v:
                    row[key], _ = fm.resolve_formula(v, cols=cols, book=book)
        for tot in sh.get("totals") or []:
            for key, f in list((tot.get("cells") or {}).items()):
                if "{" in f:
                    tot["cells"][key], _ = fm.resolve_formula(f, cols=cols, book=book)
    for sh in out:
        def _left(f, where: str) -> None:
            if isinstance(f, str) and "{" in f and PLACEHOLDER_SEARCH.search(f):
                issues.append(f"{FIXED_PREFIX}「{sh['name']}」{where}的公式有换不掉的占位符 "
                              f"{PLACEHOLDER_SEARCH.search(f).group(0)}，已原样保留")
        for i, row in enumerate(sh["rows"]):
            for key, v in row.items():
                _left(v, f"第 {fm.FIRST_DATA_ROW + i} 行 {key} 列")
        for tot in sh.get("totals") or []:
            for key, f in (tot.get("cells") or {}).items():
                _left(f, f"合计行 {key} 列")
    return out, issues



# ============================ 5. 统计 ============================

def xlsx_stats(spec) -> dict:
    """表格规格 → 工作表数、数据行数、公式数（含合计行自动生成的 SUM）、图表数、数字格数、合计行数。"""
    d = spec.model_dump() if isinstance(spec, BaseModel) else (spec if isinstance(spec, dict) else {})
    sheets = d.get("sheets") or []
    formulas = sum(1 for sh in sheets for row in (sh.get("rows") or []) if isinstance(row, dict)
                   for v in row.values() if fm.is_formula(v))
    formulas += sum(len(t.get("sum") or []) + len(t.get("cells") or {}) for sh in sheets for t in (sh.get("totals") or []))
    numbers = sum(1 for sh in sheets for row in (sh.get("rows") or []) if isinstance(row, dict)
                  for v in row.values() if isinstance(v, (int, float)) and not isinstance(v, bool))
    return {"sheets": len(sheets), "rows": sum(len(sh.get("rows") or []) for sh in sheets), "formulas": formulas,
            "charts": sum(1 for sh in sheets if sh.get("chart")), "numbers": numbers,
            "totals_rows": sum(len(sh.get("totals") or []) for sh in sheets),
            "columns": sum(len(sh.get("columns") or []) for sh in sheets)}


_TOP_ORDER = ("version", "kind", "title", "subtitle", "meta", "assumptions", "sheets", "todo", "sources")
_SHEET_ORDER = ("name", "purpose", "columns", "rows", "totals", "chart", "note", "row_spec", "points", "formulas", "todo", "keep")


def xlsx_spec_dict(spec) -> dict:
    """表格规格 → dict：顶层与每张表都按契约 §3 的字段顺序排好（存盘与送渲染用）。"""
    d = spec.model_dump() if isinstance(spec, BaseModel) else dict(spec)
    out = {**{k: d[k] for k in _TOP_ORDER if k in d}, **{k: v for k, v in d.items() if k not in _TOP_ORDER}}
    sheets = []
    for sh in out.get("sheets") or []:
        if isinstance(sh, dict):
            sheets.append({**{k: sh[k] for k in _SHEET_ORDER if k in sh}, **{k: v for k, v in sh.items() if k not in _SHEET_ORDER}})
    out["sheets"] = sheets
    return out
