"""知识库与检索：库可见性由「所有权 + 好友共享 + 团队授权 + 发布状态」决定（生产为 pgvector，此版伪向量余弦）。

可见性规则（与 social.py 的共享/发布状态机、admin.py 的团队授权联动）：
  - global/dept 且 published：全员可见
  - personal：本人可见（任何发布状态）；组织发布通过后组织成员可见
  - 共享（KbShare）：被共享好友可见（只读）
  - 团队授权（KbGrant）：授权团队全员可见；can_edit 团队可维护内容
写入权限：待审中全员只读；owner 私有库可写（已发布需先撤回）；被授权编辑的团队可维护。
"""
import base64
import datetime as dt
import os
import re

import numpy as np
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import current_user
from ..config import EMBED_DIM
from ..db import (AuditLog, Chunk, Document, KbGrant, KbShare, KbSpace,
                  Team, TeamMember, User, async_session)
from ..seed import pseudo_vec
from ..audit import write as audit_write

router = APIRouter(prefix="/api", tags=["kb"])

# 批量入库支持的文件类型（文本型直读；PDF/DOCX 提取正文）
BATCH_EXTS = (".pdf", ".docx", ".txt", ".md", ".csv", ".json",
               ".jpg", ".jpeg", ".png", ".bmp", ".webp")
BATCH_MAX_BYTES = 10 * 1024 * 1024


_OCR = None


# ---------- 真向量（D47c）：库配了 embedding 模型即真向量化；不可用一律回退伪向量 ----------
# 口径：同库「全有或全无」按次入库批量替换，查询端按切片实际维度自适应对齐——
# 2048=伪向量（历史库），其他维度=真 embedding（一次调用缓存），对不上的维度宁缺毋错。

async def true_embed_texts(model: str, texts: list[str]) -> list[str] | None:
    """批量调注册表 embedding 模型端点；未配置/停用/离线阻断/调用失败返回 None。
    返回与伪向量同构的 base64(float32) 列表。"""
    import httpx
    from .. import config as cfg
    if not model:
        return None
    entry = cfg.model_entry(model)
    base, key = cfg.llm_target(model)      # llm_target 已含离线外联阻断（D39）
    if (not entry or entry.get("type") != "embedding"
            or not entry.get("enabled", True) or not base):
        return None
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        async with httpx.AsyncClient(timeout=30) as cli:
            r = await cli.post(f"{base}/embeddings", headers=headers,
                               json={"model": model,
                                     "input": [t[:6000] for t in texts]})
            r.raise_for_status()
            data = sorted(r.json()["data"], key=lambda x: x.get("index", 0))
            return [base64.b64encode(
                        np.asarray(d["embedding"], dtype=np.float32).tobytes()).decode()
                    for d in data]
    except Exception:
        return None


def _default_embed_model() -> str:
    from .. import config as cfg
    for m in cfg.LLM_MODEL_ENTRIES:
        if m.get("type") == "embedding" and m.get("enabled", True):
            return m.get("name", "")
    return ""


async def embed_chunks(space_model: str, chunks: list[str]) -> list[str]:
    """入库向量化：库配了可用 embedding 模型 → 真向量整批；否则伪向量。"""
    if space_model and chunks:
        tv = await true_embed_texts(space_model, chunks)
        if tv is not None and len(tv) == len(chunks):
            return tv
    return [pseudo_vec(c) for c in chunks]


async def query_vecs_for(query: str, rows: list, model_hint: str = "") -> dict[int, np.ndarray]:
    """查询向量按库内切片实际维度生成：2048=伪向量恒可得；其他维度=真 embedding
    （model_hint 优先，否则注册表默认 embedding 模型）。端点不可达时该维度无查询向量，
    对应切片本轮跳过（不拿异构分数冒充排序）。"""
    dims: set[int] = set()
    for ch, _ in rows:
        try:
            dims.add(len(np.frombuffer(base64.b64decode(ch.embedding), dtype=np.float32)))
        except Exception:
            continue
    out: dict[int, np.ndarray] = {}
    if 2048 in dims or not dims:
        out[2048] = np.frombuffer(base64.b64decode(pseudo_vec(query)), dtype=np.float32)
    odd = sorted(d for d in dims if d not in out)
    if odd:
        # hint 模型不可用（混检时 .first() 可能取到无效配置）时回退默认 embedding 模型再试；
        # 仍只认维度对得上的向量——端点彻底不可达才放弃（宁缺毋错）
        tried: set[str] = set()
        for cand in (model_hint, _default_embed_model()):
            if not cand or cand in tried:
                continue
            tried.add(cand)
            tv = await true_embed_texts(cand, [query])
            if tv:
                v = np.frombuffer(base64.b64decode(tv[0]), dtype=np.float32)
                if len(v) in odd:
                    out[len(v)] = v
                    break
    return out




