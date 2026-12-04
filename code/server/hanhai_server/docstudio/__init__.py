# -*- coding: utf-8 -*-
"""出稿子系统（D164）：源与产物分离——平台保存的是「源」（规范 Markdown + 模板 + 选项），文件是源渲染出来的产物。

- source.py       源模型（DocSource）：Markdown、格式、模板、选项
- render/         渲染层：源 + 模板 → 文件。纯函数，不连库、不调模型；每种格式一个引擎，可单独替换
- mdcheck.py      Markdown 规范校验器（自动修正 + 错误清单）
- intent.py       意图判定（显式操作 → 确定性预判 → 模型分类 → 反问）
- composer.py     内容生产（规划 / 撰写 / 修改，模型只写 Markdown）
- service.py      对外的四个动作：render / restyle / export / revise

设计与验收见 docs/docstudio-design.md。本包不得被 routers 以外的模块反向依赖。"""
from __future__ import annotations

from .render import FORMATS, RenderError, RenderResult, render, templates
from .source import DocSource

__all__ = ["DocSource", "FORMATS", "RenderError", "RenderResult", "render", "templates"]
