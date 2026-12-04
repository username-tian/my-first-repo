# -*- coding: utf-8 -*-
"""Markdown 规范校验器（hanhai_server/docstudio/mdcheck.py，D164）的单测。

覆盖：规范文本零改动（含「中文全角标点不被改动」的回归）；每条自动修正规则（换行 / BOM 与零宽字符 / 外层围栏 /
YAML / 标题写法 / 跳级与正文一级降级 / 开场白 / 表格六种情形 / 列表符号与缩进 / HTML / 空行 / 段首缩进与行尾空白）；
每条错误判定（没有一级标题 / 标题前有正文 / 正文为空 / 只有标题 / 正文过短 / 表格列对不上）；围栏与公式块受保护；
统计、title_of、outline；幂等；只依赖标准库、沙箱那种按路径加载也能用。全部纯函数，不连库、不调模型。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docstudio_mdcheck.py -p no:cacheprovider -q -W ignore
"""
import importlib.util
import re
import sys
from pathlib import Path

import pytest

from hanhai_server.docstudio import mdcheck as M

SRC = Path(M.__file__)
FILLER = "正文内容足够长，用来过「正文过短」的门槛，不需要关心具体写了什么。"


def _fix(md, fmt="docx"):
    r = M.check(md, fmt)
    return r.markdown, r.errors, r.warnings


def _one(md, fmt="docx"):
    """只断言「没有错误」时用：正文用 FILLER 垫够长度。"""
    return M.check(f"# 标题\n\n{md}\n\n{FILLER}", fmt)


# ============================ 规范文本与回归 ============================

GOOD = """# 员工差旅管理制度

## 第一章 总则

**目的**：为规范公司员工差旅行为、控制差旅费用，制定本制度。

## 第二章 出差审批

| 出差人 | 预计天数 | 审批人 |
|:------|----------|-------:|
| 一般员工 | 3 天以内 | 部门负责人 |

## 第三章 交通

- 飞机：公司领导可乘头等舱。
  - 高铁：一般员工乘二等座。

1. 一线城市：800 元/晚。

> 注意：超标部分由出差人自行承担。"""


def test_canonical_text_is_untouched():
    r = M.check(GOOD)
    assert r.markdown == GOOD
    assert r.errors == [] and r.warnings == []
    assert r.stats["headings"] == 4 and r.stats["tables"] == 1 and r.stats["lists"] == 3
    assert r.stats["chars"] > 60 and r.stats["formulas"] == 0 and r.stats["images"] == 0


def test_fullwidth_punctuation_is_never_touched():
    body = "全角标点：逗号，句号。分号；冒号：问号？叹号！括号（含【方头】与「直角」）、书名号《制度》、「引号」与“弯引号”。省略号……、——破折号、～波浪、＄、％、＃、＆、全角字母Ａｂｃ，以及间隔号·和连接号—－。"
    r = M.check("# 测试：「引号」与全角标点\n\n" + body + "\n\n" + FILLER)
    assert body in r.markdown and r.markdown.startswith("# 测试：「引号」与全角标点")
    assert r.warnings == [] and r.errors == []
    assert M.title_of(r.markdown) == "测试：「引号」与全角标点"


# ============================ 字符层 ============================

def test_line_endings_bom_and_zero_width():
    md = "\ufeff# 标题\u200b\r\n\r\n正文一。\r\n\r\n\r\n正文二\u200d。\r"
    out, errors, warnings = _fix(md)
    assert "\r" not in out and "\ufeff" not in out and not re.search("[\u200b-\u200d]", out)
    assert out == "# 标题\n\n正文一。\n\n正文二。"
    assert any("LF" in w for w in warnings) and any("BOM" in w for w in warnings) and any("零宽" in w for w in warnings)