def _ocr(path: str) -> str:
    """图片 OCR（rapidocr，PP-OCRv4 中文模型内置，CPU 离线）；未安装组件返回空串。"""
    global _OCR
    from rapidocr_onnxruntime import RapidOCR
    if _OCR is None:
        _OCR = RapidOCR()          # 模型加载约 3-5s，仅首次
    result, _ = _OCR(path)
    return "\n".join(t for _, t, _sc in (result or []))


def _extract_text(path: str, name: str) -> str:
    """文件文本提取：pdf（pypdf）· docx（python-docx）· 图片（rapidocr）· 文本型直读。失败返回空。"""
    low = name.lower()
    try:
        if low.endswith((".jpg", ".jpeg", ".png", ".bmp", ".webp")):
            return _ocr(path)
        if low.endswith(".pdf"):
            from pypdf import PdfReader
            return "\n".join((p.extract_text() or "") for p in PdfReader(path).pages)
        if low.endswith(".docx"):
            # D55：表格类 docx（调查表/台账）正文段落几乎为空——必须连表格、页眉页脚一起取，
            # 否则"上传成功但模型读不到内容"（用户实测：市场调查表附件被答「引用为无」）
            from docx import Document
            doc = Document(path)
            parts = [p.text for p in doc.paragraphs if p.text.strip()]
            for sec in doc.sections:
                for hf in (sec.header, sec.footer):
                    parts += [p.text for p in hf.paragraphs if p.text.strip()]
            for t in doc.tables:
                for row in t.rows:
                    cells = [c.text.strip() for c in row.cells]
                    if any(cells):
                        parts.append(" | ".join(cells))
            return "\n".join(parts)
        # 文本型直读：先按 utf-8 严格读，失败回退 GBK（Windows 记事本中文默认编码）——
        # errors=ignore 会把 GBK 中文毁成乱码且“上传成功”，检索永久命不中（D55 同类）
        with open(path, "rb") as f:
            data = f.read()
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data.decode("gbk", errors="ignore")
    except Exception:
        return ""


def _split_chunks(content: str, chunk_size: int = 500) -> list[str]:
    """按空行段落聚合切块（与批量入库同一算法，重解析时复用）。"""
    paras = [p.strip() for p in re.split(r"\n\s*\n", content) if p.strip()]
    buf, chunks = "", []
    for p in paras:
        if len(buf) + len(p) + 1 > chunk_size and buf:
            chunks.append(buf)
            buf = p
        else:
            buf = f"{buf}\n{p}".strip()
    if buf:
        chunks.append(buf)
    return chunks


async def _my_team_ids(s: AsyncSession, username: str) -> set[int]:
    """本人所属团队（成员或组长）。"""
    ids = {t.team_id for t in (await s.execute(
        select(TeamMember).where(TeamMember.username == username))).scalars().all()}
    ids |= {t.id for t in (await s.execute(
        select(Team).where(Team.owner == username))).scalars().all()}
    return ids


