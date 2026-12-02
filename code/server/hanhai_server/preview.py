"""文件预览转换：Word / PPT / Excel / 老办公格式统一转成 PDF 供浏览器内联查看。

浏览器原生只会渲染 PDF / 图片 / 纯文本，对话里生成或上传的 docx / pptx / xlsx、doc / ppt / xls、
odt / ods / odp 此前点开只有文件名（D141 ①项）。真转换靠 LibreOffice headless（交付镜像内安装）；
开发机没装也能跑：退到「文本概览 PDF」——抽得出字就给字，抽不出给原因，界面如实标注
「文本概览 · 版式不保真」。

- 结果按（绝对路径 | 大小 | 修改时间 | 是否装了 soffice）取哈希缓存在 uploads/preview/，同一份文件只转一次；
- soffice 每次用独立的 UserInstallation（同一用户配置目录不能并发），到点杀整棵进程树；
D147：子进程只拿净化后的环境（codesandbox.sandbox_env，不含服务进程的任何密钥——转换的是用户
上传的文档）。
D150：转换走统一执行器 sbox 的「convert」类（排队 / 按类限额 / 资源限额 / 超时杀进程树 / 内存峰值记账），
不再是本模块自己的线程池；沙箱拒绝或排队超时抛 PreviewBusy（调用方回 429）。
"""
import asyncio
import hashlib
import os
import shutil
import tempfile
from pathlib import Path

from . import imgtext, textproc

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(BASE, "uploads", "preview")
SOFFICE_TIMEOUT = 120  # 仅作文档：D150 起超时以执行器 convert 类的 ttl 为准（sbox.DEFAULT_LIMITS["ttl_s"]，默认 120），到点杀进程树

