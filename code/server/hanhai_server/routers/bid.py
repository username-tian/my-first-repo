# -*- coding: utf-8 -*-
"""标书工作台（D71）：审查（招标×投标逐条比对→偏离表）/ 制作（大纲→分章起草→合并稿）。

设计要点（几百页标书的可扩展架构——批处理，不靠单轮长上下文）：
- 输入 = 上传附件临时解析（复用 /api/files + kb._extract_text/_split_chunks），
  标书是临时性材料，不入知识库；制作可另选知识库引用公司素材（资质/案例/制度）。
- 审查管线：分块批量提取招标要求（JSON 批处理）→ 每条要求按字符二元组重叠度取
  投标文件证据片段 → 分批 LLM 判定 响应/部分响应/偏离/未响应 → 偏离表（导出走
  D70 公文版式 chatdoc）。
- 制作管线：要求清单 → 大纲（章→要求序号映射）→ 逐章起草（含 KB 素材检索）→
  合并 markdown → chatdoc(toc=True) 带目录域 docx。百页级靠"章-节-段"三级增量
  扩写演进而非一轮生成。
- 模型（用户拍板）：自动强档（注册表里第一个 strong 档）+ 无强档降级默认模型，
  降级事实写入结果（内网部署质量打折但有功能）。
- 任务异步：asyncio task + BidTask 落库进度；启动时僵尸回收（main lifespan 调用）。
"""
import asyncio
import datetime as dt
import json
import logging
import re
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import config as cfg
from ..audit import write
from ..auth import current_user, require_menu
from ..db import BidTask, FileUpload, Notification, async_session
from ..llm_client import chain_for, complete
from ..sandbox import spawn_chatdoc
from ..textproc import json_loose, overlap_chunks

# 受控开关的后端闸门：标书工作台默认不配任何角色，保密员在矩阵按角色开放——
# 此前只挂登录校验，藏入口不拦请求（直接调接口照样可用）
router = APIRouter(prefix="/api/bid", tags=["bid"], dependencies=[Depends(require_menu("bid"))])

MAX_REQS = 200            # 要求条数上限（超出截断并标注）
MAX_TENDER_CHUNKS = 600   # 招标文件块上限（几百页 ~1 块/500字）
MAX_BID_CHUNKS = 1200
MAX_FILES = 20            # 一侧最多上传的原件份数（招标 / 投标各自计；D132）
EXTRACT_BATCH = 6         # 提要求：每批块数（6×500字 ≈ 3000 字/批）
JUDGE_BATCH = 6           # 判定：每批要求条数
log = logging.getLogger(__name__)

STATUSES = ("响应", "部分响应", "偏离", "未响应")

_EXTRACT_PROMPT = """你是标书审查助手。下面是招标文件片段（C1..Cn）。提取其中**对投标人的明确要求条款**：\
技术参数、商务条款、资格条件、服务承诺（指标/数量/期限/资质/人员/交付/质保/违约等）。\
只取明确要求，不推测；要求原文尽量保留数字与指标。
输出 JSON 数组，元素形如 {{"cat":"技术|商务|资格|服务","text":"要求原文(≤80字)","must":true}}，\
带★/必须/强制/不低于 等字样的 must=true。没有要求则输出 []。只输出 JSON。
片段：
{chunks}"""

_JUDGE_PROMPT = """你是标书评审专家。对下列每条招标要求，依据给出的投标文件证据片段判定响应情况。\
状态只能取：响应 / 部分响应 / 偏离 / 未响应。
- 偏离 = 投标内容与要求明确不一致（数值/期限/资质等不符）
- 未响应 = 证据中完全未提及该要求
- 部分响应 = 有提及但信息不全，无法确认完全满足
输出 JSON 数组：[{{"no":<序号>,"status":"响应|部分响应|偏离|未响应","evidence":"证据关键句(≤60字，未响应填空串)","note":"说明(≤40字)"}}]
招标要求：
{reqs}
证据片段（与要求序号对应，按相关性排序）：
{evidence}"""

