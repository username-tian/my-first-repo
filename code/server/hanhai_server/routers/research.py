# -*- coding: utf-8 -*-
"""科研工作台（D123，四方股份「AI 赋能科研管理」蓝图第一批落地）：
立项审查 / 结题审查 / 申报成册——受控开关模块（默认全关，D87/D119/D121 形态）。

架构复用标书 D71 的批处理范式（共享件走 textproc/llm_client，遵守 D73 不 import
兄弟路由私有函数；kb 依据检索走 kb.retrieval 公开接口）：
- 立项审查：申报信息卡提取（LLM JSON）→ 五维逐项审查（完整性/合规性/一致性/
  预算合理性/风险与查重；可选制度库作审查依据）→ 审查意见表导出 docx。
- 结题审查：从立项书提取目标与成果承诺 → 结题报告逐条取证判定完成度 →
  附经费执行/材料完整性意见 → 结论建议（确定性规则，不交给模型发挥）→ 意见表 docx。
- 申报成册：多份材料（2-10 份）逐份摘要卡 → 封面+材料清单+全文汇编 →
  chatdoc(toc=True) 带目录 docx。
- 模型：自动强档（llm_client.strong_chain，D71 用户拍板口径）+ 降级事实写入结果。
- 任务异步：bgtask.spawn 持引用（D75）+ ResearchTask 落库进度 + 完成/失败站内
  通知（gen/agent_tasks 同范式）+ 启动僵尸回收（main lifespan 调用）。
"""
import asyncio
import datetime as dt
import json
import re
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import bgtask
from .. import config as cfg
from ..audit import write
from ..auth import current_user
from ..db import FileUpload, Notification, ResearchTask, User, async_session
from ..llm_client import chain_for, complete
from ..sandbox import spawn_chatdoc
from ..textproc import extract_text, json_loose, overlap_chunks, split_chunks

router = APIRouter(prefix="/api/research", tags=["research"])

KINDS = {"lixiang": "立项审查", "jieti": "结题审查", "chengce": "申报成册"}
LX_STATUS = ("符合", "基本符合", "需补充", "不符合")          # 立项维度档位
JT_STATUS = ("完成", "部分完成", "未完成")                    # 结题承诺档位
MAX_LX_CHUNKS = 200        # 申请书块上限（约 10 万字）
MAX_JT_ITEMS = 40          # 立项承诺条数上限
CC_MAX_FILES = 10          # 成册材料份数上限
CC_FILE_CAP = 20000        # 单份材料收录字数上限（超长截断标注）

LX_DIMS = [
    ("完整性", "目标/内容/技术路线/进度安排/预算明细/团队构成/预期成果/风险分析等要件是否齐全"),
    ("合规性", "申报方向、周期、经费科目等是否符合科研管理制度要求（依据材料如给出）"),
    ("一致性", "目标-内容-成果-预算-周期相互匹配，工作量能否支撑目标"),
    ("预算合理性", "预算科目与占比是否规范，额度与研究工作量是否匹配，有无明显畸高/缺失科目"),
    ("风险与查重", "风险分析是否充分；是否与已有项目存在重复研究（依据材料如给出）"),
]

_LX_INFO_PROMPT = """你是科研管理助手。从下面的立项申请书中提取申报信息卡（缺失项填空串/空数组）。
输出 JSON 对象：{{"title":"项目名称","leader":"负责人","cycle":"周期(如 24个月)","budget":"预算总额(如 80万元)",
"objectives":["研究目标",...],"contents":["研究内容要点",...],"route":"技术路线概述(≤60字)",
"schedule":"进度安排概述(≤60字)","team":"团队构成概述(≤60字)","outcomes":["预期成果(形式+数量)",...],
"risks":"风险分析概述(≤60字)"}}
只输出 JSON。申请书节选：
{text}"""

