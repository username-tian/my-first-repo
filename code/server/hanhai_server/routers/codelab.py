"""代码工坊（code-interpreter v1，落地 decisions 待讨论#2）：Python 沙箱执行 + 每账号持久工作区 + AI 助手。

边界与治理（D16 / D35）：
- 运行仅 Python（stdlib 环境即可跑；三方库随部署按需装）；子进程 30s 强杀，输出 64KB 截断；
  其余语言可导入 / 编辑 / 下载 / AI 辅助，但不执行（沙箱安全边界，涉密红线）；
- 工作区 = uploads/codelab/<账号>/，跨轮持久，支持子目录（D35：本地项目 zip 导入保留结构）；
- 语言识别四层（D35）：后缀 → 专用文件名（Makefile/Dockerfile…）→ shebang → 内容特征打分；
  编辑器徽标与 AI 提示词均按识别结果注入，AI 回答语言自动跟随当前文件；
- zip 导入仅收代码/文本类文件（扩展名白名单 + UTF-8/GBK 文本校验），防 zip-slip，限 500 个 / 单文件 2MB / 共 20MB；
- 运行 / AI 调用 / 导入均写审计；路径做穿越校验（拒绝绝对路径、盘符、..），仅限工作区内。
"""
import asyncio
import datetime as dt
import io
import os
import sys
import time
import zipfile

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

from .. import config as cfg
from ..audit import write
from ..auth import current_user
from ..config import LLM_API_KEY
from ..db import User, async_session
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


def _safe_rel(p: str) -> str:
    """工作区相对路径（D35）：允许子目录，拒绝穿越 / 绝对路径 / 盘符 / 保留前缀。"""
    p = (p or "").strip().replace("\\", "/")
    if not p or len(p) > 200 or p.startswith("/") or ":" in p or "\x00" in p:
        raise HTTPException(400, "非法路径")
    segs = p.split("/")
    if any(s in ("", ".", "..") for s in segs) or segs[0].startswith("_lab"):
        raise HTTPException(400, "非法路径")
    return "/".join(segs)


# ---- 语言识别（D35）：后缀 → 专用文件名 → shebang → 内容特征，四层自动判定 ----
LANG_BY_EXT = {
    ".py": "Python", ".pyw": "Python", ".pyi": "Python",
    ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TSX", ".jsx": "JSX",
    ".vue": "Vue", ".svelte": "Svelte",
    ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin",
    ".c": "C", ".h": "C/C++", ".cpp": "C++", ".cc": "C++", ".cxx": "C++", ".hpp": "C++",
    ".cs": "C#", ".go": "Go", ".rs": "Rust", ".rb": "Ruby", ".php": "PHP",
    ".swift": "Swift", ".m": "Objective-C", ".mm": "Objective-C",
    ".sh": "Shell", ".bash": "Shell", ".zsh": "Shell",
    ".bat": "Batch", ".cmd": "Batch", ".ps1": "PowerShell",
    ".sql": "SQL", ".r": "R", ".pl": "Perl", ".lua": "Lua", ".dart": "Dart",
    ".html": "HTML", ".htm": "HTML", ".css": "CSS", ".scss": "SCSS", ".less": "Less",
    ".json": "JSON", ".yaml": "YAML", ".yml": "YAML", ".toml": "TOML",
    ".ini": "INI", ".cfg": "配置", ".conf": "配置", ".env": "环境变量",
    ".xml": "XML", ".proto": "Protobuf", ".md": "Markdown",
    ".txt": "文本", ".csv": "CSV", ".gradle": "Gradle", ".cmake": "CMake",
    ".properties": "配置", ".editorconfig": "配置", ".lock": "锁文件",
}
SPECIAL_NAMES = {
    "makefile": "Makefile", "gnumakefile": "Makefile", "dockerfile": "Dockerfile",
    ".gitignore": "Git 忽略", ".gitattributes": "Git 属性", ".dockerignore": "Docker 忽略",
    ".env": "环境变量", ".npmrc": "npm 配置", ".python-version": "Python 版本",
    ".node-version": "Node 版本", "cmakelists.txt": "CMake", "rakefile": "Rake",
    "gemfile": "Ruby Gemfile",
}
SHEBANGS = (("python", "Python"), ("node", "JavaScript"), ("bash", "Shell"),
            ("ruby", "Ruby"), ("perl", "Perl"), ("powershell", "PowerShell"))
