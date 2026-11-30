"""坐席授权 license（F9，D97 批）：机器指纹 + 坐席数 + 节点数 + 有效期 + HMAC 签名。

口径（报价单「10 坐席 + 节点扩容」的机制支撑）：
- 超席策略 = 软告警 + 审计（**不硬阻断业务**——涉密环境可用性优先，授权争议线下解决）；
- 三员可见授权状态（GET /api/license）；指纹由部署机现场读取后线下申请 license；
- 签名密钥为构建期内置（防手改 license 文本；对持有源码者不设防——授权管理非安全边界）。
"""
import datetime as dt
import hashlib
import hmac
import json
import platform
import uuid

_SECRET = b"hanhai-license-v1-2026"     # 构建期内置（随版本可换）


def fingerprint() -> str:
    """部署机指纹：主机名 + 网卡 MAC + 架构 的 sha256 前 24 位。"""
    raw = f"{platform.node()}|{uuid.getnode()}|{platform.machine()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def make_license(fp: str, seats: int, nodes: int, days: int, key: bytes = _SECRET) -> str:
    payload = {"fp": fp, "seats": int(seats), "nodes": int(nodes),
               "expire": (dt.date.today() + dt.timedelta(days=int(days))).isoformat()}
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    sig = hmac.new(key, body.encode(), hashlib.sha256).hexdigest()
    return body + "." + sig


def verify(text: str, key: bytes = _SECRET) -> "dict | None":
    """校验签名与结构；非法返回 None（不抛——调用方据此走未授权口径）。"""
    try:
        body, sig = text.strip().rsplit(".", 1)
        want = hmac.new(key, body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, want):
            return None
        d = json.loads(body)
        if not isinstance(d, dict) or "fp" not in d or "seats" not in d:
            return None
        return d
    except Exception:
        return None


def status(license_text: str, active_business_users: int) -> dict:
    """授权状态汇总（三员可见）：有效性/指纹匹配/坐席占用/到期/告警项。"""
    d = verify(license_text) if license_text else None
    out = {"licensed": bool(d), "fingerprint": fingerprint(),
           "seats": 0, "nodes": 0, "expire": "", "days_left": None,
           "used": active_business_users, "usage": 0.0, "warnings": []}
    if not d:
        out["warnings"].append("未配置 license（未授权状态：功能不受限，仅提示）")
        return out
    out.update(seats=int(d.get("seats") or 0), nodes=int(d.get("nodes") or 0),
               expire=str(d.get("expire") or ""))
    try:
        days = (dt.date.fromisoformat(out["expire"]) - dt.date.today()).days
    except ValueError:
        days = None
    out["days_left"] = days
    if d.get("fp") and d["fp"] != out["fingerprint"]:
        out["warnings"].append("指纹不匹配（license 与本机不符）")
    if days is not None and days < 0:
        out["warnings"].append(f"license 已过期 {abs(days)} 天")
    elif days is not None and days <= 30:
        out["warnings"].append(f"license 将于 {days} 天后到期")
    if out["seats"] and active_business_users > out["seats"]:
        out["warnings"].append(
            f"超席：占用 {active_business_users} / 授权 {out['seats']}（软告警，不阻断）")
    out["usage"] = round(active_business_users / out["seats"], 3) if out["seats"] else 0.0
    return out
