"""沙箱执行器 v3：真子进程隔离（可强杀）+ 任务异常兜底 + 僵尸恢复 + 对话转文档（chatdoc）。

- 每个任务在独立 python 子进程内执行（与 Web 进程隔离，超时 kill 不留残余）
- 子进程在独立临时工作目录运行，产物经 .docx/.pdf 白名单校验后移入 uploads/
- chatdoc：把对话回答渲染成 docx / pdf 新档（公文版式 + 操作人水印；修订批注模式随 D79 标注模块下线）
  —— pdf 用 fpdf2 + 自托管思源黑体（SIL OFL），版式与 docx 同口径（页眉/标题/列表/表格 + 操作人水印）
  —— 模型从不接触命令行与真实文件系统，只在临时目录内读写
- 任务持引用防 GC，任何异常都落库为 failed，不留永挂 running
- D164 按源渲染（出稿子系统，job_type = docstudio）：源（Markdown + 模板 + 选项）随任务号落盘，worker 里的渲染层出文件；
  Word 引擎要用的 pandoc 目录经 PANDOC_DIRS 登记后接在 worker 的 PATH 末尾（见 set_pandoc_dirs / worker_env）
Docker 容器化版本为规划项，见 code/deploy/docker-compose.yml（规划稿）。
"""
import asyncio
import datetime as dt
import json
import logging
import mimetypes
import os
import shutil
import sys

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from starlette.background import BackgroundTask

from .auth import current_user
from .audit import write, write_quiet
from . import preview
from .db import DocJob, FileUpload, Setting, async_session
from .styles import resolve as _style_params

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["sandbox"])

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPLOADS = os.path.join(BASE, "uploads")
os.makedirs(UPLOADS, exist_ok=True)


def _pdf_font() -> str:
    """PDF 渲染字体：自托管思源黑体 NotoSansSC（SIL OFL，D19 商用素材清零口径）。
    交付包内在 static/fonts（前端构建产物随包）；开发树回退 portal/public 原件。"""
    for p in (os.path.join(BASE, "static", "fonts", "NotoSansSC-VF.ttf"),
              os.path.join(BASE, "..", "portal", "public", "fonts", "NotoSansSC-VF.ttf")):
        if os.path.isfile(p):
            return os.path.abspath(p)
    return ""

JOB_TYPES = {"fill": "模板填充", "watermark": "水印标",
             "convert": "格式转换", "bidcheck": "标书检查",
             "chatdoc": "对话生成文档", "chatppt": "对话生成 PPT",
             "chatxls": "对话生成表格", "chatspec": "按规格生成文档",
             "docstudio": "按源渲染文档"}
TTL_SEC = 120  # 任务超时：到点 kill 子进程
# D159 三：按规格生成的四种产物。kind →（产物扩展名, 产物卡上的名字, 审计动作）
SPEC_KINDS = {"pptx": ("pptx", "演示文稿", "chat_ppt"), "docx": ("docx", "Word 文档", "chat_doc"),
              "pdf": ("pdf", "PDF 文档", "chat_doc"), "xlsx": ("xlsx", "Excel 表格", "chat_xls")}
# Word / PDF 的目录页码要靠 LibreOffice 实排（Word：读一次页码写进目录缓存；PDF：两遍法转换）。LibreOffice 提交内存
# 约 400MB，render 类的 256MB 上限下会崩（12-03 实测退出码 3221225477），所以这两类走沙箱的 convert 类（768MB），与预览转换同类
LO_KINDS = ("docx", "pdf")
# D164：按源渲染的四种格式（与 docstudio/render/base.py 的 FORMATS 同序）。源的 format 决定产物扩展名与沙箱任务类
# （docx / pdf 同 LO_KINDS 走 convert 类）；渲染层那边新增格式时这里要跟着加，否则 spawn_docstudio 按「不认识」拒收
DOCSTUDIO_KINDS = ("docx", "pdf", "pptx", "xlsx")


# 持引用：防止 asyncio.create_task 的任务被 GC，且便于进程退出前 await
_bg_tasks: set[asyncio.Task] = set()
# D150：文档任务号 → 对应的沙箱登记（在跑或排队中）。产物下载接口据此告诉用户「排在第几位」
_PENDING: dict[int, object] = {}


async def _reserve_slot(owner: str, label: str, kind: str = "render"):
    """建文档任务前先过沙箱准入（D150）：会被拒绝（排队已满 / 这个人提交太多）就不建任务，直接抛 SandboxBusy
    由调用方回 429；装得下或只是要排队，返回登记（此后 _run_job 等它轮到）。准入与建任务在同一处，
    排队期间登记已挂在任务号上，下载接口答得出「排第几位」。kind 是沙箱的任务类（默认 render；D159 三起
    按规格出 Word / PDF 的任务用 convert 类，见 LO_KINDS）。"""
    from . import sbox
    return await sbox.submit(kind, owner, label)


async def _create_job(sjob, factory) -> int:
    """建任务行并起后台任务（factory(sjob) 返回任务号）；建档出问题时把名额还给沙箱。返回任务号。"""
    from . import sbox
    try:
        return await factory(sjob)
    except BaseException:
        await sbox.finish(sjob, ok=False, reason="任务建档失败")
        raise