def test_outer_fence_and_yaml_are_dropped():
    out, _, warnings = _fix("```markdown\n# 标题\n\n" + FILLER + "\n```")
    assert out == "# 标题\n\n" + FILLER and any("外层代码围栏" in w for w in warnings)
    out, _, warnings = _fix("---\ntitle: 测试\nauthor: 张三\n---\n\n# 标题\n\n" + FILLER)
    assert out == "# 标题\n\n" + FILLER and any("YAML" in w for w in warnings)


def test_real_code_block_is_kept():
    md = "# 标题\n\n```python\nprint(1)\n```\n\n" + FILLER
    r = M.check(md)
    assert r.markdown == md and r.warnings == [] and r.stats["code_blocks"] == 1


# ============================ 标题 ============================

@pytest.mark.parametrize("raw, canon", [
    ("#标题\n\n" + FILLER, "# 标题\n\n" + FILLER),          # # 后补空格
    ("# 标题 ##\n\n" + FILLER, "# 标题\n\n" + FILLER),      # 去掉结尾的 #
    ("#\n\n# 标题\n\n" + FILLER, "# 标题\n\n" + FILLER),    # 空标题删除
    ("标题\n====\n\n" + FILLER, "# 标题\n\n" + FILLER),     # 下划线式一级
    ("# 标题\n\n一、总则\n----\n\n" + FILLER, "# 标题\n\n## 一、总则\n\n" + FILLER),   # 下划线式二级
])
def test_heading_syntax(raw, canon):
    out, errors, warnings = _fix(raw)
    assert out == canon and errors == [] and any("标题写法" in w for w in warnings)


def test_tight_heading_in_running_text_is_not_a_heading():
    out, errors, _ = _fix("#标题\n正文接着\n\n" + FILLER)
    assert out.startswith("#标题\n正文接着") and M.NO_TITLE in errors


def test_heading_level_jump_is_demoted():
    out, _, warnings = _fix("# 标题\n\n### 直接三级\n\n正文一。\n\n##### 五级\n\n正文二。\n\n## 二章\n\n#### 四级\n\n正文三。")
    heads = [ln for ln in out.split("\n") if ln.startswith("#")]
    assert heads == ["# 标题", "## 直接三级", "### 五级", "## 二章", "### 四级"]
    assert warnings == ["3 个标题跳了级，已降到上一级之下"]


def test_body_level1_is_shifted_down():
    out, _, warnings = _fix("# 标题\n\n# 一章\n\n## 一点一\n\n正文一。\n\n# 二章\n\n正文二。")
    heads = [ln for ln in out.split("\n") if ln.startswith("#")]
    assert heads == ["# 标题", "## 一章", "### 一点一", "## 二章"]
    assert len(warnings) == 1 and "整体降一级" in warnings[0]
    assert M.outline(out) == [(1, "标题"), (2, "一章"), (2, "二章")]


def test_without_title_level1_jumps_are_still_fixed_but_nothing_shifts():
    out, errors, warnings = _fix("## 一\n\n#### 二\n\n### 三\n\n" + FILLER)
    assert [ln for ln in out.split("\n") if ln.startswith("#")] == ["## 一", "### 二", "### 三"]
    assert M.NO_TITLE in errors and warnings == ["1 个标题跳了级，已降到上一级之下"]


# ============================ 错误判定 ============================

def test_error_no_level1_title():
    out, errors, _ = _fix("## 第一章\n\n" + FILLER)
    assert errors == [M.NO_TITLE] and out.startswith("## 第一章")
    assert M.title_of(out) == "" and M.outline(out) == [(2, "第一章")]