_OUTLINE_PROMPT = """你是标书编制专家。根据招标要求清单设计投标文件大纲（不含封面与目录）。\
章节须覆盖全部要求（商务/技术/服务/实施/售后等维度），5-9 章。
输出 JSON 数组：[{{"no":1,"title":"第一章 公司与项目理解","req_nos":[1,2],"brief":"本章要点(≤60字)"}}]\
req_nos 引用下面的要求序号，全部序号都要被覆盖。只输出 JSON。
要求清单：
{reqs}"""

_CHAPTER_PROMPT = """你是标书撰写专家。撰写投标文件的一章。
项目：{project}；投标人：{company}。
本章：《{title}》；要点：{brief}
本章须正面响应的招标要求（逐条体现，指标数值不得弱化）：
{reqs}
{material}要求：直接输出 Markdown 正文（## 小节、列表、表格皆可），800-1400 字；\
不写客套话与"如下所示"式空话；不得编造资质、荣誉、业绩；素材未提供的事实用「按招标文件要求响应」表述。"""


# ---------- 基础工具（D123 起 JSON 容错/强档选择/重叠取证转正共享件，本模块经别名消费） ----------

_json_loose = json_loose          # textproc.json_loose


def _emsg(e) -> str:
    """异常文案（≤100 字）；D125：httpx.ReadTimeout 等异常的 str() 是空串，回退类型名。"""
    return (str(e).strip() or type(e).__name__)[:100]


async def _llm_json(prompt: str, chain, max_tokens: int = 2200):
    """一次批处理调用 → 容错 JSON；返回 list 或 None。
    首答不是 JSON 数组时追加「只输出 JSON」重试一次（与科研工作台同款：小模型首答爱带
    解释文字）。仍失败就把原文开头记进日志——否则结果里只剩一排「需人工复核」，
    事后查不出模型到底回了什么（D132：4B 档实测同一提示词时对时错）。"""
    out = await complete([{"role": "user", "content": prompt}], chain,
                         temperature=0.15, think=False, max_tokens=max_tokens)
    data = _json_loose(out)
    if isinstance(data, list):
        return data
    log.warning("标书批处理首答不是 JSON 数组，重试一次；原文前 160 字：%r", (out or "")[:160])
    out = await complete([{"role": "user", "content": prompt + "\n（重试：只输出 JSON 数组，不要任何解释文字）"}],
                         chain, temperature=0.0, think=False, max_tokens=max_tokens)
    data = _json_loose(out)
    if not isinstance(data, list):
        log.warning("标书批处理重试后仍不是 JSON 数组；原文前 160 字：%r", (out or "")[:160])
    return data if isinstance(data, list) else None


def _overlap_evidence(req_text: str, chunks: list[str], k: int = 3) -> list[str]:
    """字符二元组重叠度选证据片段（D123 起正文在 textproc.overlap_chunks）。
    按句取证据（D132）：只把与要求最相关的句子交给模型——整段从头截断会带上大量无关内容，
    提示词更长、证据更稀；多份文件拼接后每段开头还多一行文件名。"""
    return overlap_chunks(req_text, chunks, k=k, sentences=True)


async def _set_progress(task_id: int, status: str | None = None, progress: str | None = None,
                        result=None):
    async with async_session() as s:
        t = await s.get(BidTask, task_id)
        if not t:
            return
        if status:
            t.status = status
        if progress is not None:
            t.progress = progress[:120]
        if result is not None:
            t.result = json.dumps(result, ensure_ascii=False)
        await s.commit()


async def _finish(task_id: int, ok: bool, progress: str, username: str, kind: str,
                  result=None):
    """统一收尾（D123 与 research/gen 同范式）：状态 + 站内通知——任务完成不靠盯着页面。"""
    async with async_session() as s:
        t = await s.get(BidTask, task_id)
        if not t:
            return
        t.status = "done" if ok else "failed"
        t.progress = progress[:120]
        if result is not None:
            t.result = json.dumps(result, ensure_ascii=False)
        s.add(Notification(username=username,
                           title=f"标书{'制作' if kind == 'draft' else '审查'}{'完成' if ok else '失败'}",
                           body=progress[:200], ts="刚刚"))
        await s.commit()


# ---------- 审查管线 ----------

