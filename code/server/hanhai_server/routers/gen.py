"""生成类能力路由（D81 能力面板接真）：文转图 t2i / 视频制作 vid。

治理约束：
- 两道闸门（接口与入口同一道，D129）：菜单闸门 gent2i / genvid（保密管理员在「角色与权限」
  按角色开放，提交 / 列表 / 详情 / 产物四个接口同一道，2026-12-04 打分整改 4-2 起补齐后三个——
  此前列表 / 详情 / 产物只挂登录校验）；真实闸门是「模型服务注册了对应类型端点」（无端点 400 明确报错）；
- 任务留痕：GenJob 表（queued/running/done/failed）+ 提交/下载写审计 + 站内通知；
- 并发护栏：每账号每类型进行中（queued+running）≤3，超出 400 防滥用；
- 产物带水印：PNG 右下角「内部 · 账号 · 日期」（思源黑体，涉密口径）；视频为渲染端
  原始产物（帧级水印需重编码，GPU 部署时再议，D81 登记）；
- LLM/推理调用一律走 llm_client（gen_image/gen_video），本文件不直连端点。
"""
import asyncio
import datetime as dt
import os

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func, select

from .. import config as cfg
from ..audit import write
from ..auth import current_user
from ..bgtask import spawn
from ..db import GenJob, Notification, User, async_session
from ..llm_client import gen_image, gen_video
from ..textproc import content_sig

router = APIRouter(prefix="/api/gen", tags=["gen"])

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
UPLOADS = os.path.join(BASE, "uploads")
os.makedirs(UPLOADS, exist_ok=True)

_KINDS = {"t2i": "文生图", "vid": "视频制作"}
_MAX_RUNNING = 3          # 每账号每类型进行中上限
_FONT = os.path.join(BASE, "static", "fonts", "NotoSansSC-VF.ttf")
if not os.path.isfile(_FONT):
    _FONT = os.path.join(BASE, "..", "portal", "public", "fonts", "NotoSansSC-VF.ttf")


class GenIn(BaseModel):
    prompt: str
    model: str = ""
    size: str = "512x512"     # t2i：512x512 / 768x768
    seconds: int = 2          # vid：1-5 秒


