"""审计：只增 + 带密钥签名的哈希链（防并发分叉：全局锁串行写；ts 含日期并纳入 hash，防改时间）。
B1（D99）：PG 下叠加 pg_advisory_xact_lock——多实例部署时链头读取与插入跨进程串行
（xact 锁随事务提交自动释放；SQLite 单实例仍靠进程内 _wlock）。

签名：hash = HMAC-SHA256(key, prev_hash + 规范化内容) 的十六进制——仍是 64 个字符，列长度不变。
此前是无密钥的 sha256，有库写权限的人可以把整条链重算，校验照样通过；现在没有密钥就造不出
合法的 hash。key 不落库、不写日志、不回显：
  - 环境变量 HANHAI_AUDIT_KEY（≥32 字节随机串）优先；
  - 没设时用 HKDF-SHA256 从 HANHAI_JWT_SECRET 派生（info = "hanhai-audit-chain-v1"），
    现有部署不必新配就能启用签名；开发模式下没配 JWT 密钥时派生自公开的开发默认值（只保证
    链形态一致，不防伪造）。
  ⚠ key 一经使用不能换：换了之后签名段从起点起全部校验失败。所有直接写审计的进程（服务、
    bootstrap 建号、进程内运维脚本）必须用同一把 key；要轮换 JWT 密钥、或把库整库迁到另一套
    环境的部署，应先配好两边相同的 HANHAI_AUDIT_KEY。

旧行兼容：第一次写带签名记录时，在 settings 表记 audit_sig_since（值 = "<第一条带签名记录的
id>|<标记签名>"）。校验时该 id 之前的行按旧的 sha256 规则、之后的行按 HMAC 校验，衔接处的
prev_hash 照常链接。标记本身带 HMAC：只拿到库写权限的人改不动衔接点——否则把签名段按旧规则
重算、再把标记往后挪，校验就通过了。

校验发现不了的三类（与 SECURITY.md「已知边界」同一份清单）：① 截掉链尾（删最后若干条，剩下的链
仍自洽）；② 密钥泄露后的伪造——签名不防拿到密钥的人，外部锚点也补不上，只能靠密钥管理；③ 把整条
链按旧规则重算并删掉标记（之后任何一次审计写入会在新链头重新建立起点，看上去就是一条从未签名的
旧链被升级）。①③ 要外部锚点才补得上（待定）。"""
import asyncio
import datetime as dt
import hashlib
import hmac
import json
import logging
import os

from sqlalchemy import desc, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from . import config as cfg
from .db import AuditLog, IS_PG, Setting

log = logging.getLogger(__name__)

# 全局写锁：SELECT 末条 → 算 hash → INSERT 必须原子化，否则并发下链分叉
_wlock = asyncio.Lock()

_B1_KEY = 97001      # B1 审计链 advisory 锁键（pg_advisory_xact_lock）

_SINCE_KEY = "audit_sig_since"     # settings 表的键（≤64）：签名起点 = 第一条带签名记录的 id
_KDF_INFO = b"hanhai-audit-chain-v1"
_SINCE_TAG = b"hanhai-audit-since-v1|"    # 起点标记的 HMAC 输入前缀（与链记录的输入不重叠）
_MIN_AUDIT_KEY = 32


def _check_audit_key_env() -> None:
    """安全基线：配了 HANHAI_AUDIT_KEY 就必须够长（与 config 的 JWT 弱密钥闸同口径：开发模式放行）。
    在导入期检查——短密钥如果等到写审计时才报错，登录这类后台写的审计会静默缺失。"""
    k = os.environ.get("HANHAI_AUDIT_KEY", "")
    if k and len(k.encode("utf-8")) < _MIN_AUDIT_KEY and not cfg.DEV_MODE:
        raise RuntimeError(
            "拒绝启动：HANHAI_AUDIT_KEY 不足 32 字节。请换成长度 ≥ 32 字节的随机串，"
            "或去掉该变量（改用 HANHAI_JWT_SECRET 派生）。")


_check_audit_key_env()


def _hash(prev: str, payload: str) -> str:
    """旧规则（无密钥 sha256）：只用于校验签名起点之前的旧行。seed.py 的三条种子行也按它写
    （它们先于起点，按旧规则校验）。"""
    return hashlib.sha256((prev + payload).encode()).hexdigest()


def _now() -> str:
    """审计时间戳：必须含日期（保密测评要求），格式固定参与 hash。"""
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _payload(user: str, action: str, obj: str, detail: dict, ts: str) -> str:
    """旧规则的内容串——保持原样，旧行是按它算的。"""
    return f"{ts}|{user}|{action}|{obj}|{detail or {}}"


