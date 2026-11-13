"""对话：库范围/技能/专家选择 → 密级检索 → 流式生成（真模型或模拟）→ 可选沙箱转文档。

模型不直接操控文件：转文档 = 回答文本交给沙箱子进程渲染 docx（chatdoc 任务），
上传的原文档也只在沙箱临时目录内被追加批注，产物经白名单校验入库。
"""
import asyncio
import json

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, text
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..auth import current_user
from .. import config as cfg
from ..config import LLM_API_KEY
from ..db import Agent, Conversation, Message, User, async_session, engine
from ..skills import skill_prompt
from .agents import agent_visible
from .kb import RetrQuery, retrieval, _extract_text

router = APIRouter(prefix="/api", tags=["chat"])

# 专家助手人格（前端助手中心 / 输入卡专家选择器对应）
PERSONAS = {
    "expert_zhidu": "你是制度检索助手，只依据引用内容回答制度类问题，逐条标注出处。",
    "expert_gongwen": "你是公文校核助手，检查公文格式、行文规范与表述准确性，给出修改建议。",
    "expert_guzhang": "你是故障诊断助手，按现象→可能原因→处置步骤的结构回答，安全事项置顶。",
}


class ChatIn(BaseModel):
    query: str
    conv_id: int | None = None      # 传则续聊既有会话，不传则新建
    kb_ids: list[int] | None = None  # 知识库范围：None=全部可见库；[] = 不检索（自由对话）
    skill: str = ""                 # Skill key（skills.py 注册表）
    scene: str = ""                 # 场景/专家（含 expert_* 人格）
    as_doc: bool = False            # （旧参数，保留兼容；转文档现走 /chat/todoc）
    file_id: int | None = None      # 上传附件：作为本轮上下文（pdf/docx/txt/md 提取文本）
    doc_title: str = ""             # 产物文档名（默认取问题前缀）
    model: str = ""                 # 本次回答使用的模型（空=默认模型）
    regen: bool = False             # 重新生成：复用会话内最后一条提问，删除其后旧答案

    @property
    def valid(self) -> bool:
        return 0 < len(self.query.strip()) <= 2000


