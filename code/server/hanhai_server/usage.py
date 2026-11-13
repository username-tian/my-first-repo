"""模型 token 用量计量（D47a）。

口径（诚实计量，两条路都标 source）：
- api：端点在流末尾回执 usage（OpenAI 兼容流式的空 choices 帧 / 非流式响应体）——精确值；
- est ：端点不回 usage 时的字符估算（qwen 系 tokenizer 中文 ≈ 0.75 token/字，标「估算」不冒充精确）。
高频写独立表 usage_logs，不进审计哈希链（链上只挂治理动作；用量是计量数据）。
"""
import datetime as dt

from .db import UsageLog, async_session

# 中文为主的文本按 0.75 token/字估算（qwen2.5 tokenizer 实测区间 0.6-0.9，取中偏保守）
EST_PER_CHAR = 0.75


def est_tokens(text: str) -> int:
    return round(len(text or "") * EST_PER_CHAR)


def usage_from_api(u: dict | None) -> tuple[int, int] | None:
    """从 OpenAI 兼容 usage 字段取 (prompt, completion)；缺字段返回 None。"""
    if not isinstance(u, dict):
        return None
    p = u.get("prompt_tokens")
    c = u.get("completion_tokens")
    if isinstance(p, int) and isinstance(c, int):
        return p, c
    return None


async def log_usage(username: str, model: str, prompt_tokens: int, completion_tokens: int,
                    source: str, scene: str = "chat", conv_id: int = 0) -> None:
    """记一条用量（尽力而为：失败不影响业务流）。"""
    now = dt.datetime.now()
    try:
        async with async_session() as s:
            s.add(UsageLog(
                ts=now.strftime("%Y-%m-%d %H:%M:%S"), day=now.strftime("%Y-%m-%d"),
                username=username, model=model or "(default)", scene=scene,
                prompt_tokens=int(prompt_tokens), completion_tokens=int(completion_tokens),
                total_tokens=int(prompt_tokens) + int(completion_tokens),
                source="api" if source == "api" else "est", conv_id=conv_id))
            await s.commit()
    except Exception:
        pass  # 计量失败不阻断对话/生成


async def log_usage_mixed(username: str, model: str, api_usage: dict | None,
                          prompt_text: str, completion_text: str,
                          scene: str = "chat", conv_id: int = 0) -> None:
    """API usage 优先，拿不到回退字符估算（source 相应标 api/est）。"""
    got = usage_from_api(api_usage)
    if got:
        await log_usage(username, model, got[0], got[1], "api", scene, conv_id)
    else:
        await log_usage(username, model, est_tokens(prompt_text),
                        est_tokens(completion_text), "est", scene, conv_id)