def _hkdf(ikm: bytes, info: bytes, length: int = 32, salt: bytes = b"") -> bytes:
    """HKDF-SHA256（RFC 5869）：extract + expand；salt 留空即全零（与「不传 salt」等价）。"""
    prk = hmac.new(salt or b"\x00" * 32, ikm, hashlib.sha256).digest()
    out, t = b"", b""
    for i in range(1, -(-length // 32) + 1):
        t = hmac.new(prk, t + info + bytes([i]), hashlib.sha256).digest()
        out += t
    return out[:length]


_key_cache: tuple[bytes, bytes] | None = None     # (来源指纹, 密钥)——指纹只为判断环境变量变没变


def _key() -> bytes:
    """签名密钥（32 字节）：HANHAI_AUDIT_KEY 的字节原样作密钥；没设则由 JWT 密钥经 HKDF 派生。
    JWT 密钥读环境变量 HANHAI_JWT_SECRET，开发模式下没设时与 config.JWT_SECRET（开发默认值）一致。
    按来源指纹缓存：环境变量变了自动重新派生；密钥与来源都不进日志。"""
    global _key_cache
    raw = os.environ.get("HANHAI_AUDIT_KEY", "")
    jwt = os.environ.get("HANHAI_JWT_SECRET", "") or cfg.JWT_SECRET
    fp = hashlib.sha256(raw.encode("utf-8") + b"\x00" + jwt.encode("utf-8")).digest()
    if _key_cache is not None and _key_cache[0] == fp:
        return _key_cache[1]
    key = raw.encode("utf-8") if raw else _hkdf(jwt.encode("utf-8"), _KDF_INFO)
    _key_cache = (fp, key)
    return key


def _canon(user: str, action: str, obj: str, detail: dict, ts: str) -> str:
    """签名段的内容规范化：整条记录编码成一个 JSON 数组——字段边界没有歧义（旧格式靠 | 分隔，
    对象里带 | 时一条合法签名可以挪到别的「对象 / 详情」组合上），键按字典序、无多余空白。
    detail 先过一遍 JSON 往返，按落库后的形态算（整数键、元组落库后会变），读回校验时才能复现。"""
    d = json.loads(json.dumps(detail or {}))
    return json.dumps([ts, user, action, obj, d], ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def _sign(prev: str, payload: str) -> str:
    return hmac.new(_key(), (prev + payload).encode("utf-8"), hashlib.sha256).hexdigest()


def _since_mac(row_id: int) -> str:
    return hmac.new(_key(), _SINCE_TAG + str(row_id).encode(), hashlib.sha256).hexdigest()


def _since_value(row_id: int) -> str:
    """签名起点标记的值：「id|签名」。"""
    return f"{row_id}|{_since_mac(row_id)}"


def _parse_since(value: str) -> tuple[int | None, str]:
    """解析并验签签名起点标记，返回 (起点 id, 错误原因)——原因非空即标记不可信。"""
    rid_s, sep, mac = str(value or "").partition("|")
    if not sep or not (rid_s.isascii() and rid_s.isdigit()):
        return None, "签名起点标记 audit_sig_since 不是「id|签名」的形式（被改动，或来自未知版本）"
    rid = int(rid_s)
    ok = hmac.compare_digest(mac.strip().encode("utf-8", "replace"), _since_mac(rid).encode())
    if not ok:
        return rid, ("签名起点标记 audit_sig_since 的签名对不上：标记被改动，"
                     "或校验方的密钥与写入时不一致")
    return rid, ""


async def _append(s: AsyncSession, user: str, action: str, obj: str, detail: dict | None) -> None:
    """链尾追加一条带签名记录并提交。调用方已持有链锁（进程内 _wlock，PG 另有 advisory 锁），
    所以「读链头 → 写入 → 建立签名起点」跨进程也是串行的，起点只会建一次。"""
    last = (await s.execute(
        select(AuditLog).order_by(desc(AuditLog.id)).limit(1))).scalar_one_or_none()
    prev = last.hash if last else ""
    ts = _now()
    row = AuditLog(ts=ts, user=user, action=action, object=obj,
                   detail=detail or {}, prev_hash=prev,
                   hash=_sign(prev, _canon(user, action, obj, detail or {}, ts)))
    s.add(row)
    await s.flush()                      # 拿到 id：签名起点记的是第一条带签名记录的 id
    if await s.get(Setting, _SINCE_KEY) is None:
        if last is not None:
            # 升级后的第一次写入会走到这里一次（正常）；之后再出现 = 标记曾被删除——改库的人绕过签名的
            # 痕迹之一（见模块说明）。库里留不下这个痕迹，记进服务日志。
            log.warning("审计链没有签名起点标记：已在审计记录 #%s 重新建立，它之前的记录按旧规则校验", row.id)
        s.add(Setting(key=_SINCE_KEY, value=_since_value(row.id), updated_by="system"))
    await s.commit()


async def write(s: AsyncSession, user: str, action: str, obj: str,
                detail: dict | None = None) -> None:
    """写一条审计记录并提交。commit 必须在锁内——否则下一个写者看不到未提交行，
    会取到相同 prev_hash 导致链分叉（SQLite 各连接互不可见未提交数据）。

    注意：锁段＝调用方**整个事务**的提交（含调用方在 s 上的其他写入）。治理类
    动作（审批/授权/密级变更）需要这种"动作+审计"同事务原子性，用本函数；
    高频事件（登录/顶替/计量类）请用 write_bg——独立短事务，锁段只剩本条审计
    行的提交（D83：登录风暴 200 并发被主事务提交串行在链锁上，实测 16s 墙）。"""
    async with _wlock:
        if IS_PG:      # B1（D99）：跨实例链锁——锁段=本事务提交
            await s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _B1_KEY})
        await _append(s, user, action, obj, detail)


async def write_bg(user: str, action: str, obj: str,
                   detail: dict | None = None) -> None:
    """高频事件审计：独立短事务落链（锁段≈单行 commit，PG 实测 ~1ms）。
    链序与持久性与 write() 完全一致；代价是不与调用方事务原子（事件记录允许
    微秒级先行/后行，ts 参与哈希保序可验）。"""
    from .db import async_session
    async with _wlock:
        async with async_session() as sa:
            if IS_PG:  # B1（D99）：跨实例链锁（与 write() 同键同语义）
                await sa.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _B1_KEY})
            await _append(sa, user, action, obj, detail)