_LX_REVIEW_PROMPT = """你是科研立项审查专家。按维度「{dim}」审查这份立项申请书（{dim_desc}）。
{basis}输出 JSON 对象：{{"status":"符合|基本符合|需补充|不符合","findings":["具体问题点(≤60字)",...],"advice":"审查意见(≤80字)","evidence":"依据引文(≤60字)"}}
要求：依据信息卡与片段如实判断，证据不足的项按保守档（需补充）处理，不编造依据；要件齐全且无矛盾才判「符合」。
申报信息卡：{info}
申请书相关片段：
{chunks}"""

_JT_PLAN_PROMPT = """你是科研管理助手。从下面的立项申请书中提取结题审查基准。
输出 JSON：{{"title":"项目名称","items":["考核目标/研究内容/成果承诺(逐条，保留数量指标)",...],"budget":"预算总额","cycle":"周期"}}
items 把目标、研究内容、成果承诺全部拆成逐条承诺（含「发表论文 X 篇」「申请专利 X 项」等量化承诺），最多 20 条。
只输出 JSON。立项申请书节选：
{text}"""

_JT_JUDGE_PROMPT = """你是科研结题审查专家。逐条判定下列立项承诺在结题材料中的完成情况。
状态只能取：完成 / 部分完成 / 未完成。
输出 JSON 数组：[{{"no":<序号>,"status":"完成|部分完成|未完成","evidence":"结题材料证据关键句(≤60字，未完成填空串)","note":"说明(≤40字)"}}]
立项承诺：
{items}
结题材料证据片段（与序号对应，按相关性排序）：
{evidence}"""

_JT_DIM_PROMPT = """你是科研结题审查专家。就「经费执行」与「材料完整性」两个维度审查结题材料，给出意见。
- 经费执行：经费执行/决算信息是否给出、与预算是否大体匹配
- 材料完整性：结题要件（工作报告/成果证明材料/经费决算说明等）是否齐全
输出 JSON 数组：[{{"dim":"经费执行|材料完整性","status":"符合|基本符合|需补充|不符合","findings":["问题点(≤60字)",...],"advice":"意见(≤80字)"}}]
结题材料节选：
{chunks}"""

_CC_SUM_PROMPT = """你是科研申报材料整理助手。为下面这份材料生成摘要卡。
输出 JSON：{{"type":"材料类型(如 项目申请书/经费预算表/推荐信/业绩证明/论文/成果证明/其他)","points":["要点1(≤30字)","要点2(≤30字)","要点3(≤30字)"]}}
只输出 JSON。材料节选：
{text}"""


# ---------- 基础工具 ----------

async def _llm_json(prompt: str, chain, max_tokens: int = 1800):
    """一次批处理调用 → 容错 JSON；解析失败追加「只输出 JSON」重试一次（小模型
    首答爱带解释文字，E2E 实测 4B 档承诺提取一次失败、重试可救）；仍失败返回 None。"""
    out = await complete([{"role": "user", "content": prompt}], chain,
                         temperature=0.15, think=False, max_tokens=max_tokens)
    data = json_loose(out)
    if data is not None:
        return data
    out = await complete([{"role": "user", "content": prompt + "\n（重试：只输出 JSON，不要任何解释文字）"}],
                         chain, temperature=0.0, think=False, max_tokens=max_tokens)
    return json_loose(out)


def _no(v) -> int:
    """容错取序号：模型可能回 'I7' / 7.0 / '第7条'。"""
    s = "".join(ch for ch in str(v or "") if ch.isdigit())
    return int(s) if s else 0


def _emsg(e: Exception) -> str:
    """失败文案：httpx.ReadTimeout 等异常 str() 为空串——回退异常类型名，
    不再出现「失败：」空尾巴（D125，research #19 实锤）。"""
    return (str(e).strip() or type(e).__name__)[:100]


def _check_model(model: str, u):
    """指定模型校验（D125）：不在该账号对话名单 → 400（与 gen.py 同口径文案）。"""
    if model and model not in cfg.user_model_names(u.username, "chat"):
        raise HTTPException(400, f"模型 {model} 不可用（未开放或不属于对话类型）")


