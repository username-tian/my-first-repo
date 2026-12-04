# -*- coding: utf-8 -*-
"""渲染层（D164）：每种格式一个引擎，统一接口。进：Markdown + 模板 + 选项；出：文件 + 告警。
纯函数，不连库、不调模型——单测用固定输入输出钉住；引擎可单独替换（换引擎不动上层）。

引擎模块在导入本包时逐个加载，各自把自己登记到 base 的登记表里；某个引擎或它的可选依赖缺失
（ImportError）只让那一种格式不可用（render() 抛 RenderError），不影响其它格式。"""
from __future__ import annotations

import importlib
import logging

from .base import FORMATS, RenderError, RenderResult, Renderer, register, render, templates, template_dir

log = logging.getLogger(__name__)

_ENGINES = {"docx": "word", "pdf": "pdf", "pptx": "pptx", "xlsx": "xlsx"}

for _fmt, _name in _ENGINES.items():
    try:
        importlib.import_module(f".{_name}", __package__)
    except ImportError as e:  # noqa: PERF203 —— 引擎还没实现或可选依赖缺失：该格式不可用，其它格式照常
        log.info("出稿引擎 %s 不可用：%s", _fmt, e)

__all__ = ["FORMATS", "RenderError", "RenderResult", "Renderer", "register", "render", "template_dir", "templates"]
