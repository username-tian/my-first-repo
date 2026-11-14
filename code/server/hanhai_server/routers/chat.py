"""对话：库范围/技能/专家选择 → 密级检索 → 流式生成（真模型或模拟）→ 可选沙箱转文档。

模型不直接操控文件：转文档 = 回答文本交给沙箱子进程渲染 docx（chatdoc 任务），
上传的原文档也只在沙箱临时目录内被追加批注，产物经白名单校验入库。
"""
import asyncio
import json

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_, select, text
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

# 平台能力自我认知（D38/D39）：仅当用户问平台功能/怎么用时生效（条件附录，置于知识问答规则之后——
# 前置会稀释小模型对「仅依据引用」的遵循，实测 A1 漏数字、A2 拿不相关引用硬答）。
_PLATFORM = (
    "\n（平台功能附录——仅当用户询问平台功能、能力或怎么用时才使用，此时不需要知识库引用，"
    "禁止以「无引用/无依据」为由拒绝：你是瀚海明微（涉密内网 AI 知识平台）的助手。"
    "① 技能＝可复用的提示词模板：本页任意一条回答下方都有「存为技能」按钮，一键把当前对话总结成技能草稿；"
    "「助手与技能」页可创建并发布技能（发布到团队/全局须经组长与保密管理员审批）；"
    "输入框输入「/技能名」可直接调用技能。"
    "② 知识库：上传 PDF/Word/图片入库，回答自动带引用；③ 定时任务：定期自动执行知识库问答；"
    "④ 代码工坊：Python 沙箱运行＋本地项目 zip 导入＋AI 辅助编程；⑤ 任意回答可一键转 Word 文档。）\n")


# D40 任务感知：知识库任务分三类——点问（默认，严格防幻觉）、归纳（总结整个库）、依库生成（起草/填写）。
# 归纳/生成若沿用点问的 top-k 检索＋「无关就拒答」指令，模型只见 3-4 片局部、还被禁止综合，
# 实测要么总结残缺要么漂移成谈论平台——这是「框架限制模型」的主要来源。
_SUMMARY_KW = ("总结", "归纳", "概览", "摘要", "梳理", "大纲", "目录", "都有哪", "包含哪",
               "包含什么", "有哪些内容", "包含哪些制度", "介绍一下")
_KB_KW = ("知识库", "这个库", "该库", "所选库", "库内", "所有文档", "全部文档", "这套制度",
          "这篇文档", "该文档", "这份文档", "本篇文档")
_GEN_KW = ("起草", "生成", "填写", "填好", "填入", "输出一份", "做一份", "列一份", "写一份",
           "制作一份", "拟一份", "套用", "套填", "模板")


def _kb_task(query: str) -> str:
    """识别知识库任务类型：summary=库级归纳（宽检索），gen=依库起草/填写，qa=点问（默认）。"""
    q = query or ""
    if any(k in q for k in _KB_KW) and any(k in q for k in _SUMMARY_KW):
        return "summary"
    if any(k in q for k in _GEN_KW) and any(k in q for k in (
            "文档", "文件", "表格", "报告", "通知", "纪要", "清单", "制度", "标准", "模板",
            "摘要", "说明", "函", "word", "Word")):
        return "gen"
    return "qa"


def _fallback_chain(username: str, want: str = "") -> list[str]:
    """D39 备用模型调用链：指定模型 → 条目 fallback 字段 → 账号默认；
    剔除未配置/离线基线阻断的模型，返回可实际调用的有序候选（可能为空 → 走模拟分支）。"""
    chain, seen = [], set()
    for cand in (want or "", cfg.model_entry(want or "").get("fallback") or "",
                 cfg.user_default_model(username)):
        if cand and cand not in seen and cfg.llm_target(cand)[0]:
            chain.append(cand)
            seen.add(cand)
    return chain