@router.post("/chat/stream")
async def chat_stream(body: ChatIn, u: User = Depends(current_user)):
    if not body.valid:
        raise HTTPException(400, "问题长度须在 1-2000 字之间")

    # 数据问答场景：白名单 NL2SQL 真查库（确定性结果，不经模型生成数字）
    data_sql = data_title = None
    data_cols = data_rows = None
    if body.scene == "data":
        from .jobs import NL_TEMPLATES
        for kws, s, label in NL_TEMPLATES:
            if any(k in body.query for k in kws):
                data_sql, data_title = s, label
                break
        if data_sql:
            async with engine.begin() as conn:
                res = await conn.execute(text(data_sql))
                data_cols = list(res.keys())
                data_rows = [list(r) for r in res.fetchall()]
            from ..audit import write
            async with async_session() as s:
                await write(s, u.username, "nl2sql", body.query[:32],
                            {"sql": data_sql, "rows": len(data_rows), "src": "chat"})
                await s.commit()
        retr = {"records": []}  # 查数不做文档检索
    else:
        retr = await retrieval(RetrQuery(query=body.query, kb_ids=body.kb_ids), u)

    # 解析自建技能（db:{id}）与自建助手人格（agent:{id}）：仅对本人可见者生效
    async def _custom_prompt(key: str, kind: str) -> tuple[str, str]:
        """返回 (提示词, 绑定模型)；助手可绑定对话模型（DAP：应用参数已配好）。"""
        if not key.startswith(("db:", "agent:")):
            return "", ""
        try:
            aid = int(key.split(":", 1)[1])
        except ValueError:
            return "", ""
        async with async_session() as s:
            a = await s.get(Agent, aid)
            if a and a.kind == kind and await agent_visible(s, a, u):
                return a.prompt, (a.model or "")
        return "", ""

    skill_sys = skill_prompt(body.skill)
    if body.skill.startswith("db:"):
        skill_sys, _ = await _custom_prompt(body.skill, "skill")
    persona = PERSONAS.get(body.scene, "")
    agent_model = ""
    if body.scene.startswith("agent:"):
        persona, agent_model = await _custom_prompt(body.scene, "assistant")
    # 助手绑定模型优先（用户未显式选模型时）；DAP：应用绑定模型，点开直接用
    if agent_model and not body.model:
        body.model = agent_model

    file_row = None
    if body.file_id:
        from ..db import FileUpload
        async with async_session() as s:
            f = await s.get(FileUpload, body.file_id)
            if not f or f.owner != u.username:
                raise HTTPException(404, "附件不存在")
            file_row = f

    import datetime as dt
    query = body.query
    async with async_session() as s:
        hist = []
        if body.conv_id:
            conv = await s.get(Conversation, body.conv_id)
            if not conv or conv.username != u.username:
                raise HTTPException(404, "会话不存在")
            conv_id = conv.id
            rows = (await s.execute(
                select(Message).where(Message.conv_id == conv_id)
                .order_by(Message.id.desc()).limit(10))).scalars().all()
            if body.regen:
                # 重新生成：复用最后一条用户提问（不再重复插入），其后旧回答删除
                last_user = next((m for m in rows if m.role == "user"), None)
                if not last_user:
                    raise HTTPException(400, "会话内没有可重新生成的提问")
                query = last_user.content
                for m in rows:
                    if m.id > last_user.id:
                        await s.delete(m)
                rows = [m for m in rows if m.id <= last_user.id]
            hist = list(reversed(rows))  # 时间正序，供多轮上下文
        else:
            conv = Conversation(username=u.username, title=body.query[:32],
                                created_at=dt.datetime.now().strftime("%m-%d %H:%M"))
            s.add(conv)
            await s.flush()
            conv_id = conv.id
        if not body.regen:
            umeta = {}
            if body.skill:
                umeta["skill"] = body.skill
            if body.kb_ids:
                umeta["kb_ids"] = body.kb_ids
            if file_row:
                umeta["file"] = file_row.filename
            s.add(Message(conv_id=conv_id, role="user", content=body.query,
                          meta=umeta))
        await s.commit()

    async def gen():
        yield f"data: {json.dumps({'type': 'meta', 'conv_id': conv_id}, ensure_ascii=False)}\n\n"
        yield f"data: {json.dumps({'type': 'citations', 'records': retr['records']}, ensure_ascii=False)}\n\n"
        ctx = "\n".join(f"[{i+1}] {r['doc_title']} P{r['page_no']}：{r['content']}"
                        for i, r in enumerate(retr["records"]))
        hist_txt = "".join(
            f"{'用户' if m.role == 'user' else '助手'}：{m.content}\n" for m in hist)
        prefix = "".join(p + "\n" for p in (persona, skill_sys) if p)
        file_ctx = ""
        if file_row:
            txt = _extract_text(file_row.path, file_row.filename)
            if txt:
                file_ctx = (f"附件《{file_row.filename}》内容（节选）：\n"
                            f"{txt[:24000]}\n\n")
        instr = ("你是涉密内网知识助手，优先依据用户附件内容回答（注明出自附件），"
                 "制度依据逐条标注出处；没有依据就直说不知道。"
                 if file_ctx else
                 "你是涉密内网知识助手，仅依据以下引用内容回答，逐条标注出处；"
                 "没有依据就直说不知道。")
        prompt = (f"{prefix}{instr}结合之前的对话理解本轮问题。\n\n"
                  f"引用：\n{ctx or '（无）'}\n\n{file_ctx}此前对话：\n{hist_txt or '（无）'}\n\n问题：{query}")
        full = ""
        try:
            if file_row and not file_ctx:
                # 附件在但提取不到文字（扫描件/图片型 PDF）：平台层硬拒绝，不调模型——
                # 小模型对"明说读不到"的指令遵循不可靠，实测会编造金额，故不给它机会
                ans = (f"无法读取附件《{file_row.filename}》的内容：该文件没有可提取的文字层"
                       "（很可能是扫描件或图片型 PDF）。\n\n"
                       "请改传文字版 PDF / Word / TXT，或先对扫描件做 OCR，再重新提问。")
                for k in range(0, len(ans), 6):
                    chunk = ans[k:k+6]
                    full += chunk
                    yield f"data: {json.dumps({'type': 'delta', 'text': chunk}, ensure_ascii=False)}\n\n"
                    await asyncio.sleep(0.02)
            elif body.scene == "data":
                # 数据问答：白名单命中 → 真库表格；未命中 → 提示可问范围（不让模型编数）
                if data_rows is not None:
                    md = "| " + " | ".join(data_cols) + " |\n" + \
                         "|" + "---|" * len(data_cols) + "\n" + \
                         "".join("| " + " | ".join("" if v is None else str(v)
                                                   for v in r) + " |\n" for r in data_rows)
                    ans = (f"**{data_title}** —— 来自 trials 试验台账只读副本（{len(data_rows)} 行）\n\n"
                           f"```sql\n{data_sql}\n```\n\n{md}"
                           "\n\n> 白名单 SQL 实查，本次查询已写审计。")
                else:
                    ans = ("未匹配到白名单查询（数据场景只查真实台账，不让模型编数）。\n\n"
                           "可问：**各型号试验完成率 / 进行中的试验 / A·B·C 型明细**"
                           "（输入框上方「试试」即快捷模板）。")
                for k in range(0, len(ans), 6):
                    chunk = ans[k:k+6]
                    full += chunk
                    yield f"data: {json.dumps({'type': 'delta', 'text': chunk}, ensure_ascii=False)}\n\n"
                    await asyncio.sleep(0.02)
            elif cfg.LLM_BASE_URL:
                headers = {"Authorization": f"Bearer {LLM_API_KEY}"} if LLM_API_KEY else {}
                async with httpx.AsyncClient(timeout=60) as cli:
                    async with cli.stream(
                            "POST", f"{cfg.LLM_BASE_URL}/chat/completions",
                            headers=headers,
                            json={"model": body.model or cfg.LLM_MODEL, "stream": True,
                                  "messages": [{"role": "user", "content": prompt}]}) as resp:
                        async for line in resp.aiter_lines():
                            if line.startswith("data: ") and line[6:] != "[DONE]":
                                delta = json.loads(line[6:])["choices"][0]["delta"]
                                if delta.get("content"):
                                    full += delta["content"]
                                    yield f"data: {json.dumps({'type': 'delta', 'text': delta['content']}, ensure_ascii=False)}\n\n"
            else:
                ans = (f"根据现行制度（命中 {len(retr['records'])} 条依据）：\n\n"
                       + (f"（已收到附件《{file_row.filename}》，模拟模式未接入真模型；"
                          f"接入后即可基于附件回答）\n\n" if file_row and file_ctx else ""))
                for i, r in enumerate(retr["records"], 1):
                    ans += f"[{i}] {r['doc_title']} 第 {r['page_no']} 页：{r['content']}\n"
                ans += f"\n以上为「{query}」的依据；未命中依据的问题恕无法作答。"
                for k in range(0, len(ans), 6):
                    chunk = ans[k:k+6]
                    full += chunk
                    yield f"data: {json.dumps({'type': 'delta', 'text': chunk}, ensure_ascii=False)}\n\n"
                    await asyncio.sleep(0.02)
        except Exception as e:
            # 流中途异常：保底把已生成内容落库并告知前端，不留半截会话
            yield f"data: {json.dumps({'type': 'delta', 'text': chr(10)*2 + f'[生成中断：{str(e)[:60]}]'}, ensure_ascii=False)}\n\n"
        finally:
            async with async_session() as s:
                m = Message(conv_id=conv_id, role="assistant",
                            content=full or "（生成中断，无内容）")
                s.add(m)
                await s.commit()
                from ..audit import write
                await write(s, u.username, "chat_qa", query[:48],
                            {"conv_id": conv_id, "hits": len(retr["records"]),
                             "skill": body.skill or None,
                             "regen": body.regen or None,
                             "as_doc": body.as_doc})
                await s.commit()
            # 回答已落库：把消息 id 发给前端（供「转文档/修订文档」按条操作）
            yield f"data: {json.dumps({'type': 'saved', 'msg_id': m.id}, ensure_ascii=False)}\n\n"

        # 转文档（沙箱）：正常完成的回答才生成；中止/异常不产文档
        art = None
        if body.as_doc and full.strip():
            from ..sandbox import spawn_chatdoc
            try:
                art = await spawn_chatdoc(
                    u.username,
                    body.doc_title.strip() or query[:24] or "对话产物",
                    mode="anno" if file_row else "new",
                    content=full[:200_000],
                    src_path=file_row.path if file_row else "")
                # 回填消息 meta，历史会话里也能看到产物
                async with async_session() as s:
                    m = (await s.execute(
                        select(Message).where(Message.conv_id == conv_id,
                                              Message.role == "assistant")
                        .order_by(Message.id.desc()).limit(1))).scalar_one_or_none()
                    if m:
                        m.meta = {"artifact_job_id": art["id"],
                                  "artifact_name": art["name"]}
                        await s.commit()
            except Exception:
                art = None  # 转文档失败不影响对话本身
        if art:
            yield f"data: {json.dumps({'type': 'artifact', 'job_id': art['id'], 'name': art['name']}, ensure_ascii=False)}\n\n"
        yield "data: {\"type\": \"done\"}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


