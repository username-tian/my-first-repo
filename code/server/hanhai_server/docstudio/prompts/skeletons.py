# -*- coding: utf-8 -*-
"""内容骨架库（D164 设计稿 §3.8 对策 1）：按文种给出必备章节清单与识别关键词。

两处共用同一份数据：
- 规划提示：把清单给模型当「建议章节 / 必备章节」；
- 骨架命中度校验：成稿的标题里命中了几项必备章节（composer 据此决定要不要转入重型路径、缺的补哪一章）。

匹配口径（确定性、不调模型）：
- 文种识别 match(brief)：需求里出现哪个文种的关键词就认哪个，多个命中取关键词更长的（「管理办法」比「制度」具体）；
  都不命中返回 None——此时不做骨架门槛，只在提示里给通用结构建议。
- 门槛只对「点明了文种」的需求生效（specific）：「工作报告」「实施方案」这类明确的说法命中才拿必备章节当门槛；
  只命中「报告」「计划」「方案」这类通用词的（「总结一下这份文件」「方案能不能再短点」），骨架只当建议，不当门槛。
- 章节命中 coverage(...)：成稿里任一标题（去掉序号与标点后）包含该章节的任一识别词即算命中；只对必备章节计命中率。
新增文种：在 LIBRARY 里加一条即可（章节的识别词要覆盖常见的同义叫法）。"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Section:
    title: str                       # 规范章节名（补章时直接当章标题）
    keys: tuple[str, ...]            # 识别词：标题里出现其一即认为有这一节
    hint: str                        # 这一节写什么（一句话，进提示词）
    required: bool = True            # 必备章节才计入命中率、缺了才补


@dataclass(frozen=True)
class Skeleton:
    id: str
    name: str                        # 文种名
    keywords: tuple[str, ...]        # 文种识别词：需求里出现即认这个文种
    sections: tuple[Section, ...]
    chars: int                       # 没点名篇幅时的默认目标字数（Word / PDF 正文）
    tone: str                        # 语体提示（进撰写提示）
    weak: tuple[str, ...] = ()       # keywords 里的通用词（单靠它命中时骨架只当建议、不当门槛）


_COMMON_TAIL = Section("附则", ("附则", "解释", "施行", "实施日期"), "解释部门、施行日期、与原有规定的关系")
_DUTY = Section("职责分工", ("职责", "分工", "组织", "机构"), "各部门、各岗位在这件事上各负什么责")
_SUPERVISE = Section("监督与考核", ("监督", "检查", "考核", "问责", "违规", "处理"), "谁监督、怎么考核、违规怎么处理")
_PROBLEM = Section("存在问题", ("问题", "不足", "困难", "短板", "差距"), "如实写两到三条，每条一句现象、一句原因")
_NEXT = Section("下一步安排", ("下一步", "安排", "打算", "计划", "设想", "改进"), "针对问题逐条给办法，带时间与责任人")
_DONE = Section("主要工作与成效", ("主要工作", "工作成效", "完成情况", "工作开展", "工作情况", "成效"),
                "分项写做了什么、效果如何，关键对比用表格")
_OVERALL = Section("总体情况", ("总体情况", "基本情况", "概况", "情况"), "总判断与主要指标完成情况")
_GUARANTEE = Section("保障措施", ("保障", "组织", "人员", "分工", "经费", "制度", "资源"), "组织、人员、经费、制度怎么保障")

LIBRARY: tuple[Skeleton, ...] = (
    Skeleton("guanlibanfa", "管理办法", ("管理办法", "实施办法", "实施细则", "管理细则", "暂行办法"), (
        Section("总则", ("总则", "目的", "适用范围", "依据"), "制定目的、适用范围、依据的上级文件"),
        _DUTY,
        Section("管理内容", ("管理内容", "管理事项", "使用规定", "使用要求", "范围", "对象", "标准"), "管什么、按什么标准管；标准能用表格的用表格"),
        Section("办理流程", ("流程", "程序", "办理", "审批", "申请"), "申请、审核、批准、执行各环节谁来办、多久办结"),
        Section("监督检查", ("监督", "检查", "考核", "问责", "违规", "处理"), "谁检查、多久检查一次、违规怎么处理"),
        _COMMON_TAIL,
    ), 3500, "条款式：分章分条，一条说一件事；只用陈述句，语气客观"),
    Skeleton("zhidu", "制度", ("管理制度", "管理规定", "暂行规定", "工作制度", "守则", "制度"), (
        Section("总则", ("总则", "目的", "适用范围", "依据"), "制定目的、适用范围、依据的上级文件"),
        _DUTY,
        Section("管理要求与标准", ("标准", "要求", "额度", "报销", "权限", "待遇"), "具体规定：标准、额度、审批权限；标准用表格列清楚"),
        Section("审批与流程", ("审批", "流程", "程序", "办理"), "申请、审批、报销各环节的步骤与时限"),
        _SUPERVISE,
        _COMMON_TAIL,
    ), 3000, "条款式：分章分条，一条说一件事；只用陈述句，语气客观", weak=("制度",)),
    Skeleton("diaoyanbaogao", "调研报告", ("调研报告", "调查报告", "分析报告", "研究报告"), (
        Section("调研背景与目的", ("背景", "目的", "缘由"), "为什么调研、想弄清什么"),
        Section("调研方法与范围", ("方法", "范围", "对象", "过程"), "什么时间、用什么方法、覆盖了谁"),
        Section("主要发现", ("发现", "结果", "情况", "现状", "数据"), "分条写调研到的事实，每条带数据或实例"),
        Section("分析与结论", ("分析", "结论", "原因"), "发现说明了什么"),
        Section("对策建议", ("建议", "对策", "措施", "意见"), "两到四条可落地的建议，每条写明谁来做"),
    ), 4000, "调研体：用事实说话，发现、结论、建议分开写"),
    Skeleton("huibaicailiao", "汇报材料", ("汇报材料", "汇报稿", "情况汇报", "汇报提纲", "工作汇报", "汇报"), (
        Section("基本情况", ("基本情况", "总体情况", "概况", "背景"), "一两段话说清：什么时间、做了什么、总体判断"),
        Section("主要做法与成效", ("做法", "成效", "进展", "成果", "亮点", "工作情况"), "分几条写做了什么、做到了什么程度，每条带数字"),
        _PROBLEM,
        Section("下一步措施", ("下一步", "措施", "打算", "安排", "计划", "建议"), "针对问题逐条给办法，带时间与责任人"),
    ), 2500, "口头汇报稿的写法：结论先行，一条一个意思，数字在前、判断在后"),
    Skeleton("gongzuofangan", "工作方案", ("工作方案", "实施方案", "活动方案", "策划方案", "建设方案", "方案"), (
        Section("背景与目标", ("背景", "目标", "总体要求", "指导思想", "必要性", "现状"), "为什么做、做成什么样；目标要可衡量"),
        Section("主要任务", ("任务", "措施", "主要内容", "工作内容", "重点"), "做哪几件事，每件事写清做什么、做到什么程度"),
        Section("实施步骤", ("步骤", "进度", "时间安排", "阶段", "安排"), "分几个阶段、各阶段的时间与内容，用表格"),
        _GUARANTEE,
        Section("风险与应对", ("风险", "应对", "预案"), "两到四个主要风险，每个配一条应对办法"),
    ), 4000, "方案体：目标可衡量、任务可落实、步骤有时间、保障有责任人", weak=("方案",)),
    Skeleton("gongzuojihua", "工作计划", ("工作计划", "年度计划", "月度计划", "季度计划", "工作要点", "计划"), (
        Section("目标", ("目标", "指导思想", "总体思路", "思路"), "这一期的总目标与分解指标"),
        Section("重点工作", ("重点", "任务", "工作内容", "主要工作"), "分项列出要做的事，每项有牵头人与完成标准"),
        Section("时间安排", ("步骤", "安排", "进度", "时间", "阶段"), "按月度或季度列出节点，用表格"),
        Section("保障措施", ("保障", "措施", "资源", "人员", "经费"), "人、财、物与制度上的保障"),
    ), 3000, "计划体：目标有数、任务有主、节点有时间", weak=("计划",)),
    Skeleton("gongzuobaogao", "工作报告", ("工作报告", "述职报告", "年度报告", "总结报告", "报告"), (
        _OVERALL,
        _DONE,
        _PROBLEM,
        _NEXT,
    ), 5000, "结论先行、数据说话：先给总判断，再分项摆事实", weak=("报告",)),
    Skeleton("gongzuozongjie", "工作总结", ("工作总结", "年终总结", "季度总结", "总结"), (
        _OVERALL,
        _DONE,
        Section("经验体会", ("经验", "体会", "启示"), "从工作中提炼两到三条可复用的做法"),
        _PROBLEM,
        Section("下一步打算", ("下一步", "打算", "计划", "改进"), "针对问题逐条给办法"),
    ), 3000, "总结体：先摆成绩再讲问题，经验要能复用", weak=("总结",)),
    Skeleton("peixuncailiao", "培训材料", ("培训材料", "培训教材", "培训讲义", "培训课件", "培训"), (
        Section("培训目标", ("目标", "目的", "对象", "适用对象"), "培训给谁、学完能做到什么"),
        Section("知识要点", ("知识", "要点", "概念", "基础", "原理"), "核心概念先定义再解释，一条一个"),
        Section("操作方法与示例", ("操作", "方法", "步骤", "示例", "案例", "实操"), "每个方法配一个例子或一张对照表"),
        Section("常见问题", ("常见问题", "疑问", "误区", "注意"), "三到五个常见疑问，问一句答一句"),
        Section("练习与考核", ("练习", "习题", "考核", "测试", "思考题"), "三到五道题，说明合格标准"),
    ), 5000, "讲义的口吻：概念先定义再举例，每个要点配一个例子", weak=("培训",)),
    Skeleton("huiyijiyao", "会议纪要", ("会议纪要", "纪要", "会议记录"), (
        Section("会议基本情况", ("基本情况", "时间", "地点", "主持", "参会", "出席", "概况"), "时间、地点、主持人、参加人员"),
        Section("议定事项", ("议定", "决议", "决定", "讨论", "议题", "内容"), "逐项写会议讨论后定下来的事"),
        Section("任务分工", ("分工", "责任", "落实", "牵头", "承办"), "每件事的牵头人、配合方与完成时限"),
    ), 1500, "纪要体：只记议定的事，一条一事，写明责任人与时限"),
    Skeleton("qingshi", "请示", ("请示", "请示件", "申请报告"), (
        Section("请示事由", ("事由", "缘由", "背景", "情况"), "为什么提出请示，一两段话说清"),
        Section("请示事项", ("事项", "请示", "请求", "拟请"), "请上级批准什么，分条写，每条一个事项"),
        Section("结语", ("结语", "妥否", "请批示", "请批复", "当否"), "用「妥否，请批示」一类惯用语收尾"),
    ), 800, "上行文：一文一事，事项明确，语气恳切"),
    Skeleton("han", "函", ("邀请函", "感谢函", "公函", "介绍函", "便函", "函件", "复函"), (
        Section("缘由", ("缘由", "背景", "来函", "原因"), "为什么发这封函，一两句话"),
        Section("事项", ("事项", "内容", "正文", "邀请", "说明"), "要告知或商洽的事，分条写清楚"),
        Section("联系方式与落款", ("联系", "联系人", "落款", "附件"), "联系人、电话、附件名称"),
    ), 700, "书信体：一事一函，语气得体，开头有称谓、结尾有落款"),
    Skeleton("tongzhi", "通知", ("会议通知", "培训通知", "放假通知", "任免通知", "通知", "公告", "通报"), (
        Section("通知缘由", ("缘由", "目的", "根据", "背景"), "为什么发这个通知，一两句话"),
        Section("通知事项", ("事项", "内容", "要求", "安排"), "时间、地点、对象、要做的事，分条写清楚"),
        Section("工作要求", ("要求", "执行", "落实"), "怎么落实、什么时候反馈", False),
        Section("联系方式", ("联系", "联系人", "附件", "落款"), "联系人、电话、附件名称", False),
    ), 800, "公文体：一事一通知，事项分条列出，时间、地点、对象写清楚"),
    Skeleton("jianghuagao", "讲话稿", ("讲话稿", "发言稿", "致辞", "演讲稿", "发言材料", "讲话"), (
        Section("开场", ("开场", "问候", "各位"), "称呼与一两句问候", False),
        Section("主体", ("情况", "成绩", "认识", "要求", "任务", "希望"), "按「怎么看、怎么干、要注意什么」分层展开", False),
        Section("结尾", ("结尾", "谢谢"), "一两句收束与致谢", False),
    ), 2500, "讲话的口吻：短句为主，多用「我们」，一层意思一个自然段"),
)

BY_ID: dict[str, Skeleton] = {s.id: s for s in LIBRARY}

# 演示文稿的通用骨架（PPT 不分文种）：章节较自由，门槛放宽（见 composer.SKELETON_MIN_PPTX）
DECK = Skeleton("deck", "演示文稿", (), (
    Section("背景或现状", ("背景", "现状", "介绍", "概述", "概况", "情况", "问题", "需求"), "为什么讲这件事、现在是什么状况"),
    Section("目标", ("目标", "思路", "定位", "总体"), "要达到什么、总体思路是什么", False),
    Section("主要内容", ("内容", "方案", "举措", "措施", "路径", "产品", "技术", "做法", "实施", "过程", "工作"),
            "讲什么、怎么做：占全篇一半以上"),
    Section("成效或案例", ("成效", "成果", "案例", "数据", "价值", "效益", "对比", "评估"), "做了之后的效果，用数字与对比"),
    Section("总结与展望", ("总结", "展望", "规划", "下一步", "结论", "计划", "安排"), "一句话收束，以及下一步做什么"),
), 0, "演示的口吻：标题写结论，每页只讲一个意思")

_NUM_PREFIX = re.compile(
    r"^\s*(?:第[零一二三四五六七八九十百\d]+[章节部分条篇]\s*[:：]?"
    r"|[（(][零一二三四五六七八九十\d]{1,3}[)）]"
    r"|[零一二三四五六七八九十]{1,3}[、.．]"
    r"|\d{1,2}(?:[.．]\d{1,2})?(?:[、.．)）]|\s+)(?!\d))"
)
_STRIP = re.compile(r"[\s:：，,。.、（）()《》\-—–·「」“”\"']+")
_WS = re.compile(r"\s+")


def norm_heading(text: str) -> str:
    """标题归一：去掉序号（一、／（一）／1.／第一章）与标点空白，只留字。用于章节命中与标题比对。"""
    s = _NUM_PREFIX.sub("", (text or "").strip())
    return _STRIP.sub("", s)


def get(kind: str | None) -> Skeleton | None:
    """按文种 id 取骨架（不认识返回 None）。"""
    return BY_ID.get((kind or "").strip().lower()) if kind else None


def match(brief: str) -> Skeleton | None:
    """从需求里认文种：关键词最长的那个文种；都不命中返回 None。"""
    low = _WS.sub("", (brief or "")).lower()
    best, best_len = None, 0
    for sk in LIBRARY:
        for kw in sk.keywords:
            if kw.lower() in low and len(kw) > best_len:
                best, best_len = sk, len(kw)
    return best


def specific(brief: str, skeleton: Skeleton | None) -> bool:
    """需求是否点明了文种：命中了任一非通用词才算点明（只靠通用词「报告 / 计划 / 方案 / 总结」认出来的不当门槛）。"""
    if skeleton is None:
        return False
    low = _WS.sub("", (brief or "")).lower()
    weak = {w.lower() for w in skeleton.weak}
    return any(kw.lower() in low and kw.lower() not in weak for kw in skeleton.keywords)


def covers(section: Section, headings: list[str]) -> bool:
    """某一节是否在成稿标题里出现（任一标题含任一识别词）。"""
    keys = [norm_heading(k) for k in section.keys]
    return any(any(k and k in h for k in keys) for h in headings if h)


def coverage(skeleton: Skeleton | None, headings: list[str]) -> tuple[float, list[str], list[str]]:
    """必备章节的命中率。返回 (命中率 0–1，命中的章节名，缺的章节名)；没有骨架或没有必备章节时返回 (1.0, [], [])。"""
    norm = [norm_heading(h) for h in headings]
    hit, missing = [], []
    for sec in (skeleton.sections if skeleton else ()):
        if not sec.required:
            continue
        (hit if covers(sec, norm) else missing).append(sec.title)
    if not hit and not missing:
        return 1.0, [], []
    return len(hit) / (len(hit) + len(missing)), hit, missing


def checklist(skeleton: Skeleton | None, *, missing: list[str] | None = None, required: bool = False) -> str:
    """提示词里的章节清单文本。required=True 写成「必备章节清单」并把缺的项标出来；没有骨架返回空串。"""
    if skeleton is None:
        return ""
    lost = set(missing or [])
    head = "必备章节清单（每一项都要有对应的部分，标题可以调整，意思要保留）" if required else "建议章节"
    rows = ["- " + sec.title + ("：" + sec.hint if sec.hint else "")
            + ("【上一稿缺这一项】" if sec.title in lost else "") for sec in skeleton.sections]
    return head + "：\n" + "\n".join(rows)


def hint_for(skeleton: Skeleton | None, heading: str) -> str:
    """某个标题对应的章节提示（骨架里哪一项被这个标题命中，就返回那一项的写法提示）；对不上返回空串。"""
    if skeleton is None:
        return ""
    h = norm_heading(heading)
    for sec in skeleton.sections:
        if covers(sec, [h]):
            return f"{sec.title}：{sec.hint}"
    return ""


__all__ = ["DECK", "LIBRARY", "BY_ID", "Section", "Skeleton", "checklist", "coverage", "covers", "get", "hint_for",
           "match", "norm_heading", "specific"]
