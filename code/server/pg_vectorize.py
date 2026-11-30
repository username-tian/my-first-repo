# -*- coding: utf-8 -*-
"""D80 第二阶段：pgvector 落地——建扩展与 vec 列、全库统一重嵌入（1024 真向量）、HNSW 索引。

用法：python -X utf8 pg_vectorize.py [--dim 1024]
- 幂等：vec 已建列不重复建；已向量化的切片（vec IS NOT NULL）跳过——断点续跑；
- 嵌入走本地 8082（llama.cpp embeddings，模型名不校验），批量 32；
- 同步更新 chunks.embedding（base64，与内存路径口径一致）与 vec（vector 字面量）。
"""
import asyncio
import base64
import json
import os
import pathlib
import sys
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
os.environ.setdefault("HANHAI_ALLOW_DEV", "1")

import numpy as np                                                 # noqa: E402
from sqlalchemy import text                                        # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine             # noqa: E402

EMB_URL = os.environ.get("HANHAI_EMB_URL", "http://127.0.0.1:8082/embeddings")
DIM = int(sys.argv[sys.argv.index("--dim") + 1]) if "--dim" in sys.argv else 1024
BATCH = 32


def _pg_url() -> str:
    env = os.environ.get("HANHAI_PG_URL")
    if env:
        return env
    p = pathlib.Path(__file__).resolve().parent / ".env.pg"
    for ln in p.read_text(encoding="utf-8").splitlines():
        if ln.startswith("HANHAI_PG_URL="):
            return ln.partition("=")[2].strip()
    raise SystemExit("未找到 PG URL")


def embed(texts: list[str]) -> list[list[float]] | None:
    body = json.dumps({"input": [t[:6000] for t in texts]}).encode()
    req = urllib.request.Request(EMB_URL, data=body,
                                 headers={"Content-Type": "application/json"})
    # 32 条/批在 CPU 上实测约 5-6 分钟（~10s/条），120s 超时不够，放宽到 900s
    with urllib.request.urlopen(req, timeout=900) as r:
        payload = json.loads(r.read())
    # 8082 llama.cpp /embeddings 实测返回裸数组（非 OpenAI {"data": [...]}），
    # 且每条 embedding 外面多包一层 [[1024 floats]]——两种形态都兼容并拍平
    data = payload.get("data", payload) if isinstance(payload, dict) else payload
    data = sorted(data, key=lambda x: x.get("index", 0))
    out = []
    for d in data:
        e = d["embedding"]
        if e and isinstance(e[0], (list, tuple)):
            e = e[0]
        out.append(e)
    return out


async def main():
    pg = create_async_engine(_pg_url())
    async with pg.begin() as c:
        await c.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        col = (await c.execute(text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name='chunks' AND column_name='vec'"))).first()
        if not col:
            await c.execute(text(f"ALTER TABLE chunks ADD COLUMN vec vector({DIM})"))
    print(f"[1] extension=vector ✓  vec 列({DIM}) 就绪")

    async with pg.connect() as c:
        todo = (await c.execute(text(
            "SELECT id, content FROM chunks WHERE vec IS NULL ORDER BY id"))).all()
        total = len(todo)
        print(f"[2] 待向量化切片：{total}")
        done = 0
        for i in range(0, total, BATCH):
            part = todo[i:i + BATCH]
            vecs = embed([r[1] or " " for r in part])
            if vecs is None or len(vecs) != len(part):
                raise SystemExit("嵌入端点返回异常，中止（可断点续跑）")
            for (cid, _), v in zip(part, vecs):
                v32 = np.asarray(v, dtype=np.float32)
                if len(v32) != DIM:
                    raise SystemExit(f"维度不符：{len(v32)} != {DIM}（用 --dim 调整）")
                b64 = base64.b64encode(v32.tobytes()).decode()
                lit = "[" + ",".join(f"{x:.6g}" for x in v32.tolist()) + "]"
                await c.execute(text(
                    "UPDATE chunks SET embedding=:e, vec=CAST(:v AS vector) WHERE id=:i"),
                    {"e": b64, "v": lit, "i": cid})
            await c.commit()
            done += len(part)
            print(f"    {done}/{total}")
        await c.execute(text(
            "CREATE INDEX IF NOT EXISTS idx_chunks_vec_hnsw "
            "ON chunks USING hnsw (vec vector_cosine_ops)"))
        await c.commit()
    print("[3] HNSW 索引就绪，全部完成")
    await pg.dispose()


if __name__ == "__main__":
    asyncio.run(main())
