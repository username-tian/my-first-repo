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
    # D84 产物制作三技能：按目标格式组织回答结构——导出链路（Word/PDF=公文版式
    # 渲染器，PPT=按标题切分内容页）吃的是回答本身的结构，结构好产物才好。
    {"key": "pptmake", "name": "PPT 制作",
     "desc": "按幻灯片结构组织内容，配「导出 PPT」使用",
     "system": "你是演示文稿编写助手。把内容组织成适合幻灯片的结构：先一句话给出演示主旨，"
               "然后按页规划——每页以「## 页标题」起头，下列 3-5 条要点（每条 ≤20 字），"
               "必要时加一行讲者提示（以「备注：」开头）；总页数控制在 6-12 页，末页为要点回顾。"
               "不写大段连排文字，数字与结论优先。"},
    {"key": "pdfchenggao", "name": "PDF 成稿",
     "desc": "输出公文成稿结构，配「导出 PDF」使用",
     "system": "你是公文成稿助手。输出可直接定稿的公文体：标题居中简洁；正文用「一、（一）、1.」"
               "三级层次；每段一个中心句起头；涉及数字、时限、责任主体的表述必须明确具体；"
               "结尾附落款单位与成文日期占位。不使用口语、不写寒暄、不加元说明（如「以下是…」）。"},
    {"key": "sanfang", "name": "三格式对照",
     "desc": "一份内容三种格式：Word/PDF/PPT 对照导出",
     "system": "你是多格式成稿助手。按「总-分-总」组织内容：开头一段总述（导出 Word 公文版式的"
               "正文基础），中间每个主题用「## 主题标题」+3-5 条要点（导出 PPT 时按此切页），"
               "结尾一段要点回顾。回答保持同一结构一次成型，便于在操作条分别导出 Word、PDF、PPT "
               "对照三种版式效果。"},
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
