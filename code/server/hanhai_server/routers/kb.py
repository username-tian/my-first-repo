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
import sys
import time

import numpy as np
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from ..auth import require_menu
from .. import config as cfg
from ..db import (AuditLog, Chunk, Document, IS_PG, KbGrant, KbIngestJob, KbShare,
                  KbSpace, Notification, Team, TeamMember, User, async_session)
from ..seed import pseudo_vec
# D73：文本三件套已转正迁出 textproc，私有名别名过渡（下次动 kb 顺手转正调用点）
from ..textproc import (extract_text_detail as _extract_text_detail,
                        split_chunks as _split_chunks,
                        bm25_tokens as _bm25_tokens,
                        unsupported_reason as _unsupported_reason)
from ..audit import write as audit_write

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

# D80 pgvector：chunks.vec vector(1024) 列由 pg_vectorize.py 负责建列/灌数据/HNSW 索引；
# 本模块只经 text SQL 读写该列（不进 ORM 模型），SQLite 演示回落（IS_PG=False）一律跳过。
_PGVEC_DIM = 1024


# 向量化请求的批量与超时（可按部署环境用环境变量调）。此前整篇文档的切片塞进一个
# 请求、不分批：大文档必超时 → 回落伪向量且不留痕。D80：本地嵌入引擎冷启动/重载后
# 首推理可达 160s+（实测），30s 会把查询向量静默饿死——读超时 90s
EMBED_BATCH = max(1, int(os.environ.get("HANHAI_EMBED_BATCH", "32")))
EMBED_TIMEOUT = float(os.environ.get("HANHAI_EMBED_TIMEOUT", "90"))
# 入库向量化熔断：某模型的批量调用刚失败后 60s 内不再重试——否则批量上传 50 个文件时
# 每个文件都要白等两轮超时，请求必然超时。只作用于入库，单条查询向量不受影响
_EMBED_DOWN: dict[str, float] = {}
_EMBED_COOLDOWN = 60.0


async def _embed_request(model: str, base: str, headers: dict, texts: list[str]) -> list[str]:
    import httpx
    async with httpx.AsyncClient(timeout=EMBED_TIMEOUT) as cli:
        r = await cli.post(f"{base}/embeddings", headers=headers,
                           json={"model": model, "input": [t[:6000] for t in texts]})
        r.raise_for_status()
        # D80 实锤：本机 llama-server 对数组 input 返回**裸数组**且 embedding 双层
        # 嵌套 [[dim]]（旧版 {"data":[...]} 也兼容）——两种形态统一归一
        j = r.json()
        data = j["data"] if isinstance(j, dict) and "data" in j else j
        data = sorted(data, key=lambda x: x.get("index", 0))
        out = []
        for d in data:
            emb = d["embedding"]
            if emb and isinstance(emb[0], (list, tuple)):
                emb = emb[0]                    # 剥双层嵌套
            out.append(base64.b64encode(
                np.asarray(emb, dtype=np.float32).tobytes()).decode())
        return out


async def _embed_texts(model: str, texts: list[str],
                       breaker: bool = False) -> tuple[list[str] | None, str]:
    """分批调 embedding 端点；返回 (base64(float32) 列表 | None, 失败原因)。
    任一批（重试一次后仍）失败即整体返回 None——全篇同维，不做半真半伪。"""
    from .. import config as cfg
    if not model or not texts:
        return None, "未指定向量化模型"
    if breaker and time.time() < _EMBED_DOWN.get(model, 0.0):
        return None, "向量化端点刚失败，冷却中"
    entry = cfg.model_entry(model)
    base, key = cfg.llm_target(model)      # llm_target 已含离线外联阻断（D39）
    if (not entry or entry.get("type") != "embedding"
            or not entry.get("enabled", True) or not base):
        return None, f"向量化模型「{model}」未注册、已停用或离线被阻断"
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    out: list[str] = []
    for i in range(0, len(texts), EMBED_BATCH):
        part = texts[i:i + EMBED_BATCH]
        last_err = ""
        for _attempt in (1, 2):            # 瞬时抖动重试一次
            try:
                got = await _embed_request(model, base, headers, part)
                if len(got) != len(part):
                    raise ValueError(f"端点返回 {len(got)} 条，预期 {len(part)} 条")
                out.extend(got)
                last_err = ""
                break
            except Exception as e:
                last_err = f"{type(e).__name__}: {str(e).strip() or '无详情'}"[:120]
        if last_err:
            print(f"[kb] 向量化失败（{model}，第 {i // EMBED_BATCH + 1}/"
                  f"{(len(texts) + EMBED_BATCH - 1) // EMBED_BATCH} 批，{len(part)} 条）→ {last_err}")
            if breaker:
                _EMBED_DOWN[model] = time.time() + _EMBED_COOLDOWN
            return None, last_err
    return out, ""


