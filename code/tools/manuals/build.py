# -*- coding: utf-8 -*-
"""一键打印并自检两份客户 PDF（《瀚海明微产品说明书 V1.0》《瀚海明微产品操作手册 V1.0》）。

用法：python build.py [spec|manual|all]        （在本目录或任意目录下执行均可，路径都按本文件位置推算）

步骤：
  1. 准备打印素材（只做一次，缓存在 _tmp/zcode_manual_20261204/out/build/）：
     - 图片：把 img/ 里的 WebP 另存一份 JPEG 供打印使用（浏览器打印时直接嵌入 JPEG，不再转成体积很大的 PNG）；
     - 字体：把仓库里的可变字体按用到位置实例化成静态字体（可变字体打印时会逐字形嵌入，PDF 会大好几倍）。
  2. 生成只用于打印的 HTML 副本（放在入口同目录，图片与字体换成上面的副本），把目录页码占位统一成两位数，打印成临时 PDF；
  3. 用 PyMuPDF 读出目录里每个内部链接实际指向的页，把页码写回入口 HTML（只改 <span class="pg"> 的内容）；
  4. 再打印一次，输出到 docs/客户交付/，删除临时副本；
  5. 自检：页数下限、每页文字层不为空、文字与图片不越出页边距、字体是否按样式加载、目录页码与实际一致；
     并把封面、目录与正文里的若干页转成图片（…/out/build/check/）供肉眼抽查。

改内容请改 spec/index.html、manual/index.html（目录里的页码不用手改，构建时会自动回填）。
入口 HTML 里始终引用仓库里的字体文件与 img/ 里的 WebP；打印用的副本只存在于构建目录。
"""
import re
import subprocess
import sys
import time
from pathlib import Path

import pymupdf as fitz  # PyMuPDF

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[2]
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
FONTS = REPO / "code" / "portal" / "public" / "fonts"
OUT_DIR = REPO / "docs" / "客户交付"
BUILD = REPO / "_tmp" / "zcode_manual_20261204" / "out" / "build"
DOCS = {
    "spec": ("瀚海明微产品说明书-V1.0.pdf", 24),
    "manual": ("瀚海明微产品操作手册-V1.0.pdf", 40),
}
PG = re.compile(r'(<span class="pg">)([^<]*)(</span>)')
IMG = re.compile(r'src="\.\./img/([^"]+)\.webp"')
MM = 72 / 25.4
STATIC_FONTS = [
    ("NotoSansSC-VF.ttf", "NotoSansSC-Regular.ttf", 400, "Noto Sans SC", "400"),
    ("NotoSansSC-VF.ttf", "NotoSansSC-SemiBold.ttf", 600, "Noto Sans SC", "500 900"),
    ("NotoSerifSC-VF.ttf", "NotoSerifSC-Regular.ttf", 400, "Noto Serif SC", "400"),
    ("NotoSerifSC-VF.ttf", "NotoSerifSC-SemiBold.ttf", 600, "Noto Serif SC", "500 900"),
    ("JetBrainsMono-VF.ttf", "JetBrainsMono-Regular.ttf", 400, "JetBrains Mono", "400"),
    ("JetBrainsMono-VF.ttf", "JetBrainsMono-SemiBold.ttf", 600, "JetBrains Mono", "500 900"),
]


def prepare_assets(html: str) -> str:
    """返回打印用的 HTML：图片换成 JPEG 副本，并追加静态字体的 @font-face。"""
    from PIL import Image

    img_dir = BUILD / "img_jpg"
    img_dir.mkdir(parents=True, exist_ok=True)

    def swap(m):
        jpg = img_dir / f"{m.group(1)}.jpg"
        if not jpg.exists():
            with Image.open(ROOT / "img" / f"{m.group(1)}.webp") as im:
                im.convert("RGB").save(jpg, "JPEG", quality=86, optimize=True, subsampling=0)
        return f'src="{jpg.as_uri()}"'

    text = IMG.sub(swap, html)
    css = static_font_css()
    if css:
        text = text.replace("</head>", f"<style>\n{css}\n</style>\n</head>", 1)
    return text


