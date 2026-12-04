# -*- coding: utf-8 -*-
"""出稿子系统的动作层（D164）：换模板 / 导出格式 / 改内容——三个明确动作都是「取回源 → 换选项或换内容 → 再提交一个渲染任务」。

原则（docs/docstudio-design.md §2）：源与产物分离。平台保存的是「源」（规范 Markdown + 模板 + 选项），文件是源渲染出来的
产物——换模板不调模型、不碰内容；改内容 = 模型改源，再渲染。只有这一条路径。

- 源的存取：save_source / load_source（实现在 sandbox.py：uploads/sources/<任务号>.json，与出稿规格同一套落盘方式）；
- 渲染任务：sandbox.spawn_docstudio（job_type = docstudio；worker 里的渲染层不连库、不调模型）；
- 系统开关：settings.enabled 只管对话里的出稿走不走新路径——这三个动作本身就是新路径，不受它限制。

业务错统一抛 DocstudioError（message 是给用户看的一句话，status 是接口层要回的状态码）：
  400 请求不成立（旧产物没有源 / 模板或格式不适用 / 修改意见为空）
  404 产物不存在——包括别人的产物（回同一句，不泄露存在性）
  503 依赖没就绪（内容生产模块 composer、某格式的渲染引擎）
沙箱拒绝（sbox.SandboxBusy）原样向上抛，由接口层转 429。

审计（口径同 routers/admin.py 的 docgen_settings_set：动作之后独立事务落链）：doc_restyle / doc_export / doc_revise，
只记任务号、格式 / 模板、修改意见的字数与内容签名（textproc.content_sig）——需求原文、文稿正文、修改意见、
产物标题一律不进审计，也不进日志。"""
from __future__ import annotations

import logging

from .. import sandbox
from ..audit import write
from ..db import DocJob, async_session
from ..textproc import content_sig
from .render import FORMATS, templates as _template_list
from .source import DocSource

log = logging.getLogger(__name__)

FORMAT_LABEL = {"docx": "Word", "pdf": "PDF", "pptx": "PPT", "xlsx": "Excel"}
FEEDBACK_MAX = 4000           # 修改意见上限（字）
SOURCE_KIND = "docstudio"     # 新路径的产物：源随任务落盘
LEGACY_KIND = "legacy"        # 旧产物（只存了规格 JSON，或什么都没存）
_LEGACY_FORMAT = {"chatppt": "pptx", "chatxls": "xlsx", "chatdoc": "docx"}   # 旧产物没有源：按任务类型认格式


class DocstudioError(Exception):
    """业务错：message 是给用户看的一句话，status 是接口层要回的 HTTP 状态码（400 / 404 / 503）。"""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


# ============================ 源的存取 ============================

def save_source(job_id: int, source: dict) -> str:
    """源落盘（先写临时文件再替换，读回不会读到半截）。返回文件路径。"""
    return sandbox.save_source(int(job_id), source)


def load_source(job_id: int) -> dict | None:
    """按任务号读回源；没存过（旧产物）/ 文件坏了 / 解析失败一律 None。"""
    return sandbox.load_source(int(job_id))


def _source_of(job_id: int) -> DocSource | None:
    """任务号 → 源模型。没存过（旧产物）或文件坏了（缺格式）都按「没有源」处理。"""
    try:
        return DocSource.from_dict(sandbox.load_source(job_id))
    except (TypeError, ValueError):
        return None


async def _owned_job(u, job_id: int) -> DocJob:
    """本人名下的产物任务。不存在与「别人的」回同一句 404——不泄露存在性
    （保密管理员的监督下载通道在 sandbox.download，不在这里）。"""
    async with async_session() as s:
        j = await s.get(DocJob, int(job_id))
    if j is None or j.owner != u.username:
        raise DocstudioError("产物不存在", status=404)
    return j


async def _owned_source(u, job_id: int) -> tuple[DocJob, DocSource]:
    j = await _owned_job(u, job_id)
    src = _source_of(j.id)
    if src is None:
        raise DocstudioError("这份产物是旧版出的，没有留下可复用的源——请重新生成一次，之后就能换模板、导出或改内容")
    return j, src


# ============================ 依赖是否就绪 ============================