_LANG_MARKS = [  # 无后缀无 shebang 时按内容特征打分（覆盖面不求全，识别不了就按通用代码处理）
    ("Python", ("def ", "import ", "elif ", "print(")),
    ("JavaScript", ("function ", "const ", "=>", "console.log")),
    ("Go", ("func ", "package ")),
    ("Rust", ("fn ", "let mut ")),
    ("Java", ("public class", "System.out.")),
    ("C/C++", ("#include <",)),
    ("Shell", ("echo ", "esac", "fi\n")),
]
LANG_FENCE = {"Python": "python", "JavaScript": "javascript", "TypeScript": "typescript",
              "TSX": "tsx", "JSX": "jsx", "Vue": "vue", "Svelte": "svelte",
              "Java": "java", "Kotlin": "kotlin", "C": "c", "C/C++": "c", "C++": "cpp",
              "C#": "csharp", "Go": "go", "Rust": "rust", "Ruby": "ruby", "PHP": "php",
              "Swift": "swift", "Objective-C": "objc", "Shell": "bash", "Batch": "batch",
              "PowerShell": "powershell", "SQL": "sql", "R": "r", "Perl": "perl",
              "Lua": "lua", "Dart": "dart", "HTML": "html", "CSS": "css",
              "SCSS": "scss", "Less": "less", "JSON": "json", "YAML": "yaml",
              "TOML": "toml", "INI": "ini", "XML": "xml", "Protobuf": "proto",
              "Markdown": "markdown", "CSV": "csv", "Makefile": "makefile",
              "Dockerfile": "dockerfile", "CMake": "cmake", "Gradle": "gradle"}


def _lang_of(name: str, head: str = "") -> str:
    base = (name or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1].strip().lower()
    if base in SPECIAL_NAMES:
        return SPECIAL_NAMES[base]
    ext = os.path.splitext(base)[1]
    if ext in LANG_BY_EXT:
        return LANG_BY_EXT[ext]
    h = (head or "")[:500].lstrip()
    if h.startswith("#!"):
        for k, v in SHEBANGS:
            if k in h.lower():
                return v
    best, n = "", 0
    for lang, marks in _LANG_MARKS:
        c = sum(h.count(m) for m in marks)
        if c > n:
            best, n = lang, c
    return best


def _fence(lang: str) -> str:
    return LANG_FENCE.get(lang, "")


class RunIn(BaseModel):
    code: str
    entry: str = ""        # 工作区入口文件：先把编辑器内容写回该文件，再以其为入口运行（D35）
    lang: str = ""         # 草稿语言 id（D54：不锁死 Python——python/node/…，缺省 python 兼容旧端）


# ---------- 多语言运行时（D54）：注册表 + 自动探测，语言不锁死 ----------
# 约束对所有语言一致：cwd=个人工作区、TTL 强杀、输出截断（沙箱口径不随语言放宽）。
def _detect_node() -> str:
    """便携 node（交付/开发树 tools/）优先，其次 PATH；都没有返回空（该语言不可运行）。
    路径：…/hanhai/code/server/hanhai_server/routers → 上四级 = 仓库根，tools/node…"""
    import shutil
    portable = os.path.normpath(os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "..", "..", "tools", "node-v22.14.0-win-x64", "node.exe"))
    if os.path.isfile(portable):
        return portable
    return shutil.which("node") or ""


