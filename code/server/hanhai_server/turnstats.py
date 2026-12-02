"""对话轮次观测（D137，评测报告 2.1）：平台侧的在途 / 排队计数、首字与生成耗时分布、结束原因计数。

为什么要有：评测报告里「6 路并发 9 分半 0 完成」「知识库问答首字 45 秒」只能从外部掐表，事后服务端
没有任何记录能回答时间花在哪——检索？引擎排队？预填？生成？线上 2270 条回答里 52 条是
「（生成中断…」占位，也分不清是模型空输出还是引擎忙。这里把一轮对话拆成四段计时，随流
（stats 事件）、审计明细、运维接口（/api/sys/chatstats）三处落地。

口径：
- inflight    正在服务的对话流数（请求进入到流结束；客户端「停止生成」也算到结束为止）
- 一轮四段    retrieval_ms（检索）→ attach_ms（读附件）→ queue_ms（模型调用发出到引擎回第一个
              字节，减去引擎自报的预填耗时；引擎不报就记 None）→ prefill_ms（引擎自报）→
              decode_ms（首字到末字）。ttft_ms＝请求进入到第一个正文字符。
- finish      completed（正常答完）/ cancelled（客户端断开）/ empty（模型一个字没出）/
              error（异常，code 见记录）/ canned（平台直接作答，没调模型）
- 全部在内存里，进程重启清零；记录不含任何对话文本。
"""
import collections
import time

_T0 = time.time()
_inflight = 0
_finish: collections.Counter = collections.Counter()     # 结束原因计数（进程生命周期内）
_recent: collections.deque = collections.deque(maxlen=500)   # 最近若干轮的计时记录
_ttft: collections.deque = collections.deque(maxlen=300)     # 首字耗时样本（毫秒）
_tps: collections.deque = collections.deque(maxlen=300)      # 解码速度样本（token/秒）
_per_user: collections.Counter = collections.Counter()    # 每人当前在途轮次（D150 按人准入：begin 加、end 减）

CODES = ("UPSTREAM_TIMEOUT", "UPSTREAM_ERROR", "CONTEXT_OVERFLOW", "BUSY", "EMPTY_OUTPUT")


