# -*- coding: utf-8 -*-
"""PPT 引擎（D164）：Markdown（带版式标记）→ 演示规格 → 版式引擎（ppt_layouts.render_spec）。

链路（全程纯函数：不连库、不调模型、不联网）
- build_deck(markdown, title=…) → (规格 dict, 告警列表)：Markdown → 规格，逐页经 docgen.schema 校修裁剪；
- PptxRenderer.render()：规格 → ppt_layouts.render_spec(spec, 临时文件, theme=template, style_params=…)
  → 原子改名到目标路径。任何异常都收口成 RenderError，不出空文件、不留半截文件。
接口见 base.py（Renderer / RenderResult / RenderError / register）。

沙箱里的加载方式（与 sandbox_worker 的 chatspec 分支同一做法）：worker 以 -P 启动、包目录不在 import 路径里，
所以 ppt_layouts.py 与 docgen/schema.py 这两个独立模块按路径加载（见 _dep()）；本模块自己被按路径单独加载时
（没有包上下文）base.py 也按路径取。因此本模块不 import 任何平台业务模块（db / config / routers / main）。

Markdown 约定：一级标题 = 演示标题，二级标题 = 章（平台自动出章节页），三级标题 = 一页（写成结论句），
页首可带一行版式标记（::: timeline），正文按版式取字段；平台页用 ::: summary / ::: todo / ::: closing。全文见文末。

降级与裁剪（内容不丢：只降级并记告警）
- 版式标记不认识 / 写不进所标版式（条数不够、缺必填段、没有表格、数字版式里没有数字、单位不一致）→ 整页改排成要点页；
- 条数超过版式上限 → 均衡拆成「（续）」页；拆不出合法续页的余量 → 并成要点页；
- 字数超上限 → docgen.schema 的句末优先截断，schema 的「已自动修」逐条转成告警；
- 只有标题、没有正文的页 → 跳过；正文不足 3 条的页（契约里要点页的下限）→ 仍按要点页出（渲染时版式引擎记一条数告警）；
- 章超过 5 个（目录页排不下）→ 页数最少的章并入相邻章；章数不足 3 个、单章页数不在 2–5 → 照常出稿，并告警。
- 「说明」没写的条目（cards / steps / timeline / kpi / roles / funnel，以及结论摘要的要点）：说明留空照常出稿
  （版式引擎支持空说明）。这几种的 text 在契约里是必填，为的是让模型写满，不是版式需要——留空比整页降级更忠实于原稿。

【给模型看的写法说明】
只写内容，按下面的 Markdown 写法写；不要写版式设计、动画说明、开场白和结束语。

一、骨架
# 演示标题                      ← 全文第一个一级标题，24 字以内
> 副标题                        ← 可选，一句话
## 市场与客户                   ← 二级标题 = 一章；只写章名，不带「第一章」；写 3–5 章，每章 2–5 页
> 这一章的一句话                ← 可选：章的说明
### 涉军客户是基本盘，科研单位是增量盘   ← 三级标题 = 一页；写成一句结论，30 字以内
::: timeline                    ← 可选：版式标记，写在三级标题的下一行；不写就是普通页
- 2025 年 Q1：完成首批交付：3 家客户上线
> 这页在看什么                  ← 可选：页的副题（24 字以内），写在标题下面
备注：这一页强调复购率。         ← 可选：讲者备注，写在最后

- 一页 = 一个三级标题 + 下面的正文。正文只用三种写法：短横线列表（- ）、数字列表（1. ）、管道表格。
- 标题从 # 到 ### 逐级写，不要跳级；每页只讲一个判断，各页标题连起来读就是提纲。
- 列表一行一条，段与段之间用全角冒号「：」隔开；一行写完，不要折行。
- 数字只用三种来源：用户给的、知识库里的、由前两者算出来的（在页内写明算式）。没有依据的数字标「（测算）」
  或「（目标）」，并写进 ::: todo 页；不要写「（待填）」「—」。
- 一份演示至少用 5 种版式，不要连续两页用同一种；不写标记的普通页不超过内容页的三分之一。

二、内容版式（每页只写一个标记，写在三级标题的下一行）
| 标记 | 用在什么时候 | 每一行怎么写 | 行数 |
|---|---|---|---|
| （不写，或 `::: bullets`） | 普通要点；页里有表格就按表格排 | `- 小标题：说明`，或 `- 一句完整的话` | 3–6 行 |
| `::: cards` | 并列的几个方面，各说一段 | `- 小标题：一段说明（70 字以内）` | 2–4 行 |
| `::: steps` | 有先后的步骤、测算链 | `1. 步骤名：怎么做（来源：依据）` | 3–5 行 |
| `::: timeline` | 有时间先后 | `- 时间：小标题：说明`，如 `- 2025 年 Q1：完成首批交付：3 家客户上线`；没有日期的先后关系可以写在一行：`调研立项 → 方案论证 → 试点交付` | 3–6 行 |
| `::: compare` | 两个对象逐项对比 | 管道表格：第一列是对比维度，后面每个对象一列 | 3–6 行 |
| `::: table` | 确实需要二维表 | 管道表格，每格 30 字以内 | 2–10 行 |
| `::: composition` | 各部分占多少 | `- 部分：数字：说明`，如 `- 涉军：62%：基本盘` | 3–5 行 |
| `::: kpi` | 一组关键数字 | `- 数值：名称：一句话说明`，如 `- 3,000 万：营收规模：同比增长 18%` | 3–4 行 |
| `::: roles` | 人或团队的分工 | `- 角色：职责（标签）` | 2–4 行 |
| `::: funnel` | 一级级收窄的数量 | `- 数量：层级：说明`，如 `- 300 条：销售线索：来自三条渠道` | 3–6 行 |
| `::: distribution` | 按类别或时期看分布 | `- 类别：数字`，如 `- Q1：250`；可另起一行 `说明：…` | 3–8 行 |
| `::: pairs` | 问题与对策、风险与应对 | `- 问题：应对` | 3–5 行 |

管道表格的写法（第一行是表头，第二行是横线）：
| 客户 | 诉求 | 打法 |
|---|---|---|
| 涉军单位 | 交付要快 | 提前备货 |

三、平台页（可选；写在哪里都行，平台会放到固定位置）
::: summary   结论摘要：`### 一句话结论`，下面 3–4 行 `- 要点名：一句话说明`
::: todo      需要用户补充的数据：每行一条，40 字以内，不超过 12 条
::: closing   收尾：`### 一句主张`，下面一行补充说明

四、写得不合规范时（平台自动处理，内容不会丢；但尽量按上表写）
标记不认识 → 按普通页排；行数超了 → 拆成「（续）」页；字数超了 → 截断；写不进所标版式 → 改排成要点页；
只有标题、没有正文的页 → 跳过。
【写法说明结束】
"""
from __future__ import annotations

import importlib
import importlib.util
import math
import os
import re
import sys
from pathlib import Path

from pptx import Presentation

try:
    from .base import RenderError, RenderResult, Renderer, register
except ImportError:  # 按路径单独加载（沙箱 worker）：没有包上下文，base.py 在同目录
    _spec = importlib.util.spec_from_file_location(
        "hanhai_server.docstudio.render.base", Path(__file__).resolve().parent / "base.py")
    _base = importlib.util.module_from_spec(_spec)
    sys.modules[_spec.name] = _base          # 先登记再执行：base.py 里的 @dataclass 要按模块名回查命名空间
    _spec.loader.exec_module(_base)
    RenderError, RenderResult, Renderer, register = (
        _base.RenderError, _base.RenderResult, _base.Renderer, _base.register)

__all__ = ["DEFAULT_THEME", "LAYOUTS", "PLATFORM", "PptxRenderer", "WRITING_GUIDE", "build_deck"]

_WRITING_A, _WRITING_B = "【给模型看的写法说明】", "【写法说明结束】"
WRITING_GUIDE: str = __doc__.split(_WRITING_A, 1)[1].split(_WRITING_B, 1)[0].strip("\n")   # 提示词原样引用


def _need_deps() -> None:
    """docgen.schema 依赖的 pydantic 在导入时就查：缺了让这一种格式在登记表里不可用（render/__init__ 只吞
    ImportError），别等任务排上队才失败。python-pptx 在文件头导入，同理。"""
    import pydantic  # noqa: F401


_need_deps()

# ============================ 常量 ============================

DEFAULT_THEME = "business-clean"
LAYOUTS = ("bullets", "cards", "steps", "timeline", "compare", "composition", "kpi", "roles", "funnel",
           "distribution", "pairs", "table")            # 与 docgen.schema.LAYOUTS 同序（单测钉住）
