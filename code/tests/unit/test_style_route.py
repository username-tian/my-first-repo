"""D154 对话侧：改格式直通（用户反馈：改了很多次格式还是没改；要内置能改文件的工具，离线可用）。

① 说法解析 _style_opts：整句只是在说格式才接；夹着内容修改 / 另起新稿 / 要求重新生成 / 问问题的都不接，交给模型；
② 直通路由 _style_route：版式包、显式格式项、同包无操作、深浅底互换字色对调、PDF（原文在就按新样式重新出稿，
   不在就如实拒绝）、「把仿宋换成黑体」不再被当成文字替换；
③ 进程内走完整的接口链路（鉴权 → 对话流 → 真 worker 子进程改文件 → 落库），只把模型换成脚本：对话里刚出的 Word，
   追问「字体换成仿宋」「换成商务深蓝」不调模型、产物是可预览下载的文件、meta 记下现在的版式；同包再说一次 →
   只说明不出产物；PDF「换个样式」→ 重新出稿且 note 告知；和内容修改混在一起说的格式项 → 产物卡如实说明没应用；
④ 强档工具链：只提格式的追问工具表只剩 apply_style，提示词要求在上一稿文件上改、不重新出稿；
⑤ apply_style 工具注册，经真 worker 在文件上改。"""
import json
import os
from types import SimpleNamespace as NS

import pytest
import sqlalchemy as sa
from conftest import run_async
from hanhai_server import db, fileops, sbox
from hanhai_server.routers import chat
from test_chat_turn import ask, conv_of, get, set_finish, types
from test_chat_turn import env as _chat_env

env = _chat_env                       # 夹具：进程内全链路（鉴权 → 对话流 → 落库），只把模型换成脚本

OWNER = "u1"
LONG_DOC = ("# 关于开展节约用电工作的通知\n\n各部门、各单位：\n\n为落实厉行节约要求，降低办公能耗，现将有关事项通知如下。\n\n"
            "一、提高思想认识\n\n各部门要充分认识节约用电的重要意义，把节约用电作为日常管理的一项重要内容，"
            "落实到每个岗位、每名员工。\n\n二、落实节电措施\n\n（一）合理使用空调。夏季空调温度设置不低于26摄氏度，"
            "开空调时关闭门窗，下班前半小时关闭空调。\n\n（二）随手关灯断电。离开办公室时间较长时随手关灯，"
            "下班后关闭计算机、打印机、饮水机等用电设备电源，减少待机能耗。\n\n"
            "三、加强监督检查\n\n办公室将不定期开展用电情况检查，对浪费电能的行为予以通报。\n\n特此通知。\n")


@pytest.fixture
def dirs(monkeypatch, tmp_path):
    """改格式经真 worker 子进程：目录都指到临时目录，用完清掉本次登记的附件 / 沙箱任务行。"""
    sbox._running.clear()
    sbox._waiting.clear()
    sbox._recent.clear()
    sbox._cond = None
    monkeypatch.setattr(sbox, "UPLOADS", str(tmp_path))
    monkeypatch.setattr(sbox, "SBOX_DIR", str(tmp_path / "sbox"))
    monkeypatch.setattr(sbox, "PREVIEW_DIR", str(tmp_path / "preview"))
    monkeypatch.setattr(fileops, "UPLOADS", str(tmp_path / "uploads"))
    yield tmp_path

    async def reset_rows():
        async with db.async_session() as s:
            for r in (await s.execute(sa.select(db.SandboxJob))).scalars().all():
                await s.delete(r)
            for r in (await s.execute(sa.select(db.FileUpload).where(db.FileUpload.owner == OWNER))).scalars().all():
                await s.delete(r)
            await s.commit()
    run_async(reset_rows())


def _docx(path):
    from docx import Document
    d = Document()
    d.add_paragraph("关于加强安全生产工作的通知")
    d.add_paragraph("各部门、各单位：")
    d.add_paragraph("为做好安全生产工作，现将有关事项通知如下。")
    d.save(str(path))


