"""知识库与检索：库可见性由「所有权 + 好友共享 + 团队授权 + 发布状态」决定
（D80 起生产 PG 走 pgvector SQL 向量腿，SQLite 回落内存伪向量余弦）。

可见性规则（与 social.py 的共享/发布状态机、admin.py 的团队授权联动）：
  - global/dept 且 published：全员可见
  - personal：本人可见（任何发布状态）；组织发布通过后组织成员可见
  - 共享（KbShare）：被共享好友可见（只读）
  - 团队授权（KbGrant）：授权团队全员可见；can_edit 团队可维护内容
写入权限：待审中全员只读；owner 私有库可写（已发布需先撤回）；被授权编辑的团队可维护。
"""
import asyncio
import base64
import datetime as dt
import os
import re

import numpy as np
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from ..auth import require_menu
from ..db import (AuditLog, Chunk, Document, IS_PG, KbGrant, KbIngestJob, KbShare,
                  KbSpace, Notification, Team, User, async_session)
from ..seed import pseudo_vec
# D73：文本三件套已转正迁出 textproc，私有名别名过渡（下次动 kb 顺手转正调用点）
from ..textproc import (KB_CHUNK_OVERLAP, KB_CHUNK_SIZE,
                        content_sig,
                        extract_text_detail as _extract_text_detail,
                        has_markers, indexed_text, split_marked,
                        split_chunks as _split_chunks,
                        unsupported_reason as _unsupported_reason)
from .. import kbparse, lexindex
from ..audit import write as audit_write, write_quiet as audit_quiet
# A7：检索管线与可见性迁出至 retrieval，embedding 客户端迁出至 embedding；
# 本文件只保留入库/导出/库管理端点。私有名保留给既有调用点（tools/*、sched）
from ..embedding import (_PGVEC_DIM, _embed_texts, query_vecs_for)
from ..retrieval import (RetrQuery, _my_team_ids, _rank, _visible_ids, retrieve,
                         visible_kbs)

router = APIRouter(prefix="/api", tags=["kb"])

# 批量入库支持的文件类型——单一来源在 textproc（PDF / Word 含 97-2003 老格式 / Excel / PPT /
# ODF / 图片 / 网页 / 文本 / 邮件 / 图纸 / zip）。前端选择框镜像同一张表（portal/src/upload.js），
# 前后端扩展名清单由 tests/upload_formats_e2e.py 校验一致
from ..textproc import KB_EXTS as BATCH_EXTS
BATCH_MAX_BYTES = 10 * 1024 * 1024
# D108 zip 递归入库限制：防压缩炸弹/路径穿越/无界展开
ZIP_MAX_FILES = 100          # 单包成员数上限（含嵌套展开累计）
ZIP_MAX_TOTAL = 50 * 1024 * 1024   # 解压后总字节上限
ZIP_MAX_DEPTH = 2            # 嵌套 zip 层数上限


async def embed_chunks(space_model: str, chunks: list[str],
                       info: dict | None = None) -> list[str]:
    """入库向量化：库配了可用 embedding 模型 → 真向量整批；否则伪向量。

    info（可选）回填 mode：real=真向量；pseudo=库未配模型（词袋伪向量，预期行为）；
    fallback=库配了模型但调用失败/超时，暂以伪向量入库——此前这一降级完全静默
    （大文档必超时，用户与运维都无从得知），调用方应向用户明示并支持事后「重解析」。"""
    if space_model and chunks:
        tv, err = await _embed_texts(space_model, chunks, breaker=True)
        if tv is not None and len(tv) == len(chunks):
            if info is not None:
                info.update(mode="real", error="")
            return tv
        if info is not None:
            info.update(mode="fallback", error=err)
    elif info is not None:
        info.update(mode="pseudo", error="")
    return [pseudo_vec(c) for c in chunks]


async def _sync_vec(s: AsyncSession, chunks: list) -> None:
    """D80 pgvector 写入同步：新入库 chunk 的 embedding（base64 float32）回填到
    chunks.vec——向量字面量 + CAST(:v AS vector)，与 pg_vectorize.py 同口径。
    仅 IS_PG 时执行（SQLite 无 vec 列直接 return）；逐条 UPDATE（量小可接受）。
    调用前须已 flush（chunk 拿到 id）。维度异构（伪向量 2048）或 vec 列/扩展
    尚未就绪时跳过该条、不阻断入库——留 NULL 的行由 pg_vectorize.py 断点续跑兜底。"""
    if not IS_PG:
        return
    for ch in chunks:
        if not ch.id or not ch.embedding:
            continue
        try:
            v = np.frombuffer(base64.b64decode(ch.embedding), dtype=np.float32)
            if len(v) != _PGVEC_DIM:
                continue
            lit = "[" + ",".join(f"{x:.6g}" for x in v.tolist()) + "]"
            await s.execute(
                text("UPDATE chunks SET vec = CAST(:v AS vector) WHERE id = :i"),
                {"v": lit, "i": ch.id})
        except Exception:
            continue