async def _extract_requirements(tender_text: str, chain) -> list[dict]:
    from ..textproc import split_chunks
    chunks = split_chunks(tender_text, 500)[:MAX_TENDER_CHUNKS]
    items, seen = [], set()
    batches = [chunks[i:i + EXTRACT_BATCH] for i in range(0, len(chunks), EXTRACT_BATCH)]
    for bi, bat in enumerate(batches, 1):
        body = "\n".join(f"C{i}: {c[:450]}" for i, c in enumerate(bat, 1))
        data = await _llm_json(_EXTRACT_PROMPT.format(chunks=body), chain)
        for it in (data or []):
            if not isinstance(it, dict):
                continue
            text = str(it.get("text", "")).strip()[:80]
            if len(text) < 6 or text in seen:            # 去重 + 噪声过滤
                continue
            seen.add(text)
            cat = str(it.get("cat", "技术"))
            items.append({"cat": cat if cat in ("技术", "商务", "资格", "服务") else "技术",
                          "text": text, "must": bool(it.get("must"))})
        if len(items) >= MAX_REQS:
            items = items[:MAX_REQS]
            break
    return items


def _req_no(v) -> int:
    """容错取要求序号：模型可能回 'R7' / '7.' / 7 / 7.0 / '第7条'（7.0 是 7，不能当成 70）。"""
    head = re.split(r"[.\s]", str(v if v is not None else "").strip())[0]
    digits = "".join(ch for ch in head if ch.isdigit())
    return int(digits) if digits else 0


# ---------- 多份原件（D132）----------
# 招标文件常拆成正文 / 图纸 / 工程量清单 / 澄清答疑多份，投标文件也分商务标 / 技术标——
# 一侧可上传多份，各自提取后按上传先后拼接成一份文本（每份前加「【文件】文件名」行）。
# 读不出文字的（扫描件且图里没字）记进 skipped：不拖垮其余文件，结果里如实列出。

def _label(files: list[FileUpload]) -> str:
    """任务名 / 审计里的文件说法：一份写文件名，多份写「首份文件名 等 N 份」。"""
    return files[0].filename if len(files) == 1 else f"{files[0].filename} 等 {len(files)} 份"


async def _read_files(files: list[FileUpload]) -> tuple[str, list[dict]]:
    """多份原件各自提取文字后拼接；返回 (文本, 读不出文字的 [{name, reason}])。"""
    from ..textproc import extract_text_detail
    texts = await asyncio.gather(
        *(asyncio.to_thread(extract_text_detail, f.path, f.filename) for f in files))
    parts, skipped = [], []
    for f, (txt, why) in zip(files, texts):
        if txt.strip():
            parts.append(f"【文件】{f.filename}\n{txt.strip()}")
        else:
            skipped.append({"name": f.filename, "reason": why or "读不出文字"})
    return "\n\n".join(parts), skipped


def _too_little(side: str, skipped: list[dict]) -> str:
    """文字层过少的说明：哪几份读不出、为什么（此前只有一句「扫描件无法解析」）。"""
    why = "；".join(f"{s['name']}：{s['reason']}" for s in skipped[:3]) + ("…" if len(skipped) > 3 else "")
    return f"{side}文字层过少（扫描件无法解析，请转文字版后重试）" + (f"——{why}" if why else "")


