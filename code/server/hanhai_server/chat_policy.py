# -*- coding: utf-8 -*-
"""对话口径设置（D149）：选了知识库、库内却没有相关内容时，强档模型怎么答。

两套口径各有依据，做成设置而不是写死：
- answer（默认，D66 的口径）：先明确说明「在所选知识库里没有检索到与这个问题相关的内容」；稳定的一般性常识
  （定义、原理、通用做法）可以接着按库外知识简要回答并标明「库外」；实时或无法核实的信息（天气、新闻、行情、
  未来预测）与本单位的具体制度、标准、数字、条款不得凭库外知识作答，也不得编造。
  D66 的来源是用户反馈：外接了 GLM 是为了「通过对话实现所有能操作的，而不是限制模型能力」。
  12-02 界面走查实锤过放宽的代价：只写「常识问题可简答」时，模型以库外说明的名义编了一段天气预报——
  所以库外只放开「稳定的常识」。
- strict：只说明库内没有、不按常识作答（与标准档的平台拒答口径一致；防幻觉要求更严的单位用）。
设置存 Settings 表（键 KEY），未配置或值非法 → DEFAULT。"""
from .db import Setting, async_session

KEY = "kb_scope_mode"
MODES = ("answer", "strict")
DEFAULT = "answer"
LABEL = {"answer": "说明库内无依据后，稳定常识可按库外知识简答（实时信息与单位制度不答）",
         "strict": "只说明库内没有，不按常识作答"}


async def kb_scope_mode() -> str:
    """当前生效的口径（非法值与未配置一律回落默认）。"""
    try:
        async with async_session() as s:
            row = await s.get(Setting, KEY)
            v = (row.value if row else "") or ""
    except Exception:
        return DEFAULT
    return v if v in MODES else DEFAULT