# ---------- D157 结构化入库：版面解析 → 带上下文行的切片（四处入库同一口径） ----------

_CHARS = re.compile(r"[\u3400-\u9fffA-Za-z0-9]")


def _n_chars(s: str) -> int:
    """实质字数（汉字 / 字母 / 数字）：比较两份解析结果时用，空白与标点不算。"""
    return len(_CHARS.findall(s or ""))


def _parse_summary(info: dict | None) -> dict:
    """落进 Document.meta["parse"] 的摘要：解析后端、表格数、标题数；回落时记原因。"""
    info = info or {}
    if info.get("skip"):
        return {"skip": info["skip"], "why": str(info.get("why", ""))[:120]}
    out = {"backend": info.get("backend", ""), "tables": int(info.get("tables", 0)),
           "headings": int(info.get("headings", 0)), "pages": int(info.get("pages", 0))}
    if info.get("partial"):                 # D161：扫描件没识别完（张数 / 时长封顶）——前端据此标「部分识别」
        out["partial"] = {"done": int(info["partial"].get("done", 0)), "total": int(info["partial"].get("total", 0))}
    return out


def _is_structured(meta: dict | None) -> bool:
    """这篇文档的正文是不是带标记的结构化正文（版面解析过）：重解析 / 按库重建时据此选切块口径。"""
    p = (meta or {}).get("parse") if isinstance(meta, dict) else None
    return bool(isinstance(p, dict) and not p.get("skip"))


def _split_for_kb(content: str, title: str, structured: bool,
                  size: int = KB_CHUNK_SIZE) -> list[tuple[str, str]]:
    """知识库入库 / 重切的切片 (正文, 上下文行)：结构化文档走结构化切块并带上下文行；
    其余（粘贴的文本、Excel、扫描件）走原切块，上下文行为空、切片一个字不变。"""
    if structured and has_markers(content):
        return [(p.content, p.ctx) for p in split_marked(content, size, KB_CHUNK_OVERLAP, title)]
    return [(c, "") for c in _split_chunks(content, size, KB_CHUNK_OVERLAP)]


async def _build_chunks(doc_id: int, content: str, title: str, structured: bool,
                        embed_model: str, size: int = KB_CHUNK_SIZE) -> tuple[list[Chunk], dict]:
    """切块 → 向量化 → Chunk 行。向量化的输入是「上下文行 + 正文」（标题与章节参与语义），
    正文列保持干净。返回 (切片行, 向量化信息)；调用方 flush 后再 _sync_vec / lexindex.add。"""
    pairs = _split_for_kb(content, title, structured, size)
    einfo: dict = {}
    embs = await embed_chunks(embed_model, [indexed_text(c, t) for t, c in pairs], einfo)
    return [Chunk(doc_id=doc_id, chunk_no=i, content=t, ctx=c, page_no=i, embedding=embs[i - 1])
            for i, (t, c) in enumerate(pairs, 1)], einfo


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
async def spaces(u: User = Depends(require_menu("kb", "roleperm"))):
    """库清单。闸门 2026-12-03 收窄为「知识库」菜单：此前还认 chat / bid / research / sched / org，其中 org / sched 是
    业务预设角色的恒有菜单（config.FIXED_BUSINESS_MENUS）——保密员把知识库、对话菜单都关掉后，库名照样列得出来。
    roleperm 是保密管理员专有的治理菜单（不入可分配池、制度锁定）：它没有业务菜单，但「组织与团队」页给团队授权前
    要在这里选库（授权即监督），所以带它放行。关掉知识库菜单后，对话 / 定时任务 / 智能任务 / 标书 / 科研页的选库下拉
    拿到 403——没有知识库菜单的人本就不该用库，这几个页面都已按「拉不到就没有下拉」处理。"""
    async with async_session() as s:
        kbs = await visible_kbs(s, u)
        shared = {r.kb_id for r in (await s.execute(
            select(KbShare).where(KbShare.to_user == u.username))).scalars().all()}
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
                    u: User = Depends(require_menu("kb"))):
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
    chunk_size: int = Field(700, ge=100, le=8000)   # 分块字符数（D152 起 700，相邻块重叠 50；防负值/0 逐段碎切）