async def _run_review(task_id: int, tenders: list[FileUpload], bids: list[FileUpload], username: str,
                      model: str = ""):
    from ..textproc import split_chunks
    try:
        chain, model_used, degraded = chain_for(username, model)
        await _set_progress(task_id, "running",
                            f"解析文档（招标 {len(tenders)} 份 · 投标 {len(bids)} 份；"
                            f"模型 {model_used}{'·降级' if degraded else ''}）")
        # 文本提取/OCR 是 CPU 密集的同步调用：放线程池（后台任务里直接调用同样会卡住
        # 整个事件循环——开发规范 §3 async 纪律）。多份原件各自提取后按上传先后拼接。
        (tender_text, skipped_t), (bid_text, skipped_b) = await asyncio.gather(
            _read_files(tenders), _read_files(bids))
        skipped = skipped_t + skipped_b
        if len(tender_text.strip()) < 100 or len(bid_text.strip()) < 100:
            raise ValueError(_too_little("招标文件" if len(tender_text.strip()) < 100 else "投标文件", skipped))
        reqs = await _extract_requirements(tender_text, chain)
        if not reqs:
            raise ValueError("未能从招标文件中提取到要求条款（请确认上传的是招标文件）")
        all_bid_chunks = split_chunks(bid_text, 500)
        bid_chunks = all_bid_chunks[:MAX_BID_CHUNKS]
        # 多份文件合起来超出块上限：后面的内容没进审查——结果里如实标注，界面提示
        truncated = (len(split_chunks(tender_text, 500)) > MAX_TENDER_CHUNKS
                     or len(all_bid_chunks) > MAX_BID_CHUNKS)
        rows = []
        for ri in range(0, len(reqs), JUDGE_BATCH):
            bat = reqs[ri:ri + JUDGE_BATCH]
            reqs_txt = "\n".join(f"R{ri + k + 1}{' ★' if r['must'] else ''}（{r['cat']}）{r['text']}"
                                 for k, r in enumerate(bat))
            ev_txt = ""
            for k, r in enumerate(bat):
                for e in _overlap_evidence(r["text"], bid_chunks):
                    ev_txt += f"\nE{ri + k + 1}: {e}"
            data = await _llm_json(_JUDGE_PROMPT.format(reqs=reqs_txt, evidence=ev_txt or "（无）"),
                                   chain)
            verdict = {_req_no(d.get("no")): d for d in (data or []) if isinstance(d, dict)}
            # 序号全对不上但条数一致：按顺序对应（提示词要求按给定顺序输出数组）
            if data and not any((ri + k + 1) in verdict for k in range(len(bat))) and len(data) == len(bat):
                verdict = {ri + k + 1: d for k, d in enumerate(data)}
            for k, r in enumerate(bat):
                v = verdict.get(ri + k + 1, {})
                status = str(v.get("status", ""))
                rows.append({**r, "no": ri + k + 1,
                             "status": status if status in STATUSES else "部分响应",
                             "evidence": str(v.get("evidence", ""))[:60],
                             "note": str(v.get("note", ""))[:40] or
                             ("证据不足，需人工复核" if status in STATUSES else
                              "模型未给出有效判定，需人工复核")})
            await _set_progress(task_id, progress=f"逐条比对 {min(ri + JUDGE_BATCH, len(reqs))}/{len(reqs)}")
        counts = {s: sum(1 for r in rows if r["status"] == s) for s in STATUSES}
        await _finish(task_id, True,
                      f"完成：{len(rows)} 条（偏离 {counts['偏离']}·未响应 {counts['未响应']}）",
                      username, "review",
                      {"kind": "review", "rows": rows, "counts": counts,
                       "model": model_used, "degraded": degraded,
                       "tender": _label(tenders), "bid": _label(bids),
                       "tender_files": [f.filename for f in tenders],
                       "bid_files": [f.filename for f in bids],
                       "skipped": skipped, "truncated": truncated})
        async with async_session() as s:
            await write(s, username, "bid_review",
                        f"{_label(tenders)} × {_label(bids)}：{len(rows)} 条（偏离 {counts['偏离']}）")
            await s.commit()
    except Exception as e:
        await _finish(task_id, False, f"失败：{_emsg(e)}", username, "review")


# ---------- 制作管线 ----------

async def _kb_material(query: str, username: str, kb_ids: list[int]) -> str:
    """制作引用知识库素材：复用 kb 检索链（可见性过滤），失败静默降级为空。"""
    try:
        from ..retrieval import retrieve, RetrQuery
        u = SimpleNamespace(username=username, role="user")
        r = await retrieve(RetrQuery(query=query, kb_ids=kb_ids, top_k=3), u)
        hits = r.get("records", [])[:3]
        return "可引用的公司素材（须与事实一致）：\n" + "\n".join(
            f"- 《{h['doc_title']}》段{h['page_no']}：{h['content'][:160]}" for h in hits) + "\n" \
            if hits else ""
    except Exception:
        return ""


