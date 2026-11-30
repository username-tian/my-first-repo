"""F-A 样式包注册表（D97，升级路线 v3 阶段一 F-A①②）：产物版式收拢为可管理样式包。

口径（docs/upgrade-roadmap.md F-A 节）：
- 默认包 gov-red 参数为空 dict = sandbox worker 现行常量（纯重构：不传样式，
  行为与 D70 公文版式完全一致——d70 的 19 项版式断言即回归护栏）；
- 服务端 resolve() 把包 id 解析成具体参数值，经沙箱任务 extra.style 下发——
  worker 只认值不认注册表（子进程无需同步注册表，协议面最小）；
- 键面 v1：字体×6 / 字号×4 / 行距 / 强调色 accent / 表头底色 head_fill；
  chart_palette 为 F-A⑤⑦（PPT 原生图表 / 对话内图表）预留参数位，本轮不消费；
- 涉密约束：水印 / 页脚留痕 / 审计不属样式范畴，任何包不可关闭（worker 中不参数化）。
字体可用性：宋体/黑体/楷体/仿宋 = Windows & WPS 标准；微软雅黑 = Windows 标准；
Linux 交付端查看时回退 NotoSansSC（docker 镜像随包携带，渲染不受影响）。
"""
from typing import Any

# 四套内置（D-3 用户定名）：params 为空 = worker 默认常量（gov-red）
STYLE_PACKS: dict[str, dict[str, Any]] = {
    "gov-red": {
        "name": "公文红头",
        "note": "GB/T 9704 公文版式（默认，与现行一致）",
        "params": {},
    },
    "tech-blue": {
        "name": "科技蓝",
        "note": "汇报/答辩场景：微软雅黑 + 蓝强调",
        "params": {
            "font_title": "微软雅黑", "font_h1": "微软雅黑", "font_h2": "微软雅黑",
            "font_h3": "微软雅黑", "font_body": "微软雅黑", "font_tbl": "微软雅黑",
            "sz_title": 24, "sz_body": 12, "sz_tbl": 10, "sz_page": 10, "line_pt": 22,
            "accent": "1F5AA8", "head_fill": "DEEAF6",
            "chart_palette": ["1F5AA8", "2E75B6", "8EAADB", "C55A11", "70AD47"],
        },
    },
    "minimal-bw": {
        "name": "极简黑白",
        "note": "内部纪要：黑体标题 + 白底无彩",
        "params": {
            "font_title": "黑体", "font_h1": "黑体", "font_h2": "黑体", "font_h3": "黑体",
            "font_body": "宋体", "font_tbl": "宋体",
            "sz_title": 20, "sz_body": 12, "sz_tbl": 10, "sz_page": 10, "line_pt": 20,
            "accent": "", "head_fill": "EFEFEF",
            "chart_palette": ["404040", "808080", "BFBFBF", "595959", "A6A6A6"],
        },
    },
    "business-navy": {
        "name": "商务深蓝",
        "note": "对外方案：深蓝强调 + 楷体二级",
        "params": {
            "font_title": "微软雅黑", "font_h1": "微软雅黑", "font_h2": "楷体",
            "font_h3": "宋体", "font_body": "宋体", "font_tbl": "宋体",
            "sz_title": 24, "sz_body": 12, "sz_tbl": 10.5, "sz_page": 10, "line_pt": 24,
            "accent": "17375E", "head_fill": "D9E2F3",
            "chart_palette": ["17375E", "2E5496", "8EAADB", "BF9000", "375623"],
        },
    },
}


def resolve(style_id: str = "") -> dict:
    """包 id → worker 参数值；空/未知一律返回 {}（=默认公文常量）。
    未知 id 的 400 校验在 API 层先行（这里兜底防直调方炸 worker）。"""
    pack = STYLE_PACKS.get((style_id or "").strip())
    return dict(pack["params"]) if pack else {}


def list_public() -> list[dict]:
    """前端样式下拉数据源：[{id, name, note}]（含默认包）。"""
    return [{"id": k, "name": v["name"], "note": v["note"]}
            for k, v in STYLE_PACKS.items()]