async def visible_kbs(s: AsyncSession, u: User) -> list[KbSpace]:
    """当前用户可见的库列表（好友共享 / 团队授权 / 发布范围）。"""
    kbs = (await s.execute(select(KbSpace))).scalars().all()
    shared = {r.kb_id for r in (await s.execute(
        select(KbShare).where(KbShare.to_user == u.username))).scalars().all()}
    my_teams = await _my_team_ids(s, u.username)
    granted = {g.kb_id for g in (await s.execute(
        select(KbGrant).where(KbGrant.team_id.in_(my_teams)))).scalars().all()} if my_teams else set()
    out = []
    for k in kbs:
        if k.owner == u.username:
            out.append(k)
        elif k.scope == "global" and k.pub_status == "published":
            out.append(k)          # 全局公开库全员可见（“发布到全局”的产品语义）
        elif k.id in shared:
            out.append(k)
        elif k.id in granted:
            out.append(k)          # 部门/组织库走团队授权（DAP：不授权就看不到）
        elif (k.org_id and k.pub_status == "published" and k.org_id in my_teams):
            out.append(k)          # 双审通过后发布到本人所在组织
    return out


async def _visible_ids(s: AsyncSession, u: User) -> set[int]:
    return {k.id for k in await visible_kbs(s, u)}


async def _edit_ids(s: AsyncSession, u: User) -> set[int]:
    """本人经团队拿到「编辑」授权的库（组长不在成员表同样计入其名下团队）。"""
    my_teams = await _my_team_ids(s, u.username)
    if not my_teams:
        return set()
    return {g.kb_id for g in (await s.execute(
        select(KbGrant).where(KbGrant.team_id.in_(my_teams),
                               KbGrant.can_edit == True))).scalars().all()}  # noqa: E712


def _kb_writable(kb: KbSpace, username: str, edit_ids: set[int]) -> bool:
    """写入权限：待审中全员只读（审的就是当前内容快照）；
    owner 私有/被驳回可写（已发布需先撤回，保住双审结论）；
    其余一律经团队「编辑」授权（DAP：维护权随授权走，不随公开走）。"""
    if kb.pub_status in ("pending_leader", "pending_sec"):
        return False
    if kb.owner == username:
        return kb.pub_status in ("private", "rejected")
    return kb.id in edit_ids


async def _writable_check(s: AsyncSession, u: User, kb: KbSpace):
    """统一的写权限校验：不通过时抛出带指引的 403/提示。"""
    if _kb_writable(kb, u.username, await _edit_ids(s, u)):
        return
    if kb.owner == u.username and kb.pub_status == "published":
        raise HTTPException(403, "库已发布，内容变更会使双审结论失效；请先撤回发布再修改")
    if kb.pub_status in ("pending_leader", "pending_sec"):
        raise HTTPException(403, "发布审核进行中，内容已锁定")
    raise HTTPException(403, "您对该库只有只读权限（共享库只读；维护需库主或团队编辑授权）")


@router.get("/kb/spaces")
async def spaces(u: User = Depends(current_user)):
    async with async_session() as s:
        kbs = await visible_kbs(s, u)
        shared = {r.kb_id for r in (await s.execute(
            select(KbShare).where(KbShare.to_user == u.username))).scalars().all()}
        my_teams = await _my_team_ids(s, u.username)
        edit = await _edit_ids(s, u)
        # 团队授权展示（授权给本库的团队与维度）
        grants = (await s.execute(
            select(KbGrant, Team).join(Team, KbGrant.team_id == Team.id))).all()
        per_kb: dict[int, list] = {}
        for g, t in grants:
            per_kb.setdefault(g.kb_id, []).append(
                {"team": t.name, "can_edit": g.can_edit})
        out = []
        for r in kbs:
            out.append({"id": r.id, "name": r.name, "scope": r.scope,
                        "note": r.note, "owner": r.owner,
                        "pub_status": r.pub_status, "org_id": r.org_id,
                        "embed_model": r.embed_model or "",
                        "mine": r.owner == u.username,
                        "shared_to_me": r.id in shared,
                        "grants": per_kb.get(r.id, []),
                        "writable": _kb_writable(r, u.username, edit)})
        return out


@router.get("/kb/documents")
async def documents(kb_id: int | None = None,
                    u: User = Depends(current_user)):
    """文档列表：仅返回可见库中的条目（含已停用，停用条目带标记、不进检索）。"""
    async with async_session() as s:
        vis = await _visible_ids(s, u)
        if kb_id is not None and kb_id not in vis:
            raise HTTPException(403, "该知识库对您不可见")
        q = select(Document).where(Document.status == "active",
                                   Document.kb_id.in_(vis))
        if kb_id:
            q = q.where(Document.kb_id == kb_id)
        docs = (await s.execute(q)).scalars().all()
        # 切片数（状态可见：0 = 空文本，检索命不中）
        cnt = dict((await s.execute(
            select(Chunk.doc_id, func.count()).group_by(Chunk.doc_id))).all())
        return [{"id": d.id, "title": d.title, "kb_id": d.kb_id,
                 "enabled": d.enabled, "chunks": cnt.get(d.id, 0),
                 "version": d.version, "updated_at": d.updated_at,
                 "kind": d.kind or "doc", "meta": d.meta or {}} for d in docs]