class ToDocIn(BaseModel):
    msg_id: int
    file_id: int | None = None   # 传 docx 附件 → “修订批注”模式（建议追加到原文档副本）


@router.post("/chat/todoc")
async def chat_todoc(b: ToDocIn, u: User = Depends(current_user)):
    """把一条回答转成文档：默认生成新 docx；带 docx 附件则在其副本上追加修订建议。"""
    from ..sandbox import spawn_chatdoc
    async with async_session() as s:
        m = await s.get(Message, b.msg_id)
        if not m or m.role != "assistant":
            raise HTTPException(404, "回答不存在")
        conv = await s.get(Conversation, m.conv_id)
        if not conv or conv.username != u.username:
            raise HTTPException(404, "会话不存在")
        if not (m.content or "").strip():
            raise HTTPException(400, "该回答无内容，无法转文档")
        # 产物名优先取该回答对应的问题（其前最近一条用户消息）
        prev_q = (await s.execute(
            select(Message).where(Message.conv_id == m.conv_id, Message.role == "user",
                                  Message.id < m.id).order_by(Message.id.desc())
            .limit(1))).scalar_one_or_none()
        base_title = (prev_q.content if prev_q else m.content) or "对话产物"
        src, title = "", base_title.splitlines()[0][:24]
        if b.file_id:
            from ..db import FileUpload
            f = await s.get(FileUpload, b.file_id)
            if not f or f.owner != u.username:
                raise HTTPException(404, "附件不存在")
            if not f.filename.lower().endswith(".docx"):
                raise HTTPException(400, "修订模式仅支持 docx 原文档（pdf 请用「转文档」生成新档）")
            src = f.path
            title = f.filename.rsplit(".", 1)[0][:40]
        art = await spawn_chatdoc(u.username, title,
                                  mode="anno" if src else "new",
                                  content=m.content[:200_000], src_path=src)
        m.meta = {**(m.meta or {}), "artifact_job_id": art["id"],
                  "artifact_name": art["name"]}
        from ..audit import write
        await write(s, u.username, "chatdoc", f"{title}（{'修订' if src else '新档'}）")
        await s.commit()
        return art


@router.get("/chat/history")
async def history(u: User = Depends(current_user)):
    async with async_session() as s:
        rows = (await s.execute(
            select(Conversation).where(Conversation.username == u.username)
            .order_by(Conversation.id.desc()).limit(20))).scalars().all()
        return [{"id": r.id, "title": r.title, "created_at": r.created_at}
                for r in rows]


@router.get("/chat/history/{conv_id}")
async def history_one(conv_id: int, u: User = Depends(current_user)):
    async with async_session() as s:
        conv = await s.get(Conversation, conv_id)
        if not conv or conv.username != u.username:
            raise HTTPException(404, "会话不存在")
        msgs = (await s.execute(
            select(Message).where(Message.conv_id == conv_id)
            .order_by(Message.id))).scalars().all()
        return {"id": conv.id, "title": conv.title,
                "messages": [{"id": m.id, "role": m.role, "content": m.content,
                              "meta": m.meta or {}} for m in msgs]}
