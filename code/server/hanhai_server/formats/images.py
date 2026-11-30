# -*- coding: utf-8 -*-
"""版式文档内嵌图片的取出（文字识别的前置步骤：textproc 发现文字层读不出实质内容时，把
文档里的图片逐张交给 OCR——扫描件在 Word / PDF 里就是「每页一张图」）。

覆盖：Word（.docx 按正文先后；.doc 从数据流里切出原图）、演示文稿（.pptx / .ppt）、
ODF 文字稿与演示（.odt / .odp）、PDF（页面上的图片对象）。
只用依赖清单里已有的库：zipfile / python-docx / python-pptx / pypdf / Pillow。

- 顺序尽量按文档里的先后：扫描件一张图就是一页，顺序错了上下文就错位；
- 取图是补救路径：任何一步取不了都返回空表，绝不让原本读得出文字层的文件反过来报错；
- EMF / WMF 矢量图、图标级小图、损坏图不是「可识别的位图」，如实跳过（见 ocr_ready）。"""
import io
import re
import zipfile

MIN_SIDE = 96               # 短边不足它的当图标 / 分隔线 / 项目符号：不识别（省时间，也免得把花纹认成字）
MAX_PIXELS = 80_000_000     # 约 600dpi 的 A4；再大按解码炸弹处理，不识别
_IMG_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp")
_ZIP_MEDIA = {".docx": "word/media/", ".pptx": "ppt/media/", ".odt": "Pictures/", ".odp": "Pictures/"}
_JPEG_SOI, _JPEG_EOI = b"\xff\xd8\xff", b"\xff\xd9"
_PNG_SIG, _PNG_IEND = b"\x89PNG\r\n\x1a\n", b"IEND\xaeB`\x82"
_A_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
_R_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
_R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_V_IMAGEDATA = "{urn:schemas-microsoft-com:vml}imagedata"
_ODF_HREF = re.compile(r'xlink:href="(Pictures/[^"]+)"')


def ocr_ready(blob: bytes) -> bytes | None:
    """整理成文字识别读得了的位图：RGB / 灰度的 PNG、JPEG 原样返回；带透明通道 / 调色板 / CMYK /
    带 EXIF 方向的转成摆正的白底 RGB PNG。不是位图（EMF / WMF 矢量图）、已损坏、过小、过大 → None。"""
    from PIL import Image, ImageOps
    try:
        with Image.open(io.BytesIO(blob)) as im:
            if min(im.size) < MIN_SIDE or im.width * im.height > MAX_PIXELS:
                return None
            if im.format in ("PNG", "JPEG") and im.mode in ("RGB", "L") and im.getexif().get(274, 1) == 1:
                whole = blob.rstrip(b"\x00").endswith(_JPEG_EOI) if im.format == "JPEG" \
                    else _PNG_IEND in blob[-64:]
                return blob if whole else None
            im.load()
            im = ImageOps.exif_transpose(im)          # 手机照片的方向信息落到位图上
            if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
                rgba = im.convert("RGBA")
                flat = Image.new("RGB", rgba.size, (255, 255, 255))
                flat.paste(rgba, mask=rgba.getchannel("A"))
                im = flat              # 透明底压成白底：透明处的字落在黑底上认不出
            else:
                im = im.convert("RGB")
            out = io.BytesIO()
            im.save(out, format="PNG")
            return out.getvalue()
    except Exception:
        return None


# ---------- zip 容器：OOXML / ODF ----------

def docx_images(path: str) -> list[bytes]:
    """Word：正文里的图片按出现先后（同一张图多处引用只取一次），页眉页脚里的排在后面。"""
    from docx import Document
    doc = Document(path)
    out: list[bytes] = []
    seen: set[str] = set()

    def take(part, rid: str) -> None:
        try:
            image = part.related_parts[rid]
        except KeyError:
            return
        if str(image.partname) in seen:
            return
        seen.add(str(image.partname))
        out.append(image.blob)

    def walk(part, element) -> None:
        for node in element.iter():                    # 文档顺序：先出现的先取
            if node.tag == _A_BLIP and node.get(_R_EMBED):
                take(part, node.get(_R_EMBED))
            elif node.tag == _V_IMAGEDATA and node.get(_R_ID):
                take(part, node.get(_R_ID))             # 老式 VML 图片（Word 2003 兼容模式）

    walk(doc.part, doc.element.body)
    for sec in doc.sections:
        for hf in (sec.header, sec.footer, sec.first_page_header, sec.first_page_footer,
                   sec.even_page_header, sec.even_page_footer):
            if not hf.is_linked_to_previous:
                walk(hf.part, hf._element)
    return out


def pptx_images(path: str) -> list[bytes]:
    """演示文稿：按页、按页内形状先后，组合形状递归进去；母版 / 版式里的装饰图不取。"""
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    out: list[bytes] = []

    def take(shapes) -> None:
        for shape in shapes:
            try:
                if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                    out.append(shape.image.blob)
                elif shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                    take(shape.shapes)
            except Exception:
                continue

    for slide in Presentation(path).slides:
        take(slide.shapes)
    return out


def odf_images(path: str) -> list[bytes]:
    """ODF 文字稿 / 演示：content.xml 里引用图片的先后；没被引用的按文件名序排在后面。"""
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        order = [h.replace("&amp;", "&") for h in
                 _ODF_HREF.findall(zf.read("content.xml").decode("utf-8", "replace"))]
        order += sorted(n for n in names if n.startswith("Pictures/") and n not in order)
        return [zf.read(n) for n in order if n.lower().endswith(_IMG_EXTS) and n in names]