def static_font_css() -> str:
    """静态字体就绪则返回覆盖用的 @font-face；没有 fontTools 或生成失败时返回空串（退回可变字体）。"""
    font_dir = BUILD / "fonts"
    rules = []
    try:
        font_dir.mkdir(parents=True, exist_ok=True)
        for src, dst, wght, family, weight in STATIC_FONTS:
            out = font_dir / dst
            if not out.exists():
                from fontTools.ttLib import TTFont
                from fontTools.varLib import instancer

                font = TTFont(str(FONTS / src))
                instancer.instantiateVariableFont(font, {"wght": wght}, inplace=False, updateFontNames=False).save(str(out))
            rules.append(f'@font-face {{ font-family: "{family}"; src: url("{out.as_uri()}") format("truetype"); font-weight: {weight}; }}')
    except Exception as e:  # 生成不了就退回仓库里的可变字体
        print("    静态字体没有生成，改用仓库可变字体：", type(e).__name__)
        return ""
    return "\n".join(rules)


def print_pdf(html: Path, pdf: Path) -> None:
    """无界面 Edge 打印。每次用一个全新的浏览器配置目录；轮询输出文件，结束后按 PID 精确结束本次启动的进程树。"""
    if pdf.exists():
        pdf.unlink()
    profile = BUILD / f"edge_print_{pdf.stem}"
    cmd = [EDGE, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", "--allow-file-access-from-files",
           "--disable-extensions", "--no-first-run", f"--user-data-dir={profile}", f"--print-to-pdf={pdf}", html.as_uri()]
    for _ in range(3):
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        t0 = time.time()
        while time.time() - t0 < 900:
            time.sleep(0.5)
            if pdf.exists() and pdf.stat().st_size > 20000:
                time.sleep(1.5)
                break
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        if pdf.exists() and pdf.stat().st_size > 20000:
            return
        time.sleep(2)
    raise SystemExit(f"打印失败：{html}")


def toc_targets(doc) -> list:
    """目录里的内部链接（按页面、纵向位置排序）→ 目标页码（从 1 起）。"""
    rows = []
    for pno in range(len(doc)):
        for link in doc[pno].get_links():
            # 内部链接：LINK_GOTO（页内跳转）或 LINK_NAMED（命名目标），都带目标页
            if link.get("kind") in (fitz.LINK_GOTO, fitz.LINK_NAMED) and link.get("page", -1) >= 0:
                # 目录项正好跨页时会留下一个没有文字的空白残片，不算一条
                if not doc[pno].get_textbox(link["from"]).strip():
                    continue
                rows.append((pno, round(link["from"].y0, 1), round(link["from"].x0, 1), link["page"] + 1))
    rows.sort()
    return [r[3] for r in rows]


def fill_pages(html: str, pages: list) -> str:
    it = iter(pages)

    def rep(m):
        try:
            n = next(it)
        except StopIteration:
            return m.group(0)
        return m.group(1) + str(n) + m.group(3)

    return PG.sub(rep, html)