@router.post("/kb/documents")
async def add_document(body: DocIn, u: User = Depends(require_menu("kb"))):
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
            lines = [ln for ln in body.content.splitlines() if ln.strip()]
            chunks = [", ".join(lines)] if lines else []
        else:
            chunks = None                       # 正文：走统一切块（D157；粘贴的文本不做版面解析）
        if chunks is None:
            new_chunks, _ei = await _build_chunks(doc.id, body.content, body.title, False,
                                                  kb.embed_model or "", body.chunk_size)
        else:
            embs = await embed_chunks(kb.embed_model or "", chunks)
            new_chunks = [Chunk(doc_id=doc.id, chunk_no=i, content=c, page_no=i, embedding=embs[i - 1])
                          for i, c in enumerate(chunks, 1)]
        for nc in new_chunks:
            s.add(nc)
        await s.flush()                  # flush 后 chunk 才有 id，_sync_vec 才能回填 vec
        await _sync_vec(s, new_chunks)
        await lexindex.add(s, new_chunks)   # D152 词法倒排
        await audit_write(s, u.username, "kb_upload",
                          f"doc={doc.title}", {"kb": kb.name,
                                               "kind": body.kind, "chunks": len(new_chunks)})
        await s.commit()
        return {"id": doc.id, "title": doc.title, "kind": body.kind, "chunks": len(new_chunks)}


_IMG_EXTS = (".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff")


async def _vl_enrich(path: str, name: str, username: str) -> str:
    """D108：图片/图纸 VL 富提取（结构化：图纸类型/标题栏/技术要求/明细表）。
    无 vision 端点或失败返回空（调用方保留 OCR 结果，D33 路径不动）。"""
    from ..llm_client import vision_describe
    desc = await vision_describe(
        "", path,
        "这是一张图片或工程图纸。请提取：1)图纸类型与名称（装配图/电路图/流程图/"
        "示意图/照片等）；2)标题栏信息（图号/名称/比例/材料/日期/设计单位）；"
        "3)技术要求或图内文字说明；4)明细表/表格内容（逐行）。逐项列出，没有的项跳过。",
        username=username)
    return f"【图纸识别】\n{desc.strip()}" if desc and desc.strip() else ""


def _zip_member_name(info) -> str:
    """zip 成员名：没打 UTF-8 标志的，按原始字节还原——国产压缩工具（WPS/360/WinRAR
    中文版）默认写 GBK 文件名，Python 会误按 cp437 解成乱码，入库后标题全是「ÖÆ¶È」。"""
    if info.flag_bits & 0x800:
        return info.filename
    raw = info.filename.encode("cp437", "replace")
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return info.filename


