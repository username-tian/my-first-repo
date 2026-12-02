"""向量化客户端（A7 自 routers/kb.py 迁出，行为零变化）。

入库（kb.embed_chunks / _sync_vec）与检索（retrieval.Retriever）共用同一套
embedding 端点调用；此前长在 router 文件里，检索管线无法独立依赖。
"""
import base64
import os
import time

import numpy as np

from . import config as cfg
from .seed import pseudo_vec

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
    from .llm_client import _verify_ctx   # D141：共享 TLS 上下文，不在循环上重解析证书包
    async with httpx.AsyncClient(timeout=EMBED_TIMEOUT, verify=await _verify_ctx()) as cli:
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
    for m in cfg.LLM_MODEL_ENTRIES:
        if m.get("type") == "embedding" and m.get("enabled", True):
            return m.get("name", "")
    return ""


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