class ChatIn(BaseModel):
    query: str
    conv_id: int | None = None      # 传则续聊既有会话，不传则新建
    kb_ids: list[int] | None = None  # 知识库范围：None=全部可见库；[] = 不检索（自由对话）
    skill: str = ""                 # Skill key（skills.py 注册表）
    scene: str = ""                 # 场景/专家（含 expert_* 人格）
    as_doc: bool = False            # 显式随答出稿；归纳/依库起草任务（D42）自动出稿，无需传
    file_id: int | None = None      # 上传附件：作为本轮上下文（pdf/docx/txt/md 提取文本）
    doc_title: str = ""             # 产物文档名（默认取问题前缀）
    model: str = ""                 # 本次回答使用的模型（空=默认模型）
    regen: bool = False             # 重新生成：复用会话内最后一条提问，删除其后旧答案
    think: bool = True              # 深度思考（推理模型）：False=请求上游关闭思考段，直出答案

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
    kb_task = _kb_task(body.query)      # D40：点问/归纳/依库生成 三分（检索宽度与指令随之切换）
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
        # D40 任务感知检索：归纳=按文档平衡宽取样；依库生成=加宽 top_k；点问=原 top_k
        retr = await retrieval(RetrQuery(query=body.query, kb_ids=body.kb_ids,
                                         wide=kb_task == "summary",
                                         top_k=8 if kb_task == "gen" else 4), u)
        if kb_task != "summary" and retr["records"]:
            # D40 相关性闸门：伪向量分数过低视为噪声，低相关引用不喂给模型——
            # 1.5B 对「无关引用不得使用」遵循不稳，服务端直接挡；
            # 归纳宽取样不设闸（等距取样分数本就不代表相关性）。
            # 阈值标定（D63 复测）：无关问 top≈0.06（功能词偶合）/完全无重叠≈0，
            # 但短自然问对整段制度仅 0.088（"差旅住宿标准是多少"×整篇差旅制度，
            # 原阈值 0.10 误杀 → 选库点问被答"没有检索到"）——取 0.075：噪声挡住、短问放行
            _kept = [r for r in retr["records"] if r.get("score", 0) >= 0.075]
            retr = {"records": _kept, "filtered_out": len(retr["records"]) - len(_kept)}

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
    # 模型开放治理（D20 含按人开放）：仅「对该账号开放」的对话模型可被实际调用；
    # 停用/未知/不在名单/助手绑定后失效的模型一律回退该账号的默认——
    # 前端选择器隐藏之外，接口直连也无法绕过（管理员调整即时生效）。
    _my_models = set(cfg.user_model_names(u.username, "chat"))
    if not _my_models:
        raise HTTPException(403, "当前账号没有可用的对话模型（模型使用名单未包含你），请联系系统管理员")
    if body.model and body.model not in _my_models:
        body.model = ""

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
        yield f"data: {json.dumps({'type': 'citations', 'records': retr['records'], 'filtered_out': retr.get('filtered_out', 0)}, ensure_ascii=False)}\n\n"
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
        # D40 任务感知指令：点问=严格防幻觉（原口径不动）；归纳/生成=允许综合但守住「不编造」底线
        # D48 场景分级：未选知识库=自由对话，放开写——「仅依据引用」的枷锁只属于选库点问；
        # 此前自由对话/技能执行也被兜底指令捆成「引用为空→不知道」（用户实测起草通知被拒）。
        if file_ctx:
            base_instr = ("本轮知识问答：优先依据用户附件内容回答（注明出自附件），"
                          "制度依据逐条标注出处；没有依据就直说不知道。")
        elif not body.kb_ids:
            base_instr = ("本轮为自由对话（用户未选知识库）：你是瀚海明微平台的 AI 助手，"
                          "直接回答问题、完成写作/起草/总结等任务；"
                          "涉及事实尽量准确，没有把握的明确说明，不要编造具体数字、条款或文件编号；"
                          "若问的是某单位/公司的具体制度数字或条款而上下文未提供，必须直接回答"
                          "「未提供相关制度依据，无法核实」，禁止给出任何具体金额、标准或条款号"
                          "（实测不加此句时 1.5B 会编「报销上限500元」这类假条款）。")
        elif kb_task == "summary" and retr["records"]:
            _ndocs = len({r["doc_title"] for r in retr["records"]})
            base_instr = (f"本轮任务：综合归纳以下知识库摘录（覆盖 {_ndocs} 篇文档）。"
                          "先一句话总览，再按主题分要点组织，每个要点标注来源文档；"
                          "摘录未覆盖的细节不要臆造。")
        elif kb_task == "gen" and retr["records"]:
            base_instr = ("本轮任务：依据以下知识库内容完成用户的起草/填写请求，直接产出成品内容。"
                          "数字、条款、名称等事实必须取自摘录并标注出处；"
                          "库内未涉及的字段以「库内未规定」占位，禁止编造。")
        else:
            base_instr = ("本轮知识问答：仅依据以下引用内容回答，逐条标注出处；"
                          "引用与问题无关时不得使用，直接回答不知道。")
        instr = base_instr + _PLATFORM
        prompt = (f"{prefix}{instr}结合之前的对话理解本轮问题。\n\n"
                  f"引用：\n{ctx or '（无）'}\n\n{file_ctx}此前对话：\n{hist_txt or '（无）'}\n\n问题：{query}")
        full = ""
        _cancelled = False     # D54：客户端断开（停止生成/断网）——不再产文档/发结束帧
        _api_usage = None      # D47a：流末尾 usage 帧（OpenAI 兼容；llama.cpp/GLM 均在最后回）
        _used_model = ""       # 实际服务的模型（备用链切换后与用户所选可能不同）
        try:
            if file_row and not file_ctx:
            # 附件在但提取不到文字（扫描件/图片型 PDF）：平台层硬拒绝，不调模型——
            # 小模型对"明说读不到"的指令遵循不可靠，实测会编造金额，故不给它机会
                ans = (f"无法读取附件《{file_row.filename}》的内容：该文件没有可提取的文字层"
                       "（很可能是扫描件或图片型 PDF）。\n\n"
                       "请改传文字版 PDF / Word / TXT，或先对扫描件做 OCR，再重新提问。")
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
            elif (body.kb_ids and not retr["records"] and not file_ctx
                  and not any(k in query for k in ("平台", "技能", "skill", "你能", "你会",
                                                   "怎么用", "怎么创建", "水印", "模型"))):
                # D40 相关性闸门全滤空：选了知识库但库内确无相关内容——平台层直答不调模型
                # （空引用下 1.5B 仍会泛答常识或漂成平台介绍，与扫描件同一处理口径；
                #   kb_ids=[] 为自由对话不走此分支；平台功能类提问除外，保 D38 路径）
                _n = retr.get("filtered_out", 0)
                ans = ("知识库中没有检索到与该问题相关的内容"
                       + (f"（已滤除 {_n} 条低相关引用）" if _n else "") + "。\n\n"
                       "可以：① 换个问法或用文档中的原词再问；② 确认相关文档已上传入库；"
                       "③ 清空知识库范围选择，进行自由对话。")
                for k in range(0, len(ans), 6):
                    chunk = ans[k:k+6]
                    full += chunk
                    yield f"data: {json.dumps({'type': 'delta', 'text': chunk}, ensure_ascii=False)}\n\n"
                    await asyncio.sleep(0.02)
            elif _fallback_chain(u.username, body.model):
                # D39 备用模型自动切换：指定模型连接失败 → 条目 fallback → 账号默认，逐个降级
                chain = _fallback_chain(u.username, body.model)
                got = False
                for _name in chain:
                    _base, _key = cfg.llm_target(_name)
                    _entry = cfg.model_entry(_name)
                    headers = {"Authorization": f"Bearer {_key}"} if _key else {}
                    try:
                        async with httpx.AsyncClient(
                                timeout=httpx.Timeout(60, connect=8)) as cli:
                            async with cli.stream(
                                    "POST", f"{_base}/chat/completions",
                                    headers=headers,
                                    json={"model": _name, "stream": True,
                                          # 低温采样：默认高温下 1.5B 数字提取随机漂移（实测同题
                                          # 340/650 偶发抓错甚至编出 750）；0.2 保稳定不失多样表达
                                          "temperature": 0.2,
                                          "thinking": {"type": "enabled" if body.think else "disabled"},
                                          # D47a 用量计量：请端点在流末尾回 usage 帧（空 choices）
                                          "stream_options": {"include_usage": True},
                                          **({"max_tokens": _entry.get("max_tokens")}
                                             if _entry.get("max_tokens") else {}),
                                          "messages": [{"role": "user", "content": prompt}]}) as resp:
                                async for line in resp.aiter_lines():
                                    if line.startswith("data: ") and line[6:] != "[DONE]":
                                        _js = json.loads(line[6:])
                                        ch = (_js.get("choices") or [])
                                        if not ch:        # 末尾 usage 帧（空 choices）：收下计量，不当异常
                                            if isinstance(_js.get("usage"), dict):
                                                _api_usage = _js["usage"]
                                            continue
                                        delta = ch[0].get("delta") or {}
                                        if delta.get("content"):
                                            got = True
                                            _used_model = _name
                                            full += delta["content"]
                                            yield f"data: {json.dumps({'type': 'delta', 'text': delta['content']}, ensure_ascii=False)}\n\n"
                                        elif delta.get("reasoning_content") or delta.get("reasoning"):
                                            # 推理模型思考段（GLM 等）：实时透传给前端做「思考中」动效；不并入答案正文
                                            got = True
                                            _used_model = _name
                                            _t = delta.get("reasoning_content") or delta.get("reasoning")
                                            yield f"data: {json.dumps({'type': 'think', 'text': _t}, ensure_ascii=False)}\n\n"
                        break
                    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                        if got or _name is chain[-1]:
                            raise          # 已出内容或已是最后一个：交外层兜底报中断
                        yield f"data: {json.dumps({'type': 'delta', 'text': f'[端点 {_name} 连接失败，自动切换备用模型]'}, ensure_ascii=False)}\n\n"
                        continue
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
            # 回答落库+审计+计量收进一个独立任务再 shield 等待（D54 修复）：
            # SpaCacheControl（BaseHTTPMiddleware）在客户端断开时用 anyio cancel scope
            # 硬取消整个下游——此前 finally 里的 await 被连带取消，半截回答丢失
            # （实测：用户点「停止」后会话只剩 user 行，与「保底落库」注释矛盾）。
            # shield 之外的独立任务不受取消影响，照常完成落库；取消来临时不再发帧。
            async def _persist():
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
                # D47a 用量计量：只记真实发生过模型调用的轮次（拒答/数据场景/模拟模式不冒充用量）；
                # API 回执优先，端点未回 usage 则按字符估算并标 est
                if _used_model or _api_usage:
                    from ..usage import log_usage_mixed
                    await log_usage_mixed(
                        u.username,
                        _used_model or body.model or cfg.user_default_model(u.username),
                        _api_usage, prompt, full, scene="chat", conv_id=conv_id)
                return m
            _pt = asyncio.create_task(_persist())
            _m = None
            try:
                _m = await asyncio.shield(_pt)
            except asyncio.CancelledError:
                _cancelled = True       # 客户端已断开：落库任务在取消之外继续完成
            except Exception:
                pass                    # 落库/计量失败不再打断响应（尽力而为）
            if _m is not None:
                # 回答已落库：把消息 id 发给前端（供「转文档/修订文档」按条操作）
                yield f"data: {json.dumps({'type': 'saved', 'msg_id': _m.id}, ensure_ascii=False)}\n\n"

        if _cancelled:
            return      # 客户端已断开：不产文档、不发 done——半截回答已由 _persist 落库

        # 转文档（沙箱）：正常完成的回答才生成；中止/异常不产文档。
        # D42 产物直出：归纳/依库起草任务（summary/gen）自动出 Word 卡——用户不再「每次手动转档」；
        # 拒答/数据场景/附件不可读硬拒不自动出（出的会是一段拒绝说明，没有产物价值）。
        art = None
        if ((body.as_doc or kb_task in ("summary", "gen"))
                and body.scene != "data" and full.strip()
                and not full.startswith("知识库中没有检索到")
                and not (file_row and not file_ctx)):
            from ..sandbox import spawn_chatdoc
            try:
                art = await spawn_chatdoc(
                    u.username,
                    body.doc_title.strip() or query[:24] or "对话产物",
                    mode="new", content=full[:200_000])
                # 回填消息 meta，历史会话里也能看到产物
                async with async_session() as s:
                    m = (await s.execute(
                        select(Message).where(Message.conv_id == conv_id,
                                              Message.role == "assistant")
                        .order_by(Message.id.desc()).limit(1))).scalar_one_or_none()
                    if m:
                        m.meta = {"artifact_job_id": art["id"],
                                  "artifact_name": art["name"],
                                  "artifact_ext": art.get("ext", "docx")}
                        await s.commit()
            except Exception:
                art = None  # 转文档失败不影响对话本身
        if art:
            yield f"data: {json.dumps({'type': 'artifact', 'job_id': art['id'], 'name': art['name'], 'ext': art.get('ext', 'docx')}, ensure_ascii=False)}\n\n"
        yield "data: {\"type\": \"done\"}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