# ---------- PDF ----------

def _image_xobjects(pages: list) -> int:
    """页面资源里的图片对象总数（不解码、不读内容流——数张数不该比读文字还慢）。"""
    from pypdf.generic import DictionaryObject, NullObject
    n = 0
    for page in pages:
        res = page.get("/Resources", NullObject()).get_object()
        if not isinstance(res, DictionaryObject) or "/XObject" not in res:
            continue
        xob = res["/XObject"].get_object()
        if isinstance(xob, DictionaryObject):
            n += sum(1 for k in xob if xob[k].get_object().get("/Subtype") == "/Image")
    return n


def pdf_images(pages: list) -> list[bytes]:
    """每页上的图片按页序（含内容流里的内联图），同一图片对象多处引用只取一次。"""
    out: list[bytes] = []
    seen: set = set()
    for page in pages:
        try:
            for image in page.images:
                ref = image.indirect_reference
                key = (ref.idnum, ref.generation) if ref is not None else None
                if key is not None and key in seen:
                    continue
                data = image.data
                if key is None:
                    key = hash(data)
                seen.add(key)
                out.append(data)
        except Exception:
            continue
    return out


# ---------- OLE 复合文档：Word 97-2003 / PowerPoint 97-2003 ----------

def _decodes(blob: bytes) -> bool:
    from PIL import Image
    try:
        with Image.open(io.BytesIO(blob)) as im:
            if min(im.size) < MIN_SIDE or im.width * im.height > MAX_PIXELS:
                return False
            im.load()
        return True
    except Exception:
        return False


def carve_images(buf: bytes) -> list[bytes]:
    """从一段二进制里按文件头切出完整的 JPEG / PNG（OfficeArt 把原图原样放在图片记录里）。
    JPEG 的结尾取「第一个能完整解码的 FFD9」：EXIF 里内嵌的缩略图自带一对起止符，
    按第一个 FFD9 切会把主图截断。"""
    out, pos = [], 0
    while True:
        j, p = buf.find(_JPEG_SOI, pos), buf.find(_PNG_SIG, pos)
        if j < 0 and p < 0:
            return out
        if p < 0 or 0 <= j < p:
            end, e = None, j + 3
            while True:                                # 逐个试结尾，取第一个能完整解码的
                e = buf.find(_JPEG_EOI, e)
                if e < 0:
                    break
                if _decodes(buf[j:e + 2]):
                    end, pos = buf[j:e + 2], e + 2
                    break
                e += 1
            if end is None:
                pos = j + 3
                continue
            out.append(end)
        else:
            e = buf.find(_PNG_IEND, p)
            if e < 0:
                pos = p + 8
                continue
            out.append(buf[p:e + 8])
            pos = e + 8


def ole_images(ole, kind: str) -> list[bytes]:
    """Word 97-2003：图片原样存在 Data 流（老版本在 WordDocument 流）；PowerPoint 97-2003：
    Pictures 流。被 EMF / WMF 包着的位图读不了（矢量容器），如实跳过。"""
    out: list[bytes] = []
    for name in (("Data", "WordDocument") if kind == "doc" else ("Pictures",)):
        try:
            out += carve_images(ole.stream(name))
        except Exception:                # 没有这个流：当没有图片
            continue
    return out


# ---------- 对外 ----------

def embedded(path: str, kind: str, data: bytes | None = None) -> list[bytes]:
    """按文档顺序取出内嵌图片的原始字节（识别前逐张过 ocr_ready）。kind 是带点的真实文档类型
    （.docx / .pptx / .odt / .odp / .pdf / .doc / .ppt）；取不了、没有图片返回空表。"""
    try:
        if kind in (".docx", ".pptx", ".odt", ".odp"):
            with zipfile.ZipFile(path) as zf:
                names = zf.namelist()
            if kind == ".docx" and "word/document.xml" in names:
                return docx_images(path)
            if kind == ".pptx" and "ppt/presentation.xml" in names:
                return pptx_images(path)
            if kind in (".odt", ".odp"):
                return odf_images(path)
        if kind == ".pdf":
            from pypdf import PdfReader
            return pdf_images(PdfReader(path).pages)
        if kind in (".doc", ".ppt"):
            from . import CompoundFile
            if data is None:
                with open(path, "rb") as f:
                    data = f.read()
            return ole_images(CompoundFile(data), kind[1:])
    except Exception:
        return []
    return []


def count(path: str, kind: str, data: bytes | None = None) -> int:
    """内嵌图片张数——只数、不解码（决定「要不要花时间识别」用）。
    zip 类按目录里的媒体文件数，PDF 按页面资源里的图片对象数；老格式只能切出来才知道。"""
    try:
        if kind in _ZIP_MEDIA:
            with zipfile.ZipFile(path) as zf:
                return sum(1 for n in zf.namelist()
                           if n.startswith(_ZIP_MEDIA[kind]) and n.lower().endswith(_IMG_EXTS))
        if kind == ".pdf":
            from pypdf import PdfReader
            return _image_xobjects(PdfReader(path).pages)
        return len(embedded(path, kind, data))
    except Exception:
        return 0