# Wan2.1 T2V（ComfyUI-GGUF）标准节点图：适配真实 ComfyUI 时改此模板一处（文件名
# 与 E:\模型 三件套一致；部署侧模型目录文件名不同则同步改）。
def _wan_workflow(prompt: str, seconds: int) -> dict:
    length = max(1, min(seconds, 5)) * 16 + 1
    return {
        "6": {"class_type": "CLIPTextEncode", "inputs": {
            "text": prompt[:2000], "clip": ["11", 0]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {
            "text": "色调昏暗、画面模糊、低分辨率、水印、文字变形",
            "clip": ["11", 0]}},
        "5": {"class_type": "EmptyHunyuanLatentVideo", "inputs": {
            "width": 480, "height": 832, "length": length,
            "batch_size": 1}},
        "3": {"class_type": "KSampler", "inputs": {
            "seed": int(dt.datetime.now().timestamp()) % 10**8,
            "steps": 20, "cfg": 5.0, "sampler_name": "euler",
            "scheduler": "simple", "denoise": 1.0,
            "model": ["10", 0], "positive": ["6", 0],
            "negative": ["7", 0], "latent_image": ["5", 0]}},
        "8": {"class_type": "VAEDecode", "inputs": {
            "samples": ["3", 0], "vae": ["12", 0]}},
        "9": {"class_type": "SaveVideo", "inputs": {"images": ["8", 0]}},
        "10": {"class_type": "UnetLoaderGGUF", "inputs": {
            "unet_name": "Wan2.1-T2V-1.3B-Q8_0.gguf"}},
        "11": {"class_type": "CLIPLoader", "inputs": {
            "clip_name": "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
            "type": "umt5xl"}},
        "12": {"class_type": "VAELoader", "inputs": {
            "vae_name": "wan_2.1_vae.safetensors"}},
    }


def _wm_png(raw: bytes, owner: str) -> bytes:
    """PNG 右下角水印（同步函数，调用方 to_thread 包裹）。失败返回原图——水印
    不应毁掉生成结果。"""
    try:
        import io

        from PIL import Image, ImageDraw, ImageFont
        img = Image.open(io.BytesIO(raw)).convert("RGBA")
        mark = f"内部 · {owner} · {dt.date.today().isoformat()}"
        font = ImageFont.truetype(_FONT, 18) if os.path.isfile(_FONT) else None
        d = ImageDraw.Draw(img, "RGBA")
        box = d.textbbox((0, 0), mark, font=font)
        w, h = img.size
        d.text((w - (box[2] - box[0]) - 10, h - (box[3] - box[1]) - 10),
               mark, fill=(90, 90, 90, 170), font=font)
        out = io.BytesIO()
        img.save(out, format="PNG")
        return out.getvalue()
    except Exception:
        return raw


async def _run_gen(job_id: int, size: str = "512x512", seconds: int = 2):
    """执行生成任务：queued→running→调推理端点→水印→产物落盘→通知。
    任何异常落 error 字段，不留永挂 running。
    D129：size / seconds 由提交请求透传（此前校验后即丢弃，界面选 768x768 / 5 秒
    实际仍按 512x512 / 2 秒出图出片）；任务在提交的同一请求里派生，随闭包带入即可。"""
    try:
        async with async_session() as s:
            j = await s.get(GenJob, job_id)
            if not j or j.status not in ("queued", "running"):
                return
            j.status = "running"
            await s.commit()
            kind, model, prompt = j.kind, j.model, j.prompt
            owner = j.owner
        if kind == "t2i":
            _used, raw = await asyncio.wait_for(
                gen_image(model, prompt, username=owner, size=size), timeout=360)
            ext = "png"
            raw = await asyncio.to_thread(_wm_png, raw, owner)
        else:
            _used, raw = await asyncio.wait_for(
                gen_video(model, prompt, _wan_workflow(prompt, seconds), username=owner),
                timeout=1900)
            ext = "mp4"
        fname = f"gen_{kind}_{job_id}.{ext}"
        path = os.path.join(UPLOADS, fname)
        def _write_bytes(p: str, data: bytes):
            with open(p, "wb") as f:
                f.write(data)
        await asyncio.to_thread(_write_bytes, path, raw)
        async with async_session() as s:
            j = await s.get(GenJob, job_id)
            j.status, j.artifact = "done", path
            s.add(Notification(username=owner, title="生成完成",
                               body=f"{_KINDS[kind]}任务完成，可下载产物", ts="刚刚"))
            await s.commit()
    except Exception as e:
        async with async_session() as s:
            j = await s.get(GenJob, job_id)
            if j:
                j.status, j.error = "failed", str(e)[:240]
                s.add(Notification(username=j.owner, title="生成失败",
                                   body=f"{_KINDS.get(j.kind, j.kind)}：{str(e)[:80]}",
                                   ts="刚刚"))
                await s.commit()


def _need_menu(u: User, key: str, label: str):
    """D87 菜单闸门（2026-12-04 打分整改 4-2 起提交 / 列表 / 详情 / 产物同一道）：生成属受控能力，
    须保密管理员在「角色与权限」为本角色开放对应菜单（gent2i / genvid）——藏入口不拦请求＝假权限。
    接口与入口同一道闸门（D129）。"""
    if key not in cfg.effective_menus(u.role):
        raise HTTPException(403, f"未开通「{label}」菜单，请联系保密管理员在角色与权限中开放")


async def _submit(kind: str, body: GenIn, u: User) -> dict:
    prompt = body.prompt.strip()
    if not 0 < len(prompt) <= 2000:
        raise HTTPException(400, "提示词长度须在 1-2000 字之间")
    _need_menu(u, {"t2i": "gent2i", "vid": "genvid"}[kind], _KINDS[kind])
    if kind == "t2i" and body.size not in ("512x512", "768x768"):
        raise HTTPException(400, "尺寸仅支持 512x512 / 768x768")
    if kind == "vid" and not 1 <= body.seconds <= 5:
        raise HTTPException(400, "时长须在 1-5 秒之间")
    # 真实闸门：注册表里该类型无可用端点 → 明确拒绝（能力开关只是前端入口显隐）
    kind_type = "image_gen" if kind == "t2i" else "video_gen"
    if not cfg.user_model_names(u.username, kind_type):
        raise HTTPException(400, f"模型服务未注册可用的{'图像生成' if kind == 't2i' else '视频生成'}端点，请联系系统管理员")
    # 指定模型须属于该类型且对本账号开放
    if body.model and body.model not in cfg.user_model_names(u.username, kind_type):
        raise HTTPException(400, "指定的模型不可用（未开放或不属于该类型）")
    async with async_session() as s:
        running = (await s.execute(
            select(func.count(GenJob.id)).where(
                GenJob.owner == u.username, GenJob.kind == kind,
                GenJob.status.in_(("queued", "running"))))).scalar() or 0
        if running >= _MAX_RUNNING:
            raise HTTPException(400, f"进行中的{_KINDS[kind]}任务已达 {running} 个，请等待完成后再提交")
        j = GenJob(kind=kind, model=body.model, prompt=prompt, status="queued",
                   owner=u.username,
                   created_at=dt.datetime.now().strftime("%m-%d %H:%M"))
        s.add(j)
        await write(s, u.username, f"gen_{kind}", content_sig(prompt),
                    {"model": body.model or cfg.user_default_model(u.username)})
        await s.commit()
        job_id = j.id
    spawn(_run_gen(job_id, body.size, body.seconds))
    return {"job_id": job_id, "status": "queued"}


@router.post("/t2i")
async def gen_t2i(body: GenIn, u: User = Depends(current_user)):
    """文生图：提交生成任务（异步渲染，轮询 /gen/jobs/{id}）。"""
    return await _submit("t2i", body, u)


@router.post("/vid")
async def gen_vid(body: GenIn, u: User = Depends(current_user)):
    """视频制作：提交生成任务（ComfyUI 协议渲染，分钟-小时级）。"""
    return await _submit("vid", body, u)


def _job_dict(j: GenJob) -> dict:
    return {"id": j.id, "kind": j.kind, "model": j.model, "prompt": j.prompt[:60],
            "status": j.status, "error": j.error,
            "artifact": os.path.basename(j.artifact) if j.artifact else "",
            "created_at": j.created_at}


@router.get("/jobs")
async def list_jobs(kind: str = "", u: User = Depends(current_user)):
    """本人生成任务列表（最近 20 条）。菜单口径与提交一致：按 kind 参数判 gent2i / genvid；
    不带 kind（混合列表）须两个菜单任一在册。"""
    if kind == "t2i":
        _need_menu(u, "gent2i", _KINDS["t2i"])
    elif kind == "vid":
        _need_menu(u, "genvid", _KINDS["vid"])
    elif not {"gent2i", "genvid"} & set(cfg.effective_menus(u.role)):
        _need_menu(u, "gent2i", _KINDS["t2i"])
    async with async_session() as s:
        q = select(GenJob).where(GenJob.owner == u.username)
        if kind in ("t2i", "vid"):
            q = q.where(GenJob.kind == kind)
        rows = (await s.execute(q.order_by(GenJob.id.desc()).limit(20))).scalars().all()
        return {"jobs": [_job_dict(j) for j in rows]}


@router.get("/jobs/{job_id}")
async def job_status(job_id: int, u: User = Depends(current_user)):
    # 菜单先于 404（与依赖式闸门同口径）：两个生成菜单都不在册 → 403，探不到任务存在性；
    # 有任一菜单才落到资源判定的 404，再按任务自身 kind 细判菜单
    if not {"gent2i", "genvid"} & set(cfg.effective_menus(u.role)):
        raise HTTPException(403, "未开通「文生图 / 视频制作」菜单，请联系保密管理员在角色与权限中开放")
    async with async_session() as s:
        j = await s.get(GenJob, job_id)
        if not j or j.owner != u.username:
            raise HTTPException(404, "任务不存在")   # 资源型 404：不泄露他人任务存在性
        _need_menu(u, "gent2i" if j.kind == "t2i" else "genvid", _KINDS.get(j.kind, j.kind))
        return _job_dict(j)


@router.get("/jobs/{job_id}/artifact")
async def job_artifact(job_id: int, u: User = Depends(current_user)):
    if not {"gent2i", "genvid"} & set(cfg.effective_menus(u.role)):
        raise HTTPException(403, "未开通「文生图 / 视频制作」菜单，请联系保密管理员在角色与权限中开放")
    async with async_session() as s:
        j = await s.get(GenJob, job_id)
        if not j or j.owner != u.username:
            raise HTTPException(404, "任务不存在")
        _need_menu(u, "gent2i" if j.kind == "t2i" else "genvid", _KINDS.get(j.kind, j.kind))
        if j.status == "running" or j.status == "queued":
            raise HTTPException(409, "产物仍在生成中，请稍候再试")
        if not j.artifact or not os.path.isfile(j.artifact):
            raise HTTPException(404, "产物不存在或生成失败")
        await write(s, u.username, "export", f"gen{j.id} {os.path.basename(j.artifact)}")
        await s.commit()
        mt = ("video/mp4" if j.artifact.endswith(".mp4") else "image/png")
        return FileResponse(j.artifact, filename=os.path.basename(j.artifact),
                            media_type=mt)