def _opts(q, ext="docx", cur=""):
    return chat._style_opts(q, ext, cur)


# ---------- ① 说法解析 ----------

@pytest.mark.parametrize("query,ext,cur,opts,pack,desc", [
    ("换成炫彩科技", "pptx", "tech-blue", {}, "tech-dark", ""),
    ("格式太单调了", "pptx", "tech-blue", {}, "tech-dark", ""),
    ("这个样式不好看，换个样式", "docx", "gov-red", {}, "tech-blue", ""),
    ("版式太素了，不够炫", "pptx", "gov-red", {}, "tech-dark", ""),
    ("把这个文件的格式改成公文", "docx", "", {}, "gov-red", ""),
    ("换成蓝色", "pptx", "", {}, "tech-blue", ""),
    ("加个淡入动画", "pptx", "tech-blue", {"animate": True}, "", "加淡入切换"),
    ("不要动画", "pptx", "tech-blue", {"animate": False}, "", "去掉动效"),
    ("改成16:9", "pptx", "", {"slide_size": "16:9"}, "", "比例 16:9"),
    ("横版", "pptx", "", {"slide_size": "16:9"}, "", "比例 16:9"),
    ("字体换成微软雅黑", "pptx", "", {"font": "微软雅黑"}, "", "字体 微软雅黑"),
    ("标题换成黑体", "docx", "", {"font_title": "黑体"}, "", "标题字体 黑体"),
    ("把仿宋换成黑体", "docx", "", {"font": "黑体"}, "", "字体 黑体"),
    ("正文改成三号", "docx", "", {"sz_body": 16.0}, "", "正文 16 磅"),
    ("正文三号仿宋", "docx", "", {"font_body": "仿宋", "sz_body": 16.0}, "", "正文字体 仿宋 · 正文 16 磅"),
    ("标题改成16号字", "docx", "", {"sz_title": 16.0}, "", "标题 16 磅"),
    ("行距改成28磅", "docx", "", {"line_pt": 28.0}, "", "行距 28 磅"),
    ("1.5倍行距", "docx", "", {"line_spacing": 1.5}, "", "行距 1.5 倍"),
    ("加页码", "docx", "", {"page_numbers": True}, "", "加页码"),
    ("不要页码", "docx", "", {"page_numbers": False}, "", "去掉页码"),
    ("改成横版", "docx", "", {"orientation": "landscape"}, "", "横向"),
    ("页边距改成2厘米", "docx", "", {"margins": [2.0] * 4}, "", "页边距 2 厘米"),
    ("左边距改成3厘米", "docx", "", {"margins": {"left": 3.0}}, "", "左边距 3 厘米"),
    ("页眉写上内部资料", "docx", "", {"header": "内部资料"}, "", "页眉「内部资料」"),
    ("正文两端对齐", "docx", "", {"align": "justify"}, "", "正文两端对齐"),
    ("标题改成金色", "pptx", "", {"theme": {"title": "BF9000"}}, "", "标题 金色"),
    ("标题红色", "docx", "", {"title_color": "C00000"}, "", "标题 红色"),
    ("背景改成深蓝", "pptx", "", {"theme": {"bg": "17375E"}}, "", "背景 深蓝"),
    ("表头改成灰色", "xlsx", "", {"head_fill": "7F7F7F"}, "", "表头 灰色"),
    ("表格加边框", "xlsx", "", {"borders": True}, "", "加边框"),
    ("冻结表头", "xlsx", "", {"freeze": True}, "", "冻结表头"),
    ("列宽自适应", "xlsx", "", {"autofit": True}, "", "列宽自适应"),
    ("正文用仿宋，字号小四", "docx", "", {"font_body": "仿宋", "sz_body": 12.0}, "", "正文字体 仿宋 · 正文 12 磅"),
    ("内容不用动，字体换成仿宋；行距1.5倍", "docx", "", {"font": "仿宋", "line_spacing": 1.5}, "", "行距 1.5 倍 · 字体 仿宋"),
    ("帮我把这份PPT的标题改成红色，谢谢", "pptx", "", {"theme": {"title": "C00000"}}, "", "标题 红色"),
    # 相对字号（「再大一点」）与「配色」
    ("标题再大一点", "pptx", "", {"title_pt_mul": 1.15}, "", "标题字号再大一点"),
    ("标题大一号", "docx", "", {"title_pt_mul": 1.13}, "", "标题字号大一号"),
    ("正文字号小一点", "docx", "", {"body_pt_mul": 0.8696}, "", "正文字号小一点"),
    ("字再大一些", "pptx", "", {"title_pt_mul": 1.3, "body_pt_mul": 1.3}, "", "字号再大一些"),
    ("正文字号小四", "pptx", "", {"body_pt": 12.0}, "", "正文 12 磅"),                  # 「小四」是字号，不是「缩小」
    ("配色换成金色", "pptx", "", {"theme": {"accent": "BF9000"}}, "", "配色 金色"),
    ("标题再大一点，配色换成金色", "pptx", "", {"theme": {"accent": "BF9000"}, "title_pt_mul": 1.15}, "",
     "标题字号再大一点 · 配色 金色"),
])
def test_parser_accepts_whole_sentence_format_requests(query, ext, cur, opts, pack, desc):
    got = _opts(query, ext, cur)
    assert got, query
    assert got[0] == opts and got[1] == pack and got[2] == desc, got


