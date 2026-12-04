# -*- coding: utf-8 -*-
"""渲染层的统一接口（D164）。

- render(markdown, out_path, format=…, title=…, template=…, options=…, style_params=…) -> RenderResult
  按格式分派到已登记的引擎；引擎按「模块路径:类名」登记、首次用到才导入（某个格式的可选依赖缺失不影响其它格式）。
- templates(format) -> [{"id", "name", "note"}]：内置模板清单，读 docstudio/templates/<format>/templates.json。

options 里各引擎都会用到的键（没给按默认）：
  wm        bool   是否加水印（默认 True）
  owner     str    水印上的用户名
  toc       bool   是否带目录（Word / PDF，默认 True）
  cover     bool   是否带封面（Word / PDF，默认 True）
  pages_hint int   页数要求（演示；只做校验与提示，渲染本身不依赖它）
  meta      dict   封面 / 页眉用的补充信息（单位、日期、汇报人…）
style_params 是样式包参数（styles.STYLE_PACKS[tpl]["params"] 那一层），引擎按需读；没有就按模板默认。"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

FORMATS = ("docx", "pdf", "pptx", "xlsx")
TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"


class RenderError(Exception):
    """渲染失败。message 是给用户看的一句话；reason 是给日志的技术原因。"""

    def __init__(self, message: str, *, reason: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason or message


@dataclass
class RenderResult:
    path: str
    engine: str
    warnings: list[str] = field(default_factory=list)
    seconds: float = 0.0
    pages: int | None = None


class Renderer:
    """引擎基类：子类设 format，实现 render()。"""

    format: str = ""

    def render(self, markdown: str, out_path: str, *, title: str = "", template: str = "",
               options: dict | None = None, style_params: dict | None = None) -> RenderResult:
        raise NotImplementedError


_REGISTRY: dict[str, str] = {}
_INSTANCES: dict[str, Renderer] = {}


def register(fmt: str, target: str) -> None:
    """登记引擎：target 形如 "docstudio.render.word:WordRenderer"（模块路径:类名）。"""
    if fmt not in FORMATS:
        raise ValueError(f"不支持的格式：{fmt}")
    _REGISTRY[fmt] = target
    _INSTANCES.pop(fmt, None)


def _engine(fmt: str) -> Renderer:
    if fmt not in _INSTANCES:
        module, _, cls = _REGISTRY[fmt].partition(":")
        import importlib
        _INSTANCES[fmt] = getattr(importlib.import_module(module), cls)()
    return _INSTANCES[fmt]


def render(markdown: str, out_path: str, *, format: str, title: str = "", template: str = "",
           options: dict | None = None, style_params: dict | None = None) -> RenderResult:
    """源 → 文件。失败抛 RenderError（不吞错、不生成空文件）。"""
    fmt = (format or "").strip().lower()
    if fmt not in FORMATS:
        raise RenderError(f"不支持的格式：{format or '（空）'}")
    if fmt not in _REGISTRY:
        raise RenderError(f"{fmt} 的渲染引擎还没有登记", reason=f"no renderer registered for {fmt}")
    if not (markdown or "").strip():
        raise RenderError("没有可渲染的内容")
    t0 = time.monotonic()
    try:
        res = _engine(fmt).render(markdown, out_path, title=title, template=template,
                                  options=options or {}, style_params=style_params)
    except RenderError:
        raise
    except Exception as e:  # noqa: BLE001 —— 引擎内部的任何异常都收口成 RenderError，调用方只认这一种
        raise RenderError("文件没能生成，请稍后重试或换一种格式", reason=f"{type(e).__name__}: {e}"[:300]) from e
    res.seconds = round(time.monotonic() - t0, 2)
    return res


def templates(format: str) -> list[dict]:
    """某格式的内置模板清单：templates/<format>/templates.json，形如 [{"id": …, "name": …, "note": …}]。"""
    p = TEMPLATES_DIR / (format or "").strip().lower() / "templates.json"
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [dict(x) for x in data if isinstance(x, dict) and x.get("id") and x.get("name")]


def template_dir(format: str) -> Path:
    return TEMPLATES_DIR / (format or "").strip().lower()