PLATFORM = ("summary", "todo", "closing")               # 平台页标记：不占章内位置，平台挪到固定位置
_CN = {"bullets": "要点页", "cards": "卡片页", "steps": "步骤页", "timeline": "时间轴", "compare": "对比页",
       "composition": "占比页", "kpi": "关键数字页", "roles": "分工页", "funnel": "漏斗页", "distribution": "分布页",
       "pairs": "对策页", "table": "表格页", "summary": "结论摘要", "todo": "待填清单", "closing": "收尾页"}
_HOW = {"bullets": "小标题：说明", "cards": "小标题：一段说明", "steps": "步骤名：说明（来源：依据）",
        "timeline": "时间：小标题：说明", "compare": "2–3 列的对比表格", "composition": "部分：数字：说明",
        "kpi": "数值：名称：说明", "roles": "角色：职责（标签）", "funnel": "数量：层级：说明",
        "distribution": "类别：数字", "pairs": "问题：应对", "table": "管道表格"}
# 「说明」（text）可以留空的版式：契约里必填是为了让模型写满；留空比整页降级成要点页更忠实于原稿
_TEXT_OPTIONAL = frozenset({"cards", "steps", "timeline", "kpi", "roles", "funnel"})
_COLS = {"bullets": ("head", "points"), "cards": ("head", "text"), "steps": ("head", "text", "source"),
         "timeline": ("time", "head", "text"), "kpi": ("value", "label", "text"), "funnel": ("value", "label", "text"),
         "roles": ("head", "text", "tag"), "pairs": ("head", "text"),
         "composition": ("label", "value", "text"), "distribution": ("label", "value")}     # 表格行按列位落字段
_ALIAS = {  # 标记写成了中文名 / 别名也认（提示词里只教英文 id）
    "要点": "bullets", "要点页": "bullets", "列表": "bullets", "bullet": "bullets",
    "卡片": "cards",
    "步骤": "steps", "流程": "steps", "step": "steps",
    "时间轴": "timeline", "时间线": "timeline", "历程": "timeline", "日程": "timeline",
    "对比": "compare", "对比页": "compare", "比较": "compare", "comparison": "compare",
    "占比": "composition", "结构": "composition", "构成": "composition", "比例": "composition",
    "关键数字": "kpi", "指标": "kpi", "关键指标": "kpi", "数字": "kpi", "kpis": "kpi",
    "分工": "roles", "角色": "roles", "职责": "roles", "role": "roles",
    "漏斗": "funnel",
    "分布": "distribution", "图表": "distribution", "柱状图": "distribution", "chart": "distribution",
    "配对": "pairs", "问题对策": "pairs", "对策": "pairs", "风险应对": "pairs", "风险": "pairs",
    "表格": "table",
    "摘要": "summary", "结论摘要": "summary", "结论": "summary", "总结": "summary", "abstract": "summary",
    "待填": "todo", "待补充": "todo", "补充数据": "todo", "需要补充的数据": "todo", "待办": "todo", "待补数据": "todo",
    "收尾": "closing", "结束": "closing", "结束页": "closing", "致谢": "closing", "谢谢": "closing", "end": "closing",
}
_CN_NUM = "一二三四五六七八九十"
_BLANK = "\ue000"                # 私用区字符：说明留空的条目先用它过 schema 校修，出结果时还原为空串
_FW = str.maketrans("０１２３４５６７８９％．", "0123456789%.")
_META_KEYS = {"presenter": "presenter", "author": "presenter", "汇报人": "presenter", "讲师": "presenter",
              "date": "date", "日期": "date", "org": "org", "单位": "org", "部门": "org"}
_DATE_UNITS = ("年", "月", "日", "天")

# ============================ 正则 ============================

_RE_HEAD = re.compile(r"^(#{1,6})\s*(.+?)\s*#*$")
_RE_HASH_ONLY = re.compile(r"^#+$")
_RE_RULE = re.compile(r"^(?:-[ \t]*){3,}$|^(?:\*[ \t]*){3,}$|^(?:_[ \t]*){3,}$|^(?:=[ \t]*){3,}$")
_RE_QUOTE = re.compile(r"^>\s?(.*)$")
_RE_NOTES = re.compile(r"^(?:讲者备注|演讲者备注|备注)\s*[:：]\s*(.*)$")
_RE_UL = re.compile(r"^(\s*)[-*+•·▪◦]\s+(.*)$")
_RE_OL = re.compile(r"^(\s*)(?:\d{1,2}[.．]\s+|\d{1,2}[、)）]\s*|[(（]\d{1,2}[)）]\s*)(.*)$")
_RE_BOX = re.compile(r"^\[[ xX]\]\s*")
_RE_IMG = re.compile(r"!\[([^\]]*)\]\(([^)]*)\)")
_RE_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_RE_BR = re.compile(r"<\s*br\s*/?\s*>", re.I)
_RE_TAG = re.compile(r"</?[a-zA-Z][^<>]*>")
_RE_STRONG = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_RE_EM = re.compile(r"(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])")
_RE_CODE = re.compile(r"`([^`]*)`")
_RE_ARROW = re.compile(r"\s*(?:-->|->|=>|—>|→|⟶|➔|➡|＞>)\s*")
_RE_LABEL = re.compile(r"^(单位|说明|注)\s*[:：]\s*(.*)$")
_PAUSE = re.compile(r"[，,、；;。！？]")
_RE_SOURCE = re.compile(r"[（(]\s*(?:数据来源|资料来源|来源|依据|出处)\s*[:：]\s*([^（）()]{1,60})[)）]\s*$")
_RE_TAGTAIL = re.compile(r"[（(【\[]\s*([^（）()【】\[\]]{1,12})\s*[)）】\]]\s*$")
_RE_NOT_TAG = re.compile(r"见|参|注|据|源|同上|待|略|详")
_RE_PREFIX = re.compile(r"^(?:约|近|超|超过|大于|多于|共|合计|总计|累计|达到|达)\s*")
_UW = ("元|美元|人民币|人|家|条|个|天|日|月|年|次|倍|分|台|套|件|单|户|所|项|度|吨|米|公里|小时|分钟|辆|架|艘|处|批|类"
       "|种|级|款|门|支|块|张|本|篇|份|期|届|轮|场|趟|站|线|方")
_NUM_CORE = r"[+\-−±]?\d[\d,]*(?:\.\d+)?"
_UNIT = rf"个百分点|%|{_UW}|[万亿千百](?:{_UW})?"
_RE_NUM = re.compile(rf"(?<![A-Za-z0-9.])({_NUM_CORE})\s*({_UNIT})?(?![A-Za-z0-9])")
_TW = (r"(?:19|20)\d{2}\s*(?:Q[1-4]|年(?:\s*Q[1-4])?(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?)?(?:\s*[上下]半年)?"
       r"|[-/.]\d{1,2}(?:[-/.]\d{1,2})?)"
       r"|Q[1-4]|第?[一二三四五六七八九十\d]{1,3}(?:季度|阶段|期)|[\u4e00-\u9fff]{1,6}(?:期|阶段)"
       r"|[上下]半年|年初|年中|年末|年底|近期|目前|现状|短期|中期|长期|远期|未来")
_RE_TIME = re.compile(rf"^{_TW}(?=\s|[:：，,、；;]|$)")
_RE_TIME_FULL = re.compile(rf"^{_TW}$")
_RE_MARK_TOKEN = re.compile(r"[\s（）()：:{}|]+")


# ============================ 依赖模块的取法 ============================

_PKG = Path(__file__).resolve().parents[2]          # hanhai_server/


def _dep(dotted: str, rel: str, alias: str):
    """同包的独立模块（只依赖标准库与第三方库）：进程里已有就用现成的；包能导入就正常导入；
    都不行（沙箱 worker 以 -P 启动，包目录不在 import 路径里）按路径加载并登记进 sys.modules
    ——与 sandbox_worker._load_engine 同一做法，登记进 sys.modules 是为了 pydantic 能按模块名解析注解。"""
    mod = sys.modules.get(dotted) or sys.modules.get(alias)
    if mod is not None:
        return mod
    try:
        return importlib.import_module(dotted)
    except ImportError:
        spec = importlib.util.spec_from_file_location(alias, _PKG / rel)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[alias] = mod
        spec.loader.exec_module(mod)
        return mod


def _schema():
    return _dep("hanhai_server.docgen.schema", "docgen/schema.py", "_hanhai_docstudio_pptx_schema")


def _engine():
    return _dep("hanhai_server.ppt_layouts", "ppt_layouts.py", "_hanhai_docstudio_pptx_layouts")


# ============================ 文本口径 ============================

