# -*- coding: utf-8 -*-
"""沙箱 worker（sandbox_worker.py，子进程执行体）回归。

2026-11-25：worker 源码从 sandbox.py 的内嵌字符串外提成真正的模块。外提后静态检查才查出
PPT 原生图表页一直因 NameError 被「单图失败跳过」吞掉、从未生成过。这里钉住两件事：
启动方式仍是独立子进程（-c 传源码）；docx / pdf / 带图表的 pptx 三条渲染路径出真产物。"""
import json
import os
import pathlib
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
    assert cmd[:2] == [sys.executable, "-P"], cmd[:2]      # D153：按文件路径执行，-P = 脚本目录不进 import 路径
    p = subprocess.run(cmd, cwd=tmp_path, env=sandbox.worker_env(str(tmp_path)),
                       input=json.dumps(params).encode("utf-8"),
                       capture_output=True, timeout=180)
    assert p.returncode == 0, p.stderr.decode("utf-8", "replace")[-600:]
    out = p.stdout.decode("utf-8", "replace").strip().splitlines()[-1]
    path = os.path.join(tmp_path, out)
    assert os.path.isfile(path), out
    return path


def test_worker_source_is_the_extracted_module():
    """D153：命令行不再带源码（Windows 上限 32767 字符，worker 已 4.2 万）——按路径执行；
    路径必须是包里的 sandbox_worker.py，且 worker 的 import 路径里没有程序包目录。"""
    cmd = sandbox.worker_command()
    assert cmd[:2] == [sys.executable, "-P"] and len(cmd) == 3, cmd
    assert os.path.samefile(cmd[2], os.path.join(os.path.dirname(sandbox.__file__), "sandbox_worker.py"))
    assert len(cmd[2]) < 1000
    with open(cmd[2], encoding="utf-8") as f:
        src = f.read()
    assert "def render_ppt" in src and "def _chart_slide" in src
    p = subprocess.run(cmd[:2] + ["-c", "import sys; print(sys.path[0:2])"], cwd=os.path.dirname(cmd[2]),
                       capture_output=True, timeout=60)
    assert "hanhai_server" not in p.stdout.decode(), p.stdout.decode()   # -P：脚本目录不进 sys.path


def test_worker_env_is_the_code_sandbox_allowlist(tmp_path, monkeypatch):
    """文档渲染子进程不继承服务进程的环境（JWT 密钥 / 连接串 / 模型密钥），与代码工坊同一套净化。
    2026-11-26 前启动子进程不传 env，整份 os.environ 下发。"""
    from hanhai_server import codesandbox
    for k in ("HANHAI_JWT_SECRET", "HANHAI_PG_URL", "HANHAI_KEY_X"):
        monkeypatch.setenv(k, "leak-me")
    env = sandbox.worker_env(str(tmp_path))
    base = codesandbox.sandbox_env(str(tmp_path), sys.executable)
    # D139：净化后 APPDATA 改向临时目录，worker 看不见用户级 site-packages（本机 openpyxl 装在那里，
    # chatxls 自 11-26 起全部 failed）。worker_env 只允许额外多一个 PYTHONPATH，且必须指向真实用户 site
    import site
    us = site.getusersitepackages()
    if os.path.isdir(us):
        assert env.pop("PYTHONPATH") == us, (env.get("PYTHONPATH"), us)
    assert env == base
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


