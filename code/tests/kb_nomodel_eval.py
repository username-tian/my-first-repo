# -*- coding: utf-8 -*-
"""知识库检索评测（D161）：同一批题在三种检索模式下跑，量「命中@4 / 文档召回@4 / MRR」。

为什么要有它：没有专用向量模型、没有重排模型的部署形态下，知识库只能靠「字符二元组伪向量 + BM25」。
这种形态下检索到底差多少、强化之后好多少，要有同一把尺子前后各量一遍。脚本只量检索层
（进程内跑检索管线，不调对话模型、不做评审、不登录任何账号）：
  a  hybrid+rerank  真向量（本机 8082）+ 重排（本机 8084）
  b  hybrid         真向量（8082），无重排
  c  lexical        伪向量 + BM25（没有任何专用模型）
引擎不可达的模式自动跳过，并在结果里如实记成 skipped（不是通过）。

口径：
- 语料 / 题目沿用上一轮评测留下的材料（默认 E:\\hanhai\\_tmp\\zcode_kbeval_20261203：corpus/ 与 gold.json，
  可用 --corpus 换）。切片默认取线上切片原样（镜像，--variant M）；--variant R 改为按现行 700/50 重切；
- 每题两种范围：kb = 只在该题所在库内检索（与上一轮接口评测同口径）；all = 全部可见库一起检索（其余库当干扰项）；
- 命中@4 = 锚句（去空白后）出现在前 4 片的任一片里；文档召回@4 = 题目所指文档出现在前 4 片；
  MRR = 首个含锚句的片的名次倒数（前 4 片里没有命中记 0）的平均；
- 锚句根本不在库里（截断语料丢掉的后半篇）的题两种范围下都命不中：单独数出来（anchor_missing），
  另给一份剔掉这些题的 hit@4*（可命中的题里的命中率）；
- 无答案题只统计「过闸」——按 chat 的点问闸门口径（重排分 ≥ 0.35；向量分 2048 维 ≥ 0.075、1024 维 ≥ 0.35）：
  过闸的题越少越好。
安全：只连脚本自建的临时 SQLite。导入业务包之前设好 HANHAI_ALLOW_DEV / HANHAI_FORCE_SQLITE / HANHAI_DB_PATH，
导入之后断言引擎是 SQLite 且库路径就是那个临时文件；不读 .env.pg / .llm_keys。只用本机 8082 / 8084，
不碰 8083。8082 是单槽且与线上共用：向量化 4 片一批、每批之间留空档，向量按文本哈希落盘缓存
（同一批语料只向量化一次）。结果文件只存题号与数字，不存知识库原文。

用法：
  python -X utf8 code/tests/kb_nomodel_eval.py --tag before                 # 三种模式 × 两种范围
  python -X utf8 code/tests/kb_nomodel_eval.py --tag after --modes a,b      # 只跑部分模式
  python -X utf8 code/tests/kb_nomodel_eval.py --compare before after       # 两次结果对比
  python -X utf8 code/tests/kb_nomodel_eval.py --server-dir <改前包副本> --tag before   # 量改前的代码
"""
import argparse
import asyncio
import hashlib
import json
import os
import pathlib
import re
import sys
import tempfile
import time
from collections import Counter, defaultdict
from types import SimpleNamespace

HERE = pathlib.Path(__file__).resolve().parent
SERVER = HERE.parent / "server"
DEFAULT_CORPUS = os.environ.get("HANHAI_KBEVAL_CORPUS") or r"E:\hanhai\_tmp\zcode_kbeval_20261203"
EMB = {"name": "qwen3-emb-0.6b", "type": "embedding", "base_url": "http://127.0.0.1:8082", "enabled": True}
RR = {"name": "bge-reranker-v2-m3", "type": "rerank", "base_url": "http://127.0.0.1:8084", "enabled": True}
MODES = {"a": "hybrid+rerank", "b": "hybrid", "c": "lexical"}
SCOPES = ("kb", "all")
TOP_K = 4
RR_GATE, VEC_GATE = 0.35, {2048: 0.075, 1024: 0.35}
PAUSE = 3.0                 # 每次向量化请求之后给线上用户留的空档（秒）
BATCH = 4                   # 一次送进单槽向量引擎的片数