def test_error_body_empty_only_title_too_short():
    assert _fix("")[1] == ["正文为空：没有收到任何内容"]
    assert _fix("   \n\n")[1] == ["正文为空：没有收到任何内容"]
    assert _fix("# 标题")[1] == ["正文为空：文档只有一个标题，标题下面没有任何内容，请写出正文"]
    only_heads, errors, _ = _fix("# 标题\n\n## 一章\n\n### 一点一\n\n## 二章")
    assert errors == ["只有标题没有正文：各级标题下面没有任何段落、列表、表格或公式，请把每一节的内容写出来"]
    assert only_heads == "# 标题\n\n## 一章\n\n### 一点一\n\n## 二章"
    assert "正文过短" in _fix("# 标题\n\n好的。")[1][0]
    assert _fix("# 标题\n\n好的。", "pptx")[1][0].startswith("正文过短")        # 演示的门槛是 10 字，3 个字同样过短
    assert _fix("# 标题\n\n## 第一页\n\n- 要点一内容\n- 要点二内容", "pptx")[1] == []   # 12 个字：演示够了，文档不够
    assert _fix("", "xlsx")[1] == []                             # 表格线不看 markdown
    assert _fix("# 标题\n\n" + FILLER)[1] == []


# ============================ 标题之前的内容 ============================

def test_chatter_before_title_is_removed():
    out, errors, warnings = _fix("好的，以下是您要的制度：\n\n# 员工差旅管理制度\n\n" + FILLER)
    assert out.startswith("# 员工差旅管理制度\n\n") and errors == []
    assert warnings == ["删掉了标题前的开场白：「好的，以下是您要的制度：」"]


def test_real_text_before_title_is_reported_not_removed():
    intro = "为加强公司治理体系建设，规范各项经营活动的审批流程，特制定本制度。"
    out, errors, warnings = _fix(intro + "\n\n# 标题\n\n" + FILLER)
    assert out.startswith(intro + "\n\n# 标题") and warnings == []
    assert errors == ["第一个一级标题之前有 1 行正文：规范要求第一行就是文档标题（「# 标题」），正文写在标题之后"]


# ============================ 表格 ============================

@pytest.mark.parametrize("rows, fixed, note", [
    ("| 甲 | 乙 | 丙 |\n|---|---|---|\n| 1 |\n| 1 | 2 | 3 | 4 |\n| 1 | 2 | 3 |",      # 补齐 / 截到表头列数
     "| 甲 | 乙 | 丙 |\n|---|---|---|\n| 1 |  |  |\n| 1 | 2 | 3 |\n| 1 | 2 | 3 |", "1 行补齐到 3 列，1 行多出的单元格截掉"),
    ("| 出差人 | 审批人 |\n| 一般员工 | 部门负责人 |",                                     # 缺分隔行
     "| 出差人 | 审批人 |\n| --- | --- |\n| 一般员工 | 部门负责人 |", "补上分隔行"),
    ("| 甲 | 乙 |\n| 1 | 2 |\n|---|---|\n| 3 | 4 |",                                       # 分隔行错位
     "| 甲 | 乙 |\n|---|---|\n| 1 | 2 |\n| 3 | 4 |", "分隔行不在表头下面，已挪到表头下面"),
    ("| 甲 | 乙 |\n|---|---|\n| 1 | 2 |\n| 丙 | 丁 |\n|---|---|\n| 3 | 4 |",               # 两张表粘连
     "| 甲 | 乙 |\n|---|---|\n| 1 | 2 |\n\n| 丙 | 丁 |\n|---|---|\n| 3 | 4 |", "把粘在一起的两张表分开"),
    ("| 甲 | 乙 | 丙 |\n|---|---|\n| 1 | 2 | 3 |",                                         # 分隔行比表头窄
     "| 甲 | 乙 | 丙 |\n| --- | --- | --- |\n| 1 | 2 | 3 |", "分隔行按表头改成 3 列"),
])
def test_table_repairs(rows, fixed, note):
    r = _one("段落。\n\n" + rows)
    assert fixed in r.markdown and r.errors == []
    assert any(note in w and w.startswith("表格") for w in r.warnings)
    assert r.stats["tables"] == 1 + ("两张表" in note)


