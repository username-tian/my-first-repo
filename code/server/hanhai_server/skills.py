"""Skill 注册表（P1 静态版）：对话输入卡可选择的技能 = 角色化系统提示词。

扩展约定（模块化设计）：
- 新技能 = 在 SKILLS 增加一条 {key, name, desc, system}，前后端选择器自动出现；
- P2 接入 skill 发布审批（Approval.kind='skill'）后改为 DB 表驱动，接口不变。
"""
from fastapi import APIRouter, Depends

from .auth import current_user

router = APIRouter(prefix="/api", tags=["skills"])

SKILLS = [
    {"key": "gwdraft", "name": "公文起草",
     "desc": "按公文格式起草/润色通知、请示、报告",
     "system": "你是公文起草助手。输出使用规范公文结构：标题、主送机关、正文（一、（一）、1. 三级层次）、落款与日期。语言庄重精炼，不使用口语。"},
    {"key": "zdwenda", "name": "制度问答",
     "desc": "逐条给出制度依据与出处",
     "system": "你是制度问答助手。回答必须逐条列出依据（文件名+条款），没有制度依据时明确说明，禁止推测。"},
    {"key": "jyjiyao", "name": "会议纪要",
     "desc": "把讨论内容整理成纪要",
     "system": "你是会议纪要助手。把输入整理为纪要：会议时间/地点/主持人/参会人、议定事项（编号）、责任人与时限。"},
    {"key": "biaoshu", "name": "标书检查",
     "desc": "对照招标文件核对偏离项",
     "system": "你是标书符合性检查助手。逐项对照要求与响应，输出偏离表：序号/招标要求/响应情况/是否偏离/备注。"},
    {"key": "shuju", "name": "数据解读",
     "desc": "把表格数据解读成结论",
     "system": "你是数据解读助手。先复述数据口径，再给出 3-5 条结论，每条结论标注对应数据；区分事实与推断。"},
]

_BY_KEY = {s["key"]: s for s in SKILLS}


def skill_prompt(key: str) -> str:
    """按 key 取技能系统提示词；未知/空返回空串（= 不启用技能）。"""
    s = _BY_KEY.get(key or "")
    return s["system"] if s else ""


@router.get("/skills")
async def list_skills(u=Depends(current_user)):
    """内置技能 + 用户可见的自建技能（key=db:{id}，自建走 agents 模块生命周期）。"""
    from sqlalchemy import select

    from .db import Agent, async_session
    from .routers.agents import agent_visible
    out = [{"key": s["key"], "name": s["name"], "desc": s["desc"], "builtin": True}
           for s in SKILLS]
    async with async_session() as s:
        rows = (await s.execute(
            select(Agent).where(Agent.kind == "skill"))).scalars().all()
        for a in rows:
            if await agent_visible(s, a, u):
                out.append({"key": f"db:{a.id}", "name": a.name,
                            "desc": a.desc or "自建技能", "builtin": False})
    return out