async def _set_progress(task_id: int, status: str | None = None, progress: str | None = None,
                        result=None):
    async with async_session() as s:
        t = await s.get(ResearchTask, task_id)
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
    """统一收尾：落状态 + 站内通知（gen/agent_tasks 同范式——任务完成不靠盯着页面）。"""
    async with async_session() as s:
        t = await s.get(ResearchTask, task_id)
        if not t:
            return
        t.status = "done" if ok else "failed"
        t.progress = progress[:120]
        if result is not None:
            t.result = json.dumps(result, ensure_ascii=False)
        s.add(Notification(username=username,
                           title=f"科研{KINDS[kind]}{'完成' if ok else '失败'}",
                           body=progress[:200], ts="刚刚"))
        await s.commit()


async def _kb_basis(dim: str, dim_desc: str, username: str, kb_ids: list[int]) -> str:
    """维度审查依据：制度库检索（复用 kb 公开检索链，可见性过滤），失败静默降级为空。"""
    if not kb_ids:
        return ""
    try:
        from ..retrieval import retrieve, RetrQuery
        u = SimpleNamespace(username=username, role="user")
        r = await retrieve(RetrQuery(query=f"{dim} {dim_desc}", kb_ids=kb_ids, top_k=3), u)
        hits = r.get("records", [])[:3]
        return "审查依据（制度库检索，须与材料一致才可引用）：\n" + "\n".join(
            f"- 《{h['doc_title']}》段{h['page_no']}：{h['content'][:160]}" for h in hits) + "\n" \
            if hits else ""
    except Exception:
        return ""


def _info_card(info: dict | None) -> str:
    """信息卡压成 prompt 片段（None/缺项给占位，审查按保守档处理）。"""
    if not isinstance(info, dict):
        info = {}
    lines = []
    for k, label in (("title", "项目名称"), ("leader", "负责人"), ("cycle", "周期"),
                     ("budget", "预算总额"), ("route", "技术路线"), ("schedule", "进度安排"),
                     ("team", "团队构成"), ("risks", "风险分析")):
        v = str(info.get(k, "")).strip()
        lines.append(f"{label}：{v or '（未提取到）'}")
    for k, label in (("objectives", "研究目标"), ("contents", "研究内容"),
                     ("outcomes", "预期成果")):
        v = info.get(k) or []
        lines.append(f"{label}：" + ("；".join(str(x) for x in v[:8]) if v else "（未提取到）"))
    return "\n".join(lines)


# ---------- 立项审查管线 ----------

async def _run_lixiang(task_id: int, main: FileUpload, username: str, kb_ids: list[int],
                       model: str = ""):
    try:
        chain, model_used, degraded = chain_for(username, model)
        await _set_progress(task_id, "running", f"解析申请书（模型 {model_used}{'·降级' if degraded else ''}）")
        text = await asyncio.to_thread(             # 提取/OCR 放线程池，不卡事件循环
            extract_text, main.path, main.filename)
        if len(text.strip()) < 100:
            raise ValueError("文档文字层过少（扫描件无法解析，请转文字版后重试）")
        chunks = split_chunks(text, 600)[:MAX_LX_CHUNKS]
        await _set_progress(task_id, progress="提取申报信息卡")
        info = await _llm_json(_LX_INFO_PROMPT.format(text=text[:14000]), chain, 1200)
        info = info if isinstance(info, dict) else {}
        card = _info_card(info)
        rows = []
        for di, (dim, desc) in enumerate(LX_DIMS, 1):
            basis = await _kb_basis(dim, desc, username, kb_ids)
            ev = overlap_chunks(f"{dim} {desc}", chunks, k=6, cap=420)
            data = await _llm_json(_LX_REVIEW_PROMPT.format(
                dim=dim, dim_desc=desc, basis=basis, info=card,
                chunks="\n".join(f"C{i}: {c}" for i, c in enumerate(ev, 1)) or "（无）"), chain)
            data = data if isinstance(data, dict) else {}
            status = str(data.get("status", ""))
            rows.append({"dim": dim,
                         "status": status if status in LX_STATUS else "需补充",
                         "findings": [str(f)[:60] for f in (data.get("findings") or [])][:5],
                         "advice": str(data.get("advice", ""))[:80] or "（无）",
                         "evidence": str(data.get("evidence", ""))[:60]})
            await _set_progress(task_id, progress=f"逐维审查 {di}/{len(LX_DIMS)}：{dim}")
        counts = {s: sum(1 for r in rows if r["status"] == s) for s in LX_STATUS}
        conclusion = ("同意立项（建议）" if counts["需补充"] == 0 and counts["不符合"] == 0
                      else "退回补充后受理（建议）" if counts["不符合"] == 0
                      else "不予受理（建议）")
        await _finish(task_id, True,
                      f"完成：{len(rows)} 维"
                      f"（需补充 {counts['需补充']}·不符合 {counts['不符合']}）· {conclusion}",
                      username, "lixiang",
                      {"kind": "lixiang", "info": info, "rows": rows, "counts": counts,
                       "conclusion": conclusion, "model": model_used, "degraded": degraded,
                       "main": main.filename})
        async with async_session() as s:
            await write(s, username, "research_lixiang",
                        f"{main.filename}：{conclusion}（需补充 {counts['需补充']}）")
            await s.commit()
    except Exception as e:
        await _finish(task_id, False, f"失败：{_emsg(e)}", username, "lixiang")