def _plain(s) -> str:
    """行内标记 → 纯文本：去粗体 / 斜体 / 代码标记 / HTML 标签（<br> 当停顿），链接只留文字，图片留图注与引用名，压空白。"""
    s = str(s or "").replace("\u00a0", " ").replace("\u3000", " ").replace("\u200b", "").replace("\ufeff", "")
    s = _RE_IMG.sub(_img_text, s)
    s = _RE_LINK.sub(r"\g<1>", s)
    s = _RE_BR.sub("；", s)
    s = _RE_TAG.sub("", s)
    s = _RE_STRONG.sub(lambda m: m.group(1) or m.group(2) or "", s)
    s = _RE_EM.sub(r"\g<1>", s)
    s = _RE_CODE.sub(r"\g<1>", s)
    return re.sub(r"\s+", " ", s).strip()


def _img_text(m: re.Match) -> str:
    """图片语法 → 文字：图注 +（引用名）。演示里排不了插图，但「图注」「引用的是哪个附件」不能丢；网址不留。"""
    alt, ref = m.group(1).strip(), m.group(2).strip()
    named = ref if ref and len(ref) <= 20 and not re.match(r"^(?:https?:|data:|/|\.)", ref) else ""
    if alt:
        return f"{alt}（{named}）" if named and named != alt else alt
    return f"（插图：{ref}）" if ref else "（插图）"


def _tidy(s: str) -> str:
    return (s or "").strip(" \t,，、；;。！？:：")


def _colon_at(t: str) -> int:
    """第一个可以当「小标题：说明」分隔的冒号：全角冒号，或两边不是数字 / 斜杠的半角冒号（避开 10:30 与网址）。"""
    for i, ch in enumerate(t):
        if ch == "：" and i:
            return i
        if (ch == ":" and 0 < i < len(t) - 1 and t[i + 1] != "/" and t[i - 1] != "/"
                and not (t[i - 1].isdigit() and t[i + 1].isdigit())):
            return i
    return -1


def _split(text: str, head_max: int, whole_max: int | None = None, arrows: bool = False) -> tuple[str, str, str]:
    """一行 → (小标题, 余下的说明, 怎么分的)。冒号前不超过 head_max 字 → 按冒号分（arrows 版先认「问题 → 应对」的箭头）；
    否则在 head_max 字内的第一个停顿处断开——whole_max 给了且整行不超它时不断（整句当小标题）；
    都不分 → 整行当小标题、说明为空（""）。"""
    t = _plain(text)
    k = _colon_at(t)
    if arrows:
        m = _RE_ARROW.search(t)
        if m and 0 < m.start() <= head_max and (k <= 0 or m.start() < k) and t[m.end():].strip():
            return _tidy(t[:m.start()]), t[m.end():].strip(), "arrow"
    if 0 < k <= head_max and t[k + 1:].strip():
        return _tidy(t[:k]), t[k + 1:].strip(), "colon"
    if whole_max is not None and len(t) <= whole_max:
        return _tidy(t), "", ""
    for rx in (_PAUSE, re.compile(" ")):
        for m in rx.finditer(t):
            p = m.start()
            if p > head_max:
                break
            head, rest = _tidy(t[:p]), t[p + 1:].strip()
            if head and rest:
                return head, rest, "pause"
    return _tidy(t), "", ""


def _split_points(s: str, n: int = 3, width: int = 40) -> list[str]:
    """一段说明 → 若干条要点：先按句末（。；！？）分，仍超过 width 字的再按句内停顿（，、）分；超过 n 条时后面的并进最后一条。"""
    out: list[str] = []
    for sent in (x.strip() for x in re.findall(r"[^。；！？!?]+[。；！？!?]?", s)):
        if not sent:
            continue
        if len(sent) <= width:
            out.append(_tidy(sent) or sent)
            continue
        buf = ""
        for piece in re.findall(r"[^，、]+[，、]?", sent):
            if buf and len(buf) + len(piece) > width:
                out.append(buf)
                buf = ""
            buf += piece
        if buf:
            out.append(buf)
        out[-1] = out[-1].rstrip("，、 ")
    if len(out) > n:
        out = out[:n - 1] + ["；".join(out[n - 1:])]
    return [p.strip() for p in out if p.strip()]


def _sentences(text: str) -> list[str]:
    return [x.strip() for x in re.findall(r"[^。；！？!?]+[。；！？!?]?", text or "") if x.strip()]


def _parse_num(num: str) -> int | float:
    raw = num.translate(_FW).replace("−", "-").replace("，", "").replace(",", "")
    v = float(raw)
    return int(v) if v.is_integer() else v


def _pick_num(t: str):
    """文字里第一个「当数值用」的数字（跳过年月日这类日期）；没有返回 None。"""
    ms = list(_RE_NUM.finditer(t.translate(_FW)))
    real = [m for m in ms if (m.group(2) or "") not in _DATE_UNITS]
    return (real or ms or [None])[0]


def _value_str(num: str, unit: str) -> str:
    s = f"{num}{unit}" if unit in ("%", "个百分点") or not unit else f"{num} {unit}"
    if len(s) > 10:
        s = s.replace(" ", "")
    while len(s) > 10 and "." in s:
        s = s[:-1]
    return s.rstrip(".")


def _norm_time(s: str) -> str:
    s = _plain(s.translate(_FW))
    return re.sub(r"\s+", "", s) if len(s) > 12 else s


def _cont(title: str, k: int = 1) -> str:
    """拆页 / 降级后的续页标题：原标题 + （续）；原标题接近 30 字上限时先收短。"""
    t = (title or "").strip()
    if len(t) > 27:
        t = t[:26].rstrip("，、；：,;: ") + "…"
    return t + ("（续）" if k <= 1 else f"（续{_CN_NUM[k - 2] if k <= 11 else k - 1}）")


def _is_list(raw: str) -> bool:
    return bool(_RE_UL.match(raw) or _RE_OL.match(raw))


# ============================ 条目：一行 → 版式字段 ============================

def _item_bullets(text: str, subs: list[str], no: int = 0) -> dict | None:
    head, rest, how = _split(text, 16, whole_max=60)
    if not head:
        return None
    if subs:
        pts = ([rest] if rest else []) + [_plain(x) for x in subs]
    elif how or len(head) <= 60:
        pts = _split_points(rest) if rest else []
    else:
        k = _colon_at(head)      # 整句超长、冒号前又超过 16 字：冒号后内容多就截小标题、保住说明
        if k > 16 and 16 + min(len(head) - k - 1, 120) > 60:
            head, pts = head[:k], _split_points(head[k + 1:])
        else:
            pts = []
    pts = [p for p in pts if p]
    if len(pts) > 3:
        pts = pts[:2] + ["；".join(pts[2:])]
    return {"head": head, "points": pts}


def _item_cards(text: str, subs: list[str], no: int = 0) -> dict | None:
    head, rest, _ = _split(text, 12)
    if not head or len(head) > 12:
        return None
    return {"head": head, "text": "；".join(x for x in [rest] + [_plain(s) for s in subs] if x)}


def _item_steps(text: str, subs: list[str], no: int = 0) -> dict | None:
    src = ""
    m = _RE_SOURCE.search(text)
    if m:
        src, text = m.group(1).strip(), text[:m.start()].rstrip()
    head, rest, _ = _split(text, 16)
    if not head or len(head) > 16:
        return None
    return {"head": head, "text": "；".join(x for x in [rest] + [_plain(s) for s in subs] if x), "source": _plain(src)}


def _item_timeline(text: str, subs: list[str], no: int = 0) -> dict | None:
    """「时间：小标题：说明」；也认「2025 年 Q1 完成首批交付，3 家客户上线」；没有时间的条目用「阶段一」当时间标。"""
    t = _plain(text)
    k = _colon_at(t)
    left = t[:k].strip() if k > 0 else ""
    when, rest = "", t
    if left and len(left) <= 12 and (_RE_TIME_FULL.match(left.translate(_FW)) or _colon_at(t[k + 1:]) >= 0):
        when, rest = left, t[k + 1:].strip()
    else:
        m = _RE_TIME.match(t.translate(_FW))
        if m and (not left or len(left.translate(_FW)) >= m.end()):
            when, rest = m.group(), t[m.end():].lstrip("：:，,、 ")
    head, body, _ = _split(rest, 16)
    if not head:
        return None
    body = "；".join(x for x in [body] + [_plain(s) for s in subs] if x)
    return {"time": _norm_time(when) or f"阶段{_CN_NUM[no - 1] if no <= 10 else no}", "head": head, "text": body}