def _pct(samples, p):
    """最近秩百分位；没有样本返回 None。"""
    if not samples:
        return None
    s = sorted(samples)
    return s[max(0, min(len(s) - 1, -(-p * len(s) // 100) - 1))]


class Turn:
    """一轮对话的计时与结束原因。时间戳一律 time.monotonic()，落记录时换算成毫秒。"""

    def __init__(self):
        self.t0 = time.monotonic()
        self.t_retr = None      # 检索结束
        self.t_attach = None    # 附件读取结束
        self.t_first = None     # 第一个正文字符发出的时刻
        self.queue_ms = None    # 引擎排队（平台侧估算）
        self.prefill_ms = None  # 引擎自报的预填耗时
        self.decode_ms = None   # 引擎自报的生成耗时
        self.prompt_n = None
        self.predicted_n = None
        self.model = ""
        self.user = ""
        self.conv_id = None
        self.finish = ""        # completed / cancelled / empty / error / canned
        self.code = ""          # error 时的原因码
        self.think = False
        self.tools = 0
        self.truncated = False

    def ms(self, t):
        """某个阶段结束时刻换算成「距本轮开始的毫秒数」。"""
        return round((t - self.t0) * 1000) if t else None   # round：t0≈1.79e9 时 int() 会把 199.999 截成 199（单测偶发）

    def first_token(self):
        """第一个正文字符（只记第一次）。"""
        if self.t_first is None:
            self.t_first = time.monotonic()

    def record(self) -> dict:
        """换算成对外的记录（毫秒）。"""
        total = self.ms(time.monotonic())
        rec = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "user": self.user, "model": self.model, "conv_id": self.conv_id,
            "finish": self.finish, "code": self.code or None,
            "retrieval_ms": self.ms(self.t_retr), "attach_ms": self.ms(self.t_attach),
            "queue_ms": self.queue_ms, "prefill_ms": self.prefill_ms,
            "ttft_ms": self.ms(self.t_first), "decode_ms": self.decode_ms, "total_ms": total,
            "prompt_tokens": self.prompt_n, "completion_tokens": self.predicted_n,
            "think": self.think or None, "tools": self.tools or None,
            "truncated": self.truncated or None,
        }
        # 检索 / 读附件 / 排队+预填 三段之间可能有空档（拼提示词等），total 不等于各段之和：
        # 另给一个「其他」= 总时长 − 各已知段，运维看分布时不至于对不上账
        known = sum(x for x in (rec["retrieval_ms"], rec["queue_ms"], rec["prefill_ms"], rec["decode_ms"]) if x)
        rec["other_ms"] = max(0, total - known) if rec["ttft_ms"] is not None else None
        return rec


def begin(user: str = "", conv_id=None, think: bool = False) -> Turn:
    """一轮开始：同步计数（这里不能有 await——并发的几个请求要看到逐个递增的在途数）。"""
    global _inflight
    _inflight += 1
    t = Turn()
    t.user, t.conv_id, t.think = user or "", conv_id, bool(think)
    if t.user:
        _per_user[t.user] += 1
    return t


def end(turn: Turn, keep: bool = True) -> dict:
    """一轮结束：落计数与样本，返回记录。keep=False 只减在途数（流根本没开始的请求）。
    同一轮重复调用只算一次（两个计数都不会被多减）。"""
    global _inflight
    if getattr(turn, "ended", False):
        return {}
    turn.ended = True
    _inflight = max(0, _inflight - 1)
    if turn.user and _per_user[turn.user] > 0:
        _per_user[turn.user] -= 1
        if not _per_user[turn.user]:
            del _per_user[turn.user]
    if not keep:
        return {}
    turn.finish = turn.finish or "completed"
    rec = turn.record()
    _finish[turn.finish] += 1
    _recent.append(rec)
    if rec["ttft_ms"] is not None and turn.finish in ("completed", "error"):
        _ttft.append(rec["ttft_ms"])
    if rec["decode_ms"] and rec["completion_tokens"] and rec["decode_ms"] > 500:
        _tps.append(round(rec["completion_tokens"] / (rec["decode_ms"] / 1000), 1))
    return rec


def inflight_now() -> int:
    """此刻在服务的对话流数（随 meta 事件下发给前端做展示）。"""
    return _inflight


def user_inflight(user: str) -> int:
    """这个账号此刻在途的轮次（含刚进门、流还没开始的请求）。D150：按人准入读这个数——
    chat._chat_stream_impl 的检查与 _ACTIVE 登记之间隔着几十个 await，同时到的几个请求数 _ACTIVE 都是 0。"""
    return _per_user[user] if user else 0


def snapshot(recent: int = 50) -> dict:
    """运维快照：在途数、结束原因计数、首字 / 速度分布、最近若干轮记录。只读，不改任何状态。"""
    window = list(_recent)
    called = [r for r in window if r["finish"] in ("completed", "empty", "error")]
    empty = sum(1 for r in called if r["finish"] == "empty")
    ttft = [r["ttft_ms"] for r in window if r["ttft_ms"] is not None and r["finish"] == "completed"]
    total = [r["total_ms"] for r in window if r["finish"] == "completed"]
    return {
        "since_min": int((time.time() - _T0) / 60),
        "inflight": _inflight,
        "finished": dict(_finish),
        "empty_rate": round(empty / len(called), 4) if called else 0.0,
        "ttft_ms": {"n": len(ttft), "p50": _pct(ttft, 50), "p95": _pct(ttft, 95), "max": max(ttft) if ttft else None},
        "total_ms": {"n": len(total), "p50": _pct(total, 50), "p95": _pct(total, 95)},
        "decode_tps": {"n": len(_tps), "p50": _pct(list(_tps), 50)},
        "recent": window[-recent:] if recent > 0 else [],
    }


def reset() -> None:
    """测试 / 基准前清零（线上不调用）。"""
    global _inflight
    _inflight = 0
    _per_user.clear()
    _finish.clear()
    _recent.clear()
    _ttft.clear()
    _tps.clear()