# ---------- 结题审查管线 ----------

async def _run_jieti(task_id: int, main: FileUpload, ref: FileUpload, username: str,
                    model: str = ""):
    try:
        chain, model_used, degraded = chain_for(username, model)
        await _set_progress(task_id, "running", f"解析材料（模型 {model_used}{'·降级' if degraded else ''}）")
        # 文本提取/OCR 是 CPU 密集的同步调用：放线程池（后台任务里直接调用同样会卡住
        # 整个事件循环——开发规范 §3 async 纪律）
        plan_text, final_text = await asyncio.gather(
            asyncio.to_thread(extract_text, ref.path, ref.filename),     # 立项书 = 审查基准
            asyncio.to_thread(extract_text, main.path, main.filename))   # 结题报告 = 取证对象
        if len(plan_text.strip()) < 100:
            raise ValueError("立项申请书文字层过少（扫描件无法解析，请转文字版后重试）")
        if len(final_text.strip()) < 100:
            raise ValueError("结题报告文字层过少（扫描件无法解析，请转文字版后重试）")
        await _set_progress(task_id, progress="提取立项承诺")
        plan = await _llm_json(_JT_PLAN_PROMPT.format(text=plan_text[:14000]), chain, 1400)
        plan = plan if isinstance(plan, dict) else {}
        items = [str(x).strip()[:80] for x in (plan.get("items") or [])
                 if len(str(x).strip()) >= 6][:MAX_JT_ITEMS]
        items_src = "llm"
        if not items:
            # 零依赖兜底：直接从立项书正文剥量化承诺行（E2E 实测小模型 JSON 提取
            # 偶发失败——审查链路不能靠模型运气，规则提取保底并如实标注来源）
            m = re.search(r"(?:考核指标|预期成果|考核目标|成果形式|研究目标)[:：]?(.+)",
                          plan_text, re.S)
            seg = (m.group(1) if m else plan_text)[:2000]
            parts = re.split(r"[；;\n]", seg)
            items = [re.sub(r"^\s*\d+[）).、]\s*", "", p).strip(" ：:，。")[:80]
                     for p in parts]
            items = [x for x in items if len(x) >= 6 and re.search(r"\d", x)][:MAX_JT_ITEMS]
            items_src = "fallback"
        if not items:
            raise ValueError("未能从立项申请书中提取到考核目标/成果承诺（请确认上传的是立项书）")
        final_chunks = split_chunks(final_text, 500)[:400]
        rows = []
        for ri in range(0, len(items), 6):
            bat = items[ri:ri + 6]
            items_txt = "\n".join(f"I{ri + k + 1}: {t}" for k, t in enumerate(bat))
            ev_txt = ""
            for k, t in enumerate(bat):
                for e in overlap_chunks(t, final_chunks, k=3):
                    ev_txt += f"\nE{ri + k + 1}: {e}"
            data = await _llm_json(_JT_JUDGE_PROMPT.format(
                items=items_txt, evidence=ev_txt or "（无）"), chain)
            verdict = {_no(d.get("no")): d for d in (data or []) if isinstance(d, dict)}
            for k, t in enumerate(bat):
                v = verdict.get(ri + k + 1, {})
                status = str(v.get("status", ""))
                rows.append({"no": ri + k + 1, "text": t,
                             "status": status if status in JT_STATUS else "部分完成",
                             "evidence": str(v.get("evidence", ""))[:60],
                             "note": str(v.get("note", ""))[:40] or
                                     ("证据不足，需人工复核" if status not in JT_STATUS else "")})
            await _set_progress(task_id, progress=f"逐条判定 {min(ri + 6, len(items))}/{len(items)}")
        await _set_progress(task_id, progress="经费与材料完整性意见")
        head = "\n".join(f"C{i}: {c}" for i, c in enumerate(
            overlap_chunks("经费 决算 支出 成果证明 工作报告 结题要件", final_chunks, k=8, cap=420), 1))
        dims = await _llm_json(_JT_DIM_PROMPT.format(chunks=head or "（无）"), chain)
        dim_rows = [{"dim": str(d.get("dim", ""))[:10] or ("经费执行" if i == 0 else "材料完整性"),
                     "status": str(d.get("status", "")) if str(d.get("status", "")) in LX_STATUS else "需补充",
                     "findings": [str(f)[:60] for f in (d.get("findings") or [])][:5],
                     "advice": str(d.get("advice", ""))[:80] or "（无）"}
                    for i, d in enumerate((dims if isinstance(dims, list) else [])[:2])]
        while len(dim_rows) < 2:      # 模型缺维时补占位（保守档）
            dim_rows.append({"dim": "经费执行" if not dim_rows else "材料完整性",
                             "status": "需补充", "findings": ["模型未返回该维度意见，需人工复核"],
                             "advice": "（无）"})
        counts = {s: sum(1 for r in rows if r["status"] == s) for s in JT_STATUS}
        n_unfin, n_part = counts["未完成"], counts["部分完成"]
        conclusion = ("同意结题（建议）" if n_unfin == 0 and n_part == 0
                      else "整改后复审（建议）" if n_unfin <= 1 else "不予通过（建议）")
        await _finish(task_id, True,
                      f"完成：承诺 {len(rows)} 条（完成 {counts['完成']}·部分 {n_part}·未完成 {n_unfin}）· {conclusion}",
                      username, "jieti",
                      {"kind": "jieti", "title": plan.get("title", ""), "rows": rows,
                       "counts": counts, "dims": dim_rows, "conclusion": conclusion,
                       "items_source": items_src,
                       "model": model_used, "degraded": degraded,
                       "main": main.filename, "ref": ref.filename})
        async with async_session() as s:
            await write(s, username, "research_jieti",
                        f"{main.filename}：{conclusion}（未完成 {n_unfin}）")
            await s.commit()
    except Exception as e:
        await _finish(task_id, False, f"失败：{_emsg(e)}", username, "jieti")


