# -*- coding: utf-8 -*-
"""沙箱统一执行器（D150）：文档渲染、格式转换、模型脚本、代码工坊运行共用的「登记 → 准入 → 受限执行 → 回收」底座。

为什么要有它（2026-12-02 摸底的现状）：文档渲染（sandbox._run_job）直接起子进程，没有并发上限、没有资源限额、
超时只杀直接子进程；预览转换是一个 2 线程池；代码工坊另有一套信号量。四处各管各的，没有任何地方能回答
「现在几人在用沙箱、占了多少」，导出风暴可以把同机的推理引擎挤死；工作目录与缓存也只增不减。

它管四件事：
- 登记：进程内登记（权威，重启即失效）+ sandbox_jobs 表（重启后恢复僵尸、事后核对）；
  /api/sandbox/usage 与 /api/sys/sandbox 从这里取数。
- 准入：按类限额（渲染 / 转换 / 脚本 / 代码各有上限）+ 总数硬顶 + 每人同时在跑 / 排队的数量 + 队列长度与等待
  时限。装得下立刻开跑；装不下按先来后到排队（usage() 能看到自己排第几），排队超时或队列已满就明确拒绝
  （SandboxBusy，调用方回 429 / 503 并带建议重试秒数）——不无限等，也不静默丢。
- 受限执行：调用 codesandbox.run_limited（环境净化 / 内存·进程数·单文件限额 / 超时杀整棵进程树 / Linux bubblewrap）。
  一次运行的隔离与限额在 codesandbox，这里只管「什么时候允许跑、跑了多久、占了多少」。
- 回收：每次运行的工作目录（uploads/sbox/<任务号>/）由调用方在结束时删，删不掉的由定时清扫（sweep）兜底；
  清扫还处理代码工坊 72 小时前的临时目录、超容量的预览缓存（按最久未用滚动）、30 天前的登记行。
  **产物与附件不在清扫之列**——那是用户数据，保留策略另有设置。

默认限额取路线图的「同机档」（推理引擎 + 平台同一台机器）：渲染 2 × 256MB、转换 1 × 768MB、脚本 2 × 512MB、
代码 4 × 1024MB，同时在跑总数 5；系统管理员在系统设置里按机器调（Settings 键 sbox_limits，JSON 覆盖默认值）。
进程内计数，单 worker 口径（与 turnstats、_ACTIVE 相同）。
"""
import asyncio
import collections
import contextlib
import datetime as dt
import json
import logging
import os
import shutil
import stat
import sys
import time
from dataclasses import dataclass, field

from . import codesandbox
from .db import SandboxJob, Setting, async_session, sandbox_jobs_mark_stale, sandbox_jobs_prune

log = logging.getLogger(__name__)

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPLOADS = os.path.join(BASE, "uploads")
SBOX_DIR = os.path.join(UPLOADS, "sbox")
PREVIEW_DIR = os.path.join(UPLOADS, "preview")
CODELAB_DIR = os.path.join(UPLOADS, "codelab")

