# -*- coding: utf-8 -*-
"""各场景的提示词模板（D164）：规划 / 撰写 / 补写 / 选优 / 修改（选节、改一节、加一节）/ 意图分类。

每个函数返回 messages（[{"role": "system" | "user", "content": …}]），只拼文本、不调模型、不读库。
写给小模型看的提示词，口径按开发规范 D133「给它怎么写，别只说别做什么」：
- 要求都写成「怎么写」的条目，并给出固定格式；重型路径（heavy=True）再多给一篇同文种范例（少样本）；
- 篇幅、必备内容、资料、数字规则作为具名段落（【…】）拼进用户消息，composer 只传数据；
- 任何函数都不在这里截断内容——篇幅与上下文预算由 composer 管（见 composer._fit）。
意图分类的模板 intent_messages 只输出一行 JSON，标签集与 docstudio.intent.Intent 一致（多一个 ask 表示定不下来）。"""
from __future__ import annotations

NUMBERS_RULE = "数字只用三种来源：用户给的、资料里有的、由这两者推算的（推算写明算式并标「测算」）。拿不到的数据在原位写「（待填）」。"
# 演示的数字规则与 render/pptx.py 的写法说明一致：没有依据的标「（测算）/（目标）」并写进 ::: todo 页，不写「（待填）」
NUMBERS_RULE_PPT = ("数字只用三种来源：用户给的、资料里有的、由前两者算出来的（在页内写明算式）。没有依据的数字标「（测算）」"
                    "或「（目标）」，并写进 ::: todo 页；不写「（待填）」「—」。")


def _sys(system: str, user: str) -> list[dict]:
    return [{"role": "system", "content": system.strip()}, {"role": "user", "content": user.strip()}]


def _block(label: str, text: str) -> str:
    text = (text or "").strip()
    return f"【{label}】\n{text}" if text else ""


def _material(material: str, ppt: bool = False) -> str:
    material = (material or "").strip()
    if not material:
        return ("【资料】没有提供资料。数字只用需求里给出的；其余数字标「（测算）」或「（目标）」，并写进 ::: todo 页。" if ppt else
                "【资料】没有提供资料。数字只用需求里给出的；其余需要的数据在原位写「（待填）」。")
    return "【资料】下面是可用的材料，其中的事实与数字可以直接引用：\n" + material


def _join(*parts: str) -> str:
    return "\n\n".join(p for p in parts if p and p.strip())


# ============================ 规划 ============================

_PLAN_DOC = """你是文稿总编。把用户的需求规划成一份大纲：只有标题，以及每个标题下的一句话要点，不写正文。撰写人员会照这份大纲写，所以要点要具体到「这一部分写哪几件事、数据从哪来」。

大纲的写法：
1. 第一行是文档标题，用「# 」起头，不超过 30 字。
2. 章用「## 」起头，写 4 到 8 个；章下的节用「### 」起头，每章 1 到 4 个。先有章，再有这一章的节。
3. 每个标题的下一行写「要点：……」，一句话，不超过 60 字，写明这一部分要写的事实、判断、数字来源，以及要放的表格。
4. """ + NUMBERS_RULE + """
5. 各章合计篇幅贴近给定的目标字数，各章篇幅大致均衡。
6. 只输出大纲本身：从「# 」那一行开始，到最后一行要点结束。"""