def check(doc, pages: list, min_pages: int) -> list:
    """返回问题清单（空清单＝通过）。"""
    issues = []
    n = len(doc)
    if n < min_pages:
        issues.append(f"页数 {n} 少于下限 {min_pages}")
    x0, x1, y0, y1 = 15 * MM, doc[0].rect.width - 15 * MM, 18 * MM, doc[0].rect.height - 18 * MM
    fonts = set()
    for i, page in enumerate(doc):
        if not page.get_text().strip() and i > 0:
            issues.append(f"第 {i + 1} 页文字层为空")
        for f in page.get_fonts(full=True):
            fonts.add(f[3])
        if i == 0:
            continue
        for b in page.get_text("blocks"):
            bx = fitz.Rect(b[:4])
            if bx.x0 < 3 * MM or bx.x1 > page.rect.width - 3 * MM or bx.y0 < 2 * MM or bx.y1 > page.rect.height - 2 * MM:
                issues.append(f"第 {i + 1} 页有文字贴到纸张边缘（可能被裁切）")
                break
            if not (bx.y1 < y0 or bx.y0 > y1) and (bx.x0 < x0 - 2 or bx.x1 > x1 + 2 or bx.y0 < y0 - 6 or bx.y1 > y1 + 2):
                issues.append(f"第 {i + 1} 页有文字越出版心")
                break
        for info in page.get_image_info():
            bx = fitz.Rect(info["bbox"])
            if bx.x0 < x0 - 2 or bx.x1 > x1 + 2 or bx.y0 < y0 - 2 or bx.y1 > y1 + 2:
                issues.append(f"第 {i + 1} 页有图片越出版心")
                break
    # 字体核对：如果仓库字体没加载上，就会退回系统字体并以其名字嵌入
    fallback = sorted(f for f in fonts if re.search(r"YaHei|SimSun|SimHei|DengXian|KaiTi|FangSong|Segoe|Arial|Times", f, re.I))
    if fallback or not fonts:
        issues.append(f"字体没有按文档样式加载（出现系统字体：{fallback[:3]}）")
    if pages and max(pages) > n:
        issues.append("目录页码超出了总页数")
    return issues


def render_samples(doc, name: str) -> list:
    out = BUILD / "check"
    out.mkdir(parents=True, exist_ok=True)
    n = len(doc)
    picks = sorted({0, 1, 2, n // 4, n // 2, 3 * n // 4, n - 1})
    files = []
    for i in picks:
        f = out / f"{name}_p{i + 1:02d}.png"
        doc[i].get_pixmap(dpi=100).save(str(f))
        files.append(f)
    return files


def build(key: str) -> list:
    pdf_name, min_pages = DOCS[key]
    html_path = ROOT / key / "index.html"
    html = html_path.read_text(encoding="utf-8")
    BUILD.mkdir(parents=True, exist_ok=True)
    n_entries = len(PG.findall(html))
    # 临时副本放在入口同目录（相对路径一致），只是图片换成 JPEG 副本、字体换成静态字体
    tmp_html = html_path.with_name("_build_print.html")
    try:
        print(f"[{key}] 第 1 遍打印（目录页码占位）…")
        tmp_html.write_text(prepare_assets(PG.sub(lambda m: m.group(1) + "00" + m.group(3), html)), encoding="utf-8")
        pass1 = BUILD / f"{key}_pass1.pdf"
        print_pdf(tmp_html, pass1)
        with fitz.open(pass1) as doc:
            targets = toc_targets(doc)
            if len(targets) != n_entries:
                print(f"[{key}] 目录链接数 {len(targets)} 与目录项数 {n_entries} 不一致，页码不回填")
                targets = []
            pages = targets
        html = fill_pages(html, pages) if pages else html
        html_path.write_text(html, encoding="utf-8")
        print(f"[{key}] 第 2 遍打印（页码已回填）…")
        tmp_html.write_text(prepare_assets(html), encoding="utf-8")
        final_tmp = BUILD / f"{key}_final.pdf"
        print_pdf(tmp_html, final_tmp)
    finally:
        if tmp_html.exists():
            tmp_html.unlink()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    final = OUT_DIR / pdf_name
    if final.exists():
        final.unlink()
    final_tmp.replace(final)
    with fitz.open(final) as doc:
        again = toc_targets(doc)
        issues = check(doc, again, min_pages)
        if pages and again != pages:
            issues.append("回填后目录页码与实际不一致")
        samples = render_samples(doc, key)
        print(f"[{key}] {final}  {len(doc)} 页  {final.stat().st_size / 1024 / 1024:.2f} MB")
        print(f"[{key}] 目录项 {n_entries}，已回填 {len(pages)}")
    for s in samples:
        print("    抽样页：" + str(s))
    return issues


def main() -> int:
    keys = sys.argv[1:] or ["all"]
    if keys == ["all"]:
        keys = list(DOCS)
    bad = []
    for key in keys:
        for line in build(key):
            bad.append(f"[{key}] {line}")
            print("    问题：" + line)
    print("自检结果：" + ("全部通过" if not bad else f"{len(bad)} 项问题"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