# ---------- 保险丝：只连临时 SQLite，不读密钥文件 ----------

def boot(server_dir: pathlib.Path) -> None:
    """设环境变量 → 导入业务包 → 断言落的是脚本自建的临时 SQLite。"""
    db_path = os.path.join(tempfile.mkdtemp(prefix="hh_kbeval_"), "kbeval.db")
    os.environ.update({"HANHAI_ALLOW_DEV": "1", "HANHAI_FORCE_SQLITE": "1", "HANHAI_DB_PATH": db_path,
                       "HANHAI_EMBED_BATCH": str(BATCH)})
    for k in list(os.environ):            # 不继承任何真实连接 / 密钥 / 外联开关
        if k in ("HANHAI_PG_URL", "HANHAI_SEED", "HANHAI_ALLOW_EXTERNAL") or k.startswith(("HANHAI_LLM_", "HANHAI_KEY_")):
            del os.environ[k]
    real_is_file = pathlib.Path.is_file
    hidden = {str(p.resolve()) for p in (SERVER / ".env.pg", SERVER / ".llm_keys", server_dir / ".env.pg",
                                         server_dir / ".llm_keys", pathlib.Path.cwd() / ".env.pg",
                                         pathlib.Path.cwd() / ".llm_keys")}
    pathlib.Path.is_file = lambda self, *a, **k: (False if str(self.resolve()) in hidden
                                                  else real_is_file(self, *a, **k))  # type: ignore[assignment]
    sys.path.insert(0, str(server_dir))
    from hanhai_server import config as cfg, db
    assert cfg.PG_URL == "" and db.IS_PG is False, "REFUSE：进程内检测到 PostgreSQL 连接，拒绝继续"
    assert cfg.DB_PATH == db_path and str(db.engine.url).startswith("sqlite"), "REFUSE：库路径不是脚本自建的临时 SQLite"


def reachable(base: str) -> bool:
    import httpx
    try:
        return httpx.get(base + "/health", timeout=3.0).status_code == 200
    except Exception:  # noqa: BLE001
        return False


# ---------- 语料 ----------

def ws_norm(s: str) -> str:
    """比对口径：去掉全部空白（整页抽字会在句中硬换行）。"""
    return re.sub(r"\s+", "", s or "")


def whole_chunks(rec: dict) -> list[dict]:
    """截断正文里完整保留的线上切片（正文 = 切片按序拼回后截 2 万字）；未截断的文档全保留。"""
    if not rec.get("truncated"):
        return list(rec["chunks"])
    out, keep = "", []
    for c in rec["chunks"]:
        parts = c["content"].split("\n", 1)
        out = out + ("\n" + parts[1] if out and len(parts) == 2 and out.endswith(parts[0].strip())
                     else ("\n\n" if out else "") + c["content"])
        if len(out) <= len(rec["body"]):
            keep.append(c)
    return keep


def load_corpus(root: pathlib.Path, variant: str) -> list[dict]:
    """[{doc_id, kb, title, meta, pieces:[{no, page_no, content, ctx}]}]：每篇文档一个条目。"""
    from hanhai_server.textproc import split_chunks
    out = []
    for e in json.loads((root / "corpus_index.json").read_text(encoding="utf-8")):
        rec = json.loads(pathlib.Path(e["path"]).read_text(encoding="utf-8"))
        if variant == "M":
            pieces = [{"no": c["no"], "page_no": c["page_no"], "content": c["content"], "ctx": c.get("ctx") or ""}
                      for c in whole_chunks(rec)]
        else:
            pieces = [{"no": i, "page_no": i, "content": c, "ctx": ""}
                      for i, c in enumerate(split_chunks(rec["body"], 700, 50), 1)]
        out.append({"doc_id": e["doc_id"], "kb": e["kb_name"], "title": e["title"],
                    "meta": {k: v for k, v in (rec.get("meta") or {}).items() if k != "kbeval"}, "pieces": pieces})
    return out