def worker_command() -> list[str]:
    """沙箱 worker 的启动命令行。worker 源码在 sandbox_worker.py（2026-11-25 从本文件的内嵌字符串外提，
    从此能被静态检查与编辑器当代码看）。
    D153：按文件路径执行并带 -P，不再把整份源码经 -c 塞进命令行——Windows 命令行上限 32767 字符，
    此前源码 3.08 万字符已贴着上限，PPT 主题化重写后 4.2 万字符，-c 在 Windows 上直接
    WinError 206（所有出稿全失败）。-P（Python 3.11+）不把脚本目录放进 import 路径，与此前
    「-c 下工作目录是独立临时目录、程序包目录不进 worker 的 import 路径」是同一个约束；
    PYTHONPATH（用户级 site-packages，见 worker_env）照常生效（-I / -E 会把它屏蔽掉，不能用）。"""
    return [sys.executable, "-P",
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "sandbox_worker.py")]


# ---------- D164：pandoc（出稿子系统 Word 引擎用的文档转换程序，Markdown → 套模板 → .docx）----------
# pandoc 是独立程序，不在 worker 的 PATH 白名单里。这里登记它所在的目录，worker_env(pandoc=True) 把此刻存在的目录
# 接在白名单 PATH 的末尾。默认空：没登记时 worker 的环境与按规格出稿那份逐项相同。
# 真实目录只在服务启动时由 main.lifespan 按部署配置登记（configure_pandoc：HANHAI_PANDOC / HANHAI_PANDOC_DIRS）——
# 服务进程读环境变量，worker 只拿到目录，任何 HANHAI_* 变量都不透传。Docker 镜像用 apt 装在 /usr/bin，
# 本来就在白名单里，不必配置。
PANDOC_DIRS: tuple[str, ...] = ()


def _real_dir(p) -> str:
    """→ 真实路径；不是存在的目录返回空串。"""
    try:
        rp = os.path.realpath(os.path.abspath(str(p or "").strip().strip('"')))
    except (TypeError, ValueError, OSError):
        return ""
    return rp if os.path.isdir(rp) else ""


def set_pandoc_dirs(dirs) -> tuple[str, ...]:
    """登记 pandoc 所在目录（启动期调用一次，见 configure_pandoc）。只收存在的目录，按真实路径去重；
    服务目录本身或它的上级一律拒收——完整隔离（Linux + bubblewrap）下登记的目录会被只读挂进沙箱，
    把服务目录挂进去等于把连接串 / 密钥 / 数据库所在的目录交给渲染进程。返回登记后的清单。"""
    global PANDOC_DIRS
    pkg = os.path.dirname(os.path.abspath(__file__))
    out: list[str] = []
    for d in dirs or ():
        rp = _real_dir(d)
        if not rp or rp in out:
            continue
        if pkg == rp or pkg.startswith(rp.rstrip(os.sep) + os.sep):
            log.warning("pandoc 目录 %s 包含服务目录，不登记（完整隔离下会把连接串 / 数据库所在目录挂进沙箱）", rp)
            continue
        out.append(rp)
    PANDOC_DIRS = tuple(out)
    return PANDOC_DIRS


def pandoc_dirs_from_env() -> list[str]:
    """部署配置里的 pandoc 线索（只在服务进程里读，不进 worker）：HANHAI_PANDOC = pandoc 可执行文件的完整路径
    （取它所在的目录；直接给目录也行）；HANHAI_PANDOC_DIRS = 目录清单（逗号分隔）。"""
    dirs: list[str] = []
    exe = (os.environ.get("HANHAI_PANDOC") or "").strip().strip('"')
    if exe:
        dirs.append(exe if os.path.isdir(os.path.abspath(exe)) else os.path.dirname(os.path.abspath(exe)))
    dirs += [d.strip().strip('"') for d in (os.environ.get("HANHAI_PANDOC_DIRS") or "").split(",")]
    return [d for d in dirs if d]


def configure_pandoc() -> tuple[str, ...]:
    """启动期登记 pandoc 目录（main.lifespan 调用）：没配 = 不登记；配了却用不上的逐条告警——
    否则按源出 Word 只会报「本机没有安装文档转换组件 pandoc」，没人知道是配置写错了。其余格式不受影响。"""
    want = pandoc_dirs_from_env()
    got = set_pandoc_dirs(want)
    for d in want:
        rp = _real_dir(d)
        if not rp:
            log.warning("配置的 pandoc 目录不存在（%s）：按源出 Word 会报没装 pandoc，请核对 HANHAI_PANDOC / HANHAI_PANDOC_DIRS", d)
        elif rp not in got:
            log.warning("配置的 pandoc 目录 %s 没有登记（原因见上一条告警）", rp)
    return got