# ---------- 申报成册管线 ----------

async def _run_chengce(task_id: int, files: list[FileUpload], username: str, title: str,
                       model: str = ""):
    try:
        chain, model_used, degraded = chain_for(username, model)
        await _set_progress(task_id, "running", f"整理 {len(files)} 份材料（模型 {model_used}{'·降级' if degraded else ''}）")
        cards = []
        # 每份材料只提取一次（原为摘要一遍、汇编时再一遍——图片类材料等于 OCR 两次）；
        # 提取是 CPU 密集的同步调用，放线程池
        texts = await asyncio.gather(*[
            asyncio.to_thread(extract_text, f.path, f.filename) for f in files])
        for i, f in enumerate(files, 1):
            text = texts[i - 1]
            sample = (text[:2000] + ("\n……\n" + text[-500:] if len(text) > 2600 else ""))
            card = await _llm_json(_CC_SUM_PROMPT.format(text=sample or "（空材料）"), chain, 600)
            card = card if isinstance(card, dict) else {}
            cards.append({"name": f.filename, "chars": len(text),
                          "type": str(card.get("type", "其他"))[:16] or "其他",
                          "points": [str(p)[:30] for p in (card.get("points") or [])][:3]})
            await _set_progress(task_id, progress=f"材料摘要 {i}/{len(files)}：{f.filename[:20]}")
        md = [f"# {title}申报材料汇编",
              f"自动汇编 · 材料 {len(files)} 份 · 模型 {model_used}{'（降级）' if degraded else ''}"
              f" · 汇编时间 {dt.datetime.now().strftime('%Y-%m-%d %H:%M')}",
              "", "## 材料清单", "| 序号 | 材料文件 | 类型 | 要点 |", "| --- | --- | --- | --- |"]
        md += [f"| {i} | {c['name']} | {c['type']} | {'；'.join(c['points']) or '—'} |"
               for i, c in enumerate(cards, 1)]
        md.append("")
        for i, (f, c) in enumerate(zip(files, cards), 1):
            cn = "一二三四五六七八九十"[i - 1] if i <= 10 else str(i)
            md.append(f"## {cn}、{f.filename}")
            md.append(f"**材料类型**：{c['type']} · **篇幅**：约 {c['chars']} 字")
            if c["points"]:
                md.append("> 摘要：" + "；".join(c["points"]))
            text = texts[i - 1]
            if len(text) > CC_FILE_CAP:
                md.append(text[:CC_FILE_CAP] + "\n\n（原文过长，本册截断收录前 2 万字，全文以原件为准）")
            else:
                md.append(text or "（材料无可提取文字层）")
            md.append("")
            await _set_progress(task_id, progress=f"汇编收录 {i}/{len(files)}：{f.filename[:20]}")
        await _set_progress(task_id, progress="渲染汇编 docx（含目录）")
        art = await spawn_chatdoc(username, f"{title}申报材料汇编",
                                  content="\n".join(md)[:300_000], fmt="docx", toc=True)
        for _ in range(60):                       # 等沙箱渲染落盘（120s 上限，同 bid）
            await asyncio.sleep(1.5)
            async with async_session() as s:
                from ..db import DocJob
                j = await s.get(DocJob, art["id"])
                if j and j.status in ("done", "failed"):
                    if j.status == "failed":
                        raise ValueError("文档渲染失败：" + (j.artifact or "")[:60])
                    break
        await _finish(task_id, True, f"成册 {len(files)} 份（约 {sum(c['chars'] for c in cards)} 字）",
                      username, "chengce",
                      {"kind": "chengce", "files": cards,
                       "model": model_used, "degraded": degraded,
                       "artifact_job_id": art["id"], "artifact_name": art["name"],
                       "artifact_ext": "docx"})
        async with async_session() as s:
            await write(s, username, "research_chengce",
                        f"{title}：汇编 {len(files)} 份材料成册")
            await s.commit()
    except Exception as e:
        await _finish(task_id, False, f"失败：{_emsg(e)}", username, "chengce")


