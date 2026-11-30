# -*- coding: utf-8 -*-
"""沙箱 worker（sandbox_worker.py，子进程执行体）回归。

2026-11-25：worker 源码从 sandbox.py 的内嵌字符串外提成真正的模块。外提后静态检查才查出
PPT 原生图表页一直因 NameError 被「单图失败跳过」吞掉、从未生成过。这里钉住两件事：
启动方式仍是独立子进程（-c 传源码）；docx / pdf / 带图表的 pptx 三条渲染路径出真产物。"""
import json
import os
import subprocess
import sys
import zipfile

from hanhai_server import sandbox

JOB_NAMES = {"chatdoc": "对话生成文档", "chatppt": "对话生成 PPT", "chatxls": "对话生成表格"}
CHARTS = [
    {"type": "bar", "title": "季度报销", "categories": ["一季度", "二季度"],
     "series": [{"name": "金额", "values": [12.5, 20]}], "note": "单位：万元"},
    {"type": "pie", "title": "占比", "categories": ["甲", "乙"],
     "series": [{"name": "份额", "values": [3, 7]}]},
]


def _run(tmp_path, **params):
    """与 sandbox._run_job 同一机制起一个 worker 子进程：独立临时目录 + 净化后的环境。"""
    cmd = sandbox.worker_command()
    assert cmd[:2] == [sys.executable, "-c"], cmd[:2]
    p = subprocess.run(cmd, cwd=tmp_path, env=sandbox.worker_env(str(tmp_path)),
                       input=json.dumps(params).encode("utf-8"),
                       capture_output=True, timeout=180)
    assert p.returncode == 0, p.stderr.decode("utf-8", "replace")[-600:]
    out = p.stdout.decode("utf-8", "replace").strip().splitlines()[-1]
    path = os.path.join(tmp_path, out)
    assert os.path.isfile(path), out
    return path


def test_worker_source_is_the_extracted_module():
    src = sandbox.worker_command()[2]
    assert "def render_ppt" in src and "def _chart_slide" in src
    with open(os.path.join(os.path.dirname(sandbox.__file__), "sandbox_worker.py"), encoding="utf-8") as f:
        assert f.read() == src


def test_worker_env_is_the_code_sandbox_allowlist(tmp_path, monkeypatch):
    """文档渲染子进程不继承服务进程的环境（JWT 密钥 / 连接串 / 模型密钥），与代码工坊同一套净化。
    2026-11-26 前启动子进程不传 env，整份 os.environ 下发。"""
    from hanhai_server import codesandbox
    for k in ("HANHAI_JWT_SECRET", "HANHAI_PG_URL", "HANHAI_KEY_X"):
        monkeypatch.setenv(k, "leak-me")
    env = sandbox.worker_env(str(tmp_path))
    assert env == codesandbox.sandbox_env(str(tmp_path), sys.executable)
    assert not [k for k in env if k.startswith("HANHAI")]
    p = subprocess.run([sys.executable, "-c", "import os; print(sorted(os.environ))"],
                       cwd=str(tmp_path), env=env, capture_output=True, timeout=60)
    seen = p.stdout.decode("utf-8", "replace")
    assert "HANHAI" not in seen and "leak-me" not in seen, seen


def test_chatdoc_renders_docx_with_body(tmp_path):
    path = _run(tmp_path, job_id=770001, job_type="chatdoc", input_name="差旅说明", owner="unit",
                job_names=JOB_NAMES, font=sandbox._pdf_font(),
                extra={"content": "差旅住宿标准说明\n一、一般人员\n省会城市每人每天 450 元。", "fmt": "docx"})
    assert path.endswith(".docx")
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8")
    assert "450" in xml and "差旅住宿标准说明" in xml