def _strip_echo_heading(title: str, md: str) -> str:
    """模型成稿常自行复写章标题（组装层已加 ## 章名）——去掉与标题同义的首行标题防重复。"""
    import difflib
    lines = md.splitlines()
    if not lines:
        return md
    first = lines[0].strip()
    m = re.match(r"^#{1,6}\s+(.+)$", first) or re.match(r"^[一二三四五六七八九十]{1,3}、\s*(.+)$", first)
    if not m:
        return md
    a, b = m.group(1).strip(), title.strip()
    match = difflib.SequenceMatcher(None, a, b).find_longest_match(0, len(a), 0, len(b))
    return "\n".join(lines[1:]).strip() if (a in b or b in a or match.size >= 5) else md


async def _run_draft(task_id: int, tenders: list[FileUpload], username: str,
                     project: str, company: str, kb_ids: list[int], model: str = ""):
    from ..textproc import split_chunks
    try:
        chain, model_used, degraded = chain_for(username, model)
        await _set_progress(task_id, "running",
                            f"解析招标文件（{len(tenders)} 份；模型 {model_used}{'·降级' if degraded else ''}）")
        tender_text, skipped = await _read_files(tenders)      # 提取/OCR 放线程池，不卡事件循环
        if len(tender_text.strip()) < 100:
            raise ValueError(_too_little("招标文件", skipped))
        reqs = await _extract_requirements(tender_text, chain)
        if not reqs:
            raise ValueError("未能提取到要求条款")
        await _set_progress(task_id, progress="生成大纲")
        reqs_txt = "\n".join(f"R{r_i}: {r['text']}" for r_i, r in enumerate(reqs, 1))
        outline = await _llm_json(_OUTLINE_PROMPT.format(reqs=reqs_txt), chain, 1600)
        outline = [o for o in (outline or []) if isinstance(o, dict) and o.get("title")][:9] \
            or [{"no": 1, "title": "第一章 响应方案", "req_nos": list(range(1, len(reqs) + 1)),
                 "brief": "整体响应"}]
        sections, material_q = [], f"{project} 公司资质 案例 服务承诺"
        for si, ch in enumerate(outline, 1):
            nos = [int(n) for n in (ch.get("req_nos") or [])
                   if str(n).isdigit() and 1 <= int(n) <= len(reqs)]
            req_txt = "\n".join(f"R{n} {reqs[n - 1]['text']}" for n in nos) or "（承接整体要求）"
            material = await _kb_material(f"{ch['title']} {material_q}", username, kb_ids) \
                if kb_ids else ""
            md = await complete(
                [{"role": "user", "content": _CHAPTER_PROMPT.format(
                    project=project, company=company or "（按招标文件要求）",
                    title=str(ch["title"])[:40], brief=str(ch.get("brief", ""))[:60],
                    reqs=req_txt, material=material)}],
                chain, temperature=0.4, think=False, max_tokens=3000)
            sections.append({"title": str(ch["title"])[:40],
                             "md": _strip_echo_heading(str(ch["title"]), (md or "").strip())[:6000]})
            await _set_progress(task_id, progress=f"起草 {si}/{len(outline)} 章：《{ch['title'][:16]}》")
        parts = [f"# {project}投标文件（草案·模型 {model_used}{'·降级' if degraded else ''}）"]
        parts += [f"\n## {s['title']}\n\n{s['md']}\n" for s in sections]
        content = "\n".join(parts)[:200_000]
        await _set_progress(task_id, progress="合并渲染 docx（含目录）")
        art = await spawn_chatdoc(username, f"{project}投标文件草案",
                                  content=content, fmt="docx", toc=True)
        for _ in range(60):                       # 等沙箱渲染落盘（120s 上限）
            await asyncio.sleep(1.5)
            async with async_session() as s:
                from ..db import DocJob
                j = await s.get(DocJob, art["id"])
                if j and j.status in ("done", "failed"):
                    if j.status == "failed":
                        raise ValueError("文档渲染失败：" + (j.artifact or "")[:60])
                    break
        await _finish(task_id, True, f"成稿 {len(sections)} 章", username, "draft",
                      {"kind": "draft", "outline": outline, "req_count": len(reqs),
                       "model": model_used, "degraded": degraded,
                       "artifact_job_id": art["id"],
                       "artifact_name": art["name"], "artifact_ext": "docx",
                       "tender": _label(tenders), "tender_files": [f.filename for f in tenders],
                       "skipped": skipped,
                       "truncated": len(split_chunks(tender_text, 500)) > MAX_TENDER_CHUNKS})
        async with async_session() as s:
            await write(s, username, "bid_draft",
                        f"{project} 投标文件草案：{len(sections)} 章 / 要求 {len(reqs)} 条")
            await s.commit()
    except Exception as e:
        await _finish(task_id, False, f"失败：{_emsg(e)}", username, "draft")