async def _ingest_bytes(s, kb, name: str, data: bytes, results: list, new_chunks: list,
                        deep: bool, username: str, depth: int = 0,
                        zip_state: dict | None = None) -> None:
    """单文件（bytes）入库：类型/大小检查 → 提取（deep 时图片 VL+OCR 合并）→
    分块嵌入。zip 在此展开（D108）：成员递归走同一链路（zip-slip/层数/大小/
    数量四重限制）。部分失败不影响其余（错误入 results 不抛）。"""
    import tempfile as _tf
    zs = zip_state if zip_state is not None else {"files": 0, "total": 0}
    low = name.lower()
    if not low.endswith(BATCH_EXTS):
        results.append({"filename": name, "ok": False, "error": _unsupported_reason(name, zip_ok=True)})
        return
    if len(data) > BATCH_MAX_BYTES:
        results.append({"filename": name, "ok": False, "error": "超过 10MB"})
        return
    if low.endswith(".zip"):
        # D108 zip 递归入库：解包成员逐个入库（嵌套 ≤ZIP_MAX_DEPTH 层）
        import io as _io
        import zipfile as _zf
        if depth >= ZIP_MAX_DEPTH:
            results.append({"filename": name, "ok": False, "error": "zip 嵌套过深"})
            return
        try:
            with _zf.ZipFile(_io.BytesIO(data)) as z:
                members = [i for i in z.infolist() if not i.is_dir()]
                if zs["files"] + len(members) > ZIP_MAX_FILES:
                    results.append({"filename": name, "ok": False,
                                    "error": f"zip 成员总数超 {ZIP_MAX_FILES}"})
                    return
                zs["files"] += len(members)
                skipped: list[str] = []        # 包内不是文档的成员（exe/字体/快捷方式…）：不入库但要告知
                for info in members:
                    raw = _zip_member_name(info)
                    mname = os.path.basename(raw.replace("\\", "/"))
                    # zip-slip 防护：规范化后必须相对路径且不含 ..
                    full = os.path.normpath(raw.replace("\\", "/"))
                    if full.startswith(("..", "/", "\\")) or ".." in full.split("/"):
                        results.append({"filename": mname, "ok": False,
                                        "error": "非法路径（zip-slip 拦截）"})
                        continue
                    if info.file_size > BATCH_MAX_BYTES:
                        results.append({"filename": mname, "ok": False,
                                        "error": "成员超过 10MB"})
                        continue
                    zs["total"] += info.file_size
                    if zs["total"] > ZIP_MAX_TOTAL:
                        results.append({"filename": mname, "ok": False,
                                        "error": "zip 解压总量超限"})
                        return
                    if not mname.lower().endswith(BATCH_EXTS):
                        skipped.append(mname)
                        continue
                    await _ingest_bytes(s, kb, mname or "（无名成员）",
                                        z.read(info), results, new_chunks,
                                        deep, username, depth + 1, zs)
                if skipped:
                    results.append({"filename": name, "ok": False, "skipped": skipped,
                                    "error": f"包内 {len(skipped)} 个成员不是可解析的文档，已跳过："
                                             + "、".join(skipped[:5]) + ("…" if len(skipped) > 5 else "")})
                return
        except _zf.BadZipFile:
            results.append({"filename": name, "ok": False, "error": "zip 包损坏"})
            return
    tmp = _tf.NamedTemporaryFile(delete=False, suffix=os.path.splitext(name)[1])
    try:
        tmp.write(data)
        tmp.close()
        # 先解析后入库：文本提取/OCR 是 CPU 密集的同步调用，放线程池，否则整段卡住事件循环
        # （开发规范 §3 async 纪律；一批 PDF 入库期间全站请求与对话流都会冻结）。
        # 读不出来时带原因返回，逐文件告知用户（扫描件/加密/损坏各说各的）
        content, why = await asyncio.to_thread(_extract_text_detail, tmp.name, name)
        # D157：知识库入库对 PDF / Word 多做一遍版面解析（表格还原、标题层级、页码 → 带上下文行的切片）。
        # 不用它的情况：解析不出 / 超页数或超时；纯文字层里带文字识别或图纸识别结果的（那部分内容不在版面里，
        # 用版面解析会丢）；实质字数不到纯文字层的七成。对话附件不走这条——附件原文要原样给模型 / 重新出稿。
        parse: dict = {}
        if content.strip() and "【图片" not in content and "【图纸识别】" not in content:
            s_text, s_info = await asyncio.to_thread(kbparse.extract_structured, tmp.name, data)
            if s_text and _n_chars(s_text) >= _n_chars(content) * 0.7:
                content, parse = s_text, s_info
            elif s_info.get("skip") in ("limit", "error"):
                parse = s_info
        # D108 deep：图片/图纸 VL 富提取与 OCR 合并（图纸语义：标题栏/明细表）
        if deep and low.endswith(_IMG_EXTS):
            vl = await _vl_enrich(tmp.name, name, username)
            if vl:
                content = f"{vl}\n\n{content}".strip()
    finally:
        os.unlink(tmp.name)
    if not content.strip():
        results.append({"filename": name, "ok": False,
                        "error": f"未能提取到文本：{why}" if why else "未能提取到文本"})
        return
    title = os.path.splitext(name)[0][:120] or name[:120]
    doc = Document(kb_id=kb.id, title=title, version=1, enabled=True,
                   updated_at=dt.datetime.now().strftime("%Y-%m-%d"),
                   kind="doc", meta={"filename": name, **({"parse": _parse_summary(parse)} if parse else {})})
    s.add(doc)
    await s.flush()
    new_rows, _einfo = await _build_chunks(doc.id, content, title, _is_structured(doc.meta),
                                           kb.embed_model or "")
    new_chunks.extend(new_rows)
    for nc in new_rows:
        s.add(nc)
    # 入库后的提醒：向量化降级（库配了真向量模型但本次调用失败/超时，暂以伪向量入库）；
    # 扫描件没识别完（D161：超过张数 / 时长上限，正文开头有同样的声明）
    _warns = (["向量化端点超时或不可用，已暂以词袋伪向量入库（语义检索质量下降）；请稍后对该条目「重解析」换成真向量"]
              if _einfo.get("mode") == "fallback" else [])
    if parse.get("partial"):
        _warns.append(f"扫描件只识别了前 {parse['partial']['done']} 页（共 {parse['partial']['total']} 页），"
                      "其余页未识别；请拆分成几个文件分次上传")
    results.append({"filename": name, "ok": True, "title": title,
                    "doc_id": doc.id, "chunks": len(new_rows),
                    **({"parse": {"tables": parse.get("tables", 0), "headings": parse.get("headings", 0)}}
                       if _is_structured(doc.meta) else {}),
                    **({"warn": "；".join(_warns)} if _warns else {})})