async def write_quiet(user: str, action: str, obj: str,
                      detail: dict | None = None) -> None:
    """容错写审计：独立短事务；写失败只记一条 warning，不向调用方抛。用在「响应不能被审计
    拖垮」的留痕上（切片预览的导出 / 拒绝留痕、登出）。代价要认：审计写失败时这一次动作
    就没有留痕——治理动作（审批 / 授权 / 配置）不要用它，那些必须与动作同事务，用 write()。"""
    try:
        await write_bg(user, action, obj, detail)
    except Exception as e:      # noqa: BLE001
        log.warning("审计写入失败，这一条没有留痕：user=%s action=%s object=%s（%s）",
                    user, action, obj, str(e).strip()[:200] or type(e).__name__)


def _bad(res: dict, bad_id, reason: str) -> dict:
    res.update(ok=False, first_bad_id=bad_id, first_bad_reason=reason)
    return res


async def verify_chain(s: AsyncSession) -> dict:
    """校验整条链，定位第一条坏记录。

    返回 {ok, checked, signed_from, first_bad_id, first_bad_reason, total, broken}：
      checked           连续通过校验的条数（ok 时 = total；第一条就坏时为 0）
      signed_from       签名起点（第一条带签名记录的 id）；链上还没有带签名记录时为 None
      first_bad_id      第一条坏记录的 id；坏的是起点标记时取它声称的起点（解析得出的话），否则 None
      first_bad_reason  原因
      total / broken    旧行为保留：总条数、校验不过的条数（断点之后的行仍逐条数）"""
    rows = (await s.execute(
        select(AuditLog).order_by(AuditLog.id))).scalars().all()
    res = {"ok": True, "checked": 0, "signed_from": None, "first_bad_id": None,
           "first_bad_reason": "", "total": len(rows), "broken": 0}
    since = None
    st = await s.get(Setting, _SINCE_KEY)
    if st is None:
        if rows:        # 有记录却没有起点标记：不能默认按旧规则放行（删标记即可绕过签名）
            res["broken"] = len(rows)
            return _bad(res, None, "缺少签名起点标记 audit_sig_since：标记被删除，或升级后还没有写入过"
                                   "带签名的记录（任何一次审计写入后会自动建立，再校验一次）")
    else:
        sid, err = _parse_since(st.value)
        res["signed_from"] = sid
        if err:
            res["broken"] = len(rows)
            return _bad(res, sid, err)
        if not any(r.id == sid for r in rows):
            res["broken"] = len(rows)
            return _bad(res, sid, f"签名起点记录 #{sid} 不在链上：它或它之前的记录被删除，或整条链被清空")
        since = sid
    prev, prev_id, first = "", 0, None
    for r in rows:
        signed = since is not None and r.id >= since
        expect = (_sign(prev, _canon(r.user, r.action, r.object, r.detail or {}, r.ts)) if signed
                  else _hash(prev, _payload(r.user, r.action, r.object, r.detail or {}, r.ts)))
        why = ""
        if r.prev_hash != prev:      # 断链 = 删除/乱序，或本条被插入、上一条被替换
            if not prev_id:
                why = f"prev_hash 不衔接：首条记录 #{r.id} 的 prev_hash 应为空——它前面还有被删掉的记录，或它是被插入的"
            elif r.id != prev_id + 1:      # PG 序列本来就会有空洞，所以不报「缺了几条」，只说对不上
                why = f"prev_hash 不衔接：上一条 #{prev_id} 与本条 #{r.id} 之间有记录被删除，或本条是插入的"
            else:
                why = f"prev_hash 不衔接：本条被插在 #{prev_id} 之后，或 #{prev_id} 被替换"
        elif r.hash != expect:
            why = ("签名不符：内容或时间被改，或校验方的密钥与写入时不一致" if signed
                   else "哈希不符：内容或时间被改，哈希没有跟着重算")
        if why:
            res["broken"] += 1
            if first is None:
                first = (r.id, f"#{r.id} {why}")
        elif first is None:
            res["checked"] += 1
        prev, prev_id = r.hash, r.id
    if first is not None:
        _bad(res, first[0], first[1])
    return res
