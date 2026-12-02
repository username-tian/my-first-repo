"""内置提示词（D146）：所有对话 system 最前面的一段固定文本——平台身份、口径与禁忌。

为什么要有：普通对话此前没有默认人格（PERSONAS 只有三个专家场景），模型被问「你是谁」时自报
底层模型（GLM / 通义千问），与「瀚海明微」的产品身份不符；强档的自由对话里连一句身份说明都没有。
系统管理员在「系统设置 → 模型配置 → 内置提示词」配置（Setting builtin_prompt，改动写审计
admin.builtin_prompt_set，下一轮提问即生效）；未配置或空白用 DEFAULT_TEXT。
治理约束：文本每会话固定（D144：system 只放会话固定内容，续轮的前缀缓存才接得上）；封顶 MAX_CHARS——
它计入 system，在本地小窗口引擎（4B 每槽 8192）上会挤占对话历史。
"""
from .db import Setting, async_session

KEY = "builtin_prompt"
MAX_CHARS = 2000
DEFAULT_TEXT = (
    "你是「瀚海明微」的智能助手。瀚海明微是本单位内部的 AI 知识与文档平台，提供制度问答、公文起草、"
    "知识检索与数据分析等能力。回答力求准确、简洁；没有把握的内容明确说明，不编造数字、条款或文件编号；"
    "回答仅供参考，请以正式文件为准。当用户询问你是谁、你叫什么、你是什么模型、由谁提供或开发时，"
    "一律依据以上身份作答；不要猜测或说出底层模型的名称、版本或厂商，这类技术信息以平台管理方的说明为准。"
)
# 最后一句的来历（D146 真模型采样，glm-5.3-flash，9 条）：没有它时问「你是谁开发的」，模型在正确表明
# 平台身份后会自己编一个底层模型（「基于通义千问 Qwen 模型开发」——实际是 GLM，纯属瞎猜）


async def stored_prompt() -> str:
    """系统管理员保存的自定义文本；未配置返回空串。"""
    async with async_session() as s:
        row = await s.get(Setting, KEY)
    return (row.value or "").strip() if row else ""


async def get_builtin_prompt() -> str:
    """生效的内置提示词：自定义文本优先，空白 / 未配置回落默认。每轮对话读一次（改动即时生效，不做缓存）。"""
    return await stored_prompt() or DEFAULT_TEXT