KINDS = ("render", "convert", "script", "codelab")
KIND_LABEL = {"render": "文档渲染", "convert": "格式转换", "script": "模型脚本", "codelab": "代码运行"}
DEFAULT_LIMITS = {
    "caps": {"render": 2, "convert": 1, "script": 2, "codelab": 4},   # 每类同时在跑的上限
    "total": 5,                        # 所有类合计的同时在跑上限（硬顶：各类内存上限 × 份数 = 沙箱可占用的内存硬顶）
    "per_user_running": 1,             # 每人同时在跑的任务数
    "per_user_queued": 3,              # 每人最多排队的任务数，超出直接拒绝
    "queue_max": 32,                   # 队列总长度，超出直接拒绝
    "wait_s": 120,                     # 排队等待上限（秒），超出按超时拒绝
    "mem_mb": {"render": 256, "convert": 768, "script": 512, "codelab": 1024},   # 单次运行的内存上限
    "ttl_s": {"render": 120, "convert": 120, "script": 60, "codelab": 30},       # 单次运行的墙钟上限
    "procs": {"render": 64, "convert": 64, "script": 128, "codelab": 128},       # 单次运行的进程数上限
    "fsize_mb": {"render": 64, "convert": 128, "script": 64, "codelab": 64},     # 单次运行的单文件大小上限
    "workdir_ttl_min": 60,             # 孤儿工作目录：超过这个时长没动过就清
    "codelab_tmp_hours": 72,           # 代码工坊的临时目录保留时长
    "preview_cache_gb": 5,             # 预览缓存容量上限（GB），超出按最久未用滚动清理
}
SETTING_KEY = "sbox_limits"
_ROW_RETENTION_DAYS = 30
_INT_RANGES = {"total": (1, 64), "per_user_running": (1, 8), "per_user_queued": (0, 32), "queue_max": (0, 512),
               "wait_s": (5, 3600), "workdir_ttl_min": (5, 1440), "codelab_tmp_hours": (1, 720),
               "preview_cache_gb": (0, 1024)}


class SandboxBusy(Exception):
    """按策略拒绝（队列已满 / 超出每人在跑或排队的数量 / 排队超时）。str(e) 是给用户看的原因，
    retry_after 是建议的重试秒数（调用方放进 429 / 503 的 Retry-After）。"""

    def __init__(self, msg: str, retry_after: int = 30):
        super().__init__(msg)
        self.retry_after = retry_after


@dataclass
class Job:
    id: int                       # sandbox_jobs 行号（落库失败时为负的进程内序号）
    kind: str
    owner: str
    label: str = ""
    status: str = "queued"        # queued / running / done / failed / cancelled / expired
    created: float = field(default_factory=time.time)
    started: float = 0.0
    finished: float = 0.0
    queue_wait_ms: int = 0
    elapsed_ms: int = 0
    peak_mb: int = 0
    reason: str = ""
    ok: bool = True               # track() 的调用方回填结果
    started_ev: asyncio.Event = field(default_factory=asyncio.Event)


_running: dict[int, Job] = {}
_waiting: list[Job] = []
_recent: collections.deque = collections.deque(maxlen=200)
_cond: asyncio.Condition | None = None
_local_seq = 0
_limits_at: float = 0.0
_limits: dict = dict(DEFAULT_LIMITS)
_disk_at: float = 0.0
_disk: dict = {}
last_sweep: dict = {}


# ---------- 限额（系统管理员可调；Settings 键 sbox_limits，JSON 覆盖默认值） ----------

def _clamp_limits(patch: dict) -> dict:
    """把存下来的 JSON 归一并夹到合法范围；非法的项回落默认。只认认识的键。"""
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULT_LIMITS.items()}
    if not isinstance(patch, dict):
        return out
    for k, (lo, hi) in _INT_RANGES.items():
        v = patch.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        out[k] = int(min(max(v, lo), hi))
    for k in ("caps", "mem_mb", "ttl_s", "procs", "fsize_mb"):
        for kind in KINDS:
            v = (patch.get(k) or {}).get(kind) if isinstance(patch.get(k), dict) else None
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                continue
            hi = 64 if k == "caps" else (16384 if k == "mem_mb" else (3600 if k == "ttl_s" else 4096))
            if k == "caps" and v < 1:
                continue        # 某一类至少留 1 个名额，否则这一类功能整个停摆
            out[k][kind] = int(min(v, hi))
    return out


async def limits() -> dict:
    """当前限额（缓存 5 秒）。读库失败回落默认 / 上一次的值，不影响执行路径。"""
    global _limits_at, _limits
    now = time.time()
    if now - _limits_at < 5.0:
        return _limits
    patch = {}
    try:
        async with async_session() as s:
            row = await s.get(Setting, SETTING_KEY)
            raw = (row.value if row else "") or ""
        if raw:
            patch = json.loads(raw)
    except Exception as e:       # noqa: BLE001 —— 配置坏了不该让沙箱停摆
        log.warning("沙箱限额配置读取失败，按默认 / 上次的值：%s", type(e).__name__)
    _limits = _clamp_limits(patch if isinstance(patch, dict) else {})
    _limits_at = now
    return _limits