def worker_env(workdir: str, *, pandoc: bool = False) -> dict[str, str]:
    """文档渲染子进程的环境：与代码工坊同一套净化（codesandbox.sandbox_env，从零构造的白名单）。
    2026-11-26：此前启动子进程不传 env，它继承服务进程的整份环境——HANHAI_JWT_SECRET、
    PG 连接串、模型密钥都进过渲染进程。worker 源码可信、不读这些变量，但两处沙箱应当是
    同一把尺子；HOME / TEMP 指向临时工作目录内的隐藏子目录，文档库的缓存与临时文件
    不落到服务账号的真实用户目录。
    pandoc=True（D164 按源出 Word）：PATH 末尾追加 PANDOC_DIRS 里此刻存在的目录（真实路径去重，已在 PATH 里的
    不重复加）。不读任何环境变量——服务进程里的 HANHAI_PANDOC 等线索不透传，worker 靠 PATH 找到 pandoc；
    没有可加的目录时与 pandoc=False 的结果逐项相同。"""
    from .codesandbox import sandbox_env
    env = sandbox_env(workdir, sys.executable)
    # 2026-11-30（D139 排查发现）：sandbox_env 把 APPDATA 改向临时目录后，worker 看不见用户级
    # site-packages——本机 openpyxl 装在 %APPDATA%\Python\Python312\site-packages，chatxls 自
    # 11-26 净化起全部 failed（ModuleNotFoundError）。用本进程环境算出真实用户 site，以 PYTHONPATH
    # 带进 worker（与本进程同等信任，不是用户代码）。
    import site as _site
    _us = _site.getusersitepackages()
    if os.path.isdir(_us):
        env["PYTHONPATH"] = _us
    if pandoc and PANDOC_DIRS:
        have = {os.path.realpath(p) for p in env["PATH"].split(os.pathsep) if p}
        extra: list[str] = []
        for d in PANDOC_DIRS:
            rp = _real_dir(d)
            if rp and rp not in have and rp not in extra:
                extra.append(rp)
        if extra:
            env["PATH"] = env["PATH"] + os.pathsep + os.pathsep.join(extra)
    return env


def _last_line(text: str) -> str:
    """多行文本的最后一个非空行（已 strip）；没有返回空串。"""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return lines[-1] if lines else ""


async def _run_job(job_id: int, job_type: str, input_name: str,
                   owner: str, extra: dict | None = None, sjob=None):
    """子进程隔离执行：等排队 / 准入 → 独立工作目录 → 受限的 python 子进程 → 超时杀整棵进程树 → 产物白名单校验入库。
    D150：执行走统一执行器 sbox（按类限额、每人限领、资源限额、内存峰值记账）；此前直接起子进程，
    没有并发上限、没有资源限额、超时只杀直接子进程。sjob 是 spawn_* 建任务前 submit() 拿到的登记。"""
    from . import sbox
    status, artifact_path, err = "done", "", ""
    out_name = ""
    extra = dict(extra or {})
    if job_type == "docstudio" and "soffice" not in extra:   # D164：docx / pdf 的目录页码回填与转换降级要 LibreOffice——
        _ds_sf = _soffice_for(str(((extra.get("source") or {}).get("format")) or ""))   #   探测好经任务参数下发（pptx / xlsx 不用）
        if _ds_sf:
            extra["soffice"] = _ds_sf
    try:
        if sjob is None:                              # 直接调用（工具链 / 测试）没带登记：自己登记并等
            sjob = await sbox.reserve("render", owner, f"{JOB_TYPES.get(job_type, job_type)} {input_name[:60]}")
        _PENDING[job_id] = sjob
        await sbox.admitted(sjob)                     # 排队到轮到；超时抛 SandboxBusy
        workdir = sbox.workdir(sjob)
        params = __import__("json").dumps({
            "job_id": job_id, "job_type": job_type, "input_name": input_name,
            "owner": owner,
            "job_names": JOB_TYPES, "extra": extra, "font": _pdf_font()})
        try:
            # 完整隔离（Linux + bubblewrap）下 worker 才看得见自己、版式模块与字体：只读挂载，清单口径见 codesandbox.worker_ro
            from .codesandbox import worker_ro
            _font = _pdf_font()
            _ds = job_type == "docstudio"
            # D159 三：按规格出 Word / PDF 时 worker 自己调 LibreOffice（装在 /opt 之类的地方，不在系统目录里）——把它的目录树也带进去
            # D164：按源渲染同样（extra.soffice 是上面探测后下发的）
            _lo = _soffice_for(str(((extra.get("spec") or {}).get("kind")) or "")) if job_type == "chatspec" \
                else str(extra.get("soffice") or "") if _ds else ""
            r = await sbox.run_reserved(sjob, worker_command(), workdir,
                                        env=worker_env(workdir, pandoc=True) if _ds else worker_env(workdir), stdin=params.encode(),
                                        extra_ro=worker_ro(os.path.dirname(os.path.abspath(__file__)),       # 包目录：worker + 按路径加载的版式模块
                                                           os.path.dirname(_font) if _font else "",         # 自托管字体目录
                                                           __import__("site").getusersitepackages(),         # worker_env 放进 PYTHONPATH 的
                                                           os.path.dirname(os.path.dirname(os.path.abspath(_lo))) if _lo else "",  # LibreOffice 的目录树
                                                           *(PANDOC_DIRS if _ds else ())))                   # pandoc 所在目录（D164）
            if r["killed"]:
                status, err = "failed", f"超时 {TTL_SEC}s 强杀"
            elif r["exit"] != 0:
                if _ds:
                    # 按源渲染的 worker 把给用户的中文原因写在 stderr 末行（「出稿失败：…」），它进失败通知；
                    # 前面的技术原因只进服务日志，排障用（引擎的告警原文 worker 不写，见 sandbox_worker 的 docstudio 分支）
                    status, err = "failed", _last_line(r["stderr"])[:200] or f"出稿进程异常退出（退出码 {r['exit']}）"
                    if r["stderr"].strip():
                        log.warning("按源渲染任务 job%s 渲染失败：%s", job_id,
                                    " | ".join(r["stderr"].strip().splitlines()[-4:])[-400:])
                else:
                    status, err = "failed", r["stderr"][-200:]
            else:
                lines = r["stdout"].strip().splitlines()
                out_name = lines[-1] if lines else ""
                if not out_name:
                    status, err = "failed", "渲染进程没有报告产物"
            if status == "done" and out_name:
                # 产物安全校验：必须是无路径的 .docx/.pdf 文件名（防穿越/防非白名单扩展名）
                if (os.path.basename(out_name) == out_name
                        and out_name.endswith((".docx", ".pdf", ".pptx", ".xlsx")) and ".." not in out_name):
                    src = os.path.join(workdir, out_name)
                    if os.path.isfile(src):
                        dst = os.path.join(UPLOADS, out_name)
                        shutil.move(src, dst)      # 先把产物搬出工作目录，再清目录
                        artifact_path = dst
                    else:
                        status, err = "failed", "产物文件缺失"
                else:
                    status, err = "failed", f"产物文件名非法：{out_name[:60]}"
        finally:
            await sbox.discard_workdir(workdir)          # 清理工作目录：无论成败（强杀后的句柄释放要等一拍）
    except sbox.SandboxBusy as e:
        status, err = "failed", str(e)[:200]
    except Exception as e:                     # 全异常兜底：任何失败都落库，不永挂 running
        status, err = "failed", str(e)[:200]
    finally:
        _PENDING.pop(job_id, None)
    if sjob is not None and sjob.status == "running":    # 拿到名额之后、run_reserved 之前出的错（建目录 / 序列化）：
        await sbox.finish(sjob, ok=False, reason=err[:120] or "任务失败")   # 名额不能漏，否则少一个并发位直到重启

    async with async_session() as s:
        j = await s.get(DocJob, job_id)
        if j:
            j.status = status
            j.artifact = artifact_path
            await s.commit()
        from .db import Notification
        s.add(Notification(username=owner,
                           title="任务完成" if status == "done" else "任务失败",
                           body=f"{input_name} {JOB_TYPES[job_type]}"
                                f"{'，可下载产物' if status == 'done' else f'（{err}）'}",
                           ts="刚刚"))
        await s.commit()