RUNTIMES: dict[str, dict] = {
    "python": {"label": "Python", "exts": (".py", ".pyw", ".pyi"),
               "exe": sys.executable, "draft": "_lab_main.py"},
    "node": {"label": "JavaScript（Node）", "exts": (".js", ".mjs", ".cjs"),
             "exe": _detect_node(), "draft": "_lab_main.js"},
}


def _rt_for_path(name: str) -> dict | None:
    low = name.lower()
    for rt in RUNTIMES.values():
        if low.endswith(rt["exts"]):
            return rt
    return None


@router.get("/runtimes")
async def runtimes(u: User = Depends(current_user)):
    """可用语言（前端据此显示语言选择器；探测不到运行时的语言置 ready=false 不可选）"""
    return [{"id": k, "label": v["label"], "ready": bool(v["exe"]),
             "exts": list(v["exts"])} for k, v in RUNTIMES.items()]


@router.post("/run")
async def run_code(b: RunIn, u: User = Depends(current_user)):
    ws = _ws(u.username)
    if b.entry:
        rp = _safe_rel(b.entry)
        rt = _rt_for_path(rp)
        if not rt:
            supported = " / ".join(v["label"] for v in RUNTIMES.values())
            raise HTTPException(400, f"该文件语言运行时未接入（当前支持：{supported}）")
        if not rt["exe"]:
            raise HTTPException(400, f"{rt['label']} 运行时未安装（联系系统管理员）")
        target = os.path.join(ws, *rp.split("/"))
        os.makedirs(os.path.dirname(target) or ws, exist_ok=True)   # 子目录入口首次写回时目录可能不存在
        with open(target, "w", encoding="utf-8") as f:   # 编辑器内容写回，保证所见即所跑
            f.write(b.code or "")
        argv = (rt["exe"], rp)
        label = rp
    else:
        rt = RUNTIMES.get(b.lang) or RUNTIMES["python"]
        if not rt["exe"]:
            raise HTTPException(400, f"{rt['label']} 运行时未安装（联系系统管理员）")
        target = os.path.join(ws, rt["draft"])
        with open(target, "w", encoding="utf-8") as f:
            f.write(b.code or "")
        argv = (rt["exe"], rt["draft"])
        label = rt["draft"]
    t0 = time.time()
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=ws,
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
                    f"{label} {len(b.code or '')}B exit={proc.returncode} {elapsed}ms")
        await s.commit()
    return {"exit": proc.returncode if not killed else -1,
            "killed": killed,
            "stdout": out.decode("utf-8", "replace")[:OUT_CAP],
            "stderr": (err.decode("utf-8", "replace")[:OUT_CAP]
                       or (f"超时 {TTL}s 强杀（检查死循环 / 等待输入）" if killed else "")),
            "elapsed_ms": elapsed}


@router.get("/files")
async def files(u=Depends(current_user)):
    """工作区文件树（D35：递归含子目录，逐文件带自动识别语言）。"""
    ws = _ws(u.username)
    items = []
    for root, dirs, fnames in os.walk(ws):
        dirs[:] = [d for d in dirs if not d.startswith("_lab")]
        for fn in fnames:
            if fn.startswith("_lab"):
                continue
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, ws).replace("\\", "/")
            try:
                with open(full, "r", encoding="utf-8", errors="replace") as f:
                    head = f.read(400)
            except Exception:
                head = ""
            items.append({"name": rel, "size": os.path.getsize(full),
                          "ts": dt.datetime.fromtimestamp(
                              os.path.getmtime(full)).strftime("%m-%d %H:%M"),
                          "lang": _lang_of(fn, head)})
    items.sort(key=lambda x: x["name"])
    return items


@router.get("/file")
async def read_file(name: str, download: int = 0, u=Depends(current_user)):
    rp = _safe_rel(name)
    p = os.path.join(_ws(u.username), *rp.split("/"))
    if not os.path.isfile(p):
        raise HTTPException(404, "文件不存在")
    if download:
        from urllib.parse import quote
        from fastapi.responses import Response
        with open(p, "rb") as f:
            data = f.read()
        return Response(data, media_type="application/octet-stream",
                        headers={"Content-Disposition": "attachment; filename*=UTF-8''"
                                 + quote(rp.rsplit("/", 1)[-1])})
    with open(p, "r", encoding="utf-8", errors="replace") as f:
        return {"name": rp, "content": f.read()[:OUT_CAP], "lang": _lang_of(rp)}