def _item_value(text: str, subs: list[str], label_max: int) -> dict | None:
    """关键数字 / 漏斗的一行：「数值：名称：说明」「营收规模 3,000 万 同比增长 18%」「3,000 万 营收规模，…」都认。"""
    t = _plain(text).translate(_FW)
    k = _colon_at(t)
    left = t[:k].strip() if k > 0 else ""
    body = ""
    m0 = _pick_num(left) if left and len(left) <= 10 else None
    if m0 is not None and m0.group(0).replace(" ", "") == left.replace(" ", ""):
        value = _value_str(m0.group(1), m0.group(2) or "")
        label, body, _ = _split(t[k + 1:].strip(), label_max)
    else:
        m = _pick_num(t)
        if m is None:
            return None
        value = _value_str(m.group(1), m.group(2) or "")
        before = _RE_PREFIX.sub("", _tidy(t[:m.start()]))
        after = t[m.end():].strip(" ：:，,、；;")
        if before:
            label, tail = _cut_label(before, label_max)
            body = "；".join(x for x in [tail, after] if x)
        else:
            label, body, _ = _split(after, label_max)
    if len(label) > label_max:
        label, tail = _cut_label(label, label_max)
        body = "；".join(x for x in [tail, body] if x)
    if not value or not label:
        return None
    if subs:
        body = "；".join(x for x in [body] + [_plain(s) for s in subs] if x)
    return {"value": value, "label": label, "text": body}


def _item_roles(text: str, subs: list[str], no: int = 0) -> dict | None:
    tag = ""
    m = _RE_TAGTAIL.search(text)
    if m and not _RE_NOT_TAG.search(m.group(1)):
        tag, text = m.group(1).strip(), text[:m.start()].rstrip()
    head, rest, _ = _split(text, 14)
    if not head or len(head) > 14:
        return None
    return {"head": head, "text": "；".join(x for x in [rest] + [_plain(s) for s in subs] if x), "tag": tag}


def _item_pairs(text: str, subs: list[str], no: int = 0) -> dict | None:
    head, rest, _ = _split(text, 16, arrows=True)
    body = "；".join(x for x in [rest] + [_plain(s) for s in subs] if x)
    if not head or len(head) > 16 or not body:
        return None
    return {"head": head, "text": body}


def _cut_label(s: str, limit: int) -> tuple[str, str]:
    """「标签」太长：在 limit 字内最后一个停顿处断开，后半句并进说明。"""
    s = _tidy(s)
    if len(s) <= limit:
        return s, ""
    cut = [m for m in _PAUSE.finditer(s) if 0 < m.start() <= limit]
    if cut:
        m = cut[-1]
        return _tidy(s[:m.start()]), s[m.end():].strip()
    return s[:limit].strip(), s[limit:].strip()


def _item_value_kpi(text: str, subs: list[str], no: int = 0) -> dict | None:
    return _item_value(text, subs, 12)


def _item_value_funnel(text: str, subs: list[str], no: int = 0) -> dict | None:
    return _item_value(text, subs, 10)


def _item_share(text: str, subs: list[str], label_max: int) -> dict | None:
    """占比 / 分布的一行：「部分：数字：说明」「Q1：250」「营收 3.2 亿元」——取第一个当数值用的数字。"""
    t = _plain(text).translate(_FW)
    m = _pick_num(t)
    if m is None:
        return None
    before = _RE_PREFIX.sub("", _tidy(t[:m.start()]))
    after = t[m.end():].strip(" ：:，,、；;")
    if before:
        label, tail = _cut_label(before, label_max)
        note = "；".join(x for x in [tail, after] if x)
    else:
        label, note, _ = _split(after, label_max)
    if len(label) > label_max:
        label, tail = _cut_label(label, label_max)
        note = "；".join(x for x in [tail, note] if x)
    if not label:
        return None
    if subs:
        note = "；".join(x for x in [note] + [_plain(s) for s in subs] if x)
    return {"label": label, "value": _parse_num(m.group(1)), "text": note, "_unit": m.group(2) or ""}


# 各版式的条目解析器：统一签名 (一行文字, 子项, 条目序号) → 条目 dict；写不进这一版式返回 None
_ITEMS = {"bullets": _item_bullets, "cards": _item_cards, "steps": _item_steps, "timeline": _item_timeline,
          "kpi": _item_value_kpi, "funnel": _item_value_funnel, "roles": _item_roles, "pairs": _item_pairs,
          "composition": lambda t, s, n: _item_share(t, s, 10), "distribution": lambda t, s, n: _item_share(t, s, 8)}


def _from_cells(layout: str, cells: list[str]) -> dict | None:
    """表格行 → 条目：按列位对应版式字段（第 1 列 = 第 1 个字段）；多出的列并进最后一个字段。"""
    cols = _COLS[layout]
    it: dict = {}
    for i, name in enumerate(cols):
        tail = cells[i:] if i == len(cols) - 1 else cells[i:i + 1]
        if name == "points":
            it["points"] = [c for c in tail if c][:3]
        elif name == "value" and layout in ("composition", "distribution"):
            m = _pick_num(" ".join(c for c in tail if c))
            if m is None:
                return None
            it["value"], it["_unit"] = _parse_num(m.group(1)), m.group(2) or ""
        else:
            it[name] = "；".join(c for c in tail if c)
    return it


def _page_unit(items: list[dict], hint: str) -> str | None:
    """占比 / 分布页的单位：各项单位一致就用它，都没写用「单位：」行；不一致返回 None（画在一起会误导）。"""
    units = {it["_unit"] for it in items if it.get("_unit")}
    if len(units) > 1:
        return None
    if units:
        return units.pop()
    return _tidy(hint)[:8] if hint else ""


def _expand_arrows(units: list[dict]) -> list[dict]:
    """「调研立项 → 方案论证 → 试点交付」一行拆成几个时间轴条目。"""
    out: list[dict] = []
    for u in units:
        segs = [x.strip() for x in _RE_ARROW.split(u["text"])] if "text" in u else []
        if len(segs) >= 2 and all(segs):
            out.extend({"text": x, "subs": list(u["subs"]) if i == len(segs) - 1 else []} for i, x in enumerate(segs))
        else:
            out.append(u)
    return out


def _parts(n: int, lo: int, hi: int) -> list[tuple[int, int, bool]]:
    """n 条 → 各页的 [起, 止) 与「是不是这个版式排得下的一页」：不超上限就一页；超了均衡拆分（每页都在 lo–hi）；
    均衡后仍有不足 lo 条的尾段（如关键数字 5 条 → 4 + 1）→ 首页排满上限，余量单独标出，由调用方并成要点页。"""
    if n <= hi:
        return [(0, n, True)]
    k = math.ceil(n / hi)
    base, rem = divmod(n, k)
    if base >= lo:
        out, start = [], 0
        for i in range(k):
            size = base + (1 if i < rem else 0)
            out.append((start, start + size, True))
            start += size
        return out
    return [(0, hi, True), (hi, n, False)]


def _range(layout: str) -> tuple[int, int]:
    """版式的条数 / 行数上下限：直接读 docgen.schema 严格模型的约束，不另抄一张表。"""
    f = _schema().PAGE_MODELS[layout].model_fields["rows" if layout in ("compare", "table") else "items"]
    lo = hi = 0
    for m in f.metadata:
        hi = getattr(m, "max_length", None) or hi
        lo = getattr(m, "min_length", None) or lo
    return lo, hi


# ============================ schema 校修 ============================

def _strip_issue(s: str) -> str:
    s = str(s)
    for p in (_schema().FIXED_PREFIX, _schema().REWORK_PREFIX):
        if s.startswith(p):
            return s[len(p):]
    return s


def _check(raw: dict, pos: str) -> tuple[dict | None, list[str], list[str]]:
    """docgen.schema 校修一页 → (合法页的 dict | None, schema 自动修了的清单, 修不了的清单)。
    说明可留空的版式（_TEXT_OPTIONAL）：没写说明的条目先用占位符过校验（其余字段照样按契约裁剪），出结果时还原为空串。"""
    S = _schema()
    probe = dict(raw)
    blanks = []
    if raw.get("layout") in _TEXT_OPTIONAL and isinstance(raw.get("items"), list):
        items = [dict(it) for it in raw["items"]]
        for i, it in enumerate(items):
            if not str(it.get("text") or "").strip():
                it["text"] = _BLANK
                blanks.append(i)
        probe["items"] = items
    model, issues = S.coerce_page(probe, pos)
    fixed = [_strip_issue(s) for s in issues if not s.startswith(S.REWORK_PREFIX)]
    rework = [_strip_issue(s) for s in issues if s.startswith(S.REWORK_PREFIX)]
    if model is None:
        return None, fixed, rework
    d = model.model_dump()
    for i in blanks:
        d["items"][i]["text"] = ""
    return d, fixed, rework