@pytest.mark.parametrize("query,ext", [
    ("把第二页的标题改成年度总结", "pptx"), ("用科技蓝重新出一版", "pptx"),
    ("写一份通知，字体换成仿宋", "docx"), ("删掉第二段", "docx"), ("导出成PDF", "docx"), ("把北京改成上海", "docx"),
    ("这个文件的字体是仿宋吗", "docx"), ("格式再紧凑一些", "docx"), ("标题改成《关于开展检查的通知》", "docx"),
    ("补充一页关于预算的内容，字体换成仿宋", "pptx"), ("竖版", "pptx"), ("标题居中", "docx"), ("改成16:9", "docx"),
    ("把表格里的金额改为 12000 元", "xlsx"), ("转成10页ppt", "pptx"), ("今天天气如何", "docx"), ("", "docx"),
    ("内容再大一点", "pptx"), ("小标题再大一点", "docx"), ("标题再大", "pptx"), ("配色换成金色", "docx"),
    ("标题再大一点", "xlsx"),
])
def test_parser_declines_anything_that_is_not_only_a_format_request(query, ext):
    assert _opts(query, ext, "tech-blue") is None, query


def test_style_words_and_format_only():
    assert chat._style_words("把标题改成金色") and chat._style_words("这个样式不好看，换个样式")
    assert chat._style_words("标题再大一点") and not chat._style_words("今天天气如何")
    assert chat._format_only("标题再大一点，配色换成金色")
    assert not chat._format_only("补充一页关于预算的内容，字体换成仿宋") and not chat._format_only("帮我写一份科技公司简介")


# ---------- ② 直通路由 ----------

def _file(name, **kw):
    return NS(id=-5, filename=name, path="x:\\" + name, **kw)


def _cells(route):
    return [c.cell_contents for c in route["run"].__closure__]


def _dict_cell(route, key):
    return next(c for c in _cells(route) if isinstance(c, dict) and key in c)


def test_route_applies_pack_with_the_old_palette_on_a_platform_deck():
    r = chat._style_route(NS(username=OWNER), _file("a.pptx"), "换成炫彩科技", "tech-blue")
    assert r["tool"] == "apply_style" and r["label"] == "套用版式《a.pptx》"
    assert _dict_cell(r, "pack") == {"pack": "tech-dark", "from_pack": "tech-blue"}
    up = chat._style_route(NS(username=OWNER), _file("a.docx"), "换成炫彩科技", "")           # 用户上传的附件：不带旧包
    assert _dict_cell(up, "pack") == {"pack": "tech-dark"} and up["label"] == "套用版式《a.docx》"