class ToDocIn(BaseModel):
    msg_id: int
    file_id: int | None = None   # 传 docx 附件 → “修订批注”模式（建议追加到原文档副本）
    fmt: str = "docx"            # 产物格式 docx / pdf（修订模式仅 docx）


@router.post("/chat/todoc")
async def chat_todoc(b: ToDocIn, u: User = Depends(current_user)):
    """把一条回答转成文档：默认生成新 docx；带 docx 附件则在其副本上追加修订建议。"""
    from ..sandbox import spawn_chatdoc
    if b.fmt not in ("docx", "pdf"):
        raise HTTPException(400, "产物格式仅支持 docx / pdf")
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
        if src and b.fmt != "docx":
            raise HTTPException(400, "修订模式仅支持 docx 原文档（PDF 请用「导出 PDF」生成新档）")
        art = await spawn_chatdoc(u.username, title,
                                  mode="anno" if src else "new",
                                  content=m.content[:200_000], src_path=src, fmt=b.fmt)
        m.meta = {**(m.meta or {}), "artifact_job_id": art["id"],
                  "artifact_name": art["name"],
                  "artifact_ext": art.get("ext", "docx")}
        from ..audit import write
        await write(s, u.username, "chatdoc",
                    f"{title}（{'修订' if src else '新档·' + b.fmt.upper()}）")
        await s.commit()
        return art