_PLAN_PPT = """你是演示文稿的策划。把用户的需求规划成大纲：只定章节和每一页的标题，每页配一句要点，不写页面正文。

大纲的写法：
1. 第一行是演示标题，用「# 」起头，不超过 24 字。
2. 章用「## 」起头，只写章名（不带「第一章」），写 3 到 5 章；每章下面用「### 」列出这一章的页，一页一个标题，页标题写成这一页的结论（不超过 30 字）。
3. 每页标题的下一行写「要点：……」，列出这一页要放的 3 到 5 条内容，用顿号隔开；再另起一行写「版式：::: timeline」这样的版式标记（如 ::: table、::: kpi、::: steps、::: compare、::: cards、::: pairs）。
4. 最后一章的最后两页固定是平台页：「一句话结论」（版式：::: summary，3 到 4 条要点）和「一句主张」（版式：::: closing，一行说明）。
   需要用户补充的数据另起一页放在这两个平台页之前：页标题写「待补充数据」，版式标记写 ::: todo（每行一条，40 字以内）——「:::」只出现在版式行，不要写进页标题。
5. """ + NUMBERS_RULE_PPT + """
6. 每章 2 到 5 页，各章页数大致均衡；全篇内容页合计贴近给定的目标页数。
7. 只输出大纲本身：从「# 」那一行开始，到最后一行要点结束。"""


def plan_messages(fmt: str, brief: str, *, skeleton_lines: str = "", kind_name: str = "", tone: str = "",
                  target_chars: int = 0, content_pages: int = 0, material: str = "", notes: str = "",
                  title: str = "", heavy: bool = False, chapters: int = 0) -> list[dict]:
    """规划：需求 → 大纲（只有标题与每部分一句话要点）。heavy=True 时章节清单写成「必备章节清单」。
    演示的 content_pages 是内容页数（不含封面 / 目录 / 章节页 / 平台页）；chapters > 0 时点名写几章（演示按页数算出来的）。"""
    ppt = fmt == "pptx"
    if ppt and content_pages:
        size = f"【目标页数】内容页共约 {content_pages} 页（不含平台页）"
    elif not ppt and target_chars:
        size = f"【目标篇幅】正文约 {target_chars} 字"
    else:
        size = ""
    user = _join(
        _block("需求", brief),
        _block("文种", _join(kind_name + ("，语体：" + tone if tone else ""), checklist_text(skeleton_lines, heavy))),
        f"【章数】写 {chapters} 章，每章约 {-(-content_pages // chapters)} 页（「待补充数据」页与平台页不算在章的页数里）"
        if ppt and chapters and content_pages else "",
        size,
        _material(material, ppt),
        _block("补充要求", notes),
        _block("标题", f"演示标题用「{title}」" if title and ppt else f"文档标题用「{title}」" if title else ""),
    )
    return _sys(_PLAN_PPT if ppt else _PLAN_DOC, user)


def checklist_text(skeleton_lines: str, heavy: bool) -> str:
    """骨架清单：轻型路径原样给（建议章节）；重型路径把抬头换成「必备章节清单」。"""
    text = (skeleton_lines or "").strip()
    if text and heavy and text.startswith("建议章节"):
        text = "必备章节清单（每一项都要有对应的部分，标题可以调整，意思要保留）" + text[len("建议章节"):]
    return text


# ============================ 撰写 ============================

_WRITE = "你是文稿撰写人。按给定的大纲写出指定部分的正文，输出规范 Markdown；除这部分内容外什么都不输出。\n\n{spec}"
_WRITE_SHORT = "你是文稿撰写人。按需求一次写出整篇文稿，输出规范 Markdown；除文稿本身外什么都不输出。\n\n{spec}"