# ---------- API ----------

class ReviewIn(BaseModel):
    kind: str                       # lixiang / jieti
    main_fid: int                   # 立项审查=申请书；结题审查=结题报告
    ref_fid: int | None = None      # 结题审查=立项申请书（必填）
    kb_ids: list[int] = Field(default_factory=list)   # 立项审查可选制度库依据
    model: str = ""                 # D125 指定模型（空=自动强档）


class CompileIn(BaseModel):
    title: str = Field(..., min_length=2, max_length=60)
    fids: list[int] = Field(..., min_length=2, max_length=CC_MAX_FILES)
    model: str = ""                 # D125 指定模型（空=自动强档）


async def _own_file(fid: int, u) -> FileUpload:
    async with async_session() as s:
        f = await s.get(FileUpload, fid)
        if not f or f.owner != u.username:
            raise HTTPException(404, "附件不存在")
        return f


async def _menu_user(u: User = Depends(current_user)) -> User:
    """受控开关闸门：科研工作台默认全关，保密管理员在「角色与权限」按角色开放。"""
    if "research" not in cfg.effective_menus(u.role):
        raise HTTPException(403, "未开通「科研工作台」菜单，请联系保密管理员在角色与权限中开放")
    return u


def _new_task(kind: str, u, name: str) -> ResearchTask:
    return ResearchTask(kind=kind, owner=u.username, status="queued", input_name=name[:120],
                        created_at=dt.datetime.now().strftime("%m-%d %H:%M"))


