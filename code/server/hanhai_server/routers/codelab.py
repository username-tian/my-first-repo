"""代码工坊（code-interpreter v1）：Python/Node 沙箱执行 + 每账号持久工作区 + AI 助手。
D79 下线，D120 应用户要求恢复——与标书工作台（D119）同款受控开关形态：
菜单默认不配任何角色，保密管理员在「角色与权限」矩阵按角色开放。

边界与治理（D16 / D35 / D54 / D129）：
- 运行 Python + Node（可插拔运行时表）；执行统一走 codesandbox（D129 隔离执行器）：环境净化
  （不继承服务进程的密钥与配置）、内存 / 进程数 / 单文件限额、输出 64KB 截断、墙钟 30s 强杀
  整棵进程树；Linux 装有 bubblewrap 时断网 + 系统目录只读 + 独立命名空间，否则为受限模式
  （等级随 /run 与 /sandbox 如实返回，前端如实标注）；
  其余语言可导入 / 编辑 / 下载 / AI 辅助，但不执行；
- 工作区 = uploads/codelab/<账号>/，跨轮持久，支持子目录（D35：本地项目 zip 导入保留结构）；
- 语言识别四层（D35）：后缀 → 专用文件名（Makefile/Dockerfile…）→ shebang → 内容特征打分；
  编辑器徽标与 AI 提示词均按识别结果注入，AI 回答语言自动跟随当前文件；
- zip 导入仅收代码/文本类文件（扩展名白名单 + UTF-8/GBK 文本校验），防 zip-slip，限 500 个 / 单文件 2MB / 共 20MB；
- 运行 / AI 调用 / 导入均写审计；路径做穿越校验（拒绝绝对路径、盘符、..），仅限工作区内；
- D120 适配：AI 调用改走 llm_client（开发规范唯一出口，原 httpx 直调随恢复一并收编）；
  全端点加菜单闸门（默认关，403 文案与 D87/D119 同口径）。
"""
import datetime as dt
import io
import os
import sys
import zipfile

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import codesandbox
from .. import config as cfg
from ..audit import write
from ..auth import current_user
from ..db import User, async_session
from ..llm_client import build_chain, complete as llm_complete
from ..sandbox import UPLOADS
from ..textproc import content_sig

router = APIRouter(prefix="/api/codelab", tags=["codelab"])


async def _menu_user(u: User = Depends(current_user)) -> User:
    """D120 受控开关：菜单未开放即 403（与 D87 生成菜单/D119 标书同口径）。"""
    if "codelab" not in cfg.effective_menus(u.role):
        raise HTTPException(403, "未开通「代码工坊」菜单，请联系保密管理员在角色与权限中开放")
    return u


TTL = codesandbox.TTL            # 单次运行超时（秒），口径在 codesandbox
OUT_CAP = codesandbox.OUT_CAP    # 输出 / 文件预览截断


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
async def runtimes(u: User = Depends(_menu_user)):
    """可用语言（前端据此显示语言选择器；探测不到运行时的语言置 ready=false 不可选）"""
    return [{"id": k, "label": v["label"], "ready": bool(v["exe"]),
             "exts": list(v["exts"])} for k, v in RUNTIMES.items()]


@router.get("/sandbox")
async def sandbox_status(u: User = Depends(_menu_user)):
    """本机代码执行环境的隔离等级与限额（前端据此标注「隔离运行 / 受限运行」）。"""
    return await codesandbox.status()


@router.post("/run")
async def run_code(b: RunIn, u: User = Depends(_menu_user)):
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
    # D129：执行走隔离执行器（环境净化 / 限额 / 杀进程树 / Linux 命名空间）。
    # 此前直接 create_subprocess_exec：整份 os.environ 下发给用户代码（含 JWT 密钥、PG 连接串），
    # 无资源限额，输出先全量读入内存再截断，超时只杀直接子进程。
    # D150：在统一执行器 sbox 登记（「几人在用沙箱」算上代码运行；每人同时 1 个在跑），执行仍走 codesandbox。
    from .. import sbox
    try:
        async with sbox.track("codelab", u.username, label) as sj:
            r = await codesandbox.run(list(argv), ws)
            sj.ok = not r["killed"]
            sj.reason = "超时强杀" if r["killed"] else ""
            sj.elapsed_ms = r["elapsed_ms"]
    except sbox.SandboxBusy as e:
        async with async_session() as s:
            await write(s, u.username, "codelab_blocked", label, {"reason": str(e)[:200]})
            await s.commit()
        raise HTTPException(429, str(e), headers={"Retry-After": str(e.retry_after)})
    except codesandbox.SandboxUnavailable as e:
        async with async_session() as s:
            await write(s, u.username, "codelab_blocked", label, {"reason": str(e)[:200]})
            await s.commit()
        raise HTTPException(503, str(e))
    killed, out, err = r["killed"], r["stdout"], r["stderr"]
    stderr = err
    if killed:
        stderr = err or f"超时 {TTL}s 强杀（检查死循环 / 等待输入）"
    if r["dropped"]:
        stderr += f"\n…输出超出 {OUT_CAP // 1024}KB 上限，已截断（共丢弃 {r['dropped']} 字节）"
    async with async_session() as s:
        await write(s, u.username, "codelab_run",
                    f"{label} {len(b.code or '')}B exit={r['exit']} {r['elapsed_ms']}ms",
                    {"level": r["level"], "killed": killed, "limits": r["limits"],
                     "limits_error": r["limits_error"]})
        await s.commit()
    return {"exit": r["exit"] if not killed else -1,
            "killed": killed,
            "stdout": out,
            "stderr": stderr,
            "elapsed_ms": r["elapsed_ms"],
            "level": r["level"],
            "limits": r["limits"]}