def part_messages(fmt: str, brief: str, *, title: str, outline_lines: str, part_outline: str, target_chars: int = 0,
                  target_pages: int = 0, kind_name: str = "", tone: str = "", must_lines: str = "", material: str = "",
                  notes: str = "", example: str = "", heavy: bool = False) -> list[dict]:
    """撰写：大纲里的一个部分 → 这一部分的规范 Markdown。
    outline_lines 是全篇标题列表（让模型知道上下文），part_outline 是本次要写部分的大纲（标题 + 要点）。"""
    from . import writing_spec

    ppt = fmt == "pptx"
    size = (f"这一章写 {target_pages} 页" if ppt and target_pages else "") or \
           (f"这一部分约 {target_chars} 字" if target_chars else "")
    if heavy and example:
        example_block = ("【范例】下面是一篇同类文稿的规范写法（节选）。照它的层级、段落长度、列表和表格的写法来写，内容写本次的主题，不照抄范例：\n"
                         + example.strip())
    else:
        example_block = ""
    output = ("【输出】从「## 」这一行开始，写到这一部分的最后一行。每一页：第一行「### 页标题」，第二行版式标记，然后写这一页的内容；"
              "页数、页标题、版式按上面的大纲。" if ppt else
              "【输出】从「## 」这一行开始，写到这一部分的最后一行。标题照大纲写（标题文字可以润色，意思不变），每个标题下都要有正文。")
    user = _join(
        _block("文稿", _join(f"《{title}》" if title else "（标题见大纲）", _join(kind_name, "语体：" + tone if tone else ""))),
        _block("需求", brief),
        _block("全篇大纲", outline_lines),
        _block("本次撰写的部分", part_outline),
        f"【篇幅】{size}。" if size else "",
        _block("这一部分要写到的内容", must_lines) if heavy and must_lines else "",
        _material(material, fmt == "pptx"),
        _block("补充要求", notes),
        example_block,
        output,
    )
    return _sys(_WRITE.format(spec=writing_spec(fmt)), user)


def short_messages(fmt: str, brief: str, *, skeleton_lines: str = "", kind_name: str = "", tone: str = "",
                   target_chars: int = 0, content_pages: int = 0, material: str = "", notes: str = "", title: str = "",
                   example: str = "", heavy: bool = False, previous: str = "", problems: list[str] | tuple[str, ...] = ()) -> list[dict]:
    """短文一次写成（或带着上一稿的问题清单整篇重写）。heavy=True 带范例与必备章节清单。"""
    from . import writing_spec

    ppt = fmt == "pptx"
    size = (f"内容页约 {content_pages} 页" if ppt and content_pages else "") or \
           (f"正文约 {target_chars} 字" if target_chars else "")
    user = _join(
        _block("需求", brief),
        _block("文种", _join(kind_name, "语体：" + tone if tone else "")),
        _block("章节", checklist_text(skeleton_lines, heavy)) if skeleton_lines else "",
        f"【篇幅】{size}。" if size else "",
        _material(material, fmt == "pptx"),
        _block("补充要求", notes),
        _block("标题", f"文稿标题用「{title}」" if title else ""),
        _block("上一稿", previous) if heavy and previous else "",
        _block("上一稿没写到位的地方", "\n".join(f"{i}. {p}" for i, p in enumerate(problems, 1))) if heavy and problems else "",
        ("【范例】下面是一篇同类文稿的规范写法（节选）。照它的层级、段落长度、列表和表格的写法来写，内容写本次的主题，不照抄范例：\n"
         + example.strip()) if heavy and example else "",
        "【输出】输出整篇文稿：第一行是「# 」起头的标题。" + ("每一页按「### 页标题」「::: 版式」「内容」的顺序写。" if ppt else ""),
    )
    return _sys(_WRITE_SHORT.format(spec=writing_spec(fmt)), user)


# ============================ 补写 ============================

_FIX = "你是补写员。文稿里有一个部分没写到位，把这个部分重写补足；只输出这一部分，其它部分由别人负责。\n\n{spec}"