async def set_limits(patch: dict) -> dict:
    """保存限额（系统管理员）：与默认值合并后整体落库；返回生效值。"""
    merged = _clamp_limits(patch if isinstance(patch, dict) else {})
    async with async_session() as s:
        row = await s.get(Setting, SETTING_KEY)
        if not row:
            row = Setting(key=SETTING_KEY, value="")
            s.add(row)
        row.value = json.dumps(merged, ensure_ascii=False)
        await s.commit()
    global _limits_at
    _limits_at = 0.0
    return merged


def _cond_get() -> asyncio.Condition:
    global _cond
    if _cond is None:
        _cond = asyncio.Condition()
    return _cond


def _next_id() -> int:
    global _local_seq
    _local_seq += 1
    return _local_seq


def _now_str() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------- 登记（进程内 + sandbox_jobs 表） ----------

async def _persist(job: Job) -> None:
    """把登记行的状态同步到库里。落库失败只记日志：执行路径不等它。"""
    try:
        async with async_session() as s:
            row = await s.get(SandboxJob, job.id)
            if row is not None:
                row.status = job.status
                row.queue_wait_ms = job.queue_wait_ms
                row.elapsed_ms = job.elapsed_ms
                row.peak_mb = job.peak_mb
                row.reason = job.reason[:200]
                if job.started:
                    row.started_at = dt.datetime.fromtimestamp(job.started).strftime("%Y-%m-%d %H:%M:%S")
                if job.finished:
                    row.finished_at = dt.datetime.fromtimestamp(job.finished).strftime("%Y-%m-%d %H:%M:%S")
            await s.commit()
    except Exception as e:       # noqa: BLE001
        log.warning("沙箱任务登记落库失败 job=%s：%s", job.id, type(e).__name__)


async def _alloc(kind: str, owner: str, label: str) -> Job:
    """建一条登记：先落库拿行号（全局唯一、重启不撞），落不了库退回进程内序号（负数）。"""
    job = Job(id=0, kind=kind, owner=owner, label=(label or KIND_LABEL.get(kind, kind))[:160])
    try:
        async with async_session() as s:
            row = SandboxJob(kind=kind, owner=owner, label=job.label, status="queued", created_at=_now_str())
            s.add(row)
            await s.flush()
            job.id = int(row.id)
            await s.commit()
    except Exception as e:       # noqa: BLE001
        job.id = -_next_id()
        log.warning("沙箱任务建登记失败，改用进程内序号：%s", type(e).__name__)
    return job


# ---------- 准入 ----------

def _can_start(job: Job, lim: dict) -> bool:
    if sum(1 for j in _running.values() if j.kind == job.kind) >= lim["caps"].get(job.kind, 1):
        return False
    if len(_running) >= lim["total"]:
        return False
    if sum(1 for j in _running.values() if j.owner == job.owner) >= lim["per_user_running"]:
        return False
    return True


def _start_waiting(lim: dict) -> None:
    """把队里装得下的任务按先来后到开起来。调用方须持锁。"""
    still = []
    for job in _waiting:
        if _can_start(job, lim):
            job.status = "running"
            job.started = time.time()
            job.queue_wait_ms = int((job.started - job.created) * 1000)
            _running[job.id] = job
            job.started_ev.set()
        else:
            still.append(job)
    _waiting[:] = still


async def _drop_waiting(job: Job, lim: dict, status: str, reason: str) -> None:
    """把还在排队的任务移出队列并收尾（超时 / 取消）。调用方须持锁。"""
    if job in _waiting:
        _waiting.remove(job)
    job.status, job.reason, job.finished = status, reason[:200], time.time()
    _recent.append(job)
    _start_waiting(lim)