async def build(corpus: list[dict]) -> tuple[dict, dict]:
    """建库：每个库名一个全局公开库，每篇文档一个条目。返回 ({库名: 库 id}, {线上 doc_id: 临时库 doc_id})。"""
    from hanhai_server import db, lexindex as L
    async with db.engine.begin() as conn:
        await conn.run_sync(db.Base.metadata.create_all)
    kb_ids: dict[str, int] = {}
    doc_ids: dict[int, int] = {}
    async with db.async_session() as s:
        for d in corpus:
            if d["kb"] not in kb_ids:
                kb = db.KbSpace(name=d["kb"], scope="global", owner="", pub_status="published", embed_model="",
                                note="检索评测临时库")
                s.add(kb)
                await s.flush()
                kb_ids[d["kb"]] = kb.id
            doc = db.Document(kb_id=kb_ids[d["kb"]], title=d["title"], version=1, enabled=True,
                              updated_at="2026-12-03", kind="doc", status="active", meta=d["meta"])
            s.add(doc)
            await s.flush()
            doc_ids[d["doc_id"]] = doc.id
            rows = [db.Chunk(doc_id=doc.id, chunk_no=c["no"], page_no=c["page_no"], content=c["content"],
                             ctx=c["ctx"], embedding="") for c in d["pieces"]]
            s.add_all(rows)
            await s.flush()
            await L.add(s, rows)
        await s.commit()
    return kb_ids, doc_ids


async def set_embeddings(mode: str, cache: dict) -> None:
    """按模式重写全部切片的向量：a / b 真向量（取自缓存），c 伪向量（与入库 embed_chunks 同一口径）。"""
    from sqlalchemy import select
    from hanhai_server import db
    from hanhai_server.seed import pseudo_vec
    from hanhai_server.textproc import indexed_text
    async with db.async_session() as s:
        for ch in (await s.execute(select(db.Chunk))).scalars().all():
            text = indexed_text(ch.ctx, ch.content)
            vec = cache["v"].get(_key(text)) if mode in ("a", "b") else pseudo_vec(text)
            assert vec, "切片没有真向量：向量化缓存不全"
            ch.embedding = vec
        await s.commit()


def _key(text: str) -> str:
    return hashlib.sha1((EMB["name"] + "\n" + text).encode("utf-8")).hexdigest()


def _load(path: pathlib.Path) -> dict:
    return {"v": json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}, "path": str(path)}


def _save(cache: dict) -> None:
    pathlib.Path(cache["path"]).write_text(json.dumps(cache["v"]), encoding="utf-8")


# ---------- 引擎调用：缓存 + 留空档 ----------

def wrap_embed(cache: dict, stats: dict) -> None:
    """包住 embedding._embed_request：按文本哈希缓存（片与问句共用），没缓存的才真的送引擎；
    每次真实请求后停 PAUSE 秒。"""
    from hanhai_server import embedding as E
    orig = E._embed_request

    async def cached(model, base, headers, texts):
        if model != EMB["name"]:
            return await orig(model, base, headers, texts)
        miss = list(dict.fromkeys(t for t in texts if _key(t) not in cache["v"]))
        if miss:
            stats["emb_requests"] += 1
            for t, v in zip(miss, await orig(model, base, headers, miss)):
                cache["v"][_key(t)] = v
            _save(cache)
            await asyncio.sleep(PAUSE)
        return [cache["v"][_key(t)] for t in texts]

    E._embed_request = cached