async def _run_ingest_job(job_id: int, kb_id: int, username: str,
                          tmpdir: str, items: list) -> None:
    """D109：deep 批量入库后台执行——逐文件短事务（VL 期间不持库锁），每文件
    更新进度；完成站内通知。tmpdir 用毕即删。"""
    import shutil as _sh
    from ..audit import write_bg as _awb
    try:
        results = []
        for i, (name, fpath) in enumerate(items):
            with open(fpath, "rb") as f:
                data = f.read()
            batch_res: list = []
            batch_chunks: list = []
            async with async_session() as s:
                kb = await s.get(KbSpace, kb_id)
                if kb is None:
                    raise RuntimeError("目标知识库已不存在")
                await _ingest_bytes(s, kb, name, data, batch_res, batch_chunks,
                                    True, username)
                await s.flush()
                await _sync_vec(s, batch_chunks)
                await s.commit()
            ok = sum(1 for r in batch_res if r.get("ok"))
            results += batch_res
            async with async_session() as s:
                job = await s.get(KbIngestJob, job_id)
                job.done += 1
                job.failed += (0 if ok else 1)
                job.results = results
                await s.commit()
        async with async_session() as s:
            job = await s.get(KbIngestJob, job_id)
            job.status, job.finished_at = "done", dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            await s.commit()
        ok_n = sum(1 for r in results if r.get("ok"))
        async with async_session() as s:
            s.add(Notification(username=username,
                               title=f"深度入库完成：{ok_n}/{len(items)} 个文件",
                               body=f"任务 #{job_id}（图纸视觉解析）",
                               ts=dt.datetime.now().strftime("%m-%d %H:%M")))
            await s.commit()
        await _awb(username, "kb_upload_deep_done", f"job#{job_id} {ok_n}/{len(items)}")
    except Exception as e:
        async with async_session() as s:
            job = await s.get(KbIngestJob, job_id)
            if job:
                job.status, job.finished_at = "done", dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                job.results = job.results + [{"filename": "?", "ok": False,
                                              "error": f"任务中断：{str(e)[:120]}"}]
                await s.commit()
    finally:
        _sh.rmtree(tmpdir, ignore_errors=True)


