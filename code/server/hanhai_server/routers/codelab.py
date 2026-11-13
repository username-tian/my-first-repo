"""代码工坊（code-interpreter v1，落地 decisions 待讨论#2）：Python 沙箱执行 + 每账号持久工作区 + AI 助手。

边界与治理（D16）：
- 仅 Python（stdlib 环境即可跑；三方库随部署按需装）；子进程 30s 强杀，输出 64KB 截断；
- 工作区 = uploads/codelab/<账号>/，跨轮持久——"半会话式"：每轮独立进程、文件共享可 import；
- 信任级与 sandbox.py 一致（进程级隔离 + TTL 强杀）；生产容器化沿用 sandbox 的 Docker 规划；
- 运行 / AI 调用均写审计；文件名做穿越校验，仅限工作区内平铺文件。
"""
import asyncio
import datetime as dt
import os
import sys
import time

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import config as cfg
from ..audit import write
from ..auth import current_user
from ..config import LLM_API_KEY
from ..db import async_session
from ..sandbox import UPLOADS

router = APIRouter(prefix="/api/codelab", tags=["codelab"])

TTL = 30                 # 单次运行超时（秒）
OUT_CAP = 64 * 1024      # 输出截断


def _ws(username: str) -> str:
    d = os.path.join(UPLOADS, "codelab", username)
    os.makedirs(d, exist_ok=True)
    return d


def _safe_name(name: str) -> str:
    n = os.path.basename((name or "").strip())
    if not n or n in (".", "..") or n.startswith("_lab"):
        raise HTTPException(400, "非法文件名")
    return n


class RunIn(BaseModel):
    code: str


@router.post("/run")
async def run_code(b: RunIn, u=Depends(current_user)):
    ws = _ws(u.username)
    entry = os.path.join(ws, "_lab_main.py")
    with open(entry, "w", encoding="utf-8") as f:
        f.write(b.code or "")
    t0 = time.time()
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "_lab_main.py", cwd=ws,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    killed = False
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=TTL)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        killed = True
        out, err = b"", b""
    elapsed = int((time.time() - t0) * 1000)
    async with async_session() as s:
        await write(s, u.username, "codelab_run",
                    f"{len(b.code or '')}B exit={proc.returncode} {elapsed}ms")
        await s.commit()
    return {"exit": proc.returncode if not killed else -1,
            "killed": killed,
            "stdout": out.decode("utf-8", "replace")[:OUT_CAP],
            "stderr": (err.decode("utf-8", "replace")[:OUT_CAP]
                       or (f"超时 {TTL}s 强杀（检查死循环 / 等待输入）" if killed else "")),
            "elapsed_ms": elapsed}


@router.get("/files")
async def files(u=Depends(current_user)):
    ws = _ws(u.username)
    items = []
    for n in sorted(os.listdir(ws)):
        if n.startswith("_lab"):
            continue
        p = os.path.join(ws, n)
        if os.path.isfile(p):
            items.append({"name": n, "size": os.path.getsize(p),
                          "ts": dt.datetime.fromtimestamp(
                              os.path.getmtime(p)).strftime("%m-%d %H:%M")})
    return items


@router.get("/file")
async def read_file(name: str, u=Depends(current_user)):
    n = _safe_name(name)
    p = os.path.join(_ws(u.username), n)
    if not os.path.isfile(p):
        raise HTTPException(404, "文件不存在")
    with open(p, "r", encoding="utf-8", errors="replace") as f:
        return {"name": n, "content": f.read()[:OUT_CAP]}


class AiIn(BaseModel):
    code: str
    error: str = ""
    question: str = ""


@router.post("/ai")
async def ai_help(b: AiIn, u=Depends(current_user)):
    """AI 助手：解释代码 / 修复报错 / 自由提问（带代码与报错上下文，走平台模型端点）。"""
    q = b.question.strip() or ("请修复以下 Python 代码的报错，给出修正后的完整代码与一句原因说明。"
                               if b.error else "请解释以下 Python 代码做了什么，并指出可改进之处。")
    if not cfg.LLM_BASE_URL:
        return {"live": False,
                "answer": "未配置推理端点（系统设置 → 推理端点），AI 助手暂不可用；代码运行不受影响。"}
    prompt = (f"你是内网知识平台的编程助手。{q}\n\n代码：\n```python\n{(b.code or '')[:6000]}\n```\n"
              + (f"运行报错：\n```\n{b.error[:2000]}\n```" if b.error else ""))
    headers = {"Authorization": f"Bearer {LLM_API_KEY}"} if LLM_API_KEY else {}
    try:
        async with httpx.AsyncClient(timeout=90) as cli:
            resp = await cli.post(f"{cfg.LLM_BASE_URL}/chat/completions", headers=headers,
                                  json={"model": cfg.LLM_MODEL, "stream": False,
                                        "messages": [{"role": "user", "content": prompt}]})
            resp.raise_for_status()
            answer = resp.json()["choices"][0]["message"]["content"] or ""
    except Exception as e:
        return {"live": False, "answer": f"AI 调用失败：{str(e)[:160]}"}
    async with async_session() as s:
        await write(s, u.username, "codelab_ai", q[:48])
        await s.commit()
    return {"live": True, "answer": answer}