def fix_messages(fmt: str, *, title: str, part_title: str, part_text: str, problems: list[str] | tuple[str, ...],
                 target_chars: int = 0, target_pages: int = 0, hints: str = "", before: str = "", after: str = "",
                 material: str = "", example: str = "") -> list[dict]:
    """定点补写：带着具体的问题清单只重写这一节。problems 是校验器与篇幅 / 骨架检查指出的问题（中文）。"""
    from . import writing_spec

    ppt = fmt == "pptx"
    size = (f"这一部分 {target_pages} 页" if ppt and target_pages else "") or (f"篇幅约 {target_chars} 字" if target_chars else "")
    where = _join(f"上一部分：{before}" if before else "（这是文稿的开头部分）",
                  f"下一部分：{after}" if after else "（这是文稿的最后一部分）")
    user = _join(
        f"【文稿】《{title}》" if title else "",
        _block("要补写的部分", _join(part_title, where)),
        _block("现在的内容", part_text),
        _block("没写到位的地方", "\n".join(f"{i}. {p}" for i, p in enumerate(problems, 1))),
        _block("这一部分要写到的内容", hints),
        _material(material, fmt == "pptx"),
        "【怎么改】" + "；".join(x for x in (
            "第一行照抄原来的标题行",
            f"现在约 {len(part_text)} 字" if not size else "",
            f"补足到{size}" if size else "篇幅与现在相当",
            "篇幅不足的，把要点展开成完整的段落，必要时加表格或例子",
            "缺的内容补上，已有的正确内容保留",
            ("数据写不出来的标「（测算）」或「（目标）」" if ppt else "数据写不出来的在原位写「（待填）」")) if x),
        ("【范例】同类部分的规范写法（照写法，不照抄内容）：\n" + example.strip()) if example else "",
        "【输出】输出这一部分补写后的全文。",
    )
    return _sys(_FIX.format(spec=writing_spec(fmt)), user)


# ============================ 选优 ============================

def choose_messages(fmt: str, *, title: str, part_title: str, requirements: str, text_a: str, text_b: str) -> list[dict]:
    """选优：同一部分的两份候选，校验器打分打平时才用它决胜（只输出 A 或 B）。"""
    system = "你是审稿人。同一个部分有两份稿子，判断哪一份更好：切题、要点齐全、条理清楚、没有空话和重复。只输出一个字母：A 或 B。"
    user = _join(f"【文稿】《{title}》" if title else "", _block("这一部分", part_title), _block("这一部分要写到的内容", requirements),
                 _block("A 稿", text_a), _block("B 稿", text_b), "哪一份更好？只输出 A 或 B。")
    return _sys(system, user)


# ============================ 修改 ============================

_SELECT = """你要判断用户对一份文稿的修改意见涉及哪些部分。只输出一行 JSON，不要解释，不要代码围栏。

JSON 的写法：
{"sections": ["要修改的已有部分的编号"], "add": [{"after": "新部分放在哪个编号之后", "title": "新部分的标题", "instruction": "新部分写什么", "level": 2}], "remove": ["要删除部分的编号"], "instructions": {"编号": "对这一部分的改法"}, "length": "keep"}

- sections：意见里点到的部分编号（用下面给出的编号）。整份文稿都要改时写 ["ALL"]。没有要改的已有部分就写 []。
- add：要新增的部分，不新增就写 []。after 填新部分放在哪个编号之后（排到最后就填 "END"）。
  level：新增的是章（与编号 S 开头的部分并列）填 2，是某一章里的一节或演示里的一页填 3。
- remove：要删掉的部分编号，不删就写 []。
- instructions：sections 里每个编号写一句具体的改法；sections 是 ["ALL"] 时写 {"ALL": "改法"}。
- length：篇幅变化。"keep" 不变，"more" 要写得更长或加页，"less" 要精简或减页。

例子一
结构：S1 一、总则（200 字）；S2 二、标准（600 字）；S3 三、附则（100 字）
意见：住宿标准那张表加一列「其他城市」
输出：{"sections": ["S2"], "add": [], "remove": [], "instructions": {"S2": "住宿标准表加一列「其他城市」"}, "length": "keep"}

例子二
结构：S1 一、现状（含 P1、P2）；P1 现状概述（120 字）；P2 用电构成（150 字）；P3 目标（160 字）
意见：第二页再补两个数据，最后加一页风险
输出：{"sections": ["P2"], "add": [{"after": "P3", "title": "风险与应对", "instruction": "新增一页，列三到四个风险及应对"}], "remove": [], "instructions": {"P2": "补充两个数据"}, "length": "more"}

例子三
意见：语气再正式一点
输出：{"sections": ["ALL"], "add": [], "remove": [], "instructions": {"ALL": "全文改成更正式的书面语"}, "length": "keep"}"""