def _engine_ready(fmt: str) -> bool:
    """该格式的渲染引擎是否已登记。render/__init__ 导入时逐个加载引擎，某个引擎或它的可选依赖缺失
    只让这一种格式不可用——所以提交任务前先看一眼，别让任务排上队才失败。"""
    from .render import base
    return fmt in base._REGISTRY


def _require_engine(fmt: str) -> None:
    if not _engine_ready(fmt):
        raise DocstudioError(f"{FORMAT_LABEL[fmt]} 的出稿引擎还没就绪，暂时出不了这种格式", status=503)


def _composer():
    """内容生产模块（composer.py）。它还不存在 / 导不进来抛 ImportError，调用方转「还没就绪」（503）。"""
    from . import composer
    return composer


def _composer_ready() -> bool:
    try:
        return callable(getattr(_composer(), "revise", None))
    except Exception:  # noqa: BLE001 —— 还没写 / 写了一半：按没就绪处理，不影响其余动作
        return False


def _format(v: str | None, what: str = "格式") -> str:
    fmt = (v or "").strip().lower()
    if fmt in FORMATS:
        return fmt
    names = " / ".join(FORMAT_LABEL[f] for f in FORMATS)
    raise DocstudioError(f"请指定{what}（可用：{names}）" if not fmt else f"{what}「{fmt[:16]}」不认识（可用：{names}）")


# ============================ 模板清单 / 产物详情 ============================

# 模板目录名与格式名不一致时的兜底：Word 线的模板放在 templates/word/，而骨架的 base.templates() 按格式名找
# templates/<format>/。两边统一成 templates/docx/ 之后这一行就可以删（见 D164 交付报告的待决事项）。
_TEMPLATE_DIR_ALIASES = {"docx": ("word",)}


def _templates(fmt: str) -> list[dict]:
    """某格式的内置模板清单：先按格式名找，清单为空再按别名目录找。"""
    found = _template_list(fmt)
    for alias in _TEMPLATE_DIR_ALIASES.get(fmt, ()):
        if not found:
            found = _template_list(alias)
    return found


def templates(format: str) -> list[dict]:
    """某格式的内置模板清单 [{"id", "name", "note"}]（读 docstudio/templates/<format>/templates.json）。"""
    return _templates(_format(format))


def _legacy_format(j: DocJob) -> str:
    """旧产物的格式：先看产物扩展名，再看规格里的 kind，最后按任务类型认；认不出给空串。"""
    ext = (j.artifact or "").rsplit(".", 1)[-1].lower()
    if ext in FORMATS:
        return ext
    kind = str((sandbox.load_spec(j.id) or {}).get("kind") or "").strip().lower()
    return kind if kind in FORMATS else _LEGACY_FORMAT.get(j.job_type, "")


async def describe(u, job_id: int) -> dict:
    """产物详情：格式 / 标题 / 模板 + 这份产物能不能换模板、改内容、导出（前端据此显示产物卡上的操作）。
    旧产物（没有源）source_kind = legacy，三项都是 false。"""
    j = await _owned_job(u, job_id)
    src = _source_of(j.id)
    if src is None:
        return {"job_id": j.id, "format": _legacy_format(j), "title": j.input_name, "template": "",
                "source_kind": LEGACY_KIND, "can_restyle": False, "can_revise": False, "can_export": False,
                "export_formats": []}
    exports = [f for f in FORMATS if f != src.format and _engine_ready(f)]
    return {"job_id": j.id, "format": src.format, "title": src.title or j.input_name, "template": src.template,
            "source_kind": SOURCE_KIND, "can_restyle": bool(_templates(src.format)),
            "can_revise": bool((src.markdown or "").strip()) and _composer_ready(),
            "can_export": bool(exports), "export_formats": exports}


# ============================ 新稿 ============================

async def create(u, name: str, source: DocSource, *, label: str = "") -> dict:
    """新稿：内容生产层写好的源 → 提交渲染任务（对话里的新出稿路径用它）。源随任务落盘，之后这份产物就能换模板 / 导出 / 改内容。
    该格式的引擎没就绪抛 DocstudioError(503)——提交之前就说清楚，不让任务排上队才失败。审计只记任务号、格式与模板。"""
    _require_engine(source.format)
    job = await _spawn(u, name, source)
    await _audit(u, "doc_create", f"job{job['id']} · {source.format}" + (f" · 模板 {source.template}" if source.template else ""))
    return _job_view(job, label or f"生成 {FORMAT_LABEL[source.format]}", source.template)