class SkillifyIn(BaseModel):
    conv_id: int
    msg_id: int | None = None   # 截至哪条回答（空=整段会话）


@router.post("/chat/skillify")
async def chat_skillify(b: SkillifyIn, u=Depends(current_user)):
    """把一段对话总结成「技能提示词」草稿（存为技能的预填，不落库；走账号可用模型）。"""
    async with async_session() as s:
        conv = await s.get(Conversation, b.conv_id)
        if not conv or conv.username != u.username:
            raise HTTPException(404, "会话不存在")
        q = select(Message).where(Message.conv_id == conv.id).order_by(Message.id)
        if b.msg_id:
            q = q.where(Message.id <= b.msg_id)
        msgs = (await s.execute(q)).scalars().all()
    if not msgs:
        raise HTTPException(400, "会话没有可总结的内容")
    transcript = "\n".join(f"{'用户' if m.role == 'user' else '助手'}：{(m.content or '')[:800]}"
                           for m in msgs)[-6000:]
    _name = cfg.user_default_model(u.username)
    _base, _key = cfg.llm_target(_name)
    if not _base:
        return {"draft": "", "live": False}
    prompt = ("把下面这段问答提炼成一条可复用的技能提示词：提炼方法、步骤、口径与注意事项，"
              "输出为一段第二人称指令（你是……），不超过 200 字，不要解释、不要客套。\n\n对话：\n" + transcript)
    headers = {"Authorization": f"Bearer {_key}"} if _key else {}
    try:
        async with httpx.AsyncClient(timeout=90) as cli:
            resp = await cli.post(f"{_base}/chat/completions", headers=headers,
                                  json={"model": _name, "stream": False, "max_tokens": 512,
                                        "temperature": 0.2,
                                        "thinking": {"type": "disabled"},
                                        "messages": [{"role": "user", "content": prompt}]})
            resp.raise_for_status()
            draft = (resp.json()["choices"][0]["message"]["content"] or "").strip()
            from ..usage import log_usage_mixed
            await log_usage_mixed(u.username, _name, resp.json().get("usage"),
                                  prompt, draft, scene="draft")
    except Exception:
        return {"draft": "", "live": False}
    from ..audit import write as _w
    async with async_session() as s:
        await _w(s, u.username, "skillify", conv.title[:40], {"msgs": len(msgs)})
        await s.commit()
    return {"draft": draft, "live": True}