WM_MODES = {"always": "始终附加", "optional": "允许用户选择", "off": "全部不附加"}


async def doc_wm_mode() -> str:
    """文档水印策略（D139）：Setting doc_wm ∈ always（默认，涉密基线）/ optional / off，
    sys 在系统设置切换。读不到或非法值一律按 always。"""
    async with async_session() as s:
        row = await s.get(Setting, "doc_wm")
    v = (row.value if row else "") or "always"
    return v if v in WM_MODES else "always"


def resolve_wm(mode: str, req: bool | None) -> bool:
    """策略 + 请求值 → 是否附加操作人水印。always / off 不看请求值；
    optional 看请求值（未传＝带）。"""
    if mode == "off":
        return False
    if mode == "always":
        return True
    return True if req is None else bool(req)


async def spawn_chatdoc(owner: str, title: str, content: str,
                        fmt: str = "docx", toc: bool = False,
                        style: str = "", wm: bool = True) -> dict:
    """对话回答 → 沙箱 chatdoc 任务（chat.py 调用）。失败向上抛，由调用方决定是否提示。
    toc=True（D71 标书制作）：文头后插目录域再进正文。
    style（D97 F-A 样式包）：注册表 id，空=默认公文版式。
    wm（D139）：是否附加操作人水印，由调用方按策略解析（resolve_wm）。"""
    from . import sbox
    _sty = _style_params(style)
    sjob = await _reserve_slot(owner, f"{JOB_TYPES['chatdoc']} {title[:60]}")     # D150：会被拒绝就不建任务
    _q = sbox.position(sjob)

    async def _create(sj):
        async with async_session() as s:
            j = DocJob(job_type="chatdoc", input_name=title, owner=owner,
                       status="running", created_at=dt.datetime.now().strftime("%H:%M"))
            s.add(j)
            await write(s, owner, "chat_doc",
                        f"{title}（生成新文档·{fmt.upper()}"
                        + (f"·{style}" if style else "")
                        + ("" if wm else "·无水印") + "）")
            await s.commit()
            _PENDING[j.id] = sj
            t = asyncio.create_task(_run_job(j.id, "chatdoc", title, owner,
                                             extra={"content": content, "fmt": fmt,
                                                    "toc": toc, "style": _sty, "wm": wm}, sjob=sj))
            _bg_tasks.add(t)               # 持引用防 GC
            t.add_done_callback(_bg_tasks.discard)
            return j.id
    return {"id": await _create_job(sjob, _create), "name": title, "ext": fmt, "queue_pos": _q}