_REWRITE = "你是文稿修改人。按修改要求改写文稿中的一个部分；其它部分不归你改，不要输出它们。\n\n{spec}"
_ADD = "你是文稿撰写人。在文稿中新增一个部分；只输出这个新部分。\n\n{spec}"

_MODE_TEXT = {"keep": "篇幅与现在相当", "more": "比现在写得更充分", "less": "比现在精简"}


def select_messages(fmt: str, *, title: str, structure_lines: str, feedback: str, pages_now: int = 0,
                    pages_target: int = 0) -> list[dict]:
    """修改第一步：选节。输入文稿结构（编号 + 标题 + 字数）与修改意见，输出一行 JSON 的修改计划。"""
    doc = f"《{title}》" if title else "文稿"
    pages = f"，共 {pages_now} 页" if pages_now else ""
    goal = f"用户要求总页数变为约 {pages_target} 页（现在 {pages_now} 页），差额写进 add 或 remove。" if pages_target and pages_now else ""
    user = _join(f"【文稿】{doc}{pages}", _block("结构", structure_lines), _block("修改意见", feedback), goal, "只输出一行 JSON。")
    return _sys(_SELECT, user)


def rewrite_messages(fmt: str, *, title: str, part_title: str, part_text: str, instruction: str, mode: str = "keep",
                     target_chars: int = 0, before: str = "", after: str = "", material: str = "") -> list[dict]:
    """修改第二步：改一个已有部分。mode ∈ keep / more / less 决定篇幅要求。"""
    from . import writing_spec

    where = _join(f"上一部分：{before}" if before else "（文稿的开头部分）", f"下一部分：{after}" if after else "（文稿的最后一部分）")
    size = _MODE_TEXT.get(mode, _MODE_TEXT["keep"]) + (f"，约 {target_chars} 字" if target_chars else "")
    user = _join(
        f"【文稿】《{title}》" if title else "",
        _block("要改的部分", _join(part_title, where)),
        _block("现在的内容", part_text),
        _block("修改要求", instruction),
        f"【篇幅】{size}。",
        _material(material, fmt == "pptx"),
        "【输出】输出这一部分修改后的全文：第一行照抄原来的标题行；修改要求没涉及的内容保持原样。",
    )
    return _sys(_REWRITE.format(spec=writing_spec(fmt)), user)


def add_messages(fmt: str, *, title: str, new_title: str, instruction: str, target_chars: int = 0, target_pages: int = 1,
                 after: str = "", outline_lines: str = "", material: str = "") -> list[dict]:
    """修改第二步：加一个新部分（章 / 节 / 页）。"""
    from . import writing_spec

    ppt = fmt == "pptx"
    size = f"写 {target_pages} 页" if ppt else f"约 {target_chars} 字"
    user = _join(
        f"【文稿】《{title}》" if title else "",
        _block("文稿结构", outline_lines),
        f"【位置】放在「{after}」之后。" if after else "【位置】放在文稿最后。",
        _block("要新增的部分", _join(new_title, instruction)),
        f"【篇幅】{size}。",
        _material(material, fmt == "pptx"),
        "【输出】只输出新增的这个部分：" + ("第一行「### 页标题」，第二行版式标记，然后是内容。" if ppt else "第一行是与相邻部分同级的标题。"),
    )
    return _sys(_ADD.format(spec=writing_spec(fmt)), user)


# ============================ 意图分类 ============================

