"""F-A 样式包注册表（D97，升级路线 v3 阶段一 F-A①②）：产物版式收拢为可管理样式包。

口径（docs/upgrade-roadmap.md F-A 节）：
- 默认包 gov-red 参数为空 dict = sandbox worker 现行常量（纯重构：不传样式，
  行为与 D70 公文版式完全一致——d70 的 19 项版式断言即回归护栏）；
- 服务端 resolve() 把包 id 解析成具体参数值，经沙箱任务 extra.style 下发——
  worker 只认值不认注册表（子进程无需同步注册表，协议面最小）；
- 键面 v1：字体×6 / 字号×4 / 行距 / 强调色 accent / 表头底色 head_fill；
  chart_palette 为 F-A⑤⑦（PPT 原生图表 / 对话内图表）预留参数位，本轮不消费；
- 键面 v2（D141，用户反馈「版式一直没变」）：一/二级标题字号 sz_h1/sz_h2、文头下分隔线
  title_rule、一级标题底色 h1_fill、PDF 字体面 pdf_face_head/pdf_face_body（sans/serif）——
  此前四套只差字体名/字号/颜色，PDF 直出更是标题与正文同字号同字重，肉眼几乎分不出；
- 默认版式随文档类型（auto_pick）：用户没选没点名时，按提问关键词给最贴近的包（通知→公文、
  方案/报告→商务深蓝、技术/手册→科技蓝、清单/纪要→极简），不再千篇一律公文红头；
- 涉密约束：水印 / 页脚留痕 / 审计不属样式范畴，任何包不可关闭。水印自 D139 起由
  策略 Setting doc_wm（always 默认 / optional / off）+ 请求值解析（sandbox.resolve_wm），
  经任务 extra.wm 下发，与样式包互不相干。
字体可用性：宋体/黑体/楷体/仿宋 = Windows & WPS 标准；微软雅黑 = Windows 标准；
Linux 交付端查看时回退 NotoSansSC（docker 镜像随包携带，渲染不受影响）。
- 键面 v3（D153，用户反馈「多次要改 PPT 格式都没改」）：ppt = 该包在 PPT 上的落地面（底色 / 标题色 /
  强调色 / 正文字色 / 是否深色）。此前的字体 / 字号 / 行距键是 Word / PDF 的，PPT 只吃到 accent 一个颜色，
  几套包出来的演示文稿长得一样；「炫彩科技」是这一轮加的深色演示版式（Word/PDF/Excel 上同科技蓝）。
"""
from typing import Any