class DocIn(BaseModel):
    kb_id: int
    title: str
    content: str = ""            # doc 正文 / table 的 CSV / file 的正文
    kind: str = "doc"            # doc/table/link/file
    url: str = ""                # link 类型必填
    chunk_size: int = Field(500, ge=100, le=8000)   # 分块字符数（防负值/0 逐段碎切）


@router.post("/kb/documents")
async def add_document(body: DocIn, u: User = Depends(current_user)):
    """上传条目入库（doc/table/link/file）：库可写校验 → 分块 → 伪向量 → 审计留痕。"""
    if not body.title.strip():
        raise HTTPException(400, "标题不能为空")
    if body.kind not in ("doc", "table", "link", "file"):
        raise HTTPException(400, "类型取值非法")
    if body.kind == "link" and not body.url.strip():
        raise HTTPException(400, "链接类型必须提供 URL")
    if body.kind != "link" and not body.content.strip():
        raise HTTPException(400, "正文/数据不能为空")
    async with async_session() as s:
        kb = await s.get(KbSpace, body.kb_id)
        if not kb:
            raise HTTPException(404, "目标知识库不存在")
        if kb.id not in await _visible_ids(s, u):
            raise HTTPException(403, "目标知识库对您不可见")
        await _writable_check(s, u, kb)

        meta = {}
        if body.kind == "link":
            meta["url"] = body.url.strip()
        elif body.kind == "table":
            meta["rows"] = body.content.count("\n") + 1

        doc = Document(kb_id=body.kb_id, title=body.title.strip(),
                       version=1, enabled=True,
                       updated_at=dt.datetime.now().strftime("%Y-%m-%d"),
                       kind=body.kind, meta=meta)
        s.add(doc)
        await s.flush()

        # 分块与向量化：doc 全文；table 逐行拼 CSV；link 用标题+URL；file 同 doc
        if body.kind == "link":
            chunks = [f"{body.title.strip()}：{body.url.strip()}"]
        elif body.kind == "table":
            lines = [l for l in body.content.splitlines() if l.strip()]
            chunks = [", ".join(lines)] if lines else []
        else:
            chunks = _split_chunks(body.content, body.chunk_size)
        embs = await embed_chunks(kb.embed_model or "", chunks)
        for i, c in enumerate(chunks, 1):
            s.add(Chunk(doc_id=doc.id, chunk_no=i, content=c, page_no=i,
                        embedding=embs[i - 1]))
        await audit_write(s, u.username, "kb_upload",
                          f"doc={doc.title}", {"kb": kb.name,
                                               "kind": body.kind, "chunks": len(chunks)})
        await s.commit()
        return {"id": doc.id, "title": doc.title, "kind": body.kind, "chunks": len(chunks)}