class SaveIn(BaseModel):
    name: str
    content: str = ""


@router.post("/save")
async def save_file(b: SaveIn, u=Depends(current_user)):
    """把编辑器内容保存为工作区文件（跨轮持久；支持子目录路径，防穿越，写审计）。"""
    rp = _safe_rel(b.name)
    target = os.path.join(_ws(u.username), *rp.split("/"))
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(target, "w", encoding="utf-8") as f:
        f.write(b.content or "")
    async with async_session() as s:
        await write(s, u.username, "codelab_save", rp, {"bytes": len(b.content or "")})
        await s.commit()
    return {"ok": True, "name": rp, "size": len(b.content or "")}


class AiIn(BaseModel):
    code: str
    error: str = ""
    question: str = ""
    model: str = ""          # 指定模型（须在该账号开放名单内，否则回退默认）
    path: str = ""           # 当前编辑文件（工作区相对路径，用于语言识别与提示词注入）
    context: list = []       # 附带参考文件（≤3 个工作区相对路径，AI 一并参考）


# zip 导入限额（D35）：只收代码/文本，防炸弹与穿越
IMP_MAX_FILES, IMP_MAX_FILE, IMP_MAX_TOTAL, IMP_MAX_DEPTH = 500, 2 * 1024 * 1024, 20 * 1024 * 1024, 8


@router.post("/import")
async def import_zip(file: UploadFile = File(...), u=Depends(current_user)):
    """导入本地代码项目 zip（D35）：保留目录结构，落至工作区子目录。

    只收代码/文本类（扩展名白名单 + UTF-8/GBK 文本校验，GBK 自动转 UTF-8）；
    拒 zip-slip（../、绝对路径、盘符）；限 500 个文件 / 单文件 2MB / 总量 20MB / 深度 8。
    """
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(400, "仅支持 .zip 包")
    data = await file.read()
    if len(data) > 50 * 1024 * 1024:
        raise HTTPException(400, "zip 包过大（>50MB）")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception:
        raise HTTPException(400, "zip 解析失败")
    ws = _ws(u.username)
    stem = _safe_name(file.filename[:-4])
    project, k = stem, 2
    while os.path.exists(os.path.join(ws, project)):
        project, k = f"{stem}-{k}", k + 1
    dest = os.path.join(ws, project)

    entries = [i for i in zf.infolist() if not i.is_dir()]
    norm = [i.filename.replace("\\", "/").lstrip("/") for i in entries]

    def _shaped_ok(n: str) -> bool:
        return (not any(s in ("", ".", "..") for s in n.split("/"))) and ":" not in n

    # GitHub 式包去掉共同顶层目录——判定只看路径合法的条目，防 zip-slip 项干扰剥壳；
    # 只剥真正带共同前缀的条目，其余保持原样交由校验拒收
    clean = [n for n in norm if _shaped_ok(n)]
    prefix = ""
    if clean and all("/" in n for n in clean) and len({n.split("/", 1)[0] for n in clean}) == 1:
        prefix = clean[0].split("/", 1)[0] + "/"

    n = skipped = total = 0
    for info, raw in zip(entries, norm):
        if n >= IMP_MAX_FILES or total > IMP_MAX_TOTAL:
            skipped += len(entries) - n - skipped
            break
        rel = raw[len(prefix):] if prefix and raw.startswith(prefix) else raw
        segs = rel.split("/")
        base = segs[-1].lower()
        if (info.file_size > IMP_MAX_FILE or len(segs) > IMP_MAX_DEPTH
                or any(s in ("", ".", "..") for s in segs) or ":" in rel
                or not (os.path.splitext(base)[1] in LANG_BY_EXT or base in SPECIAL_NAMES)):
            skipped += 1
            continue
        payload = zf.read(info)
        try:
            payload.decode("utf-8")
        except UnicodeDecodeError:
            try:                                  # 中文 Windows 项目常见 GBK，转 UTF-8 落盘
                payload = payload.decode("gbk").encode("utf-8")
            except Exception:
                skipped += 1
                continue
        total += len(payload)
        outp = os.path.join(dest, *segs)
        os.makedirs(os.path.dirname(outp), exist_ok=True)
        with open(outp, "wb") as f:
            f.write(payload)
        n += 1
    async with async_session() as s:
        await write(s, u.username, "codelab_import", f"{project} {n}个文件",
                    {"skipped": skipped, "bytes": total})
        await s.commit()
    return {"ok": True, "project": project, "files": n, "skipped": skipped, "bytes": total}


