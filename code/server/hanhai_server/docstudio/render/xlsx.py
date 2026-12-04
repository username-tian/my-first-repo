# -*- coding: utf-8 -*-
"""Excel 引擎（D164）：表格规格（JSON 字符串）→ xlsx_layouts.render_spec → .xlsx。包装现有规格线，不重写版式。

源的约定（docstudio/source.py）：Excel 不经过 Markdown——markdown 字段装的是**表格规格的 JSON 字符串**
（docgen/schema_xlsx.py 校过的那一份）。本引擎把它解析回 dict、做最少的形状校验（有 sheets 且每张表是 dict），
交给 xlsx_layouts 出文件。

流程：解析 JSON → 形状校验 → 渲染到临时文件 → 归一化（docProps 的创建 / 修改时间与 ZIP 条目时间钉成固定值，
让同样的输入得到同样的文件）→ 读回确认是 xlsx（PK 头）→ 原子落到 out_path。任何异常收口成 RenderError，不留半截文件。

options：wm bool 水印（默认 True）/ owner str 操作人 / today str 页脚日期 / template 只认内置模板 id
（templates/xlsx/templates.json），不认识按默认并给一条告警。

运行约束：本文件会跑在沙箱 worker 里，模块导入时只用标准库 + openpyxl（xlsx_layouts 自己带）；
xlsx_layouts 按路径加载（做法同 sandbox_worker._load_engine），不 import 平台业务模块（db / config / routers / main）。
worker 按路径加载本文件时没有包上下文，base.py 同样按路径加载。不写 `from __future__ import annotations`。"""
import importlib.util
import io
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

try:
    from .base import RenderError, RenderResult, Renderer, register
except ImportError:      # 没有包上下文（沙箱 worker 按路径加载本文件）：base.py / xlsx_layouts.py 也按路径加载
    def _load(name: str, path: Path):
        _s = importlib.util.spec_from_file_location(name, str(path))
        _m = importlib.util.module_from_spec(_s)
        sys.modules[name] = _m
        _s.loader.exec_module(_m)
        return _m

    _base = _load("_docstudio_render_base", Path(__file__).resolve().parent / "base.py")
    _layouts_mod = _load("_docstudio_xlsx_layouts", Path(__file__).resolve().parent.parent.parent / "xlsx_layouts.py")
    RenderError, RenderResult, Renderer, register = _base.RenderError, _base.RenderResult, _base.Renderer, _base.register
else:
    _XLP = Path(__file__).resolve().parent.parent.parent / "xlsx_layouts.py"
    _s = importlib.util.spec_from_file_location("_docstudio_xlsx_layouts", str(_XLP))
    _layouts_mod = importlib.util.module_from_spec(_s)
    sys.modules["_docstudio_xlsx_layouts"] = _layouts_mod
    _s.loader.exec_module(_layouts_mod)

__all__ = ["XlsxRenderer"]

FIXED_STAMP = b"2020-01-01T00:00:00Z"
_STAMPS = re.compile(rb"<dcterms:(?:created|modified)[^>]*>[^<]*</dcterms:(?:created|modified)>")


def _parse_spec(markdown: str) -> dict:
    """源的 markdown 字段 → 表格规格 dict。不是 JSON、不是对象、没有 sheets，都是同一句中文原因。"""
    try:
        spec = json.loads(str(markdown or ""))
    except ValueError:
        raise RenderError("表格规格读不出来：这一份产物的源不是合法的规格 JSON") from None
    if not isinstance(spec, dict) or not isinstance(spec.get("sheets"), list) or not spec["sheets"]:
        raise RenderError("表格规格不完整（没有工作表），请重新生成这份产物")
    if not all(isinstance(s, dict) for s in spec["sheets"]):
        raise RenderError("表格规格不完整（工作表不是对象），请重新生成这份产物")
    return spec


# 模板 → xlsx_layouts 的样式参数（缺的按引擎默认）；templates.json 是对外清单，两者保持一致
_LOOKS: dict[str, dict] = {
    "default": {},                                                  # 引擎默认（蓝灰表头、冻结首行、合计加粗）
    "color": {"head_fill": "1F6F5C", "accent": "1F6F5C", "title_rule": "1F6F5C"},   # 青绿表头与强调色
}
DEFAULT_TEMPLATE = "default"