def test_route_explicit_items_and_noop_when_already_that_pack():
    r = chat._style_route(NS(username=OWNER), _file("a.docx"), "字体换成仿宋，加页码", "")
    assert r["label"] == "改格式《a.docx》" and _dict_cell(r, "font") == {"font": "仿宋", "page_numbers": True}
    same = chat._style_route(NS(username=OWNER), _file("a.docx"), "换成商务深蓝", "business-navy")
    msg = run_async(same["run"]())["message"]
    assert "现在就是《商务深蓝》版式" in msg and same["say"]({"message": msg}) == msg
    u = NS(username=OWNER)
    assert chat._style_route(u, _file("a.docx"), "今天天气如何", "") is None
    assert chat._style_route(u, _file("a.docx"), "加边框", "") is None                 # 这项不是 Word 的格式项
    assert chat._style_route(u, _file("a.pptx"), "加页码", "tech-blue") is None


def test_route_flips_text_colour_when_the_background_changes_darkness():
    foreign = chat._style_route(NS(username=OWNER), _file("a.pptx"), "背景改成深蓝", "")
    assert _dict_cell(foreign, "theme")["theme"] == {"title": "FFFFFF", "body": "D6DEEB", "sub": "8A96AB", "bg": "17375E"}
    light = chat._style_route(NS(username=OWNER), _file("a.pptx"), "背景改成白色", "")
    assert _dict_cell(light, "theme")["theme"] == {"bg": "FFFFFF"}                     # 白底深字的稿换白底：字不用动
    from_dark = chat._style_route(NS(username=OWNER), _file("a.pptx"), "背景改成白色", "tech-dark")
    assert _dict_cell(from_dark, "theme")["theme"] == {"title": "17375E", "body": "262626", "sub": "5A6B7B", "bg": "FFFFFF"}
    named = chat._style_route(NS(username=OWNER), _file("a.pptx"), "背景改成深蓝，标题改成金色", "")
    th = _dict_cell(named, "theme")["theme"]
    assert th["title"] == "BF9000" and th["body"] == "D6DEEB"                         # 点了名的角色不被覆盖


def test_route_pdf_rerenders_refuses_or_steps_aside():
    u = NS(username=OWNER)
    job = _file("通知.pdf", content=LONG_DOC)
    r = chat._style_route(u, job, "这个样式不好看，换个样式", "gov-red")
    assert "关于开展节约用电工作的通知" in r["rerender"]["content"] and r["label"] == "重新出稿《通知.pdf》"
    refuse = chat._style_route(u, job, "字体换成仿宋", "gov-red")
    with pytest.raises(fileops.FileOpsError, match="PDF 成稿不能原地改格式"):
        run_async(refuse["run"]())
    assert chat._style_route(u, job, "这个样式不好看，换个样式", "gov-red") is not None
    # 出稿工具生成的 PDF 没留原文：交给模型按新样式重新出稿（原行为）；问问题的不接
    assert chat._style_route(u, _file("通知.pdf", content="文件已生成"), "换个样式", "gov-red") is None
    assert chat._style_route(u, job, "这份通知讲了什么", "gov-red") is None
    assert chat._style_route(u, _file("通知.pdf", content=LONG_DOC), "用科技蓝重新出一版", "gov-red") is None


def test_replace_route_no_longer_treats_font_or_colour_words_as_text():
    row = NS(id=1, filename="a.docx", path="x:\\a.docx")
    u = NS(username=OWNER)
    assert chat._file_direct_route(u, [row], "把仿宋换成黑体") is None
    assert chat._file_direct_route(u, [row], "把红色改成蓝色") is None
    assert chat._file_direct_route(u, [row], "把行距改成1.5倍") is None
    assert chat._file_direct_route(u, [row], "把北京改成上海")["tool"] == "apply_edits"       # 真正的文字替换照旧