def test_chatdoc_pdf_has_pages(tmp_path):
    from pypdf import PdfReader
    path = _run(tmp_path, job_id=770002, job_type="chatdoc", input_name="差旅说明", owner="unit",
                job_names=JOB_NAMES, font=sandbox._pdf_font(),
                extra={"content": "差旅住宿标准说明\n一、一般人员\n省会城市每人每天 450 元。", "fmt": "pdf"})
    with open(path, "rb") as f:
        assert f.read(5) == b"%PDF-"
    assert len(PdfReader(path).pages) >= 1


def test_ppt_gets_native_chart_slides(tmp_path):
    path = _run(tmp_path, job_id=770003, job_type="chatppt", input_name="季度演示", owner="unit",
                job_names=JOB_NAMES, font="",
                extra={"content": "一、概况\n要点甲\n要点乙", "charts": CHARTS})
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
    chart_parts = [n for n in names if n.startswith("ppt/charts/chart") and n.endswith(".xml")]
    slides = [n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml")]
    assert len(chart_parts) == 2, names            # 每幅图一个原生 chart 部件（查看端可编辑数据）
    assert len(slides) == 4, slides                # 标题页 + 一页正文 + 两页图表


def test_run_job_worker_does_not_inherit_server_secrets(clean_db):
    """走真实的 _run_job 启动路径验证环境净化。探针 worker 把「是否看到服务进程里的密钥变量」写进
    stderr（_run_job 把它存进失败通知）。先做对照：把 worker_env 换成「整份服务进程环境 + 密钥」
    显式下发——等于 2026-11-26 之前不传 env 的继承结果，探针必须看得到，否则说明探针不灵；
    再按真实路径跑，探针必须看不到。不用 os.environ 放变量再传 None 做对照：嵌入式 / 隔离模式
    解释器（带 python311._pth）下 putenv 不生效，密钥根本进不了子进程，对照会空转成假通过。"""
    from sqlalchemy import select

    from conftest import run_async

    from hanhai_server import db
    probe = ("import os, sys\n"
             "print('canary=' + str(int(os.environ.get('HH_CANARY_SECRET') == 'leak-me')), file=sys.stderr)\n"
             "sys.exit(3)\n")
    real_cmd, real_env = sandbox.worker_command, sandbox.worker_env
    inherit_all = lambda wd: {**os.environ, "HH_CANARY_SECRET": "leak-me"}      # noqa: E731
    seen = []
    try:
        for purify in (False, True):
            sandbox.worker_command = lambda: [sys.executable, "-c", probe]      # type: ignore[assignment]
            sandbox.worker_env = real_env if purify else inherit_all            # type: ignore[assignment]

            async def _once():
                async with db.async_session() as s:
                    j = db.DocJob(job_type="chatdoc", input_name="环境探针", owner="env_probe",
                                  status="running", created_at="")
                    s.add(j)
                    await s.flush()
                    jid = j.id
                    await s.commit()
                await sandbox._run_job(jid, "chatdoc", "环境探针", "env_probe")
                async with db.async_session() as s:
                    return (await s.execute(
                        select(db.Notification.body, db.DocJob.status)
                        .join(db.DocJob, db.DocJob.owner == db.Notification.username)
                        .where(db.Notification.username == "env_probe")
                        .order_by(db.Notification.id.desc()))).first()

            body, status = run_async(_once())
            assert status == "failed", (status, body)                           # 探针以 3 退出：如实记失败
            seen.append(body)
    finally:
        sandbox.worker_command, sandbox.worker_env = real_cmd, real_env         # type: ignore[assignment]

        async def _cleanup():
            import sqlalchemy as sa
            async with db.engine.begin() as conn:
                await conn.execute(sa.text("DELETE FROM notifications WHERE username = 'env_probe'"))
                await conn.execute(sa.text("DELETE FROM doc_jobs WHERE owner = 'env_probe'"))

        run_async(_cleanup())
    assert "canary=1" in seen[0], seen[0]            # 对照：不净化 → 继承，密钥可见
    assert "canary=0" in seen[1], seen[1]            # 真实路径：净化后不可见（真实 worker_command 不受影响）
    assert real_cmd()[2].startswith('"""沙箱 worker')