@router.post("/kb/documents/batch")
async def add_documents_batch(kb_id: int = Form(...),
                              files: list[UploadFile] = File(...),
                              deep: bool = Form(False),
                              u: User = Depends(require_menu("kb"))):
    """一次入库多个文件（pdf/docx/txt/md/csv/json/pptx/tif/eml/dxf/zip…）：自动
    分块、逐文件返回结果。zip 自动解包递归入库（D108）；deep=图片走 VL 图纸
    富提取+OCR 合并。**D109：deep 且图片>3 张自动转异步任务**（VL 10-30s/张
    超出同步承受）——返回 {async: true, job_id}，GET /kb/ingest/{job_id} 查
    进度，完成站内通知；文本/OCR 快路径仍同步（实测 50×txt=1s）。"""
    from .. import bgtask as _bg
    async with async_session() as s:
        kb = await s.get(KbSpace, kb_id)
        if not kb:
            raise HTTPException(404, "目标知识库不存在")
        if kb.id not in await _visible_ids(s, u):
            raise HTTPException(403, "目标知识库对您不可见")
        await _writable_check(s, u, kb)
        # D109 异步分流：deep 且图片类文件 >3
        if deep:
            imgs = [f for f in files if (f.filename or "").lower().endswith(_IMG_EXTS)]
            if len(imgs) > 3:
                import tempfile as _tf
                tmpdir = _tf.mkdtemp(prefix="hh_ingest_")
                items = []
                for f in files[:50]:
                    name = os.path.basename(f.filename or "")
                    p = os.path.join(tmpdir, f"{len(items)}_" + (name or "f"))
                    with open(p, "wb") as out:
                        out.write(await f.read(BATCH_MAX_BYTES + 1))   # D147 / HH-08：带上限读，超限的由 _ingest_bytes 判「超过 10MB」
                    items.append((name, p))
                job = KbIngestJob(kb_id=kb.id, username=u.username, total=len(items),
                                  status="running", results=[],
                                  created_at=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                s.add(job)
                await s.flush()
                jid = job.id
                await audit_write(s, u.username, "kb_upload_deep_async",
                                  f"kb={kb.name} job#{jid} {len(items)} 个文件")
                await s.commit()
                _bg.spawn(_run_ingest_job(jid, kb.id, u.username, tmpdir, items))
                return {"async": True, "job_id": jid, "total": len(items)}
        results, new_chunks, ok_count = [], [], 0
        zs = {"files": 0, "total": 0}
        for f in files[:50]:                      # 单次最多 50 个文件
            name = os.path.basename(f.filename or "")
            await _ingest_bytes(s, kb, name, await f.read(BATCH_MAX_BYTES + 1), results,   # D147 / HH-08：带上限读
                                new_chunks, deep, u.username, 0, zs)
            ok_count = sum(1 for r in results if r.get("ok"))
        if ok_count:
            await s.flush()              # flush 后 chunk 才有 id，_sync_vec 才能回填 vec
            await _sync_vec(s, new_chunks)
            await lexindex.add(s, new_chunks)   # D152 词法倒排
            await audit_write(s, u.username, "kb_upload_batch",
                              f"kb={kb.name} {ok_count} 个文件",
                              {"files": [r["filename"] for r in results if r["ok"]],
                               **({"deep": True} if deep else {})})
            await s.commit()
        return {"count": ok_count, "total": len(files), "results": results}


@router.get("/kb/ingest/{job_id}")
async def ingest_job_status(job_id: int, u: User = Depends(require_menu("kb"))):
    """D109：deep 异步入库任务进度（本人可见；done+failed=已完成文件数）。"""
    async with async_session() as s:
        job = await s.get(KbIngestJob, job_id)
        if not job or job.username != u.username:
            raise HTTPException(404, "任务不存在")
        return {"id": job.id, "kb_id": job.kb_id, "total": job.total,
                "done": job.done, "failed": job.failed, "status": job.status,
                "results": job.results[-10:],          # 尾部 10 条防大响应
                "created_at": job.created_at, "finished_at": job.finished_at}


@router.post("/kb/documents/{doc_id}/toword")
async def doc_toword(doc_id: int, u: User = Depends(require_menu("kb"))):
    """条目正文 → 可编辑 Word（文本版 docx，从已解析切片生成，版式/图片不还原；库管理者可用）。"""
    from docx import Document as Docx
    from fastapi.responses import Response
    from urllib.parse import quote
    import io as _io
    async with async_session() as s:
        d, kb = await _manageable(s, u, doc_id)
        # 只取正文：不把每个切片的向量大字段（数千字符 base64）一并载入内存
        chunks = (await s.execute(
            select(Chunk).where(Chunk.doc_id == doc_id)
            .order_by(Chunk.chunk_no).options(load_only(Chunk.content)))).scalars().all()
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
async def doc_chunks(doc_id: int, u: User = Depends(require_menu("kb"))):
    """切片预览：库可见即返回整篇正文——等价于导出全文，所以按导出口径留审计（谁、哪份文档、
    返回了多少切片 / 多少字）。看不到的也留痕：记一条拒绝审计，然后照旧 404 / 403
    （404 = 条目不存在或已删除，403 = 条目在但所在库不可见；沿用既有口径，对外行为不变）。
    审计走容错写：写失败不影响这次响应，只记 warning。
    动作名不用 export：/kb/exports 的「导出记录」按 action == "export" 回读，预览记成 export
    会把点开过的每个条目都塞进导出记录。"""
    async def _refuse(s: AsyncSession, status: int, msg: str, title: str = "", kb_id: int = 0) -> None:
        kb = await s.get(KbSpace, kb_id) if kb_id else None
        await audit_quiet(u.username, "kb_doc_preview_denied",
                          f"doc#{doc_id}" + (f" {title[:40]}" if title else ""),
                          {"status": status, "reason": msg,
                           **({"kb_id": kb_id, "kb": kb.name} if kb else {})})
        raise HTTPException(status, msg)

    async with async_session() as s:
        d = await s.get(Document, doc_id)
        if not d or d.status != "active":          # 已删除的条目对外同样是 404，审计里带上它是哪一条
            await _refuse(s, 404, "文档不存在", d.title if d else "", d.kb_id if d else 0)
        if d.kb_id not in await _visible_ids(s, u):
            await _refuse(s, 403, "该文档所在知识库对您不可见", d.title, d.kb_id)
        rows = (await s.execute(
            select(Chunk.content).where(Chunk.doc_id == doc_id)
            .order_by(Chunk.chunk_no))).scalars().all()     # 只取正文列，不载入向量大字段
        kb = await s.get(KbSpace, d.kb_id)
        title, kb_name = d.title, (kb.name if kb else "")
    await audit_quiet(u.username, "kb_doc_preview", f"doc={title}",
                      {"kb": kb_name, "chunks": len(rows), "chars": sum(len(c) for c in rows), "doc_id": doc_id})
    return list(rows)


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
async def delete_document(doc_id: int, u: User = Depends(require_menu("kb"))):
    """删除库内条目：管理行为不读内容，留审计即可。"""
    async with async_session() as s:
        d, kb = await _manageable(s, u, doc_id)
        # 切片批量删除（原为逐个加载再逐条 DELETE，且每个切片都带着向量字段载入）
        await s.execute(delete(Chunk).where(Chunk.doc_id == doc_id)
                        .execution_options(synchronize_session=False))
        d.status = "deleted"
        await audit_write(s, u.username, "kb_doc_delete",
                          f"doc={d.title}", {"kb": kb.name})
        await s.commit()
        return {"ok": True}


class ToggleIn(BaseModel):
    enabled: bool


@router.post("/kb/documents/{doc_id}/toggle")
async def toggle_document(doc_id: int, b: ToggleIn, u: User = Depends(require_menu("kb"))):
    """停用/启用条目（DAP 运维动作）：停用后不再被检索，但条目与审计链保留。"""
    async with async_session() as s:
        d, kb = await _manageable(s, u, doc_id)
        d.enabled = b.enabled
        await audit_write(s, u.username, "kb_doc_enable" if b.enabled else "kb_doc_disable",
                          f"doc={d.title}", {"kb": kb.name})
        await s.commit()
        return {"ok": True, "enabled": d.enabled}


@router.post("/kb/documents/{doc_id}/reparse")
async def reparse_document(doc_id: int, u: User = Depends(require_menu("kb"))):
    """重新解析：按现算法规整切片并重建向量（算法升级/切片过碎时使用）。"""
    async with async_session() as s:
        d, kb = await _manageable(s, u, doc_id)
        old = (await s.execute(
            select(Chunk.content).where(Chunk.doc_id == doc_id)
            .order_by(Chunk.chunk_no))).scalars().all()     # 只取正文列
        # D152 起切片带 50 字重叠：拼回正文要先去掉上一轮的重叠（与按库重建同一条路），否则重叠的字被算两遍
        content = _join_chunk_contents(old)
        if not content.strip():
            raise HTTPException(400, "该条目没有已解析正文，无法重解析（链接/空文本）")
        # 旧切片批量删除（原为逐个加载再逐条 DELETE）
        await s.execute(delete(Chunk).where(Chunk.doc_id == doc_id)
                        .execution_options(synchronize_session=False))
        # D157：版面解析过的文档按结构化口径重切（标题路径 / 表格行组），其余照旧
        new_chunks, _einfo = await _build_chunks(d.id, content, d.title, _is_structured(d.meta),
                                                 kb.embed_model or "")
        for nc in new_chunks:
            s.add(nc)
        await s.flush()                  # flush 后 chunk 才有 id，_sync_vec 才能回填 vec
        await _sync_vec(s, new_chunks)
        await lexindex.add(s, new_chunks)   # D152 词法倒排
        d.version = (d.version or 1) + 1
        d.updated_at = dt.datetime.now().strftime("%Y-%m-%d")
        await audit_write(s, u.username, "kb_doc_reparse",
                          f"doc={d.title}", {"kb": kb.name, "chunks": len(new_chunks)})
        await s.commit()
        return {"ok": True, "chunks": len(new_chunks), "version": d.version,
                "embed": _einfo.get("mode")}   # real=真向量 / fallback=向量化失败暂用伪向量


# ---------- D152：按库重建切片索引（切片算法升级后，把已有文档按新算法重切 + 重新向量化） ----------

_reindex_running: set[int] = set()     # 进程内：正在重建的库——同一时间只跑一个库（向量化引擎是全平台共用的）


def _join_chunk_contents(old: list[str]) -> str:
    """把一篇文档现有的切片拼回正文：相邻切片若带重叠（上一轮按 D152 重建过），去掉下一片开头的重叠，
    否则重叠的字会在再次重切时被算两遍。"""
    old = [c for c in (old or []) if c]
    if not old:
        return ""
    out = old[0]
    for c in old[1:]:
        parts = c.split("\n", 1)
        if len(parts) == 2 and out.endswith(parts[0].strip()):
            out = out + "\n" + parts[1]
        else:
            out = out + "\n\n" + c
    return out


@router.post("/kb/spaces/{kb_id}/reindex")
async def reindex_kb(kb_id: int, u: User = Depends(require_menu("kb"))):
    """按现算法重建本库全部文档的切片与向量（后台任务；进度 GET 同一路径）。只对可写库；一次只跑一个库。
    会占用向量化引擎，建议在空闲时段发起。"""
    from .. import bgtask as _bg
    async with async_session() as s:
        kb = await s.get(KbSpace, kb_id)
        if not kb:
            raise HTTPException(404, "知识库不存在")
        if kb.id not in await _visible_ids(s, u):
            raise HTTPException(403, "该知识库对您不可见")
        await _writable_check(s, u, kb)
        if _reindex_running:
            raise HTTPException(409, f"知识库 #{sorted(_reindex_running)[0]} 正在重建切片索引，等它结束再试",
                                headers={"Retry-After": "60"})
        n_docs = (await s.execute(
            select(func.count()).select_from(Document).where(
                Document.kb_id == kb_id, Document.status == "active", Document.kind != "link"))).scalar() or 0
        if not n_docs:
            raise HTTPException(400, "本库没有可重建的文档")
        job = KbIngestJob(kb_id=kb_id, username=u.username, total=n_docs, status="running", results=[],
                          kind="reindex", created_at=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        s.add(job)
        await s.flush()
        jid = job.id
        await audit_write(s, u.username, "kb_reindex", f"kb={kb.name} job#{jid} {n_docs} 篇",
                          {"chunk_size": KB_CHUNK_SIZE, "overlap": KB_CHUNK_OVERLAP})
        await s.commit()
    _reindex_running.add(kb_id)
    _bg.spawn(_run_reindex_job(jid, kb_id, u.username))
    return {"job_id": jid, "total": n_docs}


@router.get("/kb/spaces/{kb_id}/reindex")
async def reindex_kb_status(kb_id: int, u: User = Depends(require_menu("kb"))):
    """本库最近一次重建的进度（对本库可见的人；没有则空对象）。"""
    async with async_session() as s:
        if kb_id not in await _visible_ids(s, u):
            raise HTTPException(403, "该知识库对您不可见")
        job = (await s.execute(
            select(KbIngestJob).where(KbIngestJob.kb_id == kb_id, KbIngestJob.kind == "reindex")
            .order_by(KbIngestJob.id.desc()).limit(1))).scalars().first()
        if not job:
            return {}
        return {"id": job.id, "kb_id": job.kb_id, "total": job.total, "done": job.done, "failed": job.failed,
                "status": job.status, "by": job.username if job.username == u.username else "",
                "results": job.results[-10:], "created_at": job.created_at, "finished_at": job.finished_at,
                "chunk_size": KB_CHUNK_SIZE, "overlap": KB_CHUNK_OVERLAP}


async def _run_reindex_job(job_id: int, kb_id: int, username: str) -> None:
    """逐篇重切 + 重新向量化；每篇一个事务（中途失败只影响那一篇），服务重启由启动回收标记中断。"""
    from ..audit import write_bg as _awb
    kb_name = ""
    try:
        while True:
            async with async_session() as s:
                job = await s.get(KbIngestJob, job_id)
                if not job or job.status != "running":
                    break
                kb = await s.get(KbSpace, kb_id)
                if kb is None:
                    raise RuntimeError("目标知识库已不存在")
                kb_name = kb.name
                d = (await s.execute(
                    select(Document).where(Document.kb_id == kb_id, Document.status == "active",
                                           Document.kind != "link")
                    .order_by(Document.id).offset(job.done + job.failed).limit(1))).scalars().first()
                if d is None:
                    break
                old = (await s.execute(
                    select(Chunk.content).where(Chunk.doc_id == d.id).order_by(Chunk.chunk_no))).scalars().all()
                content = _join_chunk_contents(list(old))
                if not content.strip():
                    job.failed += 1
                    job.results = (list(job.results or []) + [{"doc": d.title, "ok": False, "error": "没有已解析正文"}])[-50:]
                    await s.commit()
                    continue
                await s.execute(delete(Chunk).where(Chunk.doc_id == d.id)
                                .execution_options(synchronize_session=False))
                new_chunks, _einfo = await _build_chunks(d.id, content, d.title, _is_structured(d.meta),
                                                         kb.embed_model or "")
                for nc in new_chunks:
                    s.add(nc)
                await s.flush()
                await _sync_vec(s, new_chunks)
                await lexindex.add(s, new_chunks)   # D152 词法倒排
                d.version = (d.version or 1) + 1
                d.updated_at = dt.datetime.now().strftime("%Y-%m-%d")
                job.done += 1
                job.results = (list(job.results or []) + [
                    {"doc": d.title, "ok": True, "chunks": len(new_chunks), "before": len(old),
                     "embed": _einfo.get("mode") or "pseudo"}])[-50:]
                await s.commit()
        async with async_session() as s:
            job = await s.get(KbIngestJob, job_id)
            if job:
                job.status, job.finished_at = "done", dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                await s.commit()
                ok_n, bad_n = job.done, job.failed
                fallback = sum(1 for r in (job.results or []) if r.get("embed") == "fallback")
                s.add(Notification(username=username,
                                   title=f"切片索引重建完成：{ok_n}/{job.total} 篇" + (f"（{bad_n} 篇失败）" if bad_n else ""),
                                   body=f"知识库「{kb_name}」" + (f"，{fallback} 篇向量化失败暂用伪向量，可稍后对单篇「重新解析」" if fallback else ""),
                                   ts=dt.datetime.now().strftime("%m-%d %H:%M")))
                await s.commit()
        await _awb(username, "kb_reindex_done", f"job#{job_id} kb={kb_name}")
    except Exception as e:      # noqa: BLE001
        async with async_session() as s:
            job = await s.get(KbIngestJob, job_id)
            if job:
                job.status, job.finished_at = "done", dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                job.results = list(job.results or []) + [{"doc": "（未处理的文档）", "ok": False,
                                                          "error": f"任务中断：{str(e)[:120]}"}]
                await s.commit()
    finally:
        _reindex_running.discard(kb_id)


@router.post("/retrieval")
async def retrieval(q: RetrQuery, u: User = Depends(require_menu("kb", "chat"))):
    # A7：端点与 chat / kb_search / bid / research 的内部调用统一走 retrieval.retrieve()
    return await retrieve(q, u)


class TestQuery(BaseModel):
    query: str
    top_k: int = Field(5, ge=1, le=100)


@router.post("/kb/spaces/{kb_id}/test")
async def kb_test(kb_id: int, b: TestQuery, u: User = Depends(require_menu("kb"))):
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
                          f"kb={kb.name} {content_sig(b.query)}", {"hits": len(hits)})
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
        .order_by(Chunk.chunk_no).options(load_only(Chunk.content)))).all()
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
async def kb_export(b: ExportIn, u=Depends(require_menu("kb"))):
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
async def my_exports(u=Depends(require_menu("kb"))):
    """导出记录（登记制）：从审计链回读本人最近的导出留痕。"""
    async with async_session() as s:
        rows = (await s.execute(
            select(AuditLog).where(AuditLog.user == u.username,
                                   AuditLog.action == "export")
            .order_by(AuditLog.id.desc()).limit(20))).scalars().all()
        return [{"ts": r.ts, "obj": r.object} for r in rows]