def test_chatdoc_style_v2_knobs(tmp_path):
    """F-A v2（D141，用户反馈「版式一直没变」）：样式包新键真落到产物——
    docx 一级标题底色 / 标题字号 / 文头分隔线；PDF 衬线正文 + 标题分级；默认包不带任何新元素。"""
    import re
    from pypdf import PdfReader
    sty = {"sz_h1": 15, "sz_h2": 13, "title_rule": "1F5AA8", "h1_fill": "DEEAF6",
           "pdf_face_head": "sans", "pdf_face_body": "serif", "accent": "1F5AA8"}
    content = "差旅说明\n一、一般人员\n省会城市每人每天 450 元。\n（一）二级标题\n正文段落。"
    docx = _run(tmp_path, job_id=770002, job_type="chatdoc", input_name="差旅说明", owner="unit",
                job_names=JOB_NAMES, font=sandbox._pdf_font(),
                extra={"content": content, "fmt": "docx", "style": sty})
    with zipfile.ZipFile(docx) as z:
        xml, st = z.read("word/document.xml").decode("utf-8"), z.read("word/styles.xml").decode("utf-8")
    assert re.search(r'<w:pBdr><w:bottom [^>]*w:color="1F5AA8"', xml), "文头分隔线未落"
    h1 = re.search(r'<w:style [^>]*w:styleId="Heading1".*?</w:style>', st, re.S).group(0)
    assert 'w:fill="DEEAF6"' in h1 and '<w:sz w:val="30"/>' in h1, h1          # 15pt = 30 半磅
    assert '<w:sz w:val="26"/>' in re.search(r'<w:style [^>]*w:styleId="Heading2".*?</w:style>', st, re.S).group(0)

    def _fonts(path):
        page = PdfReader(path).pages[0]
        return " ".join(str(v.get_object().get("/BaseFont", "")) for v in page["/Resources"]["/Font"].values())

    pdf = _run(tmp_path, job_id=770003, job_type="chatdoc", input_name="差旅说明", owner="unit",
               job_names=JOB_NAMES, font=sandbox._pdf_font(),
               extra={"content": content, "fmt": "pdf", "style": sty})
    fonts = _fonts(pdf)
    assert "Serif" in fonts and "Sans" in fonts, fonts                  # 正文衬线 + 文头黑体面
    assert "一般人员" in PdfReader(pdf).pages[0].extract_text()
    plain = _run(tmp_path, job_id=770004, job_type="chatdoc", input_name="差旅说明", owner="unit",
                 job_names=JOB_NAMES, font=sandbox._pdf_font(),
                 extra={"content": content, "fmt": "pdf"})
    assert "Serif" not in _fonts(plain)                                 # 默认包：仍只有思源黑体（D70 口径）
    plain_docx = _run(tmp_path, job_id=770005, job_type="chatdoc", input_name="差旅说明", owner="unit",
                      job_names=JOB_NAMES, font=sandbox._pdf_font(),
                      extra={"content": content, "fmt": "docx"})
    with zipfile.ZipFile(plain_docx) as z:
        assert b"pBdr" not in z.read("word/document.xml")               # 默认包：不画分隔线


def test_chatdoc_pdf_has_pages(tmp_path):
    from pypdf import PdfReader
    path = _run(tmp_path, job_id=770002, job_type="chatdoc", input_name="差旅说明", owner="unit",
                job_names=JOB_NAMES, font=sandbox._pdf_font(),
                extra={"content": "差旅住宿标准说明\n一、一般人员\n省会城市每人每天 450 元。", "fmt": "pdf"})
    with open(path, "rb") as f:
        assert f.read(5) == b"%PDF-"
    assert len(PdfReader(path).pages) >= 1


def test_chatdoc_pdf_wraps_by_char(tmp_path):
    """D141：PDF 直出按字符换行——fpdf2 默认按「词」换行，无空格的长中文段被当成一个词，
    两端对齐把行里仅有的几个空格拉成大空隙（实测「机票   一律乘坐经济舱…       3」）"""
    from pypdf import PdfReader
    src = pathlib.Path(sandbox.worker_command()[2]).read_text(encoding="utf-8")   # D153：命令行里是路径
    assert src.count('wrapmode="CHAR"') >= 2, "正文与标题的 multi_cell 都要按字符换行"
    para = "夜间乘车 乘车时间超过 6 小时的，可购买硬卧。机票 一律乘坐经济舱，且须提前 3 天通过差旅系统预订，未按程序预订的票据原则上不予报销。" * 3
    path = _run(tmp_path, job_id=770006, job_type="chatdoc", input_name="票据说明", owner="unit",
                job_names=JOB_NAMES, font=sandbox._pdf_font(),
                extra={"content": f"二、交通标准\n{para}", "fmt": "pdf"})
    text = "".join(p.extract_text() for p in PdfReader(path).pages)
    assert "一律乘坐经济舱" in text and "不予报销" in text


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


def test_ppt_keeps_first_section_and_body(tmp_path):
    """2026-11-30（D139 单测实锤）：中文序号章节只入列「新建的空 section」，首章节永远丢失；
    全篇只有一个「一、…」章节时正文全丢、渲染成「概述（无正文内容）」。"""
    import re
    path = _run(tmp_path, job_id=770013, job_type="chatppt", input_name="季度演示", owner="unit",
                job_names=JOB_NAMES, font="",
                extra={"content": "一、概况\n要点甲\n要点乙"})
    with zipfile.ZipFile(path) as z:
        body = "".join(z.read(n).decode("utf-8") for n in z.namelist()
                       if re.fullmatch(r"ppt/slides/slide\d+\.xml", n))
    assert "一、概况" in body and "要点甲" in body and "要点乙" in body, body[-400:]
    assert "无正文内容" not in body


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
    real = real_cmd()
    assert real[1] == "-P" and real[2].endswith("sandbox_worker.py"), real   # D153：按路径执行，-P 不带脚本目录进 import 路径