def test_table_header_too_narrow_is_an_error_and_left_alone():
    rows = "| 出差人 预计天数 审批人 |\n|---|---|\n| 一般员工 | 3 天以内 | 部门负责人 |\n| 部门负责人 | 不限 | 分管领导 |"
    r = _one("段落。\n\n" + rows)
    assert rows in r.markdown and r.warnings == []
    assert len(r.errors) == 1 and "表头只有 1 列，多数数据行却有 3 列" in r.errors[0]


def test_pipe_in_running_text_is_not_a_table():
    md = "# 标题\n\n甲 | 乙\n丙 | 丁\n\n" + FILLER
    r = M.check(md)
    assert r.markdown == md and r.warnings == [] and r.stats["tables"] == 0


def test_separator_only_block_is_not_touched():
    md = "# 标题\n\n|---|---|\n|---|---|\n\n" + FILLER                                   # 想画分割线的写法：不动，也不报粘连
    r = M.check(md)
    assert r.markdown == md and r.warnings == [] and r.stats["tables"] == 0


def test_table_alignment_and_untouched_rows_are_kept():
    rows = "|:左 | 右:|\n|:---|---:|\n| 1 | 2 |"
    r = _one(rows)
    assert rows in r.markdown and r.warnings == [] and r.stats["tables"] == 1


# ============================ 列表 / HTML / 空行 / 缩进 ============================

def test_bullet_markers_unified_and_list_dedented():
    out, errors, warnings = _fix("# 标题\n\n    * 一\n    +   二\n        - 二点一\n    * 三\n\n" + FILLER)
    assert out == "# 标题\n\n- 一\n-   二\n    - 二点一\n- 三\n\n" + FILLER and errors == []
    assert warnings == ["去掉了列表整体的前置缩进（1 处）", "列表符号统一成 -（3 处）"]
    assert M.check(out).stats["lists"] == 4


def test_lists_at_top_level_with_different_markers_are_split():
    out, _, warnings = _fix("# 标题\n\n- 一\n1. 甲\n2. 乙\n* 三\n\n" + FILLER)
    assert out == "# 标题\n\n- 一\n\n1. 甲\n2. 乙\n\n- 三\n\n" + FILLER
    assert "相邻两块之间补了空行（2 处）" in warnings


def test_br_becomes_hard_break_other_tags_are_escaped():
    out, errors, warnings = _fix("# 标题\n\n第一行<br>第二行<br/>\n\n<b>加粗</b> 与 <font color=\"red\">红</font>，"
                                 "a < b 且 c > d，<https://example.com>\n\n- 项<br>换行<br>\n\n> 引<br>用\n\n" + FILLER)
    assert errors == []
    assert ("# 标题\n\n第一行\\\n第二行\n\n&lt;b&gt;加粗&lt;/b&gt; 与 &lt;font color=\"red\"&gt;红&lt;/font&gt;，"
            "a < b 且 c > d，<https://example.com>\n\n- 项\\\n  换行\n\n> 引\\\n> 用") in out
    assert "<br>" not in out and "  换行<br>" not in out
    assert any("<br> 处理成换行" in w for w in warnings) and any("HTML 标签转义" in w for w in warnings)


def test_br_inside_code_span_and_table_cell_stays():
    md = "# 标题\n\n用 `<br>` 标签换行。\n\n| 项目 | 说明<BR/>备注 |\n|---|---|\n| 甲 | 一<br />二 |\n\n" + FILLER
    r = M.check(md)
    assert "用 `<br>` 标签换行。" in r.markdown
    assert "| 项目 | 说明<br>备注 |\n|---|---|\n| 甲 | 一<br>二 |" in r.markdown
    assert r.stats["tables"] == 1 and r.errors == []