# ---------- ③ 进程内全链路 ----------

def _fake_spawner(box):
    async def fake_doc(owner, title, content=None, fmt="docx", style="", wm=True):
        box["n"] += 1
        box["docs"].append({"title": title, "fmt": fmt, "style": style, "wm": wm, "len": len(content or "")})
        return {"id": box["n"], "name": title, "ext": fmt}
    return fake_doc


def _add_job(job_id, path, name="稿"):
    async def go():
        async with db.async_session() as s:
            s.add(db.DocJob(id=job_id, job_type="chatdoc", input_name=name, status="done",
                            owner=OWNER, artifact=str(path), created_at="2026-12-03 09:00:00"))
            await s.commit()
    run_async(go())


def test_format_followups_restyle_the_generated_file_without_calling_the_model(env, monkeypatch, dirs):
    from hanhai_server import sandbox
    box = {"n": 500, "docs": []}
    monkeypatch.setattr(sandbox, "spawn_chatdoc", _fake_spawner(box))
    env["scripts"].append([set_finish("stop"), ("delta", LONG_DOC)])
    st, _, evs = ask(env, {"query": "写一份会议通知", "as_doc": True, "caps": {"agent": False, "i2t": False}})
    conv = conv_of(evs)
    art1 = next(e for e in evs if e.get("type") == "artifact")
    assert st == 200 and art1["job_id"] == 501 and art1["style"] == "gov-red"
    p = dirs / "job501_会议通知.docx"
    _docx(p)
    _add_job(501, p, "会议通知")
    env["calls"].clear()

    # 「字体换成仿宋」：平台直接在刚出的文件上改，不调模型
    name = art1["name"]
    st, _, evs2 = ask(env, {"query": "字体换成仿宋", "conv_id": conv, "caps": {"agent": False, "i2t": False}})
    assert st == 200 and env["calls"] == []
    assert types(evs2)[0] == "meta" and "tool" in types(evs2) and types(evs2)[-1] == "done"
    art2 = next(e for e in evs2 if e.get("type") == "artifact")
    assert art2.get("file_id") and not art2.get("job_id") and art2["ext"] == "docx" and art2["style"] == "gov-red"
    assert art2["label"] == "改格式：字体 仿宋" and art2["name"] == f"{name}-排版.docx" and art2["wm"] is True
    text2 = "".join(e["text"] for e in evs2 if e.get("type") == "delta")
    assert f"已改好《{name}.docx》" in text2 and "内容都没动" in text2 and "还可以直接说" in text2
    assert next(e for e in evs2 if e.get("type") == "tool")["label"] == f"改格式《{name}.docx》"

    # 「换成商务深蓝」：接着在上一轮改过的那份上换包
    st, _, evs3 = ask(env, {"query": "换成商务深蓝", "conv_id": conv, "caps": {"agent": False, "i2t": False}})
    art3 = next(e for e in evs3 if e.get("type") == "artifact")
    assert art3.get("file_id") and art3["file_id"] != art2["file_id"] and art3["style"] == "business-navy"
    assert art3["label"] == "套用版式：商务深蓝" and env["calls"] == []

    # 同一套包再说一次：只说明，不出产物
    st, _, evs4 = ask(env, {"query": "换成商务深蓝", "conv_id": conv, "caps": {"agent": False, "i2t": False}})
    assert not [e for e in evs4 if e.get("type") == "artifact"]
    assert "现在就是《商务深蓝》版式" in "".join(e["text"] for e in evs4 if e.get("type") == "delta")
    assert env["calls"] == [] and len(box["docs"]) == 1            # 自始至终没调模型，也没重新出稿

    st, hs = get(env, env["toks"][OWNER], f"/api/chat/history/{conv}")
    metas = [m.get("meta") or {} for m in hs["messages"] if m.get("role") == "assistant"]
    f2 = next(m for m in metas if m.get("artifact_file_id") == art2["file_id"])
    assert f2["artifact_src"] == "file" and f2["artifact_style"] == "gov-red" and f2["artifact_wm"] is True
    assert f2["artifact_name"] == f"{name}-排版.docx" and "apply_style" in f2["tools"]
    assert next(m for m in metas if m.get("artifact_file_id") == art3["file_id"])["artifact_style"] == "business-navy"