def _slim(raw: dict) -> dict:
    """schema 不收、但版式引擎排得了的要点页（正文只有 1–2 条）：按契约的字数上限裁一遍后原样交给引擎。"""
    nt = _schema().norm_text
    return {"layout": "bullets", "title": nt(raw["title"], 30) or "要点页", "kicker": nt(raw["kicker"], 24),
            "items": [{"head": nt(it["head"], 60) or "（空）", "points": [nt(p, 40) for p in it.get("points") or []][:3]}
                      for it in raw["items"]],
            "notes": nt(raw["notes"], 200)}


# ============================ Markdown 解析 ============================

class _Doc:
    """解析中的文档：标题 / 副标题、章列表（第一项可以是隐含章 = 第一个二级标题之前的内容）、正在收集的页。"""

    def __init__(self) -> None:
        self.title = ""
        self.subtitle = ""
        self.n_h3 = 0
        self.chapters: list[dict] = []
        self.page: dict | None = None
        self.adopt: tuple[list, dict] | None = None     # #### 小标题之后跟随的列表项并进它的 points
        self.carry: tuple | None = None                 # 上一行是列表项：紧随的缩进行是它的续行

    @property
    def ch(self) -> dict:
        if not self.chapters:
            self.chapters.append({"title": "", "tagline": "", "lead": [], "pages": [], "implicit": True})
        return self.chapters[-1]


def _new_page(title: str) -> dict:
    return {"title": title, "layout": "", "mark": "", "mark_known": True, "kicker": "", "notes": "", "quotes": [],
            "blocks": [], "fallback": ""}


def _blocks(doc: _Doc) -> list:
    return doc.page["blocks"] if doc.page is not None else doc.ch["lead"]


def _start(doc: _Doc, title: str) -> dict:
    doc.page = _new_page(title)
    doc.carry = None
    return doc.page


def _flush(doc: _Doc) -> None:
    if doc.page is not None:
        doc.ch["pages"].append(doc.page)
        doc.page = None
    doc.adopt = None
    doc.carry = None


def _resolve(mark: str) -> tuple[str, bool]:
    tok = _RE_MARK_TOKEN.split(mark.strip().strip("`*").lower(), maxsplit=1)[0]
    if not tok:
        return "", True
    if tok in LAYOUTS or tok in PLATFORM:
        return tok, True
    return _ALIAS.get(tok, ""), tok in _ALIAS


def _heading(doc: _Doc, level: int, text: str) -> None:
    if not text:
        return
    if level == 1 and not doc.title and not doc.n_h3:
        doc.title = text
        return
    if level <= 2:
        _flush(doc)
        doc.chapters.append({"title": text, "tagline": "", "lead": [], "pages": [], "implicit": False})
        return
    if level == 3:
        pg = doc.page
        if pg is not None and pg["layout"] and not (pg["blocks"] or pg["quotes"] or pg["title"]):
            pg["title"], pg["fallback"] = text, ""       # 「::: 标记」写在标题前面：标记归这一页
            return
        _flush(doc)
        doc.n_h3 += 1
        _start(doc, text)
        return
    blocks = _blocks(doc)
    blk = {"t": "list", "items": [{"text": text, "subs": [], "ind": 0}], "base": 0}
    blocks.append(blk)                                  # 四级标题 = 下面那份列表的小标题
    doc.adopt = (blocks, blk["items"][0])


def _mark(doc: _Doc, body: str) -> None:
    name, known = _resolve(body)
    pg = doc.page
    if pg is not None and (pg["blocks"] or pg["layout"]):
        _flush(doc)
        pg = None
    if pg is None:
        pg = _start(doc, "")
    pg["layout"], pg["mark"], pg["mark_known"] = name, body.strip()[:24], known
    if not pg["fallback"]:
        pg["fallback"] = _CN.get(name, "") or "正文"


def _quote(doc: _Doc, text: str) -> None:
    """引用行：标题后 = 副标题，章标题后 = 章的一句话，页标题后 = 页的副题；其余当正文（超过 60 字的也算正文）。"""
    pg = doc.page
    if pg is not None:
        if pg["blocks"] or len(text) > 60:
            pg["blocks"].append({"t": "para", "text": text})
            doc.adopt = None
        else:
            pg["quotes"].append(text)
        return
    ch = doc.ch
    short = len(text) <= 60
    if ch["implicit"] and short and not doc.subtitle and not ch["lead"] and not ch["pages"]:
        doc.subtitle = text
    elif not ch["implicit"] and short and not ch["tagline"] and not ch["lead"] and not ch["pages"]:
        ch["tagline"] = text
    else:
        ch["lead"].append({"t": "para", "text": text})


def _notes(doc: _Doc, text: str) -> None:
    pg = doc.page or (doc.ch["pages"][-1] if doc.ch["pages"] else None)
    if pg is not None and text:
        pg["notes"] = f"{pg['notes']}\n{text}".strip()


def _para(doc: _Doc, text: str) -> None:
    if text:
        _blocks(doc).append({"t": "para", "text": text})
        doc.adopt = None


def _list_item(doc: _Doc, indent: int, text: str) -> None:
    if not text:
        return
    blocks = _blocks(doc)
    if doc.adopt is not None and doc.adopt[0] is blocks:
        doc.adopt[1]["subs"].append(text)
        doc.carry = None
        return
    blk = blocks[-1] if blocks else None
    if not blk or blk.get("t") != "list":
        blk = {"t": "list", "items": [], "base": indent}
        blocks.append(blk)
    it = {"text": text, "subs": [], "ind": indent, "sub_ind": indent}
    if indent >= blk["base"] + 2 and blk["items"]:
        last = blk["items"][-1]
        if last["subs"] and indent >= last["sub_ind"] + 2:
            last["subs"][-1] += "；" + text          # 第三层并入上一条
            doc.carry = None
            return
        last["subs"].append(text)
        last["sub_ind"] = indent
        doc.carry = ("sub", last)
    else:
        blk["items"].append(it)
        doc.carry = ("item", it)


def _cont_line(carry: tuple, text: str) -> None:
    """列表项的续行（缩进的普通文字行）：接在那一项后面。"""
    kind, target = carry
    if kind == "item":
        prev = target["text"]
        glue = " " if (re.search(r"[A-Za-z0-9]$", prev) and re.match(r"[A-Za-z0-9]", text)) else ""
        target["text"] += glue + text
    else:
        target["subs"][-1] += text


def _cells(line: str) -> list[str]:
    parts = re.split(r"(?<!\\)\|", line)
    if parts and not parts[0].strip():
        parts = parts[1:]
    if parts and not parts[-1].strip():
        parts = parts[:-1]
    return [_plain(p.replace("\\|", "|")) for p in parts]


def _is_sep(cells: list[str]) -> bool:
    return bool(cells) and all(re.fullmatch(r":?[-—－=]{1,}:?", c) for c in cells)


def _table(doc: _Doc, rows: list[str]) -> None:
    cells = [_cells(r) for r in rows]
    keep = [c for c in cells if not _is_sep(c)]
    head, body = (keep[0], keep[1:]) if len(keep) >= 2 else (None, keep)
    _blocks(doc).append({"t": "table", "head": head, "rows": body})
    doc.adopt = None