def test_blank_lines_around_blocks_and_collapse():
    md = ("  \n# 标题\n## 一章\n段落一\n- 项一\n- 项二\n紧接的段落。\n> 引用\n\n\n\n\n## 二章\n正文二。\n"
          "| 甲 | 乙 |\n|---|---|\n| 1 | 2 |\n正文三。\n$$\nx = y\n$$\n正文四。\n```\ncode\n```\n正文五。\n\n")
    out, errors, warnings = _fix(md + "\n\n" + FILLER)
    assert errors == []
    assert out == ("# 标题\n## 一章\n段落一\n\n- 项一\n- 项二\n\n紧接的段落。\n\n> 引用\n\n## 二章\n正文二。\n\n"
                   "| 甲 | 乙 |\n|---|---|\n| 1 | 2 |\n\n正文三。\n\n$$\nx = y\n$$\n\n正文四。\n\n```\ncode\n```\n\n正文五。\n\n" + FILLER)
    assert "相邻两块之间补了空行" in " ".join(warnings) and "连续空行并成一个" in " ".join(warnings)
    assert M.check(out).warnings == []


def test_leading_indent_and_trailing_spaces():
    out, errors, warnings = _fix("# 标题\n\n　　全角空格缩进。\n\n    四格缩进。\n\t制表符缩进。\n\n第一行  \n第二行。\n")
    assert out == "# 标题\n\n全角空格缩进。\n\n四格缩进。\n制表符缩进。\n\n第一行\\\n第二行。"   # 后两行原本就连着，属同一段
    assert "去掉了段首缩进（3 处）" in warnings and "去掉了行尾空白" in " ".join(warnings)
    assert errors == [] or "正文过短" in errors[0]


def test_fence_and_math_block_contents_are_protected():
    inner = "* 不是列表\n#  不是标题\n\n\n| 表 | 格 |\n< b>标签</b>\n"
    md = "# 标题\n\n```\n" + inner + "```\n\n$$\n* 公式里的星号\n\n\n#  不是标题\n$$\n\n" + FILLER
    r = M.check(md)
    assert md == r.markdown and r.warnings == [] and r.stats["code_blocks"] == 1 and r.stats["formulas"] == 1


def test_lazy_continuation_of_quote_gets_quote_mark():
    out, errors, warnings = _fix("# 标题\n\n> 注意：超标部分由出差人自行承担，\n凭会议通知据实报销。\n\n" + FILLER)
    assert "> 凭会议通知据实报销。" in out and errors == []
    assert warnings == ["引用块里行首没写 > 的续行补上了 >（1 行）"]


# ============================ 统计 / title_of / outline / 幂等 / 导入面 ============================

def test_stats_counts():
    md = ("# 标题\n\n## 一章\n\n![示意图](a.png)\n\n行内 $E=mc^2$ 与 $a_1+b_2$。\n\n$$\nx=y\n$$\n\n### 一节\n\n"
          "| 甲 | 乙 |\n|---|---|\n| 1 | 2 |\n\n> 引用\n\n- 项一\n- 项二\n\n```py\ncode\n```\n")
    r = M.check(md)
    assert r.errors == [] and r.warnings == []
    assert {k: r.stats[k] for k in ("headings", "paragraphs", "tables", "lists", "formulas", "images", "quotes", "code_blocks")} == {
        "headings": 3, "paragraphs": 2, "tables": 1, "lists": 2, "formulas": 3, "images": 1, "quotes": 1, "code_blocks": 1}
    assert set(r.stats) == set(M.STAT_KEYS)


def test_title_of_and_outline():
    assert M.title_of(GOOD) == "员工差旅管理制度"
    assert M.title_of("## 没有一级\n\n正文") == "" and M.title_of("") == "" and M.title_of(None) == ""
    assert M.outline(GOOD) == [(1, "员工差旅管理制度"), (2, "第一章 总则"), (2, "第二章 出差审批"), (2, "第三章 交通")]
    assert M.outline(GOOD, max_level=3) == [(1, "员工差旅管理制度"), (2, "第一章 总则"), (2, "第二章 出差审批"), (2, "第三章 交通")]
    deep = "# **加粗** `代码` 标题\n\n## [链接](http://x) 章\n\n### `小节`\n\n" + FILLER
    assert M.outline(deep, max_level=3) == [(1, "加粗 代码 标题"), (2, "链接 章"), (3, "小节")]
    assert M.outline(deep) == [(1, "加粗 代码 标题"), (2, "链接 章")]
    assert M.outline("# 标题\n\n### 直接三级\n\n" + FILLER) == [(1, "标题"), (2, "直接三级")]     # 跳级的按降下来的级别算