PDF_EXTS = (".pdf",)
TEXT_EXTS = (".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".log")
OFFICE_EXTS = (".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".xlsm",
               ".odt", ".ods", ".odp", ".rtf", ".htm", ".html")
PREVIEW_EXTS = PDF_EXTS + TEXT_EXTS + OFFICE_EXTS + tuple(imgtext.IMG_EXTS)

_found: list = []          # soffice 路径探测结果缓存 [path or ""]


class PreviewBusy(RuntimeError):
    """预览转换被沙箱拒绝或排队超时（调用方回 429，不让请求排长队）。D150 起上限与排队由 sbox 管。"""


def kind_of(name: str) -> str:
    """按扩展名给预览方式：pdf / img / text（浏览器直接看）、office（要转 PDF）、''（看不了）。"""
    ext = ("." + name.lower().rsplit(".", 1)[-1]) if "." in name else ""
    if ext in PDF_EXTS:
        return "pdf"
    if ext in imgtext.IMG_EXTS:
        return "img"
    if ext in TEXT_EXTS:
        return "text"
    if ext in OFFICE_EXTS:
        return "office"
    return ""


def soffice_path() -> str:
    """soffice 可执行文件：环境变量 HANHAI_SOFFICE 优先，否则在常见位置找；找不到返回 ''。"""
    p = os.environ.get("HANHAI_SOFFICE", "").strip()
    if p:
        return p if os.path.isfile(p) else ""
    if not _found:
        cands = [shutil.which("soffice"), shutil.which("libreoffice"),
                 r"C:\Program Files\LibreOffice\program\soffice.exe",
                 r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
                 os.path.join(BASE, "..", "..", "tools", "libreoffice", "program", "soffice.exe"),
                 "/usr/bin/soffice", "/usr/bin/libreoffice", "/opt/libreoffice/program/soffice"]
        _found.append(next((c for c in cands if c and os.path.isfile(c)), ""))
    return _found[0]


def default_font() -> str:
    """文本概览 PDF 用的中文字体：自托管思源黑体（与 sandbox._pdf_font 同口径）。"""
    for p in (os.path.join(BASE, "static", "fonts", "NotoSansSC-VF.ttf"),
              os.path.join(BASE, "..", "portal", "public", "fonts", "NotoSansSC-VF.ttf")):
        if os.path.isfile(p):
            return os.path.abspath(p)
    return ""


async def _soffice_pdf(src: str, owner: str) -> bytes:
    """soffice --headless --convert-to pdf，在统一执行器的 convert 类里跑，返回 PDF 字节；失败抛 RuntimeError。
    源文件先拷进这次运行的工作目录（Linux 完整隔离下只挂工作区），产物搬出后工作目录即删。
    D147：子进程只拿净化后的环境（不继承服务进程的 HANHAI_JWT_SECRET / HANHAI_PG_URL / 模型密钥）——
    与文档渲染 worker、代码工坊同一套；转换的是用户上传的文档，解析器漏洞不该读到平台密钥。"""
    from . import sbox
    exe = soffice_path()
    if not exe:
        raise RuntimeError("未安装转换组件（LibreOffice）")
    lim = await sbox.limits()                  # 超时上限以执行器的 convert 类限额为准（系统管理员可调）
    ttl = lim["ttl_s"]["convert"]
    job = await sbox.reserve("convert", owner, f"预览转换 {os.path.basename(src)[:60]}")
    td = sbox.workdir(job)
    try:
        ext = os.path.splitext(src)[1] or ".bin"
        infile = os.path.join(td, "in" + ext)
        shutil.copy2(os.path.abspath(src), infile)
        prof = os.path.join(td, "prof")
        outdir = os.path.join(td, "out")
        os.makedirs(prof)
        os.makedirs(outdir)
        cmd = [exe, "-env:UserInstallation=" + Path(prof).as_uri(),
               "--headless", "--norestore", "--convert-to", "pdf", "--outdir", outdir, infile]
        r = await sbox.run_reserved(job, cmd, td)
        if r["killed"]:
            raise RuntimeError(f"转换超时（>{ttl}s）")
        pdfs = [f for f in os.listdir(outdir) if f.lower().endswith(".pdf") and os.path.getsize(os.path.join(outdir, f)) > 0]
        if r["exit"] != 0 or not pdfs:
            raise RuntimeError("转换失败：" + (r["stderr"].strip()[-300:] or f"退出码 {r['exit']}"))
        with open(os.path.join(outdir, pdfs[0]), "rb") as f:
            return f.read()
    finally:
        await sbox.discard_workdir(td)


def text_pdf(src: str, name: str, font: str) -> bytes:
    """文本概览 PDF：按 textproc 抽文本排版（无 soffice 时的兜底；读不出就把原因写在页上）。"""
    from fpdf import FPDF
    txt, why = textproc.extract_text_detail(src, name)
    body = txt.strip() or (f"【无法预览】{why}" if why else "【无法预览】文件没有可显示的文本。")
    fam = "noto" if font else "helvetica"
    if not font:   # 核心字体只有 Latin-1：没有自托管字体时把中文折成 '?'，宁可难看也不能报错
        name, body = name.encode("latin-1", "replace").decode("latin-1"), body.encode("latin-1", "replace").decode("latin-1")
    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(True, margin=18)
    if font:
        pdf.add_font(fam, "", font)
        pdf.add_font(fam, "B", font)
    pdf.add_page()
    pdf.set_font(fam, "B", 11)
    # 宽度显式给 epw：fpdf2≥2.7 的 multi_cell 默认 new_x=RIGHT，连着写 w=0 会把第二段宽度算成 0
    pdf.multi_cell(pdf.epw, 7, name)
    pdf.set_font(fam, "", 9)
    pdf.multi_cell(pdf.epw, 6, "文本概览 · 版式不保真（未安装转换组件或转换失败）" if font else "Text outline (no converter installed)")
    pdf.ln(3)
    pdf.set_font(fam, "", 11)
    pdf.multi_cell(pdf.epw, 7, body)
    return bytes(pdf.output())


def _cache(src: str) -> str:
    st = os.stat(src)
    tag = "lo" if soffice_path() else "txt"
    key = hashlib.sha1(f"{os.path.abspath(src)}|{st.st_size}|{int(st.st_mtime)}|{tag}".encode()).hexdigest()[:24]
    return os.path.join(CACHE_DIR, key + ".pdf")


def _write_temp(out: str, data: bytes) -> str:
    """把不落缓存的这一次结果写到缓存目录下的临时文件（tmp- 前缀）：调用方发完响应即删；
    没来得及删的（进程中途退出）由 sbox.sweep 在 1 小时后回收。"""
    fd, p = tempfile.mkstemp(prefix="tmp-", suffix=".pdf", dir=os.path.dirname(out))
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return p


def _store_mode(out: str, mode: str) -> None:
    """记下缓存这份是用什么方式转的（sidecar，与缓存文件同生共死——清扫删缓存文件时它也被带走）。"""
    try:
        Path(out + ".mode").write_text(mode, encoding="utf-8")
    except OSError:
        pass


def _cached_mode(out: str) -> str:
    """缓存命中的那份的转换方式；没有 sidecar 的老缓存按「装没装转换组件」推断（与写它时的口径一致）。"""
    try:
        return Path(out + ".mode").read_text(encoding="utf-8").strip() or ("soffice" if soffice_path() else "text")
    except OSError:
        return "soffice" if soffice_path() else "text"


async def abuild(src: str, name: str, font: str = "", owner: str = "") -> tuple[str, str, str]:
    """统一入口：返回 (可内联查看的文件路径, kind, mode)。
    kind ∈ pdf / img / text / office / ''；mode ∈ native（原文件直接给）/ soffice / text。
    看不了的类型返回 (src, '', 'native')，由端点回 415。
    D150：转换在统一执行器 sbox 的 convert 类里排队执行（有排队位置、按类限额、资源限额）；
    沙箱拒绝 / 排队超时抛 PreviewBusy；没装 soffice 或转换失败退到文本概览（经 to_thread，不占事件循环）。
    owner 是请求者账号：沙箱按人限领，也是登记里的归属。"""
    kind = kind_of(name)
    if kind not in ("pdf", "office"):
        return src, kind, "native"
    if kind == "pdf":
        return src, kind, "native"
    os.makedirs(CACHE_DIR, exist_ok=True)
    out = _cache(src)
    if os.path.isfile(out):
        return out, kind, _cached_mode(out)
    have = bool(soffice_path())
    data = None
    if have:
        from . import sbox
        try:
            data = await _soffice_pdf(src, owner)
        except sbox.SandboxBusy:
            raise PreviewBusy("预览转换排队中，请稍后再试") from None
        except Exception:
            data = None                       # 转换失败：退到文本概览，不让预览整个报错
    if data is None:
        data = await asyncio.to_thread(text_pdf, src, name, font or default_font())
        mode = "text"
    else:
        mode = "soffice"
    if have and mode == "text":
        # 装了转换组件却没转成（超时 / 被强杀 / 文件坏）：文本概览只给这一次，不落缓存——否则一次瞬时失败
        # 会让这份文件永远只看得到降级版。写在临时文件里，响应发完由 sandbox._preview_response 删
        return _write_temp(out, data), kind, mode
    # 先写临时文件再原子替换：并发请求同一份文件时读到的一定是完整的 PDF（缓存键是文件指纹的哈希，不含用户输入）
    part = Path(out + f".{os.getpid()}.part")
    part.write_bytes(data)
    os.replace(part, out)
    _store_mode(out, mode)
    return out, kind, mode