async def spawn_chatppt(owner: str, title: str, content: str,
                        style: str = "", charts: list | None = None,
                        wm: bool = True, animate: bool = False) -> dict:
    """对话回答 → 沙箱 chatppt 任务（D81 能力面板 PPT 制作，chat.py 调用）。
    与 spawn_chatdoc 同范式；失败向上抛，由调用方决定是否提示。
    style（D97 F-A 样式包）：注册表 id，空=默认版式；D153 起包里的 ppt 主题一并下发（底色 / 标题条 / 强调色）。
    charts（F-A⑤）：原生图表规格列表 [{type,title,categories,series}]。
    wm（D139）：是否附加操作人水印。
    animate（D153）：每页加淡入切换（用户要「动画 / 动效」时）。"""
    from . import sbox
    _sty = _style_params(style)
    sjob = await _reserve_slot(owner, f"{JOB_TYPES['chatppt']} {title[:60]}")      # D150
    _q = sbox.position(sjob)

    async def _create(sj):
        async with async_session() as s:
            j = DocJob(job_type="chatppt", input_name=title, owner=owner,
                       status="running", created_at=dt.datetime.now().strftime("%H:%M"))
            s.add(j)
            await write(s, owner, "chat_ppt",
                        f"{title}（生成新 PPT" + (f"·{style}" if style else "")
                        + ("·动效" if animate else "")
                        + ("" if wm else "·无水印") + "）")
            await s.commit()
            _PENDING[j.id] = sj
            t = asyncio.create_task(_run_job(j.id, "chatppt", title, owner,
                                             extra={"content": content[:200_000],
                                                    "style": _sty, "wm": wm, "animate": animate,
                                                    "charts": charts or []}, sjob=sj))
            _bg_tasks.add(t)               # 持引用防 GC（D75）
            t.add_done_callback(_bg_tasks.discard)
            return j.id
    return {"id": await _create_job(sjob, _create), "name": title, "ext": "pptx", "queue_pos": _q}


async def spawn_chatxls(owner: str, title: str, content: str,
                        style: str = "", wm: bool = True) -> dict:
    """对话回答 → 沙箱 chatxls 任务（D86 Excel 直出，chat.py 调用）。
    与 spawn_chatppt 同范式；失败向上抛，由调用方决定是否提示。
    style（D97 F-A 样式包）：注册表 id，空=默认版式。
    wm（D139）：是否附加操作人水印。"""
    from . import sbox
    _sty = _style_params(style)
    sjob = await _reserve_slot(owner, f"{JOB_TYPES['chatxls']} {title[:60]}")      # D150
    _q = sbox.position(sjob)

    async def _create(sj):
        async with async_session() as s:
            j = DocJob(job_type="chatxls", input_name=title, owner=owner,
                       status="running", created_at=dt.datetime.now().strftime("%H:%M"))
            s.add(j)
            await write(s, owner, "chat_xls",
                        f"{title}（生成新表格" + (f"·{style}" if style else "")
                        + ("" if wm else "·无水印") + "）")
            await s.commit()
            _PENDING[j.id] = sj
            t = asyncio.create_task(_run_job(j.id, "chatxls", title, owner,
                                             extra={"content": content[:200_000],
                                                    "style": _sty, "wm": wm}, sjob=sj))
            _bg_tasks.add(t)               # 持引用防 GC（D75）
            t.add_done_callback(_bg_tasks.discard)
            return j.id
    return {"id": await _create_job(sjob, _create), "name": title, "ext": "xlsx", "queue_pos": _q}


# ---------- 出稿规格（D159）：随演示产物保存的结构化规格，供「按意见重出一版」「只换版式重渲染」取用 ----------
# 规格与下面的出稿源（D164）是同一套落盘方式：uploads/<目录>/<任务号>.json，先写临时文件再替换
SPEC_DIR = os.path.join(UPLOADS, "specs")


def _job_json_path(root: str, job_id: int) -> str:
    """任务号 → 落盘路径：只由任务号拼出来（不接收外部路径）。"""
    os.makedirs(root, exist_ok=True)
    return os.path.join(root, f"{int(job_id)}.json")


def _save_json(p: str, data: dict) -> str:
    """先写临时文件再替换，读回不会读到半截。"""
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data or {}, f, ensure_ascii=False)
    os.replace(tmp, p)
    return p


def _load_json(p: str) -> dict | None:
    """读回 JSON；文件不在 / 不是字典 / 解析失败一律返回 None。"""
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def spec_path(job_id: int) -> str:
    """规格文件路径。"""
    return _job_json_path(SPEC_DIR, job_id)


def save_spec(job_id: int, spec: dict) -> str:
    """规格落盘。返回文件路径。"""
    return _save_json(spec_path(job_id), spec)


def load_spec(job_id: int) -> dict | None:
    """按任务号读回规格。"""
    return _load_json(spec_path(job_id))