INTENT_SYSTEM = """你要判断用户在办公对话里这句话想对「出稿」做什么，只输出一行 JSON。

action 只有下面几种：
- new：要新做一份文件（写、做、生成、起草一份 Word / PPT / PDF / Excel）。点名了格式却没说主题也算 new，主题由后面再问。
- revise：改上一份文件的文字内容：补充、删改、扩写、精简、改错、加一页、改标题；语气、措辞、详略、正式程度也属于改内容。
- restyle：只换上一份文件的外观：换模板、换风格、换配色、美化；字号、字体这类外观要求也算，内容不变。
  一句话里既有外观要求又有内容要求（既要好看又要加内容）时按 revise。
- export：把上一份文件换成另一种格式。没说要换成哪种格式、或目标格式与上一份相同，都不算 export，改用 ask。
- text_only：明确说不要文件、只要文字（如「不用出文件」）。普通的提问、总结、解释不算，填 none。
- continue：让上一条输出接着写下去。
- none：与出稿无关：提问、询问信息（哪怕问的是上一份文件里的内容）、闲聊、道谢、评价；问某个模板长什么样、问某种文件怎么写，也不算操作。
- ask：定不下来：可能有几种理解；要操作的上一份文件并不存在；话里没有实质内容。宁可 ask，不要猜着替用户做。

其它字段：format 填 docx / pdf / pptx / xlsx 之一，没提到填 ""；template 填用户点名的模板名原文，没点名填 ""；feedback 在 action 是 revise 时把修改要求原样抄一遍，否则填 ""。
只输出一行 JSON，形如 {"action":"new","format":"pptx","template":"","feedback":""}，不要解释，不要代码围栏。

例子（「上一份文件：无」时，换模板、改内容、导出都做不了）
上一份文件：PPT（商务简约）；这一句：配色换个暖色的 → {"action":"restyle","format":"pptx","template":"","feedback":""}
上一份文件：Word（制度）；这一句：第二条后面再加两条审批要求 → {"action":"revise","format":"docx","template":"","feedback":"第二条后面再加两条审批要求"}
上一份文件：无；这一句：帮我起草一份会议室管理办法 → {"action":"new","format":"docx","template":"","feedback":""}
上一份文件：PPT（炫彩科技）；这一句：这套模板效果怎么样 → {"action":"none","format":"","template":"","feedback":""}
上一份文件：Word（报告）；这一句：导出 → {"action":"ask","format":"","template":"","feedback":""}
上一份文件：PPT（商务简约）；这一句：字号有点大 → {"action":"restyle","format":"pptx","template":"","feedback":""}
上一份文件：无；这一句：做成 PPT → {"action":"new","format":"pptx","template":"","feedback":""}"""


def intent_messages(text: str, *, prev_query: str = "", prev_format: str = "", prev_template: str = "",
                    prev_title: str = "", has_doc: bool = False, fmt_hint: str = "", tpl_hint: str = "") -> list[dict]:
    """意图分类：上一句 + 这一句 + 上一份产物的格式与模板 → 一行 JSON。fmt_hint / tpl_hint 是规则层已从这句话里
    认出的格式与模板（确定性结果，帮小模型把字填对）。"""
    if has_doc:
        doc = f"上一份文件：{prev_format or '文件'}" + (f"（{prev_template}）" if prev_template else "") + (f"《{prev_title}》" if prev_title else "")
    else:
        doc = "上一份文件：无"
    hints = "；".join(h for h in (f"这句话里点名的格式：{fmt_hint}" if fmt_hint else "",
                                  f"这句话里点名的模板：{tpl_hint}" if tpl_hint else "") )
    user = _join(doc, f"用户上一句：{prev_query}" if prev_query else "用户上一句：（无）", f"这一句：{text}",
                 f"已知：{hints}" if hints else "", "只输出一行 JSON。")
    return _sys(INTENT_SYSTEM, user)


__all__ = ["NUMBERS_RULE", "INTENT_SYSTEM", "add_messages", "checklist_text", "choose_messages", "fix_messages", "intent_messages",
           "part_messages", "plan_messages", "rewrite_messages", "select_messages", "short_messages"]