def position(job: Job) -> int:
    """排队位置（第几位，1 起）；不在队列里为 0。"""
    try:
        return _waiting.index(job) + 1
    except ValueError:
        return 0


async def submit(kind: str, owner: str, label: str = "") -> Job:
    """登记并过准入，不等待：装得下当场开跑；装不下进队列（此后由 admitted() 等它轮到）。
    队列已满 / 超出每人在跑或排队的数量 → 立刻 SandboxBusy。
    两步写法的用处：调用方拿到 Job 就能把它挂到自己的任务号上——排队期间也能答「排第几位」；
    准入判断与调用方建任务在同一处、中间没有 await，不会「建任务时说能排、真去排队时已被拒」。
    调用方随后必须 await admitted(job)，用完调 finish()。"""
    if kind not in KINDS:
        raise ValueError(f"未知的沙箱任务类型：{kind}")
    lim = await limits()
    cond = _cond_get()
    async with cond:
        job, lim = await _admit(kind, owner, label, lim)
        if job.status == "running":
            job.queue_wait_ms = 0        # 同一次调用里就开跑：没有排队（建登记那几十毫秒不算等）
        await _persist(job)
        cond.notify_all()
        return job


async def admitted(job: Job) -> Job:
    """等 submit() 登记的任务轮到开跑并返回它。排队超时 → SandboxBusy（retry_after 更长，登记按 expired 收尾）；
    等待中被取消 → 登记按 cancelled 收尾，异常原样抛出；任务在开跑前就被收尾（调用方建任务失败后 finish 了它）
    → SandboxBusy 带收尾原因。"""
    if job.status != "queued":
        if job.status == "running":
            return job
        raise SandboxBusy(job.reason or "任务未能开始", 30)
    lim = await limits()
    cond = _cond_get()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + lim["wait_s"]
    async with cond:
        while job.status == "queued":
            remain = deadline - loop.time()
            if remain <= 0:
                await _drop_waiting(job, lim, "expired", f"排队超时（等了 {lim['wait_s']} 秒）")
                await _persist(job)
                raise SandboxBusy(
                    f"沙箱排队超时（已等 {lim['wait_s']} 秒，当前 {len(_running)} 个在运行），请稍后再试", 60)
            try:
                await asyncio.wait_for(cond.wait(), remain)
            except asyncio.TimeoutError:
                pass
            except BaseException:
                if job.status == "queued":       # 等待中被取消（调用方断开 / 任务取消）：别把名额留在队里
                    await _drop_waiting(job, lim, "cancelled", "等待中取消")
                    await _persist(job)
                raise
    if job.status != "running":                   # 排队期间被 finish() 收尾（建任务失败等）
        raise SandboxBusy(job.reason or "任务未能开始", 30)
    return job


async def reserve(kind: str, owner: str, label: str = "") -> Job:
    """登记并取得一个运行名额：装得下立即开跑并返回；装不下排队，直到轮到或超时。
    队列已满 / 超出每人在跑或排队的数量 → SandboxBusy；排队超时 → SandboxBusy（retry_after 更长）。
    调用方必须在用完后调 finish()（run() 与 track() 已经包了）。= submit() + admitted()。"""
    return await admitted(await submit(kind, owner, label))


async def _admit(kind: str, owner: str, label: str, lim: dict) -> tuple[Job, dict]:
    """准入检查 + 建登记 + 入队 / 开跑（调用方须持锁）。拒绝抛 SandboxBusy。"""
    mine_q = sum(1 for j in _waiting if j.owner == owner)
    mine_r = sum(1 for j in _running.values() if j.owner == owner)
    if mine_q >= lim["per_user_queued"] or (mine_q + mine_r >= lim["per_user_running"] + lim["per_user_queued"]):
        raise SandboxBusy("你提交给沙箱的任务太多：请等前面的任务结束再提交", 30)
    if _waiting and len(_waiting) >= lim["queue_max"]:
        raise SandboxBusy(
            f"沙箱排队已满（{len(_running)} 个在运行、{len(_waiting)} 个在排队），请稍后再试", 30)
    job = await _alloc(kind, owner, label)
    _waiting.append(job)
    _start_waiting(lim)
    return job, lim