@router.post("/kb/documents/batch")
async def add_documents_batch(kb_id: int = Form(...),
                              files: list[UploadFile] = File(...),
                              u: User = Depends(current_user)):
    """一次入库多个文件（pdf/docx/txt/md/csv/json）：自动分块、逐文件返回结果。
    部分失败不影响其他文件；全程写审计。"""
    import tempfile as _tf
    async with async_session() as s:
        kb = await s.get(KbSpace, kb_id)
        if not kb:
            raise HTTPException(404, "目标知识库不存在")
        if kb.id not in await _visible_ids(s, u):
            raise HTTPException(403, "目标知识库对您不可见")
        await _writable_check(s, u, kb)
        results, ok_count = [], 0
        for f in files[:50]:                      # 单次最多 50 个文件
            name = os.path.basename(f.filename or "")
            if not name.lower().endswith(BATCH_EXTS):
                results.append({"filename": name, "ok": False, "error": "不支持的类型"})
                continue
            data = await f.read()
            if len(data) > BATCH_MAX_BYTES:
                results.append({"filename": name, "ok": False, "error": "超过 10MB"})
                continue
            tmp = _tf.NamedTemporaryFile(delete=False, suffix=os.path.splitext(name)[1])
            try:
                tmp.write(data)
                tmp.close()
                content = _extract_text(tmp.name, name)
            finally:
                os.unlink(tmp.name)
            if not content.strip():
                results.append({"filename": name, "ok": False,
                                   "error": "未能提取到文本（扫描件/图片型 PDF 无文字层，请改传文字版或单独上传图片走 OCR）"})
                continue
            title = os.path.splitext(name)[0][:120] or name[:120]
            doc = Document(kb_id=kb.id, title=title, version=1, enabled=True,
                           updated_at=dt.datetime.now().strftime("%Y-%m-%d"),
                           kind="doc", meta={"filename": name})
            s.add(doc)
            await s.flush()
            chunks = _split_chunks(content)
            embs = await embed_chunks(kb.embed_model or "", chunks)
            for i, c in enumerate(chunks, 1):
                s.add(Chunk(doc_id=doc.id, chunk_no=i, content=c, page_no=i,
                            embedding=embs[i - 1]))
            results.append({"filename": name, "ok": True, "title": title,
                            "doc_id": doc.id, "chunks": len(chunks)})
            ok_count += 1
        if ok_count:
            await audit_write(s, u.username, "kb_upload_batch",
                              f"kb={kb.name} {ok_count} 个文件",
                              {"files": [r["filename"] for r in results if r["ok"]]})
            await s.commit()
        return {"count": ok_count, "total": len(files), "results": results}


@router.post("/kb/documents/{doc_id}/toword")
async def doc_toword(doc_id: int, u: User = Depends(current_user)):
    """条目正文 → 可编辑 Word（文本版 docx，从已解析切片生成，版式/图片不还原；库管理者可用）。"""
    from docx import Document as Docx
    from fastapi.responses import Response
    from urllib.parse import quote
    import io as _io
    async with async_session() as s:
        d, kb = await _manageable(s, u, doc_id)
        chunks = (await s.execute(
            select(Chunk).where(Chunk.doc_id == doc_id)
            .order_by(Chunk.chunk_no))).scalars().all()
        if not chunks:
            raise HTTPException(400, "该条目没有已解析正文，无法转换")
        title = d.title
        await audit_write(s, u.username, "kb_doc_toword",
                          f"doc={d.title}", {"kb": kb.name, "chunks": len(chunks)})
        await s.commit()
    doc = Docx()
    doc.add_heading(title, level=1)
    for c in chunks:
        for para in c.content.splitlines():
            if para.strip():
                doc.add_paragraph(para.strip())
    buf = _io.BytesIO()
    doc.save(buf)
    fn = quote(f"{title[:40]}.docx")
    return Response(
        buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fn}"})


@router.get("/kb/documents/{doc_id}/chunks")
async def doc_chunks(doc_id: int, u: User = Depends(current_user)):
    """切片预览：库可见即返回内容。"""
    async with async_session() as s:
        d = await s.get(Document, doc_id)
        if not d or d.status != "active":
            raise HTTPException(404, "文档不存在")
        if d.kb_id not in await _visible_ids(s, u):
            raise HTTPException(403, "该文档所在知识库对您不可见")
        rows = (await s.execute(
            select(Chunk).where(Chunk.doc_id == doc_id).order_by(Chunk.chunk_no))).scalars().all()
        return [r.content for r in rows]