async def spawn_chatspec(owner: str, title: str, spec: dict, style: str = "",
                         wm: bool = True, animate: bool = False, style_extra: dict | None = None) -> dict:
    """按规格 JSON 渲染产物（D159 出稿流水线的最后一步，chat.py 调用）：规格先落盘，再建 chatspec 任务——
    worker 里的版式引擎按路径加载、按规格排版。D159 三起按 spec["kind"] 分派四种产物：
    pptx → ppt_layouts（主题 = 样式包 id）；docx / pdf → docx_layouts、xlsx → xlsx_layouts（这三类只吃样式包参数）。
    docx / pdf 的目录页码要 LibreOffice 实排，走沙箱的 convert 类（内存上限 768MB）；其余走 render 类。
    style_extra（D154 换版式的规格重渲染用）：叠在样式包参数之上的具体格式值（引擎认得的键，如 font_body / sz_body），
    空值忽略；worker 只认值。
    返回 {"id", "name", "ext", "queue_pos"}，ext 与 kind 一致；沙箱拒绝向上抛 SandboxBusy，由调用方决定怎么提示；
    kind 不认识抛 ValueError（调用方回退单次生成）。"""
    from . import sbox
    kind = str((spec or {}).get("kind") or "pptx").strip().lower()
    if kind not in SPEC_KINDS:
        raise ValueError(f"规格的 kind「{kind}」不认识（可用：{' / '.join(SPEC_KINDS)}）")
    ext, kind_name, action = SPEC_KINDS[kind]
    _over = {str(k): v for k, v in (style_extra or {}).items() if v not in (None, "")}
    _sty = {**_style_params(style), **_over}
    sjob = await _reserve_slot(owner, f"{JOB_TYPES['chatspec']} {title[:60]}", kind="convert" if kind in LO_KINDS else "render")
    _q = sbox.position(sjob)

    async def _create(sj):
        async with async_session() as s:
            j = DocJob(job_type="chatspec", input_name=title, owner=owner,
                       status="running", created_at=dt.datetime.now().strftime("%H:%M"))
            s.add(j)
            await write(s, owner, action,
                        f"{title}（按规格生成 {'PPT' if kind == 'pptx' else kind_name}" + (f"·{style}" if style else "")
                        + ("·改格式项" if _over else "")
                        + ("·动效" if animate and kind == "pptx" else "")
                        + ("" if wm else "·无水印") + "）")
            await s.commit()
            save_spec(j.id, spec)
            _PENDING[j.id] = sj
            extra = {"spec": spec, "style": _sty, "wm": wm, "kind": kind, "soffice": _soffice_for(kind)}
            if kind == "pptx":
                extra.update(animate=animate, theme=style or "business-clean")
            t = asyncio.create_task(_run_job(j.id, "chatspec", title, owner, extra=extra, sjob=sj))
            _bg_tasks.add(t)               # 持引用防 GC（D75）
            t.add_done_callback(_bg_tasks.discard)
            return j.id
    return {"id": await _create_job(sjob, _create), "name": title, "ext": ext, "queue_pos": _q}


def _soffice_for(kind: str) -> str:
    """Word / PDF 的规格渲染要用的 LibreOffice 路径（worker 不能 import 平台模块，由这里探好经任务参数下发）；
    这一类之外、或本机没装，返回空串（worker 退回估算页码 / fpdf2 路径）。"""
    if kind not in LO_KINDS:
        return ""
    try:
        from . import preview
        return preview.soffice_path()
    except Exception:  # noqa: BLE001 —— 探测失败按没装处理
        return ""


# ---------- 出稿源（D164）：按源渲染的产物（job_type = docstudio）随任务号保存的源，供换模板 / 导出格式 / 改内容取回 ----------
SOURCE_DIR = os.path.join(UPLOADS, "sources")


def source_path(job_id: int) -> str:
    """源文件路径。"""
    return _job_json_path(SOURCE_DIR, job_id)


def save_source(job_id: int, source: dict) -> str:
    """源落盘（与出稿规格同一套：先写临时文件再替换）。返回文件路径。"""
    return _save_json(source_path(job_id), source)


def load_source(job_id: int) -> dict | None:
    """按任务号读回源；没存过（旧产物）/ 文件坏了 / 解析失败一律返回 None。"""
    return _load_json(source_path(job_id))


async def spawn_docstudio(owner: str, name: str, source: dict, *, wm: bool = True) -> dict:
    """按源渲染（D164 出稿子系统）：源先落盘，再建 docstudio 任务——worker 里的渲染层（docstudio/render）把
    Markdown + 模板排成文件，不连库、不调模型。源的 format 决定产物扩展名与沙箱任务类：docx / pdf 走 convert 类
    （同 LO_KINDS），pptx / xlsx 走 render 类。wm 是调用方按系统策略解析后的水印开关（resolve_wm），
    worker 只认它、不认源里的 wm。返回 {"id", "name", "ext", "queue_pos"}。
    格式不认识抛 ValueError——先校验再占名额，不建任务；沙箱拒绝向上抛 SandboxBusy，由调用方决定怎么提示。
    这里不写审计：审计由调用方落（docstudio/service.py 的四个动作 create / restyle / export / revise 各写一条，只记任务号
    与格式 / 模板，不记标题与正文）。"""
    from . import sbox
    src = dict(source or {})
    fmt = str(src.get("format") or "").strip().lower()
    if fmt not in DOCSTUDIO_KINDS:
        raise ValueError(f"源的格式「{fmt}」不认识（可用：{' / '.join(DOCSTUDIO_KINDS)}）")
    sjob = await _reserve_slot(owner, f"{JOB_TYPES['docstudio']} {name[:60]}", kind="convert" if fmt in LO_KINDS else "render")
    _q = sbox.position(sjob)

    async def _create(sj):
        async with async_session() as s:
            j = DocJob(job_type="docstudio", input_name=name, owner=owner,
                       status="running", created_at=dt.datetime.now().strftime("%H:%M"))
            s.add(j)
            await s.commit()
            save_source(j.id, src)
            _PENDING[j.id] = sj
            t = asyncio.create_task(_run_job(j.id, "docstudio", name, owner, extra={"source": src, "wm": bool(wm)}, sjob=sj))
            _bg_tasks.add(t)               # 持引用防 GC（D75）
            t.add_done_callback(_bg_tasks.discard)
            return j.id
    return {"id": await _create_job(sjob, _create), "name": name, "ext": fmt, "queue_pos": _q}