async def finish(job: Job, ok: bool = True, reason: str = "", elapsed_ms: int = 0, peak_mb: int = 0) -> None:
    """归还名额、记账并唤醒排队的任务。run() / track() 会调用；直接用 submit() / reserve() 的调用方必须自己调。
    还在排队中的任务也能收尾（调用方建任务失败时用它撤回名额）。"""
    lim = await limits()
    cond = _cond_get()
    async with cond:
        if job in _waiting:
            _waiting.remove(job)
        _running.pop(job.id, None)
        if job.status != "cancelled":
            job.status = "done" if ok else "failed"
        job.finished = job.finished or time.time()
        job.reason = (reason or job.reason)[:200]
        job.elapsed_ms = elapsed_ms or job.elapsed_ms
        job.peak_mb = peak_mb or job.peak_mb
        if job not in _recent:
            _recent.append(job)
        _start_waiting(lim)
        cond.notify_all()
    await _persist(job)


# ---------- 执行 ----------

def workdir(job: Job) -> str:
    """这次运行专属的工作目录（uploads/sbox/<任务号>/），不存在就建。调用方结束时删；删不掉的由 sweep 兜底。"""
    d = os.path.join(SBOX_DIR, str(job.id))
    os.makedirs(d, exist_ok=True)
    return d


def _rm_error(func, path, _exc) -> None:
    """rmtree 的兜底：Windows 给「文档」这类已知文件夹打只读属性（LibreOffice 以重定向的 USERPROFILE 起来时系统会建
    <home>/Documents），rmdir 对只读目录拒绝访问——清掉只读位再删一次。"""
    try:
        os.chmod(path, stat.S_IWRITE)
    except OSError:
        pass
    try:
        func(path)
    except OSError:
        pass


def _rm_tree(path: str) -> None:
    """删整棵目录；带只读属性的目录也能删（见 _rm_error）。目录已不存在时静默返回。"""
    if not os.path.lexists(path):
        return
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_rm_error)
    else:
        shutil.rmtree(path, onerror=_rm_error)       # type: ignore[call-arg]


async def discard_workdir(path: str, attempts: int = 4) -> bool:
    """任务结束后删工作目录。刚被强杀的进程树在 Windows 上还要几百毫秒才放开文件句柄（soffice 尤其明显），
    第一次 rmtree 会静默失败——隔 0.3 秒再试几次；仍删不掉的留给定时清扫（sweep 按孤儿目录处理），返回是否删净。"""
    for i in range(attempts):
        if not os.path.isdir(path):
            return True
        try:
            _rm_tree(path)
        except OSError:
            pass
        if not os.path.isdir(path):
            return True
        if i < attempts - 1:
            await asyncio.sleep(0.3)
    log.info("沙箱工作目录暂未删净，交给定时清扫：%s", path)
    return False


def limits_for(kind: str, lim: dict | None = None) -> dict:
    """某一类任务的资源限额（喂给 codesandbox.run_limited 的 limits）。"""
    lim = lim or _limits
    return {"mem_mb": lim["mem_mb"][kind], "procs": lim["procs"][kind], "fsize_mb": lim["fsize_mb"][kind]}


async def run(kind: str, owner: str, label: str, argv: list[str], ws: str, *,
              stdin: bytes | None = None, env: dict | None = None, extra_ro: list[str] | None = None) -> dict:
    """登记 → 排队 / 准入 → 受限执行 → 归还名额。返回 codesandbox.run_limited 的结果，另带
    queue_wait_ms（排了多久）与 job_id。SandboxBusy 原样抛出，由调用方决定怎么回应用户。"""
    job = await reserve(kind, owner, label)
    return await run_reserved(job, argv, ws, stdin=stdin, env=env, extra_ro=extra_ro)