async def _manageable(s: AsyncSession, u: User, doc_id: int) -> tuple[Document, KbSpace]:
    """条目级管理（删除/停用/重解析）的前置校验：文档存在 + 写权限。"""
    d = await s.get(Document, doc_id)
    if not d or d.status != "active":
        raise HTTPException(404, "文档不存在")
    kb = await s.get(KbSpace, d.kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    await _writable_check(s, u, kb)
    return d, kb


@router.delete("/kb/documents/{doc_id}")
async def delete_document(doc_id: int, u: User = Depends(current_user)):
    """删除库内条目：管理行为不读内容，留审计即可。"""
    async with async_session() as s:
        d, kb = await _manageable(s, u, doc_id)
        for ch in (await s.execute(
                select(Chunk).where(Chunk.doc_id == doc_id))).scalars().all():
            await s.delete(ch)
        d.status = "deleted"
        await audit_write(s, u.username, "kb_doc_delete",
                          f"doc={d.title}", {"kb": kb.name})
        await s.commit()
        return {"ok": True}


class ToggleIn(BaseModel):
    enabled: bool


@router.post("/kb/documents/{doc_id}/toggle")
async def toggle_document(doc_id: int, b: ToggleIn, u: User = Depends(current_user)):
    """停用/启用条目（DAP 运维动作）：停用后不再被检索，但条目与审计链保留。"""
    async with async_session() as s:
        d, kb = await _manageable(s, u, doc_id)
        d.enabled = b.enabled
        await audit_write(s, u.username, "kb_doc_enable" if b.enabled else "kb_doc_disable",
                          f"doc={d.title}", {"kb": kb.name})
        await s.commit()
        return {"ok": True, "enabled": d.enabled}


@router.post("/kb/documents/{doc_id}/reparse")
async def reparse_document(doc_id: int, u: User = Depends(current_user)):
    """重新解析：按现算法规整切片并重建向量（算法升级/切片过碎时使用）。"""
    async with async_session() as s:
        d, kb = await _manageable(s, u, doc_id)
        old = (await s.execute(
            select(Chunk).where(Chunk.doc_id == doc_id)
            .order_by(Chunk.chunk_no))).scalars().all()
        content = "\n\n".join(c.content for c in old)
        if not content.strip():
            raise HTTPException(400, "该条目没有已解析正文，无法重解析（链接/空文本）")
        for c in old:
            await s.delete(c)
        await s.flush()
        chunks = _split_chunks(content)
        embs = await embed_chunks(kb.embed_model or "", chunks)
        for i, c in enumerate(chunks, 1):
            s.add(Chunk(doc_id=d.id, chunk_no=i, content=c, page_no=i,
                        embedding=embs[i - 1]))
        d.version = (d.version or 1) + 1
        d.updated_at = dt.datetime.now().strftime("%Y-%m-%d")
        await audit_write(s, u.username, "kb_doc_reparse",
                          f"doc={d.title}", {"kb": kb.name, "chunks": len(chunks)})
        await s.commit()
        return {"ok": True, "chunks": len(chunks), "version": d.version}


class RetrQuery(BaseModel):
    query: str
    top_k: int = Field(4, ge=1, le=100)   # 负值会让切片倒截（[:-1]），越界值直接 422
    kb_ids: list[int] | None = None   # 对话输入卡的“知识库范围”：None=全部可见库
    wide: bool = False                # D40 归纳模式：按文档平衡取样（总结/生成类任务用）


def _cos(a: np.ndarray, b: np.ndarray) -> float:
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na == 0 or nb == 0:
        return 0.0
    return float(a @ b / (na * nb))


def _rank(query: str, rows: list, top_k: int, qvs: dict | None = None) -> list[dict]:
    """余弦排序（rows: [(Chunk, Document)]），返回 top_k 命中。
    qvs=按切片维度预生成的查询向量（D47c）；缺省回退伪向量口径（兼容旧调用方）。"""
    if qvs is None:
        qvs = {2048: np.frombuffer(base64.b64decode(pseudo_vec(query)), dtype=np.float32)}
    scored = []
    for ch, doc in rows:
        v = np.frombuffer(base64.b64decode(ch.embedding), dtype=np.float32)
        qv = qvs.get(len(v))
        if qv is None:
            continue           # 真向量端点此刻不可达：宁缺毋错
        scored.append((_cos(qv, v), ch, doc))
    scored.sort(key=lambda x: -x[0])
    return [{"score": round(sc, 4),
             "content": ch.content, "page_no": ch.page_no,
             "doc_title": doc.title, "doc_id": doc.id}
            for sc, ch, doc in scored[:top_k] if sc > 0.02]


def _rank_wide(query: str, rows: list, max_docs: int = 16,
               chunk_chars: int = 420, char_budget: int = 12000,
               qvs: dict | None = None) -> list[dict]:
    """归纳类任务的广覆盖检索（D40）：每篇文档取样数随文档数自适应（篇多取少、篇少取多），
    切片多的文档内按阅读顺序等距取样（伪向量 top-N 会聚在同一段），全局字符预算封顶——
    点问 top-k 只见局部，“总结整个库/依库起草”需要见到每篇文档。"""
    if qvs is None:
        qvs = {2048: np.frombuffer(base64.b64decode(pseudo_vec(query)), dtype=np.float32)}
    by_doc: dict = {}
    for ch, doc in rows:
        v = np.frombuffer(base64.b64decode(ch.embedding), dtype=np.float32)
        qv = qvs.get(len(v))
        if qv is None:
            continue
        by_doc.setdefault(doc.id, (doc, []))[1].append((_cos(qv, v), ch))
    per_doc = 2 if len(by_doc) >= 8 else 4 if len(by_doc) >= 3 else 24
    docs = []
    for doc, lst in by_doc.values():
        seq = sorted(lst, key=lambda x: x[1].id)          # id 序≈阅读顺序
        if len(seq) > per_doc * 3:
            step = len(seq) / per_doc                     # 等距抽样铺满全篇
            top = [seq[min(len(seq) - 1, int(i * step))] for i in range(per_doc)]
        else:
            top = sorted(lst, key=lambda x: -x[0])[:per_doc]
        docs.append((max(sc for sc, _ in lst), doc, sorted(top, key=lambda x: -x[0])))
    docs.sort(key=lambda x: -x[0])
    out, used = [], 0
    for _best, doc, lst in docs[:max_docs]:
        for _sc, ch in lst:
            txt = ch.content[:chunk_chars]
            # 不带 score：归纳取样按覆盖选片，分数对用户无意义（显示 0 反而误导）
            out.append({"content": txt,
                        "page_no": ch.page_no, "doc_title": doc.title, "doc_id": doc.id})
            used += len(txt)
            if used >= char_budget:
                return out
    return out


@router.post("/retrieval")
async def retrieval(q: RetrQuery, u: User = Depends(current_user)):
    async with async_session() as s:
        # 可见性过滤在 SQL 内完成；停用条目不进检索
        vis = await _visible_ids(s, u)
        if q.kb_ids is not None:      # None=全部可见库；[]=不检索（自由对话）
            vis &= set(q.kb_ids)
        rows = (await s.execute(
            select(Chunk, Document)
            .join(Document, Chunk.doc_id == Document.id)
            .where(Document.status == "active",
                   Document.enabled == True,           # noqa: E712
                   Document.kb_id.in_(vis)))).all()    # in_(空集) 安全返回空
        # 真向量库的查询口径：取目标库里第一个配了 embedding 模型的（多库混检以主库为准）
        hint = ""
        if q.kb_ids:
            sp = (await s.execute(
                select(KbSpace).where(KbSpace.id.in_(q.kb_ids),
                                      KbSpace.embed_model != ""))).scalars().first()
            hint = sp.embed_model if sp else ""
        qvs = await query_vecs_for(q.query, rows, hint)
        hits = (_rank_wide(q.query, rows, qvs=qvs) if q.wide
                else _rank(q.query, rows, q.top_k, qvs))
        await audit_write(s, u.username, "retrieval",
                          f"query={q.query[:32]}",
                          {"hits": len(hits), "kbs": len(vis)})
        await s.commit()
        return {"records": hits, "elapsed_ms": 8}


class TestQuery(BaseModel):
    query: str
    top_k: int = Field(5, ge=1, le=100)


@router.post("/kb/spaces/{kb_id}/test")
async def kb_test(kb_id: int, b: TestQuery, u: User = Depends(current_user)):
    """库内检索测试（DAP：解析完先自测再交付）：返回命中片段，便于调切片。"""
    if not b.query.strip():
        raise HTTPException(400, "请输入测试问题")
    async with async_session() as s:
        kb = await s.get(KbSpace, kb_id)
        if not kb or kb_id not in await _visible_ids(s, u):
            raise HTTPException(403, "该知识库对您不可见")
        rows = (await s.execute(
            select(Chunk, Document)
            .join(Document, Chunk.doc_id == Document.id)
            .where(Document.kb_id == kb_id,
                   Document.status == "active",
                   Document.enabled == True))).all()    # noqa: E712
        qvs = await query_vecs_for(b.query, rows, kb.embed_model or "")
        hits = _rank(b.query, rows, b.top_k, qvs)
        await audit_write(s, u.username, "kb_test",
                          f"kb={kb.name} query={b.query[:24]}", {"hits": len(hits)})
        await s.commit()
        return {"records": hits, "total_chunks": len(rows)}


# ---------- 批量导出（登记制：不再逐单审批，每次导出直接下载并全量留痕）----------
class ExportIn(BaseModel):
    doc_ids: list[int]


def _zip_docs(docs: dict[int, tuple[str, str]]) -> bytes:
    """doc_id -> (标题, 正文文本)，每文档一个 txt 打包 zip。"""
    import io as _io
    import re as _re
    import zipfile as _zf
    buf = _io.BytesIO()
    used: dict[str, int] = {}
    with _zf.ZipFile(buf, "w", _zf.ZIP_DEFLATED) as z:
        for did, (title, text) in docs.items():
            safe = _re.sub(r"[^\w\u4e00-\u9fff.-]", "_", title)[:60] or f"doc{did}"
            n = used.get(safe, 0)
            used[safe] = n + 1
            name = f"{safe}.txt" if n == 0 else f"{safe}({n}).txt"
            z.writestr(name, f"{title}\n\n{text}\n\n— 瀚海明微导出 · 已审计 —\n")
    return buf.getvalue()


async def _exportable_docs(s: AsyncSession, doc_ids: list[int],
                           u: User) -> dict[int, tuple[str, str]]:
    """取可见库中的文档正文；越权直接 403（不部分导出）。"""
    vis = await _visible_ids(s, u)
    rows = (await s.execute(
        select(Document, Chunk).join(Chunk, Chunk.doc_id == Document.id)
        .where(Document.id.in_(doc_ids), Document.status == "active")
        .order_by(Chunk.chunk_no))).all()
    grouped: dict[int, tuple[str, list[str]]] = {}
    for d, c in rows:
        if d.kb_id not in vis:
            raise HTTPException(403, f"「{d.title}」超出您的可见范围，无法导出")
        t, txt = grouped.setdefault(d.id, (d.title, []))
        txt.append(c.content)
    if not grouped:
        raise HTTPException(404, "未找到可导出的文档")
    return {k: (v[0], "\n\n".join(v[1])) for k, v in grouped.items()}


def _zip_response(data: bytes) -> StreamingResponse:
    return StreamingResponse(iter([data]), media_type="application/zip",
                             headers={"Content-Disposition":
                                      'attachment; filename="hanhai-export.zip"'})


@router.post("/kb/export")
async def kb_export(b: ExportIn, u=Depends(current_user)):
    """导出（登记制）：校验可见性 → 直接打包下载 → 写审计（保密员可在审计中心回查）。"""
    doc_ids = list(dict.fromkeys(b.doc_ids))
    if not doc_ids:
        raise HTTPException(400, "请先选择要导出的条目")
    if len(doc_ids) > 100:
        raise HTTPException(400, f"一次最多导出 100 条（已选 {len(doc_ids)} 条），请分批")
    async with async_session() as s:
        docs = await _exportable_docs(s, doc_ids, u)
        data = _zip_docs(docs)
        await audit_write(s, u.username, "export",
                          f"{len(docs)} 份（登记制 · 已直接下载）",
                          {"docs": [t for t, _ in docs.values()]})
        await s.commit()
        return _zip_response(data)


@router.get("/kb/exports")
async def my_exports(u=Depends(current_user)):
    """导出记录（登记制）：从审计链回读本人最近的导出留痕。"""
    async with async_session() as s:
        rows = (await s.execute(
            select(AuditLog).where(AuditLog.user == u.username,
                                   AuditLog.action == "export")
            .order_by(AuditLog.id.desc()).limit(20))).scalars().all()
        return [{"ts": r.ts, "obj": r.object} for r in rows]