# 五套内置（D-3 用户定名）：params 为空 = worker 默认常量（gov-red）
STYLE_PACKS: dict[str, dict[str, Any]] = {
    "gov-red": {
        "name": "公文红头",
        "note": "GB/T 9704 公文版式（默认，与现行一致）",
        "params": {},
    },
    "tech-blue": {
        "name": "科技蓝",
        "note": "汇报/答辩场景：微软雅黑 + 蓝强调；PPT 为白底蓝色标题条",
        "params": {
            "font_title": "微软雅黑", "font_h1": "微软雅黑", "font_h2": "微软雅黑",
            "font_h3": "微软雅黑", "font_body": "微软雅黑", "font_tbl": "微软雅黑",
            "sz_title": 24, "sz_body": 12, "sz_tbl": 10, "sz_page": 10, "line_pt": 22,
            "sz_h1": 15, "sz_h2": 13, "title_rule": "1F5AA8", "h1_fill": "DEEAF6",
            "pdf_face_head": "sans", "pdf_face_body": "sans",
            "accent": "1F5AA8", "head_fill": "DEEAF6",
            "chart_palette": ["1F5AA8", "2E75B6", "8EAADB", "C55A11", "70AD47"],
            "ppt": {"bg": "F5F8FC", "title": "1F5AA8", "accent": "1F5AA8", "accent2": "",
                    "body": "262626", "sub": "5A6B7B", "dark": False, "font": "微软雅黑", "band": True},
        },
    },
    "minimal-bw": {
        "name": "极简黑白",
        "note": "内部纪要：黑体标题 + 白底无彩",
        "params": {
            "font_title": "黑体", "font_h1": "黑体", "font_h2": "黑体", "font_h3": "黑体",
            "font_body": "宋体", "font_tbl": "宋体",
            "sz_title": 20, "sz_body": 12, "sz_tbl": 10, "sz_page": 10, "line_pt": 20,
            "sz_h1": 14, "sz_h2": 12.5, "title_rule": "000000", "h1_fill": "",
            "pdf_face_head": "sans", "pdf_face_body": "serif",
            "accent": "", "head_fill": "EFEFEF",
            "chart_palette": ["404040", "808080", "BFBFBF", "595959", "A6A6A6"],
            "ppt": {"bg": "FFFFFF", "title": "111111", "accent": "111111", "accent2": "",
                    "body": "333333", "sub": "777777", "dark": False, "font": "微软雅黑", "band": False},
        },
    },
    "business-navy": {
        "name": "商务深蓝",
        "note": "对外方案：深蓝强调 + 楷体二级；PPT 为白底深蓝标题条 + 金色细线",
        "params": {
            "font_title": "微软雅黑", "font_h1": "微软雅黑", "font_h2": "楷体",
            "font_h3": "宋体", "font_body": "宋体", "font_tbl": "宋体",
            "sz_title": 24, "sz_body": 12, "sz_tbl": 10.5, "sz_page": 10, "line_pt": 24,
            "sz_h1": 16, "sz_h2": 13, "title_rule": "17375E", "h1_fill": "",
            "pdf_face_head": "sans", "pdf_face_body": "serif",
            "accent": "17375E", "head_fill": "D9E2F3",
            "chart_palette": ["17375E", "2E5496", "8EAADB", "BF9000", "375623"],
            "ppt": {"bg": "FFFFFF", "title": "17375E", "accent": "17375E", "accent2": "BF9000",
                    "body": "262626", "sub": "5A6B7B", "dark": False, "font": "微软雅黑", "band": True},
        },
    },
    "tech-dark": {
        "name": "炫彩科技",
        "note": "深色演示版式：深空黑底 + 霓虹青紫渐变（PPT 专用观感；Word/PDF/Excel 同科技蓝）",
        "params": {
            "font_title": "微软雅黑", "font_h1": "微软雅黑", "font_h2": "微软雅黑",
            "font_h3": "微软雅黑", "font_body": "微软雅黑", "font_tbl": "微软雅黑",
            "sz_title": 24, "sz_body": 12, "sz_tbl": 10, "sz_page": 10, "line_pt": 22,
            "sz_h1": 15, "sz_h2": 13, "title_rule": "1F5AA8", "h1_fill": "DEEAF6",
            "pdf_face_head": "sans", "pdf_face_body": "sans",
            "accent": "1F5AA8", "head_fill": "DEEAF6",
            "chart_palette": ["1F5AA8", "2E75B6", "8EAADB", "C55A11", "70AD47"],
            "ppt": {"bg": "0B1020", "title": "FFFFFF", "accent": "00C2FF", "accent2": "7B5CFF",
                    "body": "D6DEEB", "sub": "8A96AB", "dark": True, "font": "微软雅黑", "band": True},
        },
    },
}

# 默认版式随文档类型（D141）：按提问关键词挑最贴近的包。顺序即优先级——公文词最具体先判，
# 「技术方案」同时命中技术/方案归科技蓝，「工作总结」归商务深蓝，「采购清单」归极简黑白。
# 返回 "" = 默认公文包（与显式 gov-red 同参数）。
_AUTO_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("gov-red", ("通知", "公告", "请示", "批复", "函", "决定", "通报", "命令", "议案", "纪要",
                 "规定", "办法", "条例", "公文", "红头", "意见书")),
    ("tech-blue", ("技术", "接口", "手册", "规范", "部署", "教程", "指引", "白皮书", "答辩", "研究",
                   "实验", "架构", "代码", "开发", "测试", "运维", "算法", "模型", "数据说明")),
    ("minimal-bw", ("备忘", "清单", "笔记", "要点", "日程", "流程", "步骤", "待办", "对比", "列表",
                    "表格", "checklist")),
    ("business-navy", ("方案", "报告", "总结", "计划", "规划", "汇报", "预算", "可行性", "立项", "述职",
                       "复盘", "建议", "分析", "策划", "营销", "商业", "项目", "周报", "月报", "年报",
                       "演示", "ppt")),
)


def auto_pick(query: str) -> str:
    """提问关键词 → 最贴近的默认版式包 id；都不命中返回 ""（默认公文）。

    只在用户既没点名样式、也没有上一份产物可继承时兜底（chat.py 样式决策最后一级）；
    纯问答不会出稿，判成什么都不影响回答本身。"""
    q = (query or "").lower()
    for sid, words in _AUTO_RULES:
        if any(w in q for w in words):
            return sid
    return ""


def resolve(style_id: str = "") -> dict:
    """包 id → worker 参数值；空/未知一律返回 {}（=默认公文常量）。
    未知 id 的 400 校验在 API 层先行（这里兜底防直调方炸 worker）。"""
    pack = STYLE_PACKS.get((style_id or "").strip())
    return dict(pack["params"]) if pack else {}


def list_public() -> list[dict]:
    """前端样式下拉数据源：[{id, name, note}]（含默认包）。"""
    return [{"id": k, "name": v["name"], "note": v["note"]}
            for k, v in STYLE_PACKS.items()]