async def run_reserved(job: Job, argv: list[str], ws: str, *, stdin: bytes | None = None,
                       env: dict | None = None, extra_ro: list[str] | None = None) -> dict:
    """对已取得名额的任务做受限执行并归还名额（先 reserve() 再执行的两个阶段写法：工作目录要在拿到任务号之后建，
    排队期间的失败也能区分开）。返回同 run()。"""
    lim = await limits()
    try:
        r = await codesandbox.run_limited(argv, ws, ttl=lim["ttl_s"][job.kind], limits=limits_for(job.kind, lim),
                                          env=env, stdin=stdin, extra_ro=extra_ro)
    except BaseException as e:
        await finish(job, ok=False, reason=f"{type(e).__name__}: {str(e)[:120]}")
        raise
    ok = (not r["killed"]) and r["exit"] == 0
    await finish(job, ok=ok, reason="" if ok else ("超时强杀" if r["killed"] else f"退出码 {r['exit']}"),
                 elapsed_ms=r["elapsed_ms"], peak_mb=r.get("peak_mb") or 0)
    return {**r, "queue_wait_ms": job.queue_wait_ms, "job_id": job.id}


def peek(kind: str, owner: str) -> dict:
    """不登记，只看一眼：这一类现在能不能马上跑、排上去会是第几位、会不会被拒绝。spawn_* 用它在建任务前
    快速判断（真正的准入仍以 reserve() 为准）。"""
    lim = _limits
    mine_q = sum(1 for j in _waiting if j.owner == owner)
    mine_r = sum(1 for j in _running.values() if j.owner == owner)
    if mine_q >= lim["per_user_queued"] or (mine_q + mine_r >= lim["per_user_running"] + lim["per_user_queued"]):
        return {"busy": True, "reject": True, "position": 0, "retry_after": 30,
                "msg": "你提交给沙箱的任务太多：请等前面的任务结束再提交"}
    if _waiting and len(_waiting) >= lim["queue_max"]:
        return {"busy": True, "reject": True, "position": 0, "retry_after": 30,
                "msg": f"沙箱排队已满（{len(_running)} 个在运行、{len(_waiting)} 个在排队），请稍后再试"}
    probe = Job(id=0, kind=kind, owner=owner)
    now = _can_start(probe, lim) and not _waiting
    pos = 0 if now else len(_waiting) + 1
    return {"busy": not now, "reject": False, "position": pos,
            "retry_after": 0 if now else max(5, pos * 10), "msg": "" if now else f"沙箱排队中，当前排第 {pos} 位"}


@contextlib.asynccontextmanager
async def track(kind: str, owner: str, label: str = ""):
    """给自带执行器的调用方（代码工坊）用：只登记与准入，不管执行。用法：
        async with sbox.track("codelab", user, name) as job:
            r = await codesandbox.run(...)
            job.ok, job.reason, job.elapsed_ms, job.peak_mb = ...
    块内抛异常按失败收尾；SandboxBusy 在进入块时抛出。"""
    job = await reserve(kind, owner, label)
    t0 = time.time()
    try:
        yield job
    except BaseException as e:
        await finish(job, ok=False, reason=f"{type(e).__name__}: {str(e)[:120]}",
                     elapsed_ms=int((time.time() - t0) * 1000))
        raise
    await finish(job, ok=job.ok, reason=job.reason, elapsed_ms=job.elapsed_ms or int((time.time() - t0) * 1000),
                 peak_mb=job.peak_mb)


# ---------- 可见：几人在用、占了多少 ----------