@router.post("/ai")
async def ai_help(b: AiIn, u=Depends(current_user)):
    """AI 助手：解释代码 / 修复报错 / 自由提问（按当前文件自动识别语言，可附带参考文件）。"""
    lang = _lang_of(b.path, b.code or "")
    q = b.question.strip() or (f"请修复以下{lang or ''}代码的报错，给出修正后的完整代码与一句原因说明。"
                               if b.error else f"请解释以下{lang or ''}代码做了什么，并指出可改进之处。")
    _my = set(cfg.user_model_names(u.username, "chat"))
    if b.model and b.model not in _my:
        b.model = ""
    _name = b.model or cfg.user_default_model(u.username)
    _base, _key = cfg.llm_target(_name)
    if not _base:
        return {"live": False, "model": _name, "lang": lang,
                "answer": "未配置推理端点（系统设置 → 推理端点），AI 助手暂不可用；代码运行不受影响。"}
    where = b.path.strip() or "编辑器未命名代码"
    prompt = (f"你是内网知识平台的编程助手。当前文件：{where}"
              f"（识别语言：{lang or '未知，请按代码内容自行判断'}）。"
              f"回答与示例代码必须遵循该语言/技术栈的语法与惯例。\n\n{q}\n\n"
              f"代码：\n```{_fence(lang)}\n{(b.code or '')[:6000]}\n```"
              + (f"\n\n运行报错：\n```\n{b.error[:2000]}\n```" if b.error else ""))
    ws = _ws(u.username)
    budget = 12000                            # 参考文件总预算（字符）
    for c in (b.context or [])[:3]:
        if budget <= 0:
            break
        try:
            rp = _safe_rel(c)
        except HTTPException:
            continue
        p = os.path.join(ws, *rp.split("/"))
        if not os.path.isfile(p):
            continue
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            head = f.read(min(4000, max(budget, 0)))
        cl = _lang_of(rp, head)
        prompt += f"\n\n参考文件 {rp}（{cl}）：\n```{_fence(cl)}\n{head}\n```"
        budget -= len(head)
        if budget <= 0:
            break
    headers = {"Authorization": f"Bearer {_key}"} if _key else {}
    try:
        async with httpx.AsyncClient(timeout=90) as cli:
            resp = await cli.post(f"{_base}/chat/completions", headers=headers,
                                  json={"model": _name, "stream": False,
                                        "thinking": {"type": "disabled"},
                                        "messages": [{"role": "user", "content": prompt}]})
            resp.raise_for_status()
            answer = resp.json()["choices"][0]["message"]["content"] or ""
            from ..usage import log_usage_mixed
            await log_usage_mixed(u.username, _name, resp.json().get("usage"),
                                  prompt, answer, scene="codelab")
    except Exception as e:
        return {"live": False, "model": _name, "lang": lang, "answer": f"AI 调用失败：{str(e)[:160]}"}
    async with async_session() as s:
        await write(s, u.username, "codelab_ai", q[:48])
        await s.commit()
    return {"live": True, "model": _name, "lang": lang, "answer": answer}