@router.get("/files")
async def files(u=Depends(_menu_user)):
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
async def read_file(name: str, download: int = 0, u=Depends(_menu_user)):
    rp = _safe_rel(name)
    p = os.path.join(_ws(u.username), *rp.split("/"))
    if not os.path.isfile(p):
        raise HTTPException(404, "文件不存在")
    if download:
        # D129：流式返回，不把整个文件读进内存（用户代码可能生成很大的文件）
        from urllib.parse import quote
        return FileResponse(p, media_type="application/octet-stream",
                            headers={"Content-Disposition": "attachment; filename*=UTF-8''"
                                     + quote(rp.rsplit("/", 1)[-1])})
    with open(p, "r", encoding="utf-8", errors="replace") as f:
        return {"name": rp, "content": f.read(OUT_CAP), "lang": _lang_of(rp)}


class SaveIn(BaseModel):
    name: str
    content: str = ""


@router.post("/save")
async def save_file(b: SaveIn, u=Depends(_menu_user)):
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


@router.delete("/file")
async def delete_file(name: str, u=Depends(_menu_user)):
    """删除工作区单个文件（D123 真实使用补全：试错/临时文件可自助清理，写审计）。"""
    rp = _safe_rel(name)
    target = os.path.join(_ws(u.username), *rp.split("/"))
    if not os.path.isfile(target):
        raise HTTPException(404, "文件不存在")
    os.remove(target)
    async with async_session() as s:
        await write(s, u.username, "codelab_delete", rp)
        await s.commit()
    return {"ok": True, "name": rp}


@router.delete("/project")
async def delete_project(name: str, u=Depends(_menu_user)):
    """删除整个项目目录（工作区一级子目录；导错的 zip 项目一键清理，写审计）。"""
    import shutil
    top = _safe_name(name)                      # 仅一级目录名，拒绝路径注入
    target = os.path.join(_ws(u.username), top)
    if not os.path.isdir(target):
        raise HTTPException(404, "项目目录不存在")
    n = sum(len(fs) for _, _, fs in os.walk(target))
    shutil.rmtree(target)
    async with async_session() as s:
        await write(s, u.username, "codelab_delete", top, {"files": n, "dir": True})
        await s.commit()
    return {"ok": True, "name": top, "files": n}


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
async def import_zip(file: UploadFile = File(...), u=Depends(_menu_user)):
    """导入本地代码项目 zip（D35）：保留目录结构，落至工作区子目录。

    只收代码/文本类（扩展名白名单 + UTF-8/GBK 文本校验，GBK 自动转 UTF-8）；
    拒 zip-slip（../、绝对路径、盘符）；限 500 个文件 / 单文件 2MB / 总量 20MB / 深度 8。
    """
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(400, "仅支持 .zip 包")
    # D129：最多读到上限 + 1 字节即拒，不把超大请求体整个读进内存后再判断
    data = await file.read(50 * 1024 * 1024 + 1)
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
async def ai_help(b: AiIn, u=Depends(_menu_user)):
    """AI 助手：解释代码 / 修复报错 / 自由提问（按当前文件自动识别语言，可附带参考文件）。
    D120：LLM 调用改走 llm_client（build_chain 解析 指定模型→fallback→账号默认，含离线剔除）。"""
    lang = _lang_of(b.path, b.code or "")
    q = b.question.strip() or (f"请修复以下{lang or ''}代码的报错，给出修正后的完整代码与一句原因说明。"
                               if b.error else f"请解释以下{lang or ''}代码做了什么，并指出可改进之处。")
    _my = set(cfg.user_model_names(u.username, "chat"))
    if b.model and b.model not in _my:
        b.model = ""
    _name = b.model or cfg.user_default_model(u.username)
    chain = build_chain(_name, username=u.username)
    if not chain:
        return {"live": False, "model": _name, "lang": lang,
                "answer": "推理服务未接入 · 请联系系统管理员在「系统设置」配置；代码运行不受影响。"}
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
    stats: dict = {}
    try:
        answer = await llm_complete([{"role": "user", "content": prompt}], chain,
                                    temperature=0.2, stats=stats)
        from ..usage import log_usage_mixed
        await log_usage_mixed(u.username, stats.get("model", _name), stats.get("usage"),
                              prompt, answer, scene="codelab")
    except Exception as e:
        return {"live": False, "model": _name, "lang": lang, "answer": f"AI 调用失败：{str(e)[:160]}"}
    async with async_session() as s:
        await write(s, u.username, "codelab_ai", content_sig(q), {"lang": lang or None})
        await s.commit()
    return {"live": True, "model": stats.get("model", _name), "lang": lang, "answer": answer}