def wrap_rerank(cache: dict, stats: dict) -> None:
    """包住 retrieval._rerank_scores：按「问句 + 实际送引擎的片」缓存；引擎失败（返回 None）重试三次，
    仍失败记 rr_failed——重排模式下静默回落会污染数字。"""
    from hanhai_server import retrieval as R
    orig = R._rerank_scores

    async def cached(query, docs):
        if not docs or not stats.get("rr_on"):       # 非重排模式（注册表里没有重排条目）：原样回落，不重试不缓存
            return None
        send, n = R._rerank_plan(query, docs)
        key = hashlib.sha1(json.dumps([query, send], ensure_ascii=False).encode("utf-8")).hexdigest()
        if key in cache["v"]:
            stats["rr_cached"] += 1
            return list(cache["v"][key]) + [None] * (len(docs) - n)
        rs = None
        for _attempt in range(3):
            rs = await orig(query, docs)
            if rs is not None:
                break
            await asyncio.sleep(5.0)
        stats["rr_requests"] += 1
        if rs is None:
            stats["rr_failed"] += 1
            return None
        cache["v"][key] = rs[:n]
        _save(cache)
        return rs

    R._rerank_scores = cached


# ---------- 跑题 ----------

def gated(rec: dict) -> bool:
    """chat 的点问闸门口径（routers/chat.py：重排分按任务档，向量分按维度档）。"""
    if rec.get("scorer") == "rerank":
        return (rec.get("score") or 0) >= RR_GATE
    return (rec.get("score") or 0) >= VEC_GATE.get(rec.get("dim", 2048), 0.30)


async def run_scope(scope: str, gold: list[dict], kb_ids: dict, doc_ids: dict, stats: dict) -> list[dict]:
    """每题跑一遍检索管线，只留题号与数字（不留正文）。"""
    from hanhai_server import retrieval as R
    u = SimpleNamespace(username="kbeval")
    R._tf_cache.clear()
    rows = []
    async with R.async_session() as s:
        for g in gold:
            t0 = time.perf_counter()
            ctx = await R.Retriever().run(s, u, R.RetrQuery(
                query=g["q"], top_k=TOP_K, kb_ids=[kb_ids[g["kb"]]] if scope == "kb" else None))
            recs = ctx.records[:TOP_K]
            base = {"id": g["id"], "kind": g["kind"], "kb": g["kb"], "type": g["type"],
                    "type_doc": g.get("type_doc", "-"), "difficulty": g.get("difficulty"), "source": g["source"],
                    "ms": ctx.elapsed_ms, "wall_ms": int((time.perf_counter() - t0) * 1000),
                    "scorers": [r.get("scorer") for r in recs], "scores": [r.get("score") for r in recs],
                    "mode": getattr(ctx, "mode", "")}
            if g["kind"] == "answerable":
                hit = [i for i, r in enumerate(recs, 1) if ws_norm(g["anchor"]) in ws_norm(r["content"])]
                base.update({"hit4": bool(hit), "first_rank": hit[0] if hit else 0,
                             "doc_hit4": doc_ids.get(g["doc_id"]) in [r["doc_id"] for r in recs],
                             "gated_hit": any(ws_norm(g["anchor"]) in ws_norm(r["content"]) and gated(r) for r in recs)})
            else:
                base.update({"gated_n": sum(1 for r in recs if gated(r)), "n": len(recs)})
            rows.append(base)
    stats["modes_seen"] = dict(Counter(r["mode"] for r in rows))
    return rows


def _pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))] if xs else None