# ---------- API ----------

class ReviewIn(BaseModel):
    # D132：一侧可传多份（*_fids）。旧的单个编号字段继续可用——老页面、脚本、历史用例不必改。
    tender_fid: int = 0
    bid_fid: int = 0
    tender_fids: list[int] = Field(default_factory=list)
    bid_fids: list[int] = Field(default_factory=list)
    model: str = ""          # D125 指定模型（空=自动强档）


class DraftIn(BaseModel):
    tender_fid: int = 0
    tender_fids: list[int] = Field(default_factory=list)     # D132：多份招标文件
    project: str = Field(..., min_length=2, max_length=60)
    company: str = Field("", max_length=60)
    kb_ids: list[int] = Field(default_factory=list)
    model: str = ""          # D125 指定模型（空=自动强档）


_bg: set[asyncio.Task] = set()


async def _own_files(fids: list[int], single: int, u, side: str) -> list[FileUpload]:
    """一侧的原件列表：*_fids 优先、并入旧的单个编号；去重保序；逐个核对归属（不是自己的
    一律 404，不透露别人的附件是否存在）。"""
    ids = list(dict.fromkeys([*fids, *([single] if single else [])]))
    if not ids:
        raise HTTPException(400, f"请先上传{side}")
    if len(ids) > MAX_FILES:
        raise HTTPException(400, f"{side}一次最多 {MAX_FILES} 份（本次 {len(ids)} 份），请合并后上传或分批处理")
    out = []
    async with async_session() as s:
        for fid in ids:
            f = await s.get(FileUpload, fid)
            if not f or f.owner != u.username:
                raise HTTPException(404, f"{side}附件不存在（编号 {fid}），请重新上传")
            out.append(f)
    return out


def _new_task(kind: str, u, name: str) -> BidTask:
    return BidTask(kind=kind, owner=u.username, status="queued", input_name=name[:120],
                   created_at=dt.datetime.now().strftime("%m-%d %H:%M"))


@router.post("/review")
async def bid_review(b: ReviewIn, u=Depends(current_user)):
    if b.model and b.model not in cfg.user_model_names(u.username, "chat"):
        raise HTTPException(400, f"模型 {b.model} 不可用（未开放或不属于对话类型）")
    tenders = await _own_files(b.tender_fids, b.tender_fid, u, "招标文件")
    bids = await _own_files(b.bid_fids, b.bid_fid, u, "投标文件")
    async with async_session() as s:
        t = _new_task("review", u, f"{_label(tenders)} × {_label(bids)}")
        s.add(t)
        await s.commit()
        task = asyncio.create_task(_run_review(t.id, tenders, bids, u.username, b.model))
        _bg.add(task)
        task.add_done_callback(_bg.discard)
        return {"id": t.id}


@router.post("/draft")
async def bid_draft(b: DraftIn, u=Depends(current_user)):
    if b.model and b.model not in cfg.user_model_names(u.username, "chat"):
        raise HTTPException(400, f"模型 {b.model} 不可用（未开放或不属于对话类型）")
    tenders = await _own_files(b.tender_fids, b.tender_fid, u, "招标文件")
    async with async_session() as s:
        t = _new_task("draft", u, f"{b.project} 投标文件")
        s.add(t)
        await s.commit()
        task = asyncio.create_task(_run_draft(t.id, tenders, u.username,
                                              b.project.strip(), b.company.strip(),
                                              b.kb_ids or [], b.model))
        _bg.add(task)
        task.add_done_callback(_bg.discard)
        return {"id": t.id}