@router.post("/review")
async def research_review(b: ReviewIn, u=Depends(_menu_user)):
    if b.kind not in ("lixiang", "jieti"):
        raise HTTPException(400, "kind 只能取 lixiang / jieti")
    if b.kind == "jieti" and not b.ref_fid:
        raise HTTPException(400, "结题审查须同时上传立项申请书作对照基准")
    _check_model(b.model, u)
    main = await _own_file(b.main_fid, u)
    ref = await _own_file(b.ref_fid, u) if b.ref_fid else None
    name = (f"{main.filename} 立项审查" if b.kind == "lixiang"
            else f"{main.filename} × {ref.filename} 结题审查")
    async with async_session() as s:
        t = _new_task(b.kind, u, name)
        s.add(t)
        await s.commit()
        coro = (_run_lixiang(t.id, main, u.username, b.kb_ids or [], b.model) if b.kind == "lixiang"
                else _run_jieti(t.id, main, ref, u.username, b.model))
        bgtask.spawn(coro)
        return {"id": t.id}


@router.post("/compile")
async def research_compile(b: CompileIn, u=Depends(_menu_user)):
    _check_model(b.model, u)
    files = [await _own_file(fid, u) for fid in b.fids]
    names = {f.filename for f in files}
    if len(names) != len(files):
        raise HTTPException(400, "材料清单存在重名文件，请改名后重新上传")
    async with async_session() as s:
        t = _new_task("chengce", u, f"{b.title.strip()}（{len(files)} 份）")
        s.add(t)
        await s.commit()
        bgtask.spawn(_run_chengce(t.id, files, u.username, b.title.strip(), b.model))
        return {"id": t.id}


@router.get("/tasks")
async def research_tasks(u=Depends(_menu_user)):
    async with async_session() as s:
        rows = (await s.execute(select(ResearchTask).where(ResearchTask.owner == u.username)
                                .order_by(ResearchTask.id.desc()).limit(20))).scalars().all()
        return [{"id": t.id, "kind": t.kind, "status": t.status, "progress": t.progress,
                 "input_name": t.input_name, "created_at": t.created_at} for t in rows]


@router.get("/tasks/{task_id}")
async def research_task(task_id: int, u=Depends(_menu_user)):
    async with async_session() as s:
        t = await s.get(ResearchTask, task_id)
        if not t or t.owner != u.username:
            raise HTTPException(404, "任务不存在")
        try:
            result = json.loads(t.result) if t.result else None
        except Exception:
            result = None
        return {"id": t.id, "kind": t.kind, "status": t.status, "progress": t.progress,
                "input_name": t.input_name, "created_at": t.created_at, "result": result}