def test_pdf_style_change_rerenders_from_the_stored_text(env, monkeypatch, dirs):
    from hanhai_server import sandbox
    box = {"n": 600, "docs": []}
    monkeypatch.setattr(sandbox, "spawn_chatdoc", _fake_spawner(box))
    env["scripts"].append([set_finish("stop"), ("delta", LONG_DOC)])
    st, _, evs = ask(env, {"query": "写一份关于节约用电的通知，出pdf", "caps": {"agent": False, "i2t": False}})
    conv = conv_of(evs)
    art1 = next(e for e in evs if e.get("type") == "artifact")
    assert st == 200 and art1["ext"] == "pdf" and art1["job_id"] == 601
    p = dirs / "job601_通知.pdf"
    p.write_bytes(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    _add_job(601, p, "关于节约用电的通知")
    env["calls"].clear()

    _st, _, evs2 = ask(env, {"query": "这个样式不好看，换个样式", "conv_id": conv, "caps": {"agent": False, "i2t": False}})
    art2 = next(e for e in evs2 if e.get("type") == "artifact")
    assert art2["ext"] == "pdf" and art2["job_id"] == 602 and art2["style"] == "tech-blue"
    assert "已换成" in (art2.get("note") or "") and env["calls"] == []
    assert box["docs"][-1]["fmt"] == "pdf" and box["docs"][-1]["style"] == "tech-blue"
    assert box["docs"][-1]["len"] > 200 and box["docs"][-1]["title"] == art1["name"]
    assert "重新出了 PDF" in "".join(e["text"] for e in evs2 if e.get("type") == "delta")


def test_mixed_turn_keeps_the_model_but_says_which_format_items_were_dropped(env, monkeypatch, dirs):
    from hanhai_server import sandbox
    box = {"n": 700, "docs": []}
    monkeypatch.setattr(sandbox, "spawn_chatdoc", _fake_spawner(box))
    env["scripts"].append([set_finish("stop"), ("delta", LONG_DOC)])
    st, _, evs = ask(env, {"query": "写一份会议通知", "as_doc": True, "caps": {"agent": False, "i2t": False}})
    conv = conv_of(evs)
    assert st == 200 and next(e for e in evs if e.get("type") == "artifact")["job_id"] == 701
    p = dirs / "job701_会议通知.docx"
    _docx(p)
    _add_job(701, p, "会议通知")
    env["calls"].clear()
    env["scripts"].append([set_finish("stop"), ("delta", LONG_DOC)])
    _st, _, evs2 = ask(env, {"query": "补充一段关于奖惩的内容，字体换成仿宋", "conv_id": conv,
                             "caps": {"agent": False, "i2t": False}})
    art = next(e for e in evs2 if e.get("type") == "artifact")
    assert len(env["calls"]) == 1 and art.get("job_id") == 702          # 内容修改照旧由模型重写后出稿
    assert "格式要求没有应用：字体 仿宋" in (art.get("note") or ""), art.get("note")
    # 只点了版式包（已按新包出稿）的不提示
    env["scripts"].append([set_finish("stop"), ("delta", LONG_DOC)])
    _st, _, evs3 = ask(env, {"query": "补充一段关于监督的内容，换成商务深蓝", "conv_id": conv,
                             "caps": {"agent": False, "i2t": False}})
    art3 = next(e for e in evs3 if e.get("type") == "artifact")
    assert art3["style"] == "business-navy" and "格式要求没有应用" not in (art3.get("note") or "")


# ---------- ④ 强档工具链 ----------

def test_format_only_followup_on_strong_tier_offers_only_apply_style(env, monkeypatch, dirs):
    from hanhai_server import sandbox
    box = {"n": 800, "docs": []}
    monkeypatch.setattr(sandbox, "spawn_chatdoc", _fake_spawner(box))
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)      # 强档带工具
    env["scripts"].append([set_finish("stop"), ("delta", LONG_DOC)])
    _st, _, evs = ask(env, {"query": "写一份会议通知", "as_doc": True, "caps": {"agent": True, "i2t": False}})
    conv = conv_of(evs)
    assert _st == 200 and next(e for e in evs if e.get("type") == "artifact")["job_id"] == 801
    p = dirs / "job801_会议通知.docx"
    _docx(p)
    _add_job(801, p, "会议通知")
    env["calls"].clear()
    env["scripts"].append([set_finish("stop"), ("delta", "已改好。")])
    _st, _, _ = ask(env, {"query": "标题再大一点，配色换成金色", "conv_id": conv, "caps": {"agent": True, "i2t": False}})
    assert len(env["calls"]) == 1
    msgs, kw = env["calls"][0]["msgs"], env["calls"][0]["kw"]
    assert [t["function"]["name"] for t in kw["tools"]] == ["apply_style"]      # 只给改格式工具
    tail = msgs[-1]["content"]
    assert "直接调用 apply_style" in tail and "只提了格式 / 版式要求" in tail
    assert "直接调用 gen_doc" not in tail and "上一稿全文" not in tail