@router.get("/tasks")
async def bid_tasks(u=Depends(current_user)):
    async with async_session() as s:
        rows = (await s.execute(select(BidTask).where(BidTask.owner == u.username)
                                .order_by(BidTask.id.desc()).limit(20))).scalars().all()
        return [{"id": t.id, "kind": t.kind, "status": t.status, "progress": t.progress,
                 "input_name": t.input_name, "created_at": t.created_at} for t in rows]


@router.get("/tasks/{task_id}")
async def bid_task(task_id: int, u=Depends(current_user)):
    async with async_session() as s:
        t = await s.get(BidTask, task_id)
        if not t or t.owner != u.username:
            raise HTTPException(404, "任务不存在")
        try:
            result = json.loads(t.result) if t.result else None
        except Exception:
            result = None
        return {"id": t.id, "kind": t.kind, "status": t.status, "progress": t.progress,
                "input_name": t.input_name, "created_at": t.created_at, "result": result}


@router.post("/tasks/{task_id}/export")
async def bid_export(task_id: int, u=Depends(current_user)):
    """审查 → 偏离表 docx（D70 公文版式）；制作 → 返回已成稿的 DocJob。幂等。"""
    async with async_session() as s:
        t = await s.get(BidTask, task_id)
        if not t or t.owner != u.username:
            raise HTTPException(404, "任务不存在")
        if t.status != "done":
            raise HTTPException(409, "任务尚未完成")
        try:
            result = json.loads(t.result) if t.result else {}
        except Exception:
            result = {}
        if result.get("artifact_job_id"):
            return {"job_id": result["artifact_job_id"], "name": result.get("artifact_name"),
                    "ext": result.get("artifact_ext", "docx")}
        rows = result.get("rows") or []
        if not rows:
            raise HTTPException(400, "没有可导出的审查结果")
        c = result.get("counts", {})
        md = [f"# {t.input_name[:40]} 审查偏离表",
              f"模型 {result.get('model', '')}{'（降级）' if result.get('degraded') else ''}"
              f" · 共 {len(rows)} 条：响应 {c.get('响应', 0)} / 部分响应 {c.get('部分响应', 0)}"
              f" / 偏离 {c.get('偏离', 0)} / 未响应 {c.get('未响应', 0)}",
              "一、偏离与未响应清单", ""]
        bad = [r for r in rows if r["status"] in ("偏离", "未响应")]
        md.append("| 序号 | 类别 | 招标要求 | 状态 | 证据/说明 |")
        md.append("| --- | --- | --- | --- | --- |")
        md += [f"| {r['no']} | {r['cat']} | {r['text']} | **{r['status']}** | "
               f"{r['evidence'] or '—'}{'；' + r['note'] if r['note'] else ''} |" for r in bad]
        md += ["", "二、全量对照表", "| 序号 | 类别 | 招标要求 | 状态 | 证据 | 说明 |",
               "| --- | --- | --- | --- | --- | --- |"]
        md += [f"| {r['no']} | {r['cat']} | {r['text']} | {r['status']} | {r['evidence'] or '—'} | {r['note'] or '—'} |"
               for r in rows]
        md += ["", "> 注：AI 辅助审查结果，正式投标前须人工复核。"]
        art = await spawn_chatdoc(u.username, f"{t.input_name.split('×')[0].strip()[:20]}偏离表",
                                  content="\n".join(md), fmt="docx")
        result["artifact_job_id"] = art["id"]
        result["artifact_name"] = art["name"]
        result["artifact_ext"] = "docx"
        t.result = json.dumps(result, ensure_ascii=False)
        await write(s, u.username, "bid_export", f"{t.input_name}（偏离表 docx）")
        await s.commit()
        return {"job_id": art["id"], "name": art["name"], "ext": "docx"}


async def recover_zombie_tasks() -> int:
    """启动时回收僵尸任务（进程重启遗留 running/queued → failed）。"""
    async with async_session() as s:
        rows = (await s.execute(select(BidTask).where(
            BidTask.status.in_(("queued", "running"))))).scalars().all()
        for t in rows:
            t.status = "failed"
            t.progress = "服务重启，任务中断，请重试"
        await s.commit()
        return len(rows)