async def true_embed_texts(model: str, texts: list[str]) -> list[str] | None:
    """批量调注册表 embedding 模型端点；未配置/停用/离线阻断/调用失败返回 None。
    返回与伪向量同构的 base64(float32) 列表。"""
    tv, _err = await _embed_texts(model, texts)
    return tv


def _default_embed_model() -> str:
    from .. import config as cfg
    for m in cfg.LLM_MODEL_ENTRIES:
        if m.get("type") == "embedding" and m.get("enabled", True):
            return m.get("name", "")
    return ""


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
async def spaces(u: User = Depends(require_menu("kb", "chat", "bid", "research", "sched", "org"))):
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
    chunk_size: int = Field(500, ge=100, le=8000)   # 分块字符数（防负值/0 逐段碎切）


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
            chunks = _split_chunks(body.content, body.chunk_size)
        embs = await embed_chunks(kb.embed_model or "", chunks)
        new_chunks = []
        for i, c in enumerate(chunks, 1):
            nc = Chunk(doc_id=doc.id, chunk_no=i, content=c, page_no=i,
                       embedding=embs[i - 1])
            s.add(nc)
            new_chunks.append(nc)
        await s.flush()                  # flush 后 chunk 才有 id，_sync_vec 才能回填 vec
        await _sync_vec(s, new_chunks)
        await audit_write(s, u.username, "kb_upload",
                          f"doc={doc.title}", {"kb": kb.name,
                                               "kind": body.kind, "chunks": len(chunks)})
        await s.commit()
        return {"id": doc.id, "title": doc.title, "kind": body.kind, "chunks": len(chunks)}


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
                   kind="doc", meta={"filename": name})
    s.add(doc)
    await s.flush()
    chunks = _split_chunks(content)
    _einfo: dict = {}
    embs = await embed_chunks(kb.embed_model or "", chunks, _einfo)
    for i, c in enumerate(chunks, 1):
        nc = Chunk(doc_id=doc.id, chunk_no=i, content=c, page_no=i,
                   embedding=embs[i - 1])
        s.add(nc)
        new_chunks.append(nc)
    results.append({"filename": name, "ok": True, "title": title,
                    "doc_id": doc.id, "chunks": len(chunks),
                    # 向量化降级明示：库配了真向量模型但本次调用失败/超时，暂以伪向量入库
                    **({"warn": "向量化端点超时或不可用，已暂以词袋伪向量入库（语义检索"
                                "质量下降）；请稍后对该条目「重解析」换成真向量"}
                       if _einfo.get("mode") == "fallback" else {})})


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
                        out.write(await f.read())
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
            await _ingest_bytes(s, kb, name, await f.read(), results,
                                new_chunks, deep, u.username, 0, zs)
            ok_count = sum(1 for r in results if r.get("ok"))
        if ok_count:
            await s.flush()              # flush 后 chunk 才有 id，_sync_vec 才能回填 vec
            await _sync_vec(s, new_chunks)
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
    """切片预览：库可见即返回内容。"""
    async with async_session() as s:
        d = await s.get(Document, doc_id)
        if not d or d.status != "active":
            raise HTTPException(404, "文档不存在")
        if d.kb_id not in await _visible_ids(s, u):
            raise HTTPException(403, "该文档所在知识库对您不可见")
        rows = (await s.execute(
            select(Chunk.content).where(Chunk.doc_id == doc_id)
            .order_by(Chunk.chunk_no))).scalars().all()     # 只取正文列，不载入向量大字段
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
        content = "\n\n".join(c for c in old if c)
        if not content.strip():
            raise HTTPException(400, "该条目没有已解析正文，无法重解析（链接/空文本）")
        # 旧切片批量删除（原为逐个加载再逐条 DELETE）
        await s.execute(delete(Chunk).where(Chunk.doc_id == doc_id)
                        .execution_options(synchronize_session=False))
        chunks = _split_chunks(content)
        _einfo: dict = {}
        embs = await embed_chunks(kb.embed_model or "", chunks, _einfo)
        new_chunks = []
        for i, c in enumerate(chunks, 1):
            nc = Chunk(doc_id=d.id, chunk_no=i, content=c, page_no=i,
                       embedding=embs[i - 1])
            s.add(nc)
            new_chunks.append(nc)
        await s.flush()                  # flush 后 chunk 才有 id，_sync_vec 才能回填 vec
        await _sync_vec(s, new_chunks)
        d.version = (d.version or 1) + 1
        d.updated_at = dt.datetime.now().strftime("%Y-%m-%d")
        await audit_write(s, u.username, "kb_doc_reparse",
                          f"doc={d.title}", {"kb": kb.name, "chunks": len(chunks)})
        await s.commit()
        return {"ok": True, "chunks": len(chunks), "version": d.version,
                "embed": _einfo.get("mode")}   # real=真向量 / fallback=向量化失败暂用伪向量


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
    # dim 随记录返回：chat 的相关性闸门按维度取阈值（2048 伪向量 / 1024 真向量分档）
    return [{"score": round(sc, 4), "dim": len(np.frombuffer(base64.b64decode(ch.embedding),
                                                             dtype=np.float32)),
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


# ---------- D67 混合检索 + 重排（开源栈吸收 B：LlamaIndex/Verba 混检模式 + llama.cpp 原生 /v1/rerank） ----------
# 向量检索语义强、BM25 精确词面强（制度编号/型号/专名）——两路召回 RRF 融合后，
# 本地 bge-reranker 交叉编码器精排 top 候选。重排端点不可用时融合序即终序，
# 检索永不因重排挂掉（降级链：rerank → vec/bm25 融合序 → 纯向量序）。

_BM25_K1, _BM25_B = 1.5, 0.75
# chunk.id → (文档长度 dl, 词频表 tf)。缓存的是打分真正需要的两项——原实现缓存整段
# token 列表，每次查询都要对全部可见切片重算一遍词频。词项字符串经 intern 共享
# （同一二元组全库只有一个字符串对象），缓存内存约为原 token 列表缓存的 1/3。
# 重解析=删旧插新，id 变化即失效。
_tf_cache: dict[int, tuple[int, dict]] = {}
_TF_CACHE_MAX = 50_000


def _bm25_rank(query: str, rows: list, top_n: int) -> list[tuple]:
    """BM25(k1=1.5, b=0.75) 打分（语料=本次可见切片集合，df 按集合统计）。

    得分与原逐词实现逐项相等，只改计算方式：① 每个切片的词频表按 chunk.id 缓存；
    ② 文档频率 df 只对「查询里出现过的词」统计（非查询词的 df 从不参与打分，原实现
    却对语料全部词项统计）。检索每次都把可见范围的全部切片载入后过这里——大库下
    这两项是每一问的固定 CPU 开销。"""
    if len(_tf_cache) > _TF_CACHE_MAX:
        _tf_cache.clear()
    q = _bm25_tokens(query)
    if not q or not rows:
        return []
    n_docs = len(rows)
    qset = set(q)
    df: dict[str, int] = {w: 0 for w in qset}
    tfs: list[tuple[int, dict]] = []
    total_dl = 0
    for ch, _doc in rows:
        item = _tf_cache.get(ch.id)
        if item is None:
            tf: dict[str, int] = {}
            for w in _bm25_tokens(ch.content or ""):
                w = sys.intern(w)
                tf[w] = tf.get(w, 0) + 1
            item = (sum(tf.values()), tf)      # 文档长度＝token 总数（含重复）
            _tf_cache[ch.id] = item
        tfs.append(item)
        total_dl += item[0]
        ctf = item[1]
        for w in qset:
            if w in ctf:
                df[w] += 1
    avgdl = total_dl / n_docs or 1.0
    scored = []
    for (ch, doc), (dl, tf) in zip(rows, tfs):
        sc = 0.0
        for w in q:
            f = tf.get(w)
            if not f:
                continue
            d = df[w]
            idf = (n_docs - d + 0.5) / (d + 0.5)
            sc += (idf + 1) * f * (_BM25_K1 + 1) / (
                f + _BM25_K1 * (1 - _BM25_B + _BM25_B * dl / avgdl))
        if sc > 0:
            scored.append((sc, ch, doc))
    scored.sort(key=lambda x: -x[0])
    return scored[:top_n]


async def _rerank_scores(query: str, docs: list[str]) -> list[float] | None:
    """本地重排：注册表 type=rerank 条目（D21 目录预留类型）→ llama.cpp /v1/rerank
    （bge-reranker-v2-m3，--reranking 起的 8084）。未配置/不可达 → None（融合序兜底）。"""
    e = next((m for m in cfg.LLM_MODEL_ENTRIES
              if m.get("type") == "rerank" and m.get("enabled", True)
              and cfg.llm_target(m.get("name", ""))[0]
              and not cfg.model_blocked_offline(m)), None)
    if e is None or not docs:
        return None
    base = cfg.llm_target(e["name"])[0].rstrip("/")
    try:
        import httpx
        async with httpx.AsyncClient(timeout=30) as cli:
            r = await cli.post(f"{base}/rerank",
                               json={"model": e["name"], "query": query, "documents": docs})
            r.raise_for_status()
            out = [0.0] * len(docs)
            for it in r.json().get("results", []):
                if 0 <= it.get("index", -1) < len(out):
                    # llama.cpp 返回原始 logit（实测相关 +4、无关 -5~-11）：
                    # sigmoid 归一到 0-1，闸门阈值才可跨端点移植
                    import math
                    out[it["index"]] = 1.0 / (1.0 + math.exp(
                        -max(-30.0, min(30.0, float(it.get("relevance_score", 0))))))
            return out
    except Exception:
        return None


def _rec(ch, doc, score, scorer: str) -> dict:
    return {"score": score,
            "dim": len(np.frombuffer(base64.b64decode(ch.embedding), dtype=np.float32)),
            "content": ch.content, "page_no": ch.page_no,
            "doc_title": doc.title, "doc_id": doc.id, "scorer": scorer}


async def _vec_topk_sql(s: AsyncSession, qv: np.ndarray, vis: set[int],
                        n: int) -> list[tuple[float, int]]:
    """D80 查询路径 SQL 化（仅向量腿）：pgvector 余弦距离（<=>）取 top-N，
    可见性/停用过滤与内存路径同口径（active + enabled + kb 白名单）。
    qv 传向量字面量字符串经 CAST，vis 传 list（asyncpg 原生数组 ↔ ANY）。
    返回 [(sim, chunk_id)]，按相似度降序（ORDER BY 距离升序）。"""
    lit = "[" + ",".join(f"{x:.6g}" for x in qv.tolist()) + "]"
    rows = (await s.execute(text(
        "SELECT c.id, 1 - (c.vec <=> CAST(:qv AS vector)) AS sim "
        "FROM chunks c JOIN documents d ON c.doc_id = d.id "
        "WHERE d.status = 'active' AND d.enabled AND d.kb_id = ANY(:vis) "
        "AND c.vec IS NOT NULL "
        "ORDER BY c.vec <=> CAST(:qv AS vector) LIMIT :n"),
        {"qv": lit, "vis": list(vis), "n": n})).all()
    # SELECT 列序是 (id, sim)——这里翻转为调用方约定的 (sim, chunk_id)
    return [(float(sim), cid) for cid, sim in rows]


async def _rank_fused(query: str, rows: list, top_k: int,
                      qvs: dict | None = None,
                      vec_cand: list[tuple] | None = None) -> list[dict]:
    """点问/起草的混合检索主管线：向量 top-N ∪ BM25 top-N → RRF(k=60) 融合
    → 重排模型精排（不可用则融合序即终序，记录保留向量分供闸门分档）。
    vec_cand：D80 pgvector SQL 向量腿候选 [(sim, ch, doc)]（已按 sim 降序、
    截断到 n_cand），传入时替代 Python 余弦循环；None 走原内存路径。
    融合/重排/闸门阈值不因候选来源变化而改。"""
    if qvs is None:
        qvs = {2048: np.frombuffer(base64.b64decode(pseudo_vec(query)), dtype=np.float32)}
    n_cand = max(top_k * 3, 12)
    vec: list[tuple] = []
    if vec_cand is not None:
        vec = list(vec_cand)
    else:
        for ch, doc in rows:
            v = np.frombuffer(base64.b64decode(ch.embedding), dtype=np.float32)
            qv = qvs.get(len(v))
            if qv is not None:
                vec.append((_cos(qv, v), ch, doc))
    vec.sort(key=lambda x: -x[0])
    vec = vec[:n_cand]
    bm = _bm25_rank(query, rows, n_cand)
    fused: dict[int, list] = {}             # chunk.id → [rrf, ch, doc, vec_score]
    for rank, (sc, ch, doc) in enumerate(vec):
        fused.setdefault(ch.id, [0.0, ch, doc, sc])[0] += 1.0 / (60 + rank + 1)
    for rank, (_sc, ch, doc) in enumerate(bm):
        fused.setdefault(ch.id, [0.0, ch, doc, 0.0])[0] += 1.0 / (60 + rank + 1)
    order = sorted(fused.values(), key=lambda x: -x[0])[:n_cand]
    rs = await _rerank_scores(query, [ch.content[:800] for _, ch, _d, _v in order])
    out = []
    if rs is not None:
        for sc, (_r, ch, doc, _v) in sorted(zip(rs, order), key=lambda x: -x[0]):
            out.append(_rec(ch, doc, round(float(sc), 4), "rerank"))
    else:
        for _r, ch, doc, vsc in order:
            if vsc > 0.02:
                out.append(_rec(ch, doc, round(vsc, 4),
                                "vec" if vsc else "bm25"))
    return out[:top_k]


@router.post("/retrieval")
async def retrieval(q: RetrQuery, u: User = Depends(require_menu("kb", "chat"))):
    _t0 = time.time()        # D129：如实回报耗时（此前写死 8ms）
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
        # D80 pgvector 向量腿 SQL 化：IS_PG 且 qvs 里存在与库内真向量同维（1024）的
        # 查询向量时，向量腿候选取 _vec_topk_sql 的 top-N，按 chunk_id 从已加载 rows
        # 映射回 (sim, ch, doc)（rows 留在内存供 BM25/重排；映射不到的 id 忽略）；
        # SQLite 或无匹配维度向量时保持原 Python 余弦路径不动。SQL 腿异常（vec 列/
        # 扩展未就绪、绑定问题）同样回落内存路径——检索不因 SQL 腿挂掉。
        vec_cand = None
        # 覆盖率护栏：本批 rows 中 1024 维真向量占比 ≥95% 才启用 SQL 腿——
        # 全库重嵌入的过渡期（pg_vectorize 断点续跑中）走内存路径保证不丢候选
        _cov = (sum(1 for ch, _d in rows
                    if len(ch.embedding or "") > 5000) / len(rows)) if rows else 0
        if (IS_PG and not q.wide and rows and _PGVEC_DIM in qvs
                and _cov >= 0.95):
            try:
                by_id = {ch.id: (ch, doc) for ch, doc in rows}
                n_cand = max(q.top_k * 3, 12)     # 与 _rank_fused 的 n_cand 同式
                top = await _vec_topk_sql(s, qvs[_PGVEC_DIM], vis, n_cand)
                vec_cand = [(sim, *by_id[cid]) for sim, cid in top if cid in by_id]
            except Exception:
                vec_cand = None
        # D67：点问/起草走混合检索（BM25+向量 RRF 融合 → 本地重排）；归纳仍宽取样
        hits = (_rank_wide(q.query, rows, qvs=qvs) if q.wide
                else await _rank_fused(q.query, rows, q.top_k, qvs, vec_cand))
        await audit_write(s, u.username, "retrieval",
                          f"query={q.query[:32]}",
                          {"hits": len(hits), "kbs": len(vis)})
        await s.commit()
        return {"records": hits, "elapsed_ms": int((time.time() - _t0) * 1000)}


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