def metrics(rows: list[dict], missing: set) -> dict:
    ans = [x for x in rows if x["kind"] == "answerable"]
    na = [x for x in rows if x["kind"] != "answerable"]
    reach = [x for x in ans if x["id"] not in missing]
    m = {"n": len(rows), "n_ans": len(ans), "n_na": len(na), "anchor_missing": len(ans) - len(reach)}
    if ans:
        n = len(ans)
        m.update({"hit@4": round(sum(x["hit4"] for x in ans) / n, 3),
                  "mrr": round(sum(1.0 / x["first_rank"] for x in ans if x["first_rank"]) / n, 3),
                  "m1": round(sum(1 for x in ans if x["first_rank"] == 1) / n, 3),
                  "doc_recall@4": round(sum(bool(x["doc_hit4"]) for x in ans) / n, 3),
                  "gated_hit@4": round(sum(bool(x["gated_hit"]) for x in ans) / n, 3)})
    if reach:
        m["hit@4*"] = round(sum(x["hit4"] for x in reach) / len(reach), 3)
    if na:
        m.update({"na_gated_q": sum(1 for x in na if x["gated_n"]), "na_gated_recs": sum(x["gated_n"] for x in na)})
    m["ms_p50"], m["ms_p95"] = _pct([x["wall_ms"] for x in rows], 0.5), _pct([x["wall_ms"] for x in rows], 0.95)
    return m


def breakdown(rows: list[dict], key: str) -> dict:
    groups = defaultdict(list)
    for x in rows:
        if x["kind"] == "answerable":
            groups[str(x.get(key))].append(x)
    out = {}
    for k, xs in groups.items():
        out[k] = {"n": len(xs), "hit4": round(sum(x["hit4"] for x in xs) / len(xs), 3),
                  "mrr": round(sum(1.0 / x["first_rank"] for x in xs if x["first_rank"]) / len(xs), 3)}
    return dict(sorted(out.items()))


def print_table(res: dict) -> None:
    print(f"\n===== {res['tag']}（{res['variant']} 切片，{res['n_docs']} 篇 / {res['n_chunks']} 片，"
          f"{res['n_ans']} 道可答题 + {res['n_na']} 道无答案题；锚句不在库里的题 {res['anchor_missing_kb']} 道）")
    print("  模式              范围  命中@4  命中@4*  文档召回@4   MRR   首位命中  过闸命中  无答案过闸题  p50 ms")
    for mk, name in MODES.items():
        for scope in SCOPES:
            r = res["runs"].get(f"{mk}:{scope}")
            if not r:
                continue
            if r.get("skipped"):
                print(f"  {mk} {name:<16} {scope:<5} 跳过：{r['skipped']}")
                continue
            m = r["metrics"]
            na = f"{m['na_gated_q']}/{m['n_na']}" if m.get("n_na") else "-"
            print(f"  {mk} {name:<16} {scope:<5} {m['hit@4']:.1%}   {m.get('hit@4*', 0):.1%}    "
                  f"{m['doc_recall@4']:.1%}     {m['mrr']:.3f}  {m['m1']:.1%}     {m['gated_hit@4']:.1%}    {na:>6}     {m['ms_p50']}")


def _delta(a, b, pct=False) -> str:
    f = "{:+.1%}（{:.1%}→{:.1%}）" if pct else "{:+.3f}（{:.3f}→{:.3f}）"
    return f.format(b - a, a, b) if pct else f.format(b - a, a, b)