# ---------- ⑤ 工具 ----------

def test_apply_style_tool_is_registered_and_runs_through_the_worker(dirs):
    from hanhai_server.tools import openai_schemas, run_tool
    names = [s["function"]["name"] for s in openai_schemas()]
    assert "apply_style" in names
    src = dirs / "通知.docx"
    _docx(src)
    ctx = chat._tool_ctx(NS(username=OWNER), None, {"style": ""}, extra=[NS(id=-7, filename="通知.docx", path=str(src))])
    assert ctx.file.filename == "通知.docx" and len(ctx.files) == 1
    out = run_async(run_tool("apply_style", json.dumps({"pack": "tech-blue", "sz_body": "三号", "title_color": "金色"}, ensure_ascii=False), ctx))
    assert out["label"] == "改格式《通知.docx》" and out["artifact"]["src"] == "file" and out["artifact"]["style"] == "tech-blue"
    body = json.loads(out["result"])
    out_dir = os.path.join(str(dirs), "uploads", "chat", OWNER)
    assert body["ok"] is True and body["source"] == "通知.docx" and body["name"] == "通知-排版.docx"
    assert os.path.isfile(os.path.join(out_dir, f"{out['artifact']['id']}_{body['name']}"))
    bad = run_async(run_tool("apply_style", json.dumps({"颜色": "更醒目一点"}, ensure_ascii=False), ctx))
    assert '"error"' in bad["result"] and "没有可应用的格式参数" in bad["result"] and "sz_title" in bad["result"]
    nobody = run_async(run_tool("apply_style", json.dumps({"pack": "tech-blue"}), chat._tool_ctx(NS(username=OWNER))))
    assert "没有附件" in nobody["result"]
    # 平台按版式包出的文件（带 pack）：工具里自动补 from_pack——产物还算原来那套版式，PPT 换配色 / 改字色时按旧调色板处理
    ctx2 = chat._tool_ctx(NS(username=OWNER), None, {"style": ""},
                          extra=[NS(id=-7, filename="通知.docx", path=str(src), pack="tech-blue")])
    keep = run_async(run_tool("apply_style", json.dumps({"sz_body": "小四"}, ensure_ascii=False), ctx2))
    assert json.loads(keep["result"])["ok"] is True and keep["artifact"]["style"] == "tech-blue"