def _dir_bytes(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def disk_usage(max_age: float = 30.0) -> dict:
    """uploads 下各用途目录的占用（缓存 30 秒：整棵树走一遍在大库上不便宜）。"""
    global _disk_at, _disk
    if time.time() - _disk_at < max_age:
        return _disk
    out = {}
    for name in ("sbox", "preview", "codelab", "chat"):
        p = os.path.join(UPLOADS, name)
        out[name] = _dir_bytes(p) if os.path.isdir(p) else 0
    try:                                    # 对话出稿的产物是 uploads 根下的 job{id}_*.docx 这类散文件
        out["artifacts"] = sum(os.path.getsize(os.path.join(UPLOADS, f)) for f in os.listdir(UPLOADS)
                               if f.startswith("job") and os.path.isfile(os.path.join(UPLOADS, f)))
    except OSError:
        out["artifacts"] = 0
    _disk, _disk_at = out, time.time()
    return out


def usage(username: str | None = None) -> dict:
    """当前占用快照（给所有登录用户的：只有人数与数量，没有用户名）。"""
    lim = _limits
    running_k = {k: sum(1 for j in _running.values() if j.kind == k) for k in KINDS}
    queued_k = {k: sum(1 for j in _waiting if j.kind == k) for k in KINDS}
    mine_r = sum(1 for j in _running.values() if j.owner == username) if username else 0
    mine_q = [j for j in _waiting if j.owner == username] if username else []
    return {"running": len(_running), "queued": len(_waiting),
            "users": len({j.owner for j in _running.values()} | {j.owner for j in _waiting}),
            "by_kind": {"running": running_k, "queued": queued_k, "cap": dict(lim["caps"]),
                        "mem_mb": dict(lim["mem_mb"])},
            "total_cap": lim["total"], "queue_max": lim["queue_max"], "wait_s": lim["wait_s"],
            "per_user": {"running": lim["per_user_running"], "queued": lim["per_user_queued"]},
            "my": {"running": mine_r, "queued": len(mine_q),
                   "position": position(mine_q[0]) if mine_q else 0}}


def brief(username: str | None = None) -> dict:
    """给对话流 meta 帧带的精简占用（D150）：几个在跑 / 上限 / 几个排队 / 我的。"""
    u = usage(username)
    return {"running": u["running"], "cap": u["total_cap"], "queued": u["queued"], "my": u["my"]}


def admin_view() -> dict:
    """系统管理员视角：在 usage() 之上多出「谁在用」与磁盘、清扫、隔离等级、限额全貌。"""
    now = time.time()
    st = codesandbox._status or {}

    def pub(j: Job) -> dict:
        return {"id": j.id, "kind": j.kind, "kind_label": KIND_LABEL.get(j.kind, j.kind), "owner": j.owner,
                "label": j.label[:80], "since_s": int(now - (j.started or j.created)), "position": position(j)}
    return {**usage(), "limits": _limits, "default_limits": DEFAULT_LIMITS,
            "running_jobs": [pub(j) for j in sorted(_running.values(), key=lambda j: j.started)],
            "waiting_jobs": [pub(j) for j in _waiting],
            "recent_done": sum(1 for j in _recent if j.status == "done"),
            "recent_failed": sum(1 for j in _recent if j.status == "failed"),
            "disk": disk_usage(), "last_sweep": last_sweep,
            "isolation": {"level": st.get("level", ""), "label": codesandbox._LABEL.get(st.get("level", ""), ""),
                          "detail": st.get("detail", "")}}


async def recover() -> int:
    """启动时：上次进程遗留的 queued / running 登记行改 failed，并清掉所有沙箱工作目录（此刻不可能有在跑的）。"""
    try:
        n = await sandbox_jobs_mark_stale("服务重启，任务未完成")
    except Exception as e:       # noqa: BLE001
        log.warning("沙箱僵尸登记恢复失败：%s", type(e).__name__)
        n = 0
    try:
        if os.path.isdir(SBOX_DIR):
            for name in os.listdir(SBOX_DIR):
                try:
                    _rm_tree(os.path.join(SBOX_DIR, name))
                except OSError:
                    pass
    except OSError:
        pass
    return n


# ---------- 回收：定时清扫 ----------

def _remove(path: str, rep: dict, counter: str) -> bool:
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            _rm_tree(path)
        else:
            os.remove(path)
        rep[counter] += 1
        return True
    except OSError:
        rep["errors"] += 1
        return False


async def sweep() -> dict:
    """清扫：孤儿工作目录、代码工坊过期临时目录、超容量的预览缓存、30 天前的登记行。产物与附件不动。
    返回本次清理报告（同时留在 last_sweep 供系统设置页展示）。"""
    global last_sweep
    lim = await limits()
    rep = {"at": _now_str(), "workdirs": 0, "codelab_tmp": 0, "preview_files": 0, "preview_bytes": 0,
           "rows": 0, "errors": 0}
    # ① 孤儿工作目录：超过 workdir_ttl_min 没动过、且不属于在跑 / 排队中任务的
    try:
        live = {str(j.id) for j in _running.values()} | {str(j.id) for j in _waiting}
        cutoff = time.time() - lim["workdir_ttl_min"] * 60
        if os.path.isdir(SBOX_DIR):
            for name in os.listdir(SBOX_DIR):
                p = os.path.join(SBOX_DIR, name)
                if name in live:
                    continue
                try:
                    if os.path.getmtime(p) < cutoff:
                        _remove(p, rep, "workdirs")
                except OSError:
                    rep["errors"] += 1
    except OSError:
        rep["errors"] += 1
    # ② 代码工坊的临时目录（_lab_tmp / _lab_home 里的条目）：超过 codelab_tmp_hours 没动过的
    try:
        cutoff = time.time() - lim["codelab_tmp_hours"] * 3600
        if os.path.isdir(CODELAB_DIR):
            for user in os.listdir(CODELAB_DIR):
                for sub in ("_lab_tmp", "_lab_home"):
                    d = os.path.join(CODELAB_DIR, user, sub)
                    if not os.path.isdir(d):
                        continue
                    for name in os.listdir(d):
                        p = os.path.join(d, name)
                        try:
                            if os.path.getmtime(p) < cutoff:
                                _remove(p, rep, "codelab_tmp")
                        except OSError:
                            rep["errors"] += 1
    except OSError:
        rep["errors"] += 1
    # ③ 预览缓存：按容量滚动，超出上限时从最久未访问的开始删，删到 90% 为止
    try:
        cap = int(lim["preview_cache_gb"] * 1_000_000_000)
        files = []
        if os.path.isdir(PREVIEW_DIR):
            for f in os.listdir(PREVIEW_DIR):
                p = os.path.join(PREVIEW_DIR, f)
                try:
                    st = os.stat(p)
                    if os.path.isfile(p):
                        files.append((st.st_atime, st.st_size, p))
                except OSError:
                    continue
        total = sum(sz for _a, sz, _p in files)
        rep["preview_bytes"] = total
        # 预览接口发完没来得及删的临时文件（preview._write_temp 的 tmp- 前缀）：1 小时没动过就回收
        cutoff_tmp = time.time() - 3600
        for f in os.listdir(PREVIEW_DIR):
            p = os.path.join(PREVIEW_DIR, f)
            if f.startswith("tmp-") and os.path.isfile(p):
                try:
                    if os.path.getmtime(p) < cutoff_tmp:
                        _remove(p, rep, "preview_files")
                except OSError:
                    rep["errors"] += 1
        if cap > 0 and total > cap:
            files.sort()
            for _at, sz, p in files:
                if total <= cap * 0.9:
                    break
                if _remove(p, rep, "preview_files"):
                    total -= sz
            rep["preview_bytes"] = total
    except OSError:
        rep["errors"] += 1
    # ④ 登记行：30 天前的
    try:
        rep["rows"] = await sandbox_jobs_prune(_ROW_RETENTION_DAYS)
    except Exception as e:       # noqa: BLE001
        log.warning("沙箱登记行清理失败：%s", type(e).__name__)
        rep["errors"] += 1
    last_sweep = rep
    return rep