# ============================ 三个动作 ============================

async def restyle(u, job_id: int, template: str) -> dict:
    """换模板：同一份源换模板重渲染，不调模型、不碰内容。template 必须在该格式的内置模板清单里。"""
    j, src = await _owned_source(u, job_id)
    tpls = _templates(src.format)
    if not tpls:
        raise DocstudioError(f"{FORMAT_LABEL[src.format]} 暂时没有可换的模板")
    tpl = (template or "").strip()
    if not tpl:
        raise DocstudioError("请选择一套模板")
    hit = next((t for t in tpls if t.get("id") == tpl), None)
    if hit is None:
        raise DocstudioError(f"模板「{tpl[:32]}」不适用于 {FORMAT_LABEL[src.format]}，"
                             f"可选：{'、'.join(str(t.get('name') or t.get('id')) for t in tpls)}")
    _require_engine(src.format)
    new = DocSource(format=src.format, title=src.title, template=tpl, markdown=src.markdown,
                    options=dict(src.options), meta={**src.meta, "derived_from": j.id, "action": "restyle"})
    job = await _spawn(u, j.input_name, new)
    await _audit(u, "doc_restyle", f"job{j.id}→job{job['id']} · {src.format} · 模板 {tpl}")
    return _job_view(job, f"换模板：{hit.get('name') or tpl}", tpl)


async def export_doc(u, job_id: int, fmt: str) -> dict:
    """导出格式：同一份源换格式渲染。fmt 必须是支持的格式且不同于当前格式；
    源里的模板不属于新格式时，取新格式模板清单的第一项（清单为空 = 引擎默认）。"""
    j, src = await _owned_source(u, job_id)
    if not (fmt or "").strip():
        raise DocstudioError("请选择导出格式")
    out = _format(fmt, "导出格式")
    if out == src.format:
        raise DocstudioError(f"这份产物已经是 {FORMAT_LABEL[out]} 了")
    _require_engine(out)
    tpls = _templates(out)
    tpl = src.template if any(t.get("id") == src.template for t in tpls) else (tpls[0]["id"] if tpls else "")
    new = DocSource(format=out, title=src.title, template=tpl, markdown=src.markdown,
                    options=dict(src.options), meta={**src.meta, "derived_from": j.id, "action": "export"})
    job = await _spawn(u, j.input_name, new)
    await _audit(u, "doc_export", f"job{j.id}→job{job['id']} · {src.format}→{out}")
    return _job_view(job, f"导出 {FORMAT_LABEL[out]}", tpl)


async def revise(u, job_id: int, feedback: str) -> dict:
    """改内容：源 + 意见 → 内容生产层改源（composer.revise，调模型）→ 校验由它负责 → 新源写回（version +1）→ 重渲染。
    composer 返回 (new_markdown, warnings)；同步等待，首个版本不做流式进度。响应里带 warnings（内容生产层的提示，
    只回给产物所有者，不进审计 / 日志）。
    传给内容生产层的 options 多带一个 username：它按这个账号的对话名单选出稿用的模型（D20 按人开放）；落盘的新源不带它。"""
    j, src = await _owned_source(u, job_id)
    text = (feedback or "").strip()
    if not text:
        raise DocstudioError("请先填写修改意见")
    if len(text) > FEEDBACK_MAX:
        raise DocstudioError(f"修改意见太长（最多 {FEEDBACK_MAX} 字），请精简后再试")
    if not (src.markdown or "").strip():
        raise DocstudioError("这份产物没有可修改的正文，暂不支持改内容")
    _require_engine(src.format)
    try:
        comp = _composer()
    except Exception as e:  # noqa: BLE001 —— 模块还不存在 / 导不进来：按没就绪处理（日志只记异常类型，不带内容）
        log.warning("改内容功能未就绪：composer 模块导不进来（%s）", type(e).__name__)
        raise DocstudioError("改内容功能还没就绪，请稍后再试", status=503) from e
    level = await _revise_level(u.username)
    try:
        new_md, warnings = await comp.revise(src.markdown, text, format=src.format,
                                             options={**src.options, "username": u.username},
                                             level=level, progress=None)
    except Exception as e:  # noqa: BLE001 —— 内容生产层的失败（模型不可用 / 没改出合格的内容…）：中文说明照用，其余收口成一句
        raise DocstudioError(_reason(e, "改内容没能完成，请稍后再试"), status=_status_of(e, 503)) from None
    if not isinstance(new_md, str) or not new_md.strip():
        raise DocstudioError("这次没能改出新的内容，请换个说法再试一次", status=503)
    if isinstance(warnings, str):
        warnings = [warnings]
    notes = [str(w).strip()[:200] for w in (warnings or []) if str(w).strip()][:20]
    try:
        v0 = int(src.meta.get("version") or 1)
    except (TypeError, ValueError):
        v0 = 1
    new_h1 = _h1(new_md)
    # 源的标题取自正文第一个一级标题时（两者一致），模型按意见改了标题就跟着改；标题是单独指定的（与一级标题不同）则不动
    title = new_h1 if new_h1 and _h1(src.markdown) == src.title else src.title
    new = DocSource(format=src.format, title=title, template=src.template, markdown=new_md,
                    options=dict(src.options),
                    meta={**src.meta, "version": v0 + 1, "derived_from": j.id, "action": "revise"})
    job = await _spawn(u, j.input_name, new)
    await _audit(u, "doc_revise", f"job{j.id}→job{job['id']} · {src.format} · 意见 {content_sig(text)} · v{v0}→v{v0 + 1}")
    out = _job_view(job, "按意见修改", src.template)
    out["warnings"] = notes
    return out