async def recover_zombie_jobs() -> int:
    """启动时把 running 状态的僵尸任务（进程重启遗留）重置为 failed；沙箱登记行与工作目录一并处理（D150）。"""
    async with async_session() as s:
        rows = (await s.execute(
            select(DocJob).where(DocJob.status == "running"))).scalars().all()
        for j in rows:
            j.status = "failed"
            j.artifact = ""
        await s.commit()
    from . import sbox
    await sbox.recover()
    return len(rows)


# 手动文档任务入口（POST/GET /jobs）已随「文档任务」页下线；
# 对话转文档产物下载仍走下方 /jobs/{id}/artifact。


@router.get("/jobs/{job_id}/artifact")
async def download(job_id: int, u=Depends(current_user)):
    async with async_session() as s:
        j = await s.get(DocJob, job_id)
        # 沙箱任务是异步渲染的：刚创建的产物还没落盘，409 让前端稍候重试（而非误报“不存在”）
        if j and j.status == "running":
            # D150：排队中的如实说排第几位，并给建议重试间隔（前端按 Retry-After 重试）
            from . import sbox
            sj = _PENDING.get(job_id)
            pos = sbox.position(sj) if sj is not None else 0
            if pos:
                raise HTTPException(409, f"产物在沙箱排队中（前面还有 {pos - 1} 个任务），请稍候再试",
                                    headers={"Retry-After": str(max(5, pos * 10))})
            raise HTTPException(409, "产物仍在生成中，请稍候再试", headers={"Retry-After": "3"})
        if not j or not j.artifact:
            raise HTTPException(404, "产物不存在或生成失败")
        if j.owner != u.username:
            # sec 监督下载（登记制下的保密员回查通道）
            if u.role != "sec":
                raise HTTPException(403, "仅任务所有者可下载")
            await write(s, u.username, "sec_artifact_inspect",
                        f"job{job_id} {j.input_name}（监督下载，owner={j.owner}）")
        else:
            await write(s, u.username, "export", f"job{job_id} {j.input_name}")
        await s.commit()
        # D129：按扩展名给 MIME（此前 xlsx 产物被标成 docx 的类型，浏览器下载后扩展名对不上）
        _mt = {"pdf": "application/pdf",
               "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
               "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}.get(
                   j.artifact.lower().rsplit(".", 1)[-1],
                   "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        return FileResponse(j.artifact, filename=os.path.basename(j.artifact), media_type=_mt)


# ---------- 预览（D141 ①项：Word / PPT / Excel / 老格式点开即看，统一转 PDF 内联）----------
def _preview_media(kind: str, name: str) -> str:
    if kind == "img":
        return mimetypes.guess_type(name)[0] or "application/octet-stream"
    return {"pdf": "application/pdf", "text": "text/plain; charset=utf-8"}.get(kind, "application/pdf")


async def _preview_response(src: str, name: str, owner: str = "") -> FileResponse:
    """转成可内联查看的文件并以内联方式返回；看不了的类型 415，转换被沙箱拒绝 / 排队超时 429（D147 / D150）。
    转换在统一执行器 sbox 的 convert 类里排队执行（async 纪律：子进程不占事件循环）。
    响应头 X-Preview-Kind（pdf/img/text）与 X-Preview-Mode（native/soffice/text）供前端决定渲染方式
    与是否标注「文本概览」。owner 是请求者账号（沙箱按人限领）。"""
    try:
        path, kind, mode = await preview.abuild(src, name, _pdf_font(), owner=owner)
    except preview.PreviewBusy:
        raise HTTPException(429, "预览转换排队中，请稍后再试",
                            headers={"Retry-After": "20"}) from None
    if not kind:
        raise HTTPException(415, "该格式不支持预览，请下载后查看")
    # 装了转换组件却没转成的那一次：文本概览写在临时文件里（tmp- 前缀），发完即删、不落缓存
    _bg = BackgroundTask(os.remove, path) if os.path.basename(path).startswith("tmp-") else None
    return FileResponse(path, media_type=_preview_media(kind, name), background=_bg,
                        headers={"Content-Disposition": "inline", "X-Preview-Kind": kind, "X-Preview-Mode": mode})


async def _own_file(s, file_id: int, u, inspect: bool) -> FileUpload:
    """取本人上传的附件；保密员走监督查看（登记审计）。"""
    row = await s.get(FileUpload, file_id)
    if not row or not row.path or not os.path.isfile(row.path):
        raise HTTPException(404, "文件不存在（可能已被清理）")
    if row.owner != u.username:
        if u.role != "sec":
            raise HTTPException(403, "仅上传者可访问")
        await write(s, u.username, "sec_artifact_inspect",
                    f"file{file_id} {row.filename}（监督{'预览' if inspect else '下载'}，owner={row.owner}）")
    return row


@router.get("/files/{file_id}")
async def download_file(file_id: int, u=Depends(current_user)):
    """取回自己上传的附件原件（此前只有上传接口，附件传上去就拿不回来）。"""
    async with async_session() as s:
        row = await _own_file(s, file_id, u, inspect=False)
        if row.owner == u.username:
            await write(s, u.username, "export", f"file{file_id} {row.filename}（附件原件）")
        await s.commit()
        return FileResponse(row.path, filename=row.filename,
                            media_type=mimetypes.guess_type(row.filename)[0] or "application/octet-stream")


@router.get("/files/{file_id}/preview")
async def preview_file(file_id: int, u=Depends(current_user)):
    async with async_session() as s:
        row = await _own_file(s, file_id, u, inspect=True)
        if row.owner == u.username:
            # 预览把整份内容以内联形态给出去，与下载等价——按知识库切片预览（kb_doc_preview）的口径留痕：
            # 谁看了哪份、体量多大（字节数，取登记列，不为审计多读文件）；不记文件内容。
            # 保密员走上面 _own_file 的监督审计，不重复记。容错写：审计写失败不影响这次预览。
            await write_quiet(u.username, "file_preview", f"file{file_id} {row.filename}",
                              {"name": row.filename, "size_bytes": row.size, "file_id": file_id})
        await s.commit()
        return await _preview_response(row.path, row.filename, u.username)


@router.get("/jobs/{job_id}/preview")
async def preview_artifact(job_id: int, u=Depends(current_user)):
    """产物预览：PDF 原样给，图片/文本直接给，docx/pptx/xlsx 等转 PDF（见 preview.py）。"""
    async with async_session() as s:
        j = await s.get(DocJob, job_id)
        if j and j.status == "running":
            raise HTTPException(409, "产物仍在生成中，请稍候再试", headers={"Retry-After": "3"})
        if not j or not j.artifact or not os.path.isfile(j.artifact):
            raise HTTPException(404, "产物不存在或生成失败")
        name = os.path.basename(j.artifact)
        if j.owner != u.username:
            if u.role != "sec":
                raise HTTPException(403, "仅任务所有者可查看")
            await write(s, u.username, "sec_artifact_inspect",
                        f"job{job_id} {j.artifact}（监督预览，owner={j.owner}）")
            await s.commit()
        else:
            # 与附件预览同口径的本人留痕（谁、哪份产物、多少字节；不记内容）。415 / 429 是在
            # _preview_response 里抛的，留痕记的是「本人取看了这份产物」这个动作本身。
            await write_quiet(u.username, "artifact_preview", f"job{job_id} {name}",
                              {"name": name, "size_bytes": os.path.getsize(j.artifact), "job_id": job_id})
            await s.commit()
        return await _preview_response(j.artifact, name, u.username)


# ---------- 对话附件（沙箱改文件的输入原件）----------
@router.post("/files")
async def upload_file(file: UploadFile, u=Depends(current_user), warm: int = 0):
    """对话附件上传。warm=1（对话页调用）：图片上传完即后台预跑视觉理解（D134）——
    用户组织问题的时间里先把慢的那一路做掉，首轮不必干等 2 分钟；其他页面（标书 / 科研）
    不带 warm，不占视觉引擎。"""
    import re as _re
    from . import imgtext
    from .textproc import ATTACH_EXTS, extract_text_detail as _extract_text, unsupported_reason
    name = os.path.basename(file.filename or "")
    # 白名单单一来源在 textproc（含 D81 图转文放行的图片：对话侧 caps.i2t 开启时优先走
    # 视觉理解，回落 rapidocr）。读不了内容的类型在入库前就说明白怎么办
    if not name or not name.lower().endswith(ATTACH_EXTS):
        raise HTTPException(400, unsupported_reason(name))
    data = await file.read(10 * 1024 * 1024 + 1)     # D147 / HH-08：带上限读，超限的只多读 1 字节（此前先整个读进内存再判）
    if len(data) > 10 * 1024 * 1024:
        raise HTTPException(400, "附件超过 10MB 上限")
    safe = _re.sub(r"[^\w.\-]", "_", name)[:120]
    d = os.path.join(UPLOADS, "chat", u.username)
    os.makedirs(d, exist_ok=True)
    async with async_session() as s:
        row = FileUpload(owner=u.username, filename=safe, path="", size=len(data),
                         ts=dt.datetime.now().strftime("%m-%d %H:%M"))
        s.add(row)
        await s.flush()
        path = os.path.join(d, f"{row.id}_{safe}")
        with open(path, "wb") as f:
            f.write(data)
        row.path = path
        await write(s, u.username, "file_upload", f"{safe} {len(data)}B")
        await s.commit()
        # 上传即检文字层：扫描件/图片型 PDF 提取为 0 字，前端据此提示（防"模型读不到却静默"）
        # D81：图片也走此处（rapidocr 同步阻塞 3-5s，必须 to_thread——async 纪律）。
        # 读不出内容时带回原因（先解析后定论：加密/扫描件/损坏各说各的）
        text, why = await asyncio.to_thread(_extract_text, path, safe)
        if warm and safe.lower().endswith(imgtext.IMG_EXTS):
            imgtext.warm_vl(path, u.username)      # 该账号没有可用视觉端点时内部直接返回
        return {"id": row.id, "filename": safe, "text_chars": len(text.strip()),
                **({"reason": why} if why and not text.strip() else {})}
