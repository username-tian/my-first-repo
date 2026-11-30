"""客户端真实 IP 解析（D104）：可信代理链下采信 X-Forwarded-For。

背景：Docker 交付拓扑 nginx(front) 反代 app——request.client.host 恒为 front 容器
内网 IP，登录审计 IP（D57 入链字段）失真、开户申请按 IP 限流退化为全站共享桶。
口径：X-Forwarded-For 可被任意客户端伪造，仅当**直连 peer 命中可信代理列表**
（config.TRUSTED_PROXY，交付=front 固定 IP）时才采信；未配置=一律直连 peer。
"""
import ipaddress

from starlette.requests import Request


def _trusted(ip: str) -> bool:
    """peer 是否可信代理：精确 IP 或 CIDR（配置见 config.TRUSTED_PROXY）。"""
    for ent in _PROXIES:
        try:
            if "/" in ent:
                if ipaddress.ip_address(ip) in ipaddress.ip_network(ent, strict=False):
                    return True
            elif ip == ent:
                return True
        except ValueError:
            continue      # 配置项非法（如主机名）跳过，不让单条坏配置炸登录
    return False


def _load() -> list:
    from .config import TRUSTED_PROXY
    return TRUSTED_PROXY


_PROXIES = _load()    # 模块级快照（与 config 其它项同口径：启动时定形）


def client_ip(request: Request) -> str:
    """真实客户端 IP：peer 可信 → 从 X-Forwarded-For 最右往左跳过可信代理，
    首个非可信即客户端；peer 不可信/头缺失 → 直连 peer。"""
    peer = request.client.host if request.client else ""
    if not peer or not _trusted(peer):
        return peer
    chain = [s.strip() for s in request.headers.get("x-forwarded-for", "").split(",")
             if s.strip()]
    if not chain:
        return peer
    for ip in reversed(chain):
        if not _trusted(ip):
            return ip
    return chain[0]      # 全链可信（多级同网代理）：取最左（原始客户端）