@router.post("/tasks/{task_id}/export")
async def research_export(task_id: int, u=Depends(_menu_user)):
    """审查 → 意见表 docx（D70 公文版式）；成册 → 返回已成稿的 DocJob。幂等。"""
    async with async_session() as s:
        t = await s.get(ResearchTask, task_id)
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
        md = _opinion_md(t, result)
        if not md:
            raise HTTPException(400, "没有可导出的审查结果")
        art = await spawn_chatdoc(u.username,
                                  f"{t.input_name.split('×')[0].strip()[:20]}审查意见表",
                                  content=md, fmt="docx")
        result["artifact_job_id"] = art["id"]
        result["artifact_name"] = art["name"]
        result["artifact_ext"] = "docx"
        t.result = json.dumps(result, ensure_ascii=False)
        await write(s, u.username, "research_export", f"{t.input_name}（审查意见表 docx）")
        await s.commit()
        return {"job_id": art["id"], "name": art["name"], "ext": "docx"}


def _opinion_md(t: ResearchTask, result: dict) -> str:
    """审查结果 → 意见表 markdown（立项=五维意见；结题=承诺对照+维度意见+结论）。"""
    model_line = (f"模型 {result.get('model', '')}{'（降级）' if result.get('degraded') else ''}"
                  f" · 审查时间 {t.created_at}")
    if result.get("kind") == "lixiang":
        rows, c = result.get("rows") or [], result.get("counts", {})
        if not rows:
            return ""
        md = [f"# {result.get('info', {}).get('title') or t.input_name[:30]} 立项审查意见表",
              f"{model_line} · 结论建议：**{result.get('conclusion', '')}**"
              f"（符合 {c.get('符合', 0)} / 基本符合 {c.get('基本符合', 0)}"
              f" / 需补充 {c.get('需补充', 0)} / 不符合 {c.get('不符合', 0)}）",
              "", "## 一、审查意见总览", "| 维度 | 档位 | 审查意见 |", "| --- | --- | --- |"]
        md += [f"| {r['dim']} | **{r['status']}** | {r['advice']} |" for r in rows]
        md += ["", "## 二、逐维明细"]
        for i, r in enumerate(rows, 1):
            md.append(f"### {i}. {r['dim']}（{r['status']}）")
            for f_ in r.get("findings") or []:
                md.append(f"- {f_}")
            if r.get("evidence"):
                md.append(f"> 依据：{r['evidence']}")
            md.append("")
        md.append("> 注：AI 辅助审查结果，正式立项决策须专家委员会人工复核。")
        return "\n".join(md)
    if result.get("kind") == "jieti":
        rows, c = result.get("rows") or [], result.get("counts", {})
        if not rows:
            return ""
        md = [f"# {result.get('title') or t.input_name.split('×')[0].strip()[:30]} 结题审查意见表",
              f"{model_line} · 结论建议：**{result.get('conclusion', '')}**"
              f"（完成 {c.get('完成', 0)} / 部分完成 {c.get('部分完成', 0)} / 未完成 {c.get('未完成', 0)}）",
              "", "## 一、立项承诺完成情况对照", "| 序号 | 立项承诺 | 完成情况 | 结题证据 | 说明 |",
              "| --- | --- | --- | --- | --- |"]
        md += [f"| {r['no']} | {r['text']} | **{r['status']}** | {r['evidence'] or '—'} | {r['note'] or '—'} |"
               for r in rows]
        md += ["", "## 二、维度意见"]
        for r in result.get("dims") or []:
            md.append(f"### {r['dim']}（{r['status']}）")
            for f_ in r.get("findings") or []:
                md.append(f"- {f_}")
            md.append(f"意见：{r['advice']}\n")
        if result.get("items_source") == "fallback":
            md.append("> 注：承诺清单由规则自动提取（模型解析未成），请人工核对承诺条目。")
        md.append("> 注：AI 辅助审查结果，正式结题结论须专家委员会人工复核。")
        return "\n".join(md)
    return ""


async def recover_zombie_tasks() -> int:
    """启动时回收僵尸任务（进程重启遗留 running/queued → failed）。"""
    async with async_session() as s:
        rows = (await s.execute(select(ResearchTask).where(
            ResearchTask.status.in_(("queued", "running"))))).scalars().all()
        for t in rows:
            t.status = "failed"
            t.progress = "服务重启，任务中断，请重试"
        await s.commit()
        return len(rows)