@router.get("/chat/history")
async def history(u: User = Depends(current_user)):
    async with async_session() as s:
        rows = (await s.execute(
            select(Conversation).where(Conversation.username == u.username)
            .order_by(Conversation.id.desc()).limit(100))).scalars().all()
        return [{"id": r.id, "title": r.title, "created_at": r.created_at}
                for r in rows]


@router.get("/chat/search")
async def chat_search(q: str, u: User = Depends(current_user)):
    """历史会话内容搜索（D39，gap#6）：标题 + 消息正文关键词命中，返回会话与命中片段。"""
    kw = (q or "").strip()
    if not kw:
        return []
    like = f"%{kw}%"
    async with async_session() as s:
        rows = (await s.execute(
            select(Conversation, Message)
            .join(Message, Message.conv_id == Conversation.id)
            .where(Conversation.username == u.username,
                   or_(Message.content.like(like), Conversation.title.like(like)))
            .order_by(Conversation.id.desc(), Message.id.desc())
            .limit(120))).all()
        out: dict[int, dict] = {}
        for conv, m in rows:
            if conv.id in out:
                continue
            c = m.content or ""
            i = c.find(kw)
            snip = (c[max(0, i - 16):i + 64].replace("\n", " ") if i >= 0
                    else (conv.title or "")[:64])
            out[conv.id] = {"id": conv.id, "title": conv.title,
                            "created_at": conv.created_at, "snippet": snip}
        return list(out.values())[:30]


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