def cmd_compare(a: dict, b: dict) -> None:
    print(f"\n===== 对比：{a['tag']} → {b['tag']}")
    print("  模式              范围  命中@4                     文档召回@4                 MRR                   首位命中")
    for mk, name in MODES.items():
        for scope in SCOPES:
            ra, rb = a["runs"].get(f"{mk}:{scope}"), b["runs"].get(f"{mk}:{scope}")
            if not ra or not rb or ra.get("skipped") or rb.get("skipped"):
                continue
            ma, mb = ra["metrics"], rb["metrics"]
            print(f"  {mk} {name:<16} {scope:<5} {_delta(ma['hit@4'], mb['hit@4'], True):<24} "
                  f"{_delta(ma['doc_recall@4'], mb['doc_recall@4'], True):<24} "
                  f"{_delta(ma['mrr'], mb['mrr']):<20} {_delta(ma['m1'], mb['m1'], True)}")
            print(f"  {'':<25} 过闸命中 {_delta(ma['gated_hit@4'], mb['gated_hit@4'], True)}"
                  + (f"；无答案题过闸 {ma['na_gated_q']}/{ma['n_na']} → {mb['na_gated_q']}/{mb['n_na']}"
                     f"（过闸片 {ma['na_gated_recs']} → {mb['na_gated_recs']}）" if ma.get("n_na") else ""))
            before = {x["id"]: x for x in ra["rows"] if x["kind"] == "answerable"}
            after = [x for x in rb["rows"] if x["kind"] == "answerable"]
            hit_up = [x["id"] for x in after if x["hit4"] and not before[x["id"]]["hit4"]]
            hit_down = [x["id"] for x in after if not x["hit4"] and before[x["id"]]["hit4"]]
            rank_up = [x["id"] for x in after if x["first_rank"] and x["first_rank"] < before[x["id"]]["first_rank"]]
            rank_down = [x["id"] for x in after if before[x["id"]]["first_rank"] and x["first_rank"] > before[x["id"]]["first_rank"]]
            print(f"  {'':<25} 新命中 {hit_up or '无'}；丢命中 {hit_down or '无'}；名次前移 {rank_up or '无'}；名次后移 {rank_down or '无'}")


# ---------- 主流程 ----------