def _template(template: str) -> tuple[str, str]:
    """模板 id → (id, 给用户的提示)。不认识 / 没给按默认。"""
    name = (template or "").strip()
    if name in _LOOKS:
        return name, ""
    return DEFAULT_TEMPLATE, (f"没有叫「{str(name)[:40]}」的模板，已按默认样式出稿" if name else "")


def _stable(data: bytes) -> bytes:
    """docProps 里的创建 / 修改时间与 ZIP 条目时间钉成固定值（同样的输入得到同样的文件）；这份 xlsx 读不开就原样返回。"""
    try:
        src = ZipFile(io.BytesIO(data))
    except Exception:  # noqa: BLE001 —— 不是合法 ZIP：交给 _verify 去报，这里不吞
        return data
    out = io.BytesIO()
    with ZipFile(out, "w", ZIP_DEFLATED) as dst:
        for info in src.infolist():
            raw = src.read(info.filename)
            if info.filename == "docProps/core.xml":
                raw = _STAMPS.sub(lambda m: m.group(0)[: m.group(0).index(b">") + 1] + FIXED_STAMP + m.group(0)[m.group(0).rindex(b"<"):],
                                  raw)
            kept = ZipInfo(info.filename, date_time=(2020, 1, 1, 0, 0, 0))
            kept.compress_type = info.compress_type
            kept.external_attr = info.external_attr
            dst.writestr(kept, raw)
    return out.getvalue()


def _verify(path: Path) -> None:
    """读回成品：不是 xlsx（ZIP 头）、或小得不像一份表格，都当失败（不输出空文件）。"""
    try:
        data = path.read_bytes()
    except OSError:
        data = b""
    if not data.startswith(b"PK") or len(data) < 800:
        raise RenderError("生成的内容是空的，没有输出文件", reason=f"xlsx output is {len(data)} bytes")


class XlsxRenderer(Renderer):
    """表格规格 JSON + 模板 → .xlsx。不连库、不调模型；同样的输入出同样的文件（时间戳钉死）。"""
    format = "xlsx"

    def render(self, markdown: str, out_path: str, *, title: str = "", template: str = "", options: dict | None = None,
               style_params: dict | None = None) -> RenderResult:
        opts = dict(options or {})
        spec = _parse_spec(markdown)
        tpl_id, note = _template(template)
        looks = dict(_LOOKS[tpl_id])
        if style_params:                                        # 调用方显式给的样式参数盖过模板（与 Word 引擎同口径）
            looks.update({k: v for k, v in style_params.items() if v not in (None, "")})
        owner = str(opts.get("owner") or "")
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=".docstudio_xlsx_", dir=str(out.parent)))
        tmp = work / "out.xlsx"
        try:
            info = _layouts_mod.render_spec(spec, str(tmp), style_params=looks or None, owner=owner,
                                            wm=bool(opts.get("wm", True)), today=str(opts.get("today") or ""))
            warns = [str(w) for w in (info.get("warnings") or []) if str(w).strip()]
            if note:
                warns.append(note)
            _verify(tmp)
            final = work / "fin.xlsx"
            final.write_bytes(_stable(tmp.read_bytes()))
            _verify(final)
            os.replace(str(final), str(out))                    # 同一分区原子替换；成品确认无误才落到 out_path
            return RenderResult(path=str(out), engine="xlsx_layouts", warnings=warns)
        except RenderError:
            raise
        except Exception as e:  # noqa: BLE001 —— 引擎内部的任何异常都收口成 RenderError，调用方只认这一种
            raise RenderError("文件没能生成，请稍后重试或换一种格式", reason=f"{type(e).__name__}: {e}"[:300]) from e
        finally:
            shutil.rmtree(work, ignore_errors=True)             # 工作目录连同半截文件一起清掉


register("xlsx", "hanhai_server.docstudio.render.xlsx:XlsxRenderer")