SAMPLES = [GOOD, "", "   ", "# 标题", "# 标题\n\n好的。", "#标题\n\n" + FILLER,
           "\ufeff# 标题\u200b\r\n\r\n正文一。\r\n\r\n\r\n正文二。\r", "```markdown\n# 标题\n\n" + FILLER + "\n```",
           "好的，以下是您要的制度：\n\n# 标题\n\n" + FILLER, "## 一\n\n#### 二\n\n### 三\n\n" + FILLER,
           "# 标题\n\n# 一章\n\n## 一点一\n\n正文一。\n\n# 二章\n\n正文二。", "# 标题\n\n### 直接三级\n\n##### 五级\n\n## 二章\n\n#### 四级\n\n" + FILLER,
           "# 标题\n\n段落。\n| 甲 | 乙 |\n|---|---|\n| 1 |\n| 1 | 2 | 3 | 4 |\n| 丙 | 丁 |\n|---|---|\n| 3 | 4 |\n",
           "# 标题\n\n    * 一\n    +   二\n        - 二点一\n1. 甲\n* 三\n\n" + FILLER,
           "# 标题\n\n第一行<br>第二行<br/>\n\n<b>加粗</b>\n\n- 项<br>换行<br>\n\n> 引<br>用\n\n" + FILLER,
           "# 标题\n\n　　全角空格。\n\n    四格。\n\t制表符。\n\n第一行  \n第二行。\n\n" + FILLER,
           "# 标题\n\n```\n* 不是列表\n#  不是标题\n\n\n```\n\n$$\nx = y\n$$\n\n行内 $E=mc^2$。\n\n" + FILLER,
           "  \n# 标题\n## 一章\n段落一\n- 项一\n紧接的段落。\n> 引用\n\n\n\n## 二章\n正文二。\n| 甲 | 乙 |\n|---|---|\n| 1 | 2 |\n正文三。\n\n",
           "标题\n====\n\n" + FILLER, "# 标题\n\n一、总则\n----\n\n" + FILLER, "---\ntitle: x\n---\n\n# 标题\n\n" + FILLER,
           "> 引用一：\n> - 项甲\n> - 项乙\n\n# 标题\n\n" + FILLER]


@pytest.mark.parametrize("fmt", ["docx", "pdf", "pptx", "xlsx"])
def test_check_is_idempotent(fmt):
    for md in SAMPLES:
        once = M.check(md, fmt)
        twice = M.check(once.markdown, fmt)
        assert twice.markdown == once.markdown, md
        assert twice.warnings == [] and twice.errors == once.errors, md


def test_module_is_stdlib_only_and_loads_by_path_like_the_sandbox():
    src = SRC.read_text(encoding="utf-8")
    mods = re.findall(r"^\s*(?:from|import)\s+([\w.]+)", src, re.MULTILINE)
    assert not {m.split(".")[0] for m in mods} & {"hanhai_server", "sqlalchemy", "fastapi", "docx", "pypdf"}
    assert not re.search(r"^from __future__ import annotations", src, re.MULTILINE)   # 按路径加载时 dataclass 的坑（见模块头）
    name = "mdcheck_bypath_probe"
    sys.modules.pop(name, None)                      # 与 sandbox_worker._load_engine 相同：不登记 sys.modules
    spec = importlib.util.spec_from_file_location(name, str(SRC))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.check(GOOD).markdown == GOOD and mod.title_of(GOOD) == "员工差旅管理制度"