def main() -> None:
    ap = argparse.ArgumentParser(description="知识库检索评测：三种模式 × 两种范围")
    ap.add_argument("--tag", default="", help="本轮结果的名字（before / after），结果落在 <out>/<tag>.json")
    ap.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"), help="只对比两次结果，不跑题")
    ap.add_argument("--corpus", default=DEFAULT_CORPUS)
    ap.add_argument("--out", default="", help="结果目录（默认 <corpus>/nomodel）")
    ap.add_argument("--server-dir", default=str(SERVER), help="业务包所在目录（量改前代码时指向包副本）")
    ap.add_argument("--variant", default="M", choices=("M", "R"))
    ap.add_argument("--modes", default="a,b,c")
    ap.add_argument("--scopes", default="kb,all")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 道题（冒烟用）")
    args = ap.parse_args()
    root = pathlib.Path(args.corpus)
    out = pathlib.Path(args.out) if args.out else root / "nomodel"
    out.mkdir(parents=True, exist_ok=True)
    if args.compare:
        def load(t):
            return json.loads((out / f"{t}.json").read_text(encoding="utf-8"))
        cmd_compare(load(args.compare[0]), load(args.compare[1]))
        return
    if not args.tag:
        ap.error("要跑题必须给 --tag")
    server_dir = pathlib.Path(args.server_dir).resolve()
    boot(server_dir)
    from hanhai_server import config as cfg, embedding as E
    from hanhai_server.textproc import indexed_text

    gold = json.loads((root / "gold.json").read_text(encoding="utf-8"))
    if args.limit:
        gold = gold[:args.limit]
    corpus = load_corpus(root, args.variant)
    kb_ids, doc_ids = asyncio.run(build(corpus))
    by_kb = defaultdict(list)
    for d in corpus:
        by_kb[d["kb"]] += [c["content"] for c in d["pieces"]]
    missing = {g["id"] for g in gold if g["kind"] == "answerable"
               and not any(ws_norm(g["anchor"]) in ws_norm(c) for c in by_kb[g["kb"]])}
    emb_cache, rr_cache = _load(out / "emb_cache.json"), _load(out / "rr_cache.json")
    stats: dict = defaultdict(int)
    ok = {"emb": reachable(EMB["base_url"]), "rr": reachable(RR["base_url"])}
    print(f"引擎：向量化 8082 {'可达' if ok['emb'] else '不可达'}；重排 8084 {'可达' if ok['rr'] else '不可达'}"
          "（不可达的模式记 skipped）")
    print(f"建库：{len(kb_ids)} 个库 / {len(corpus)} 篇 / {sum(len(d['pieces']) for d in corpus)} 片；题 {len(gold)} 道；"
          f"锚句不在库里的可答题 {len(missing)} 道")
    modes = [x.strip() for x in args.modes.split(",") if x.strip()]
    for mk in modes:
        if mk not in MODES:
            ap.error(f"未知模式 {mk}")
    cfg.LLM_MODEL_ENTRIES = [dict(EMB)]                      # 向量化条目先挂上：补切片向量要用
    if ok["emb"] and {"a", "b"} & set(modes):
        wrap_embed(emb_cache, stats)
        texts = [indexed_text(c["ctx"], c["content"]) for d in corpus for c in d["pieces"]]
        todo = list(dict.fromkeys(t for t in texts if _key(t) not in emb_cache["v"]))
        for j in range(0, len(todo), BATCH):
            got = asyncio.run(E.true_embed_texts(EMB["name"], todo[j:j + BATCH]))   # 向量化不碰库：单独起循环无碍
            assert got and len(got) == min(BATCH, len(todo) - j), "向量化失败：引擎没按数返回"
            print(f"  向量化 {min(j + BATCH, len(todo))}/{len(todo)} 片", flush=True)
        _save(emb_cache)
        print(f"切片向量化完成：本次真实请求 {stats['emb_requests']} 次（其余命中缓存）", flush=True)

    runs = {}
    if ok["rr"]:
        wrap_rerank(rr_cache, stats)
    for mk in modes:
        if not {"a": ok["emb"] and ok["rr"], "b": ok["emb"], "c": True}[mk]:
            runs[f"{mk}:kb"] = runs[f"{mk}:all"] = {"skipped": "引擎不可达（8082 / 8084）"}
            continue
        cfg.LLM_MODEL_ENTRIES = ([dict(EMB)] if mk in ("a", "b") else []) + ([dict(RR)] if mk == "a" else [])
        asyncio.run(set_embeddings(mk, emb_cache))
        for scope in [x.strip() for x in args.scopes.split(",") if x.strip()]:
            stats.clear()
            stats["rr_on"] = mk == "a"
            rows = asyncio.run(run_scope(scope, gold, kb_ids, doc_ids, stats))
            m = metrics(rows, missing)
            m.update({"by_kb": breakdown(rows, "kb"), "by_type": breakdown(rows, "type"),
                      "by_doctype": breakdown(rows, "type_doc"), "by_difficulty": breakdown(rows, "difficulty"),
                      "modes_seen": stats.get("modes_seen", {}),
                      "engine": {k: stats.get(k, 0) for k in ("rr_requests", "rr_cached", "rr_failed")}})
            runs[f"{mk}:{scope}"] = {"metrics": m, "rows": rows}
            print(f"  [{mk}:{scope}] 命中@4 {m['hit@4']:.1%}（可命中题 {m.get('hit@4*', 0):.1%}）文档召回 "
                  f"{m['doc_recall@4']:.1%} MRR {m['mrr']:.3f}；重排请求 {m['engine']['rr_requests']} / 缓存 "
                  f"{m['engine']['rr_cached']} / 失败 {m['engine']['rr_failed']}；管线自报模式 {m['modes_seen']}", flush=True)
    res = {"tag": args.tag, "variant": args.variant, "corpus": str(root), "server_dir": str(server_dir),
           "n_docs": len(corpus), "n_chunks": sum(len(d["pieces"]) for d in corpus),
           "n_ans": sum(1 for g in gold if g["kind"] == "answerable"), "n_na": sum(1 for g in gold if g["kind"] != "answerable"),
           "anchor_missing_kb": len(missing), "missing_ids": sorted(missing), "engines": ok, "runs": runs}
    (out / f"{args.tag}.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    print_table(res)
    print(f"\n结果：{out / (args.tag + '.json')}")


if __name__ == "__main__":
    main()