def _parse(md: str) -> _Doc:
    doc = _Doc()
    lines = str(md or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    k, n, fence, first = 0, len(lines), "", True
    while k < n:
        raw = lines[k].rstrip()
        s = raw.strip()
        if not s:
            doc.carry = None
            k += 1
            continue
        if first and s == "---":                      # YAML 头：跳到下一行 ---
            k += 1
            while k < n and lines[k].strip() != "---":
                k += 1
            first, k = False, k + 1
            continue
        first = False
        prev_carry, doc.carry = doc.carry, None
        if s[:3] in ("```", "~~~"):
            fence = "" if fence == s[:3] else (fence or s[:3])
            k += 1
            continue
        if fence:
            _para(doc, _plain(s))
            k += 1
            continue
        if _RE_HASH_ONLY.match(s) or _RE_RULE.match(s):
            k += 1
            continue
        m = _RE_HEAD.match(s)
        if m:
            _heading(doc, len(m.group(1)), _plain(m.group(2)))
            k += 1
            continue
        if s.startswith(":::"):
            _mark(doc, s[3:])
            k += 1
            continue
        if "|" in s and not _is_list(raw):
            rows, j = [], k
            while j < n:
                t = lines[j].strip()
                if t and "|" in t and not _is_list(lines[j].rstrip()) and not t.startswith((">", ":::")) \
                        and not _RE_HEAD.match(t):
                    rows.append(t)
                    j += 1
                else:
                    break
            if len(rows) >= 2 or rows[0].startswith("|"):
                _table(doc, rows)
                k = j
                continue
        m = _RE_QUOTE.match(s)
        if m:
            inner = m.group(1).strip()
            if inner:
                nm = _RE_NOTES.match(inner)
                if nm:
                    _notes(doc, nm.group(1))
                elif inner.startswith(":::"):
                    _mark(doc, inner[3:])
                else:
                    _quote(doc, _plain(inner))
            k += 1
            continue
        m = _RE_NOTES.match(s)
        if m:
            _notes(doc, m.group(1))
            k += 1
            continue
        m = _RE_UL.match(raw) or _RE_OL.match(raw)
        if m:
            _list_item(doc, len(m.group(1).expandtabs(4)), _RE_BOX.sub("", m.group(2)).strip())
            k += 1
            continue
        if prev_carry is not None and raw[:1] in (" ", "\t"):
            _cont_line(prev_carry, _plain(s))
            k += 1
            continue
        _para(doc, _plain(s))
        k += 1
    _flush(doc)
    return doc


def _units(blocks: list[dict]) -> list[dict]:
    """页面正文 → 「条目」序列（保持先后）：列表项 {text, subs}；表格的数据行 {cells}（按列位落字段）；段落按句拆 {text}。"""
    out: list[dict] = []
    for b in blocks:
        if b["t"] == "list":
            out.extend({"text": it["text"], "subs": list(it["subs"])} for it in b["items"] if it["text"])
        elif b["t"] == "table":
            out.extend({"cells": list(r)} for r in b["rows"] if any(r))
        elif b["t"] == "para":
            out.extend({"text": x, "subs": []} for x in _sentences(b["text"]))
    return out


def _unit_text(u: dict) -> str:
    if "cells" in u:
        return " ｜ ".join(c for c in u["cells"] if c)
    return "；".join([u["text"]] + list(u.get("subs") or []))


def _fit_row(row: list[str], n: int) -> list[str]:
    """行列数对不上：少的补空，多出的格并进最后一格（不丢字）。"""
    row = list(row)
    if len(row) < n:
        return row + [""] * (n - len(row))
    return row[:n - 1] + ["；".join(c for c in row[n - 1:] if c)]


class _Builder:
    def __init__(self) -> None:
        self.warns: list[str] = []
        self.summary: list[dict] = []
        self.n_sum = 0
        self.headline = ""
        self.todo: list[str] = []
        self.n_todo = 0
        self.closing: dict | None = None

    def warn(self, msg: str) -> None:
        msg = str(msg or "").strip()
        if msg and msg not in self.warns:
            self.warns.append(msg)

    def _issues(self, issues: list[str]) -> None:
        for s in issues:
            self.warn(s)

    # ---------- 入口 ----------

    def run(self, doc: _Doc, title: str, meta: dict, sources: list[str]) -> tuple[dict, list[str]]:
        chapters = self._chapters(doc)
        title = (title or "").strip() or doc.title
        if not title:
            title = "未命名演示"
            self.warn("没有一级标题（# 演示标题），封面用了「未命名演示」")
        chs: list[dict] = []
        no = 0
        for ch in chapters:
            pages: list[dict] = []
            for pg in ch["pages"]:
                no += 1
                pos = f"源稿第{no}页"
                if pg["layout"] in PLATFORM:
                    pages.extend(self._platform(pg["layout"], pg, f"{pos}「{(pg['title'] or _CN[pg['layout']])[:16]}」"))
                    continue
                if not pg["blocks"]:
                    if pg["kicker"]:                    # 只有副题的页：副题就是正文
                        pg["blocks"].append({"t": "para", "text": pg["kicker"]})
                        pg["kicker"] = ""
                    else:
                        if pg["title"]:
                            self.warn(f"{pos}「{pg['title'][:20]}」没有正文，已跳过")
                        continue
                pages.extend(self._content(pos, pg))
            if pages:
                chs.append({"title": self._chapter_title(ch["title"]), "tagline": self._tagline(ch["tagline"]),
                            "pages": pages})
        self._merge_chapters(chs)
        n_pg = sum(len(c["pages"]) for c in chs)
        if not n_pg:
            raise RenderError("正文里没有可出的页面：每个三级标题（###）是一页，标题下要有正文",
                              reason="markdown has no content pages")
        if len(chs) < 3:
            self.warn(f"全文只有 {len(chs)} 章（建议 3–5 章），已照常出稿")
        for c in chs:
            name = c["title"][:12]
            if len(c["pages"]) == 1:
                self.warn(f"「{name}」只有 1 页（建议每章 2–5 页），已照常出稿")
            elif len(c["pages"]) > 5:
                self.warn(f"「{name}」有 {len(c['pages'])} 页（建议每章 2–5 页），已照常出稿")
        top = {"title": title, "subtitle": doc.subtitle, "meta": meta, "todo": self.todo, "sources": sources}
        if self.closing and any(self.closing.values()):
            top["closing"] = self.closing
        if len(self.summary) >= 3:
            top["summary"] = {"headline": self.headline, "points": self.summary}
        top, issues = self._shell(top)
        self._issues(issues)
        if 0 < len(self.summary) < 3:
            top["summary"] = self._slim_summary()
            self.warn(f"结论摘要只有 {len(self.summary)} 条（建议 3–4 条），已照常出稿")
        top["chapters"] = chs
        return _schema().spec_dict(top), list(self.warns)

    # ---------- 章与页的整理 ----------

    def _chapters(self, doc: _Doc) -> list[dict]:
        """隐含章命名、章下直接写的正文变成一页、全文没有三级标题时二级标题就是页（平铺写法）。"""
        has_real = any(not c["implicit"] for c in doc.chapters)
        out: list[dict] = []
        flat_pages: list[dict] = []
        for ch in doc.chapters:
            lead, pages, tag = list(ch["lead"]), list(ch["pages"]), ch["tagline"]
            for pg in pages:                           # 页首的引用行 = 副题；多出来的引用当正文
                quotes = pg.pop("quotes", [])
                if quotes and len(quotes[0]) <= 60:
                    pg["kicker"] = quotes[0]
                    quotes = quotes[1:]
                pg["blocks"] = [{"t": "para", "text": q} for q in quotes] + pg["blocks"]
            if doc.n_h3 == 0:                          # 平铺：二级标题当页，全部进一个隐含章
                if ch["implicit"]:
                    if lead:
                        flat_pages.append({**_new_page("正文"), "blocks": lead})
                    flat_pages.extend(pages)
                    continue
                head = {**_new_page(ch["title"]), "kicker": tag, "blocks": lead, "fallback": "概述"}
                if pages and not pages[0]["title"]:    # 「::: 标记」先于标题写的页：章名当它的标题
                    first = pages[0]
                    first["title"], first["fallback"] = ch["title"], ""
                    first["kicker"] = first["kicker"] or tag
                    first["blocks"] = lead + first["blocks"]
                else:
                    flat_pages.append(head)
                flat_pages.extend(pages)
                continue
            if ch["implicit"]:
                if lead or pages:
                    name = "前言" if has_real else "正文"
                    if lead:
                        pages.insert(0, {**_new_page(name), "blocks": lead})
                    out.append({"title": name, "tagline": "", "pages": pages})
                continue
            if lead:
                if not tag and len(lead) == 1 and lead[0]["t"] == "para" and len(lead[0]["text"]) <= 30:
                    tag = lead[0]["text"]                 # 章标题下的一句话 = 章的说明
                else:
                    pages.insert(0, {**_new_page(ch["title"]), "blocks": lead, "fallback": "概述"})
            out.append({"title": ch["title"], "tagline": tag, "pages": pages})
        if doc.n_h3 == 0:
            return [{"title": "正文", "tagline": "", "pages": flat_pages}] if flat_pages else []
        return out

    def _merge_chapters(self, chs: list[dict]) -> None:
        """章超过 5 个：目录页排不下，页数最少的章并入相邻章（首章并入后一章，其余并入前一章）。"""
        while len(chs) > 5:
            i = min(range(len(chs)), key=lambda j: (len(chs[j]["pages"]), j))
            if i == 0:
                i = 1
            a, b = chs[i - 1], chs[i]
            a["pages"].extend(b["pages"])
            a["_merged"] = a.get("_merged", []) + [b["title"]]
            self.warn(f"章超过 5 个（目录页最多排 5 章），已把「{b['title']}」并入「{a['title']}」")
            del chs[i]
        for c in chs:
            if c.get("_merged"):
                c["tagline"] = c["tagline"] or ("含：" + "、".join(c["_merged"]))[:30]
                c.pop("_merged")

    def _chapter_title(self, raw) -> str:
        nt = _schema().norm_text
        t = nt(raw) or str(raw or "").strip()
        if len(t) > 12:
            self.warn(f"章名「{t[:18]}」超过 12 字，已截断")
            t = nt(t, 12)
        return t or "未命名章节"

    def _tagline(self, raw) -> str:
        nt = _schema().norm_text
        t = nt(raw)
        if len(t) > 30:
            self.warn(f"章的说明「{t[:18]}…」超过 30 字，已截断")
            t = nt(t, 30)
        return t

    # ---------- 平台页 ----------

    def _platform(self, kind: str, pg: dict, pos: str) -> list[dict]:
        units = _units(pg["blocks"])
        if not units:
            return []
        title = pg["title"]
        if kind == "closing":
            if self.closing is None:
                self.closing = {"text": title, "sub": "；".join(_unit_text(u) for u in units)}
                return []
            self.warn(f"{pos} 收尾页只出一张，这里的 ::: closing 改排在正文里")
            return self._as_bullets(units, title or "收尾", pg["kicker"], pg["notes"], pos)
        if kind == "todo":
            items = [x for x in (_unit_text(u) for u in units) if x]
            take = items[:max(0, 12 - self.n_todo)]
            self.n_todo += len(take)
            self.todo.extend(take)
            rest = items[len(take):]
            if rest:
                self.warn(f"{pos} 待填清单最多 12 条，多出的 {len(rest)} 条改排在正文里")
                return self._as_bullets([{"text": x, "subs": []} for x in rest], "需要你补充的数据（续）", "",
                                        pg["notes"], pos)
            return []
        pts = [self._point(u) for u in units]
        keep = [p for p in pts if p]
        take = keep[:max(0, 4 - self.n_sum)]
        if take and not self.headline:
            self.headline = title
        self.n_sum += len(take)
        self.summary.extend(take)
        if len(keep) > len(take):
            self.warn(f"{pos} 结论摘要最多 4 条，多出的 {len(keep) - len(take)} 条改排在正文里")
            rest_units = [u for u, p in zip(units, pts) if p][len(take):]
            return self._as_bullets([{"text": _unit_text(u), "subs": []} for u in rest_units],
                                    _cont(title or "结论摘要"), "", pg["notes"], pos)
        return []

    @staticmethod
    def _point(u: dict) -> dict | None:
        t, x, _ = _split(u["text"], 16, whole_max=16)
        if not t:
            return None
        return {"title": t, "text": "；".join(y for y in [x] + [_plain(s) for s in u.get("subs") or []] if y)}

    def _slim_summary(self) -> dict:
        nt = _schema().norm_text
        return {"headline": nt(self.headline, 30),
                "points": [{"title": nt(p["title"], 16), "text": nt(p["text"], 60)} for p in self.summary]}

    def _shell(self, top: dict) -> tuple[dict, list[str]]:
        """顶层字段（标题 / 副标题 / 封面信息 / 摘要 / 收尾 / 待填 / 来源）交给 docgen.schema.coerce 裁剪；章与页已逐页校过。"""
        S = _schema()
        raw, blanks = dict(top), []
        if isinstance(raw.get("summary"), dict):
            pts = [dict(p) for p in raw["summary"].get("points") or []]
            for i, p in enumerate(pts):
                if not str(p.get("text") or "").strip():
                    p["text"] = _BLANK
                    blanks.append(i)
            raw["summary"] = {**raw["summary"], "points": pts}
        spec, issues = S.coerce({**raw, "chapters": []})
        out = S.spec_dict(spec)
        for k in ("chapters", "theme"):
            out.pop(k, None)
        if isinstance(out.get("summary"), dict):
            for i in blanks:
                out["summary"]["points"][i]["text"] = ""
        for k in ("summary", "closing", "todo", "sources"):
            if not out.get(k):
                out.pop(k, None)
        cl = out.get("closing")
        if isinstance(cl, dict) and not any(str(x).strip() for x in cl.values()):
            out.pop("closing", None)
        return out, [_strip_issue(s) for s in issues if not _strip_issue(s).startswith("chapters")]

    # ---------- 内容页 ----------

    def _content(self, pos: str, pg: dict) -> list[dict]:
        want = pg["layout"]
        nt = _schema().norm_text
        title = pg["title"] if nt(pg["title"]) else (pg["fallback"] or _CN.get(want, "要点页"))
        pos = f"{pos}「{title[:16]}{'…' if len(title) > 16 else ''}」"   # 告警里的位置：源稿页序 + 标题
        if pg["mark"] and not pg["mark_known"]:
            self.warn(f"{pos} 版式标记「{pg['mark']}」不认识，已按普通页排")
        blocks = pg["blocks"]
        tbl = next((b for b in blocks if b["t"] == "table"), None)
        kicker, note, unit_hint, dist_note = pg["kicker"], pg["notes"], "", ""
        units: list[dict] = []
        for u in _units(blocks):
            m = _RE_LABEL.match(u["text"]) if "text" in u else None
            if m and m.group(1) == "注":
                note = f"{note}\n{m.group(2)}".strip()
                continue
            if m and m.group(1) == "单位" and want in ("composition", "distribution"):
                unit_hint = m.group(2)
                continue
            if m and m.group(1) == "说明" and want == "distribution":
                dist_note = m.group(2)
                continue
            units.append(u)
        if want in ("compare", "table") or (not want and tbl is not None):
            pages, why = self._table_pages(want or "table", title, kicker, note, tbl, units, pos)
        elif want:
            if not kicker and tbl is not None and tbl["head"] and any("cells" in u for u in units):
                kicker = " ｜ ".join(tbl["head"])       # 表格当列表版式用：表头这行字不丢，放到位副题
            pages, why = self._list_pages(want, title, kicker, note, units, pos, unit_hint, dist_note)
        else:
            return self._as_bullets(units, title, kicker, note, pos)
        if pages is not None:
            return pages
        return self._as_bullets(units, title, kicker, note, pos, why)

    def _table_pages(self, layout, title, kicker, notes, tbl, units, pos) -> tuple[list[dict] | None, str]:
        if tbl is None:
            return None, f"排不进{_CN[layout]}（要写成管道表格）"
        cols = [c for c in (tbl["head"] or [])]
        rows = [list(r) for r in tbl["rows"] if any(r)]
        if not rows:
            return None, f"排不进{_CN[layout]}（表格只有表头、没有数据行）"
        ncol = len(cols) or max(len(r) for r in rows)      # 表头说了算：行里多出的格并进最后一格，不另立列
        if layout == "compare" and ncol > 3:
            if ncol > 6:
                return None, f"排不进对比页（有 {ncol} 列，对比页最多 3 列、表格页最多 6 列）"
            self.warn(f"{pos} 对比表有 {ncol} 列（对比页最多 3 列），已按表格页排")
            layout = "table"
        if ncol > 6:
            return None, f"排不进表格页（有 {ncol} 列，最多 6 列）"
        lo, hi = _range(layout)
        if len(rows) < lo:
            if layout == "compare" and len(rows) >= _range("table")[0]:
                self.warn(f"{pos} 对比表只有 {len(rows)} 行（对比页至少 3 行），已按表格页排")
                layout, (lo, hi) = "table", _range("table")
            else:
                return None, f"排不进{_CN[layout]}（表格只有 {len(rows)} 行，至少 {lo} 行）"
        for i, r in enumerate(rows):
            if len(r) != ncol:
                self.warn(f"{pos} 表格第 {i + 1} 行有 {len(r)} 格、表头 {ncol} 列，已"
                          f"{'补空' if len(r) < ncol else '把多出的格并进最后一格'}")
            rows[i] = _fit_row(r, ncol)
        cols = [c or f"第{i + 1}列" for i, c in enumerate(cols)]
        idx = [i for i, u in enumerate(units) if "cells" in u]
        first, last = (idx[0], idx[-1]) if idx else (0, -1)
        before = [u for i, u in enumerate(units) if i < first and "text" in u]
        after = [u for i, u in enumerate(units) if i > last and "text" in u]
        pages: list[dict] = []
        if before:
            if len(before) == 1 and not kicker and len(before[0]["text"]) <= 24 and not before[0]["subs"]:
                kicker = before[0]["text"]
            else:
                self.warn(f"{pos} 表格前面还有文字，已分成两页")
                pages += self._as_bullets(before, title, kicker, "", pos)
                title, kicker = _cont(title), ""
        parts = _parts(len(rows), lo, hi)
        for k, (a, b, ok) in enumerate(parts):
            if not ok:
                pages += self._as_bullets([{"cells": r} for r in rows[a:b]], _cont(title, k), "", notes, pos)
                continue
            raw = {"layout": layout, "title": title if k == 0 else _cont(title, k), "kicker": kicker if k == 0 else "",
                   "columns": cols, "rows": rows[a:b], "notes": notes}
            d, fixed, rework = _check(raw, pos)
            if d is None:
                return None, f"排不进{_CN[layout]}（{'；'.join(rework or fixed)[:120]}）"
            self._issues(fixed)
            pages.append(d)
        if after:
            self.warn(f"{pos} 表格后面还有文字，已分成两页")
            pages += self._as_bullets(after, _cont(title, len(parts)), "", notes, pos)
        return pages, ""

    def _list_pages(self, layout, title, kicker, notes, units, pos, unit_hint="", dist_note="") -> tuple[list[dict] | None, str]:
        if layout == "timeline":
            units = _expand_arrows(units)
        lo, hi = _range(layout)
        items: list[dict] = []
        for no, u in enumerate(units, 1):
            it = _from_cells(layout, u["cells"]) if "cells" in u else _ITEMS[layout](u["text"], u["subs"], no)
            if it is None:
                return None, f"排不进{_CN[layout]}（第 {no} 条「{_unit_text(u)[:18]}」不是「{_HOW[layout]}」的写法）"
            items.append(it)
        if not items:
            return None, f"排不进{_CN[layout]}（没有可排的条目）"
        if len(items) < lo:
            return None, f"排不进{_CN[layout]}（只有 {len(items)} 条，要 {lo}–{hi} 条）"
        extra: dict = {}
        if layout in ("composition", "distribution"):
            unit = _page_unit(items, unit_hint)
            if unit is None:
                return None, "排不进占比 / 分布页（各项单位不一致）"
            for it in items:
                it.pop("_unit", None)
            extra["unit"] = unit
        if layout == "distribution" and dist_note:
            extra["note"] = dist_note
        pages: list[dict] = []
        for k, (a, b, ok) in enumerate(_parts(len(items), lo, hi)):
            if not ok:
                self.warn(f"{pos} {_CN[layout]}一页最多 {hi} 条，多出的 {b - a} 条改排在后面的要点页")
                pages += self._as_bullets(units[a:b], _cont(title, k), "", notes, pos)
                continue
            raw = {"layout": layout, "title": title if k == 0 else _cont(title, k), "kicker": kicker if k == 0 else "",
                   "notes": notes, **extra, "items": items[a:b]}
            d, fixed, rework = _check(raw, pos)
            if d is None:
                return None, f"排不进{_CN[layout]}（{'；'.join(rework or fixed)[:120]}）"
            self._issues(fixed)
            n_blank = sum(1 for it in items[a:b] if "text" in it and not str(it.get("text") or "").strip())
            if layout in _TEXT_OPTIONAL and n_blank:
                self.warn(f"{pos}（{_CN[layout]}）有 {n_blank} 条没写说明，说明处留空")
            pages.append(d)
        return pages, ""

    def _as_bullets(self, units, title, kicker, notes, pos, why="") -> list[dict]:
        """要点页（也是所有排不进时的落点）：每条一句话，超过 6 条自动分页；不足 3 条也照常出（见 _slim）。"""
        items = []
        for u in units:
            it = _item_bullets(" ｜ ".join(c for c in u["cells"] if c), []) if "cells" in u else _item_bullets(
                u["text"], list(u.get("subs") or []))
            if it and it["head"]:
                items.append(it)
        if not items:
            return []
        if why:
            self.warn(f"{pos}{why}，已改排成要点页")
        out: list[dict] = []
        for k, (a, b, _ok) in enumerate(_parts(len(items), 3, 6)):
            raw = {"layout": "bullets", "title": title if k == 0 else _cont(title, k), "kicker": kicker if k == 0 else "",
                   "items": items[a:b], "notes": notes}
            d, fixed, _rework = _check(raw, pos)
            if d is None:                              # 不足 3 条：schema 不收，引擎排得了，照常出（引擎自己会记一条数告警）
                d = _slim(raw)
            self._issues(fixed)
            out.append(d)
        return out


def build_deck(markdown: str, title: str = "", *, meta: dict | None = None, sources=None) -> tuple[dict, list[str]]:
    """Markdown → 演示规格 dict（纯函数）+ 告警列表。
    - title 给了就用它当封面标题（DocSource.title），否则取全文第一个一级标题；
    - meta：封面信息 {presenter, date, org}（也认 汇报人 / 日期 / 单位）；sources：依据来源清单。
    规格的字数与条数已按 docgen.schema 的契约裁剪，可直接送 ppt_layouts.render_spec。"""
    srcs = [str(x).strip() for x in (sources or []) if str(x).strip()]
    return _Builder().run(_parse(markdown), (title or "").strip(), _meta_of({"meta": meta}), srcs)


# ============================ 渲染器 ============================

def _meta_of(options: dict) -> dict:
    """封面信息：只认 presenter / date / org 三个键（汇报人 / 日期 / 单位 等中文名也认），空值不带。"""
    out: dict = {}
    src = options.get("meta")
    for k, v in (src.items() if isinstance(src, dict) else ()):
        key = _META_KEYS.get(str(k).strip().lower())
        if key and str(v).strip():
            out[key] = str(v).strip()
    return out


def _truthy(v, default: bool) -> bool:
    if v is None or (isinstance(v, str) and not v.strip()):
        return default
    if isinstance(v, str):
        return v.strip().lower() not in ("0", "false", "no", "off")
    return bool(v)


class PptxRenderer(Renderer):
    """Markdown（带版式标记）→ PPTX。
    template = 主题 id（见 docstudio/templates/pptx/templates.json，默认 business-clean 商务简约）；
    style_params 原样透传给版式引擎（只读其 ppt 子字典）；options 读 wm / owner / animate / meta / sources / pages_hint。"""
    format = "pptx"

    def render(self, markdown: str, out_path: str, *, title: str = "", template: str = "",
               options: dict | None = None, style_params: dict | None = None) -> RenderResult:
        try:
            return self._render(markdown, out_path, title=title, template=template,
                                options=options if isinstance(options, dict) else {}, style_params=style_params)
        except RenderError:
            raise
        except Exception as e:  # noqa: BLE001 —— 引擎内部的任何异常都收口成 RenderError
            raise RenderError("演示文稿没能生成，请稍后重试或换一种格式", reason=f"{type(e).__name__}: {e}"[:300]) from e

    def _render(self, markdown: str, out_path: str, *, title: str, template: str, options: dict,
                style_params) -> RenderResult:
        warns: list[str] = []

        def add(msg: str) -> None:
            msg = str(msg or "").strip()
            if msg and msg not in warns:
                warns.append(msg)

        sources = options.get("sources")
        spec, warns = build_deck(markdown, title=title, meta=_meta_of(options),
                                 sources=[s for s in sources if isinstance(s, str)] if isinstance(sources, (list, tuple)) else None)
        eng = _engine()
        theme = (template or "").strip() or DEFAULT_THEME
        if theme not in eng.THEMES:
            add(f"模板「{theme}」不认识，已按「商务简约」出稿")
            theme = DEFAULT_THEME
        owner = str(options.get("owner") or "").strip()
        wm = _truthy(options.get("wm"), True)
        animate = _truthy(options.get("animate"), False)
        hint = options.get("pages_hint")
        out = Path(out_path)
        if out.suffix.lower() != ".pptx":
            out = out.with_name(out.name + ".pptx")
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(f".{out.stem}.{os.getpid()}.part")
        try:
            info = eng.render_spec(spec, str(tmp), theme=theme, style_params=style_params if isinstance(
                style_params, dict) else None, owner=owner, wm=wm, animate=animate)
            if not tmp.is_file() or tmp.stat().st_size == 0:
                raise RuntimeError("版式引擎没有产出文件")
            os.replace(tmp, out)
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        pages = info.get("pages") if isinstance(info, dict) else None
        if not isinstance(pages, int) or isinstance(pages, bool) or pages <= 0:
            pages = len(Presentation(str(out)).slides)     # 以成稿的实际页数为准
        for w in (info.get("warnings") or []) if isinstance(info, dict) else ():
            add(w)
        if isinstance(hint, int) and not isinstance(hint, bool) and hint > 0 and abs(pages - hint) > max(2, round(hint * 0.2)):
            add(f"要求约 {hint} 页，实际出了 {pages} 页")
        return RenderResult(path=str(out), engine="ppt_layouts", warnings=warns, pages=pages)


register("pptx", "hanhai_server.docstudio.render.pptx:PptxRenderer")