# ============================ 内部件 ============================

def _h1(markdown: str) -> str:
    """正文第一个一级标题（源模型约定：它是文档标题）。"""
    for ln in (markdown or "").splitlines():
        if ln.startswith("# "):
            return ln[2:].strip()
    return ""


def _status_of(e: Exception, default: int) -> int:
    """异常自带的状态码（内容生产层若用带 status 的业务错，照它回）；没有就按 default。"""
    v = getattr(e, "status", None)
    return v if isinstance(v, int) and 400 <= v < 600 else default


def _reason(e: Exception, default: str) -> str:
    """异常给用户看的原因：内容生产层抛的中文说明原样用（限长）；不是中文的（库 / 网络异常的英文原文、
    带内部细节的报错）不往外露，用默认那句。"""
    msg = str(e).strip()
    return msg[:200] if msg and any("\u4e00" <= ch <= "\u9fff" for ch in msg) else default


async def _revise_level(username: str) -> str:
    """改内容所用模型的出稿能力（注册表 docgen_level：auto / strong / weak）。
    模型由内容生产层自己选（composer.default_chain：出稿分工的「快速任务模型」→ 它的备用模型 → 账号默认模型，
    都只在「该账号对话名单」里挑）；这里按同一条链把排第一的模型名算出来查表，两边用的是同一份设置。查不到一律 auto。"""
    from .. import config as cfg
    from .. import llm_client
    from ..docgen import models as dm
    try:
        fast = str((await dm.read_settings()).get("fast") or "").strip()
        chain = llm_client.build_chain(fast, username) or llm_client.build_chain("", username)
        return cfg.model_docgen_level(chain[0][0] if chain else "")
    except Exception as e:  # noqa: BLE001 —— 读不到分工设置 / 注册表取不出链：按 auto（不因为一项标注让改内容失败）
        log.warning("查出稿能力失败，按 auto 处理：%s", type(e).__name__)
        return "auto"


async def _spawn(u, name: str, source: DocSource) -> dict:
    """提交渲染任务。水印按系统策略解析（doc_wm：always / optional / off；optional 时看源里的 wm，没写 = 带）。"""
    wm = sandbox.resolve_wm(await sandbox.doc_wm_mode(), source.options.get("wm"))
    return await sandbox.spawn_docstudio(u.username, (name or "").strip() or source.title or "产物",
                                         source.to_dict(), wm=wm)


async def _audit(u, action: str, obj: str) -> None:
    """动作之后落一条审计（独立事务）。obj 只含任务号 / 格式 / 模板 / 意见签名，限长 128（audit_logs.object 的列宽）。"""
    async with async_session() as s:
        await write(s, u.username, action, obj[:128])
        await s.commit()


def _job_view(job: dict, label: str, style: str) -> dict:
    """三个动作的响应：job 与对话流产物事件同形（前端按现有产物机制轮询 /api/jobs/{id}/artifact）。"""
    return {"job": {"id": job["id"], "name": job["name"], "ext": job["ext"], "label": label,
                    "style": style, "queue_pos": job.get("queue_pos") or 0}}
