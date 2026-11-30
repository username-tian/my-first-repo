# -*- coding: utf-8 -*-
"""对话一轮带多份附件（D135）。

此前一轮只能带一份（`file_id`）：传第二份会替换第一份，「按这两份文件出一份合同」做不到。
现在 `file_ids` 收多份（与旧的 `file_id` 合并去重），全部须为本人上传；各份并行读、逐份拼接。
钉住：
- 归属与上限：不是本人的 404（不泄露存在性）、超过上限 400、去重保序；
- 拼接：单份沿用旧格式（不改提示词）；多份逐份标序号、读不出的那几份占序号并写原因、各份平分篇幅；
- 全部读不出：平台直接逐份说明（不调模型）；单份时沿用原来的措辞；
- attach_* 工具：多份时按 filename 挑，挑不出唯一一份时回 error JSON 而不是随便挑一个。"""
import json
import types

import pytest
from conftest import run_async

from hanhai_server import db
from hanhai_server.routers import chat
from hanhai_server.tools import file_tools


def _item(name, text, src="", img=False, why="", vl=False):
    return {"name": name, "text": text, "src": src, "why": why, "img": img, "vl": vl}


# ---------- 归属与上限 ----------

def test_resolve_files_dedups_checks_owner_and_limit(clean_db):
    from fastapi import HTTPException

    async def seed():
        async with db.async_session() as s:
            s.add(db.FileUpload(id=1, owner="gaolei", filename="报价单.png", path="x", size=1, ts=""))
            s.add(db.FileUpload(id=2, owner="gaolei", filename="合同样本.docx", path="x", size=1, ts=""))
            s.add(db.FileUpload(id=3, owner="lisi", filename="别人的.pdf", path="x", size=1, ts=""))
            await s.commit()

    run_async(seed())
    assert [f.id for f in run_async(chat._resolve_files([1, 2, 1, None], "gaolei"))] == [1, 2]   # 去重保序
    assert run_async(chat._resolve_files([], "gaolei")) == []
    assert run_async(chat._resolve_files([3], "lisi"))[0].id == 3
    with pytest.raises(HTTPException) as e:                      # 别人的附件：404，不说「无权」
        run_async(chat._resolve_files([1, 3], "gaolei"))
    assert e.value.status_code == 404 and e.value.detail == "附件不存在"
    with pytest.raises(HTTPException) as e2:
        run_async(chat._resolve_files([99], "gaolei"))
    assert e2.value.status_code == 404
    with pytest.raises(HTTPException) as e3:
        run_async(chat._resolve_files(list(range(1, chat.MAX_ATTACH + 2)), "gaolei"))
    assert e3.value.status_code == 400 and str(chat.MAX_ATTACH) in e3.value.detail


def test_tool_context_carries_all_files_and_keeps_the_first():
    a, b = types.SimpleNamespace(id=1), types.SimpleNamespace(id=2)
    ctx = chat._tool_ctx(None, [a, b])
    assert ctx.files == [a, b] and ctx.file is a             # 旧工具只认 file（第一份）照旧可用
    empty = chat._tool_ctx(None)
    assert empty.file is None and empty.files == []
    assert chat._tool_ctx(None, None).file is None


# ---------- 拼接 ----------

def test_single_attachment_keeps_the_legacy_prompt():
    doc = _item("制度.docx", "第一条 为规范差旅费管理。\n第二条 本办法适用于全体职工。")
    ctx, bad, cut = chat._attach_context([doc])
    assert ctx == ("附件《制度.docx》内容（节选）：\n第一条 为规范差旅费管理。\n第二条 本办法适用于全体职工。\n\n"
                   "（附件全文已如上提供：涉及附件的问题——内容、数字、表格——"
                   "直接依据上述文本回答，不要检索知识库、不要调用其他工具。）\n\n")
    assert bad == [] and cut == []
    img = _item("报价单.png", "报价单编号 BJ-2026-1347", src="视觉理解 + 文字识别", img=True)
    ctx, _, _ = chat._attach_context([img])
    assert ctx.startswith("附件《报价单.png》内容（图片：视觉理解 + 文字识别）：\n报价单编号 BJ-2026-1347\n\n（附件全文已如上提供")
    assert "两路独立读取" in ctx and ctx.endswith("以原图为准。）\n\n")       # 两路并用时提醒不一致以原图为准
    assert "两路独立读取" not in chat._attach_context([_item("a.png", "图上的字", src="文字识别", img=True)])[0]
    long = _item("长文.txt", "字" * (chat._ATTACH_TOTAL + 500))
    ctx, _, cut = chat._attach_context([long])
    assert cut == ["长文.txt"] and ("字" * chat._ATTACH_TOTAL) in ctx and ("字" * (chat._ATTACH_TOTAL + 1)) not in ctx


def test_multiple_attachments_are_labelled_and_share_the_budget():
    a = _item("值班制度.docx", "本单位值班电话是 0100-123456。")
    b = _item("报价单.png", "单价 386500 元", src="文字识别", img=True)
    c = _item("空白扫描页.pdf", "", why="PDF 里读不出文字层")
    d = _item("长表.xlsx", "行" * 9000)                   # 三份可读各分 24000 // 3 = 8000 字：这份超了
    ctx, bad, cut = chat._attach_context([a, b, c, d])
    assert ctx.startswith("本轮共有 4 份附件，逐份内容如下。\n\n【附件 1】《值班制度.docx》（节选）：\n本单位值班电话是 0100-123456。\n\n"
                          "【附件 2】《报价单.png》（图片：文字识别）：\n单价 386500 元\n\n")
    assert "【附件 3】《空白扫描页.pdf》：没有读出内容（PDF 里读不出文字层）" in ctx       # 读不出的占着序号
    assert bad == [("空白扫描页.pdf", "PDF 里读不出文字层")]
    assert ("【附件 4】《长表.xlsx》（节选）：\n" + "行" * 8000 + "\n\n（以上附件") in ctx and cut == ["长表.xlsx"]
    assert "注明出自哪一份附件" in ctx and "标着「没有读出内容」的附件，请如实告诉用户是哪一份" in ctx
    assert "《长表.xlsx》只放入了前一部分" in ctx


def test_nothing_readable_yields_no_context_but_the_reasons():
    assert chat._attach_context([_item("图标.png", "", img=True, why="文字识别没有读出内容")]) == (
        "", [("图标.png", "文字识别没有读出内容")], [])
    assert chat._attach_context([]) == ("", [], [])


def test_unreadable_answer_lists_every_file():
    one = [_item("报价单.png", "", img=True, why="文字识别没有读出内容", vl=True)]
    assert chat._unreadable_answer(one) == chat._unreadable_text("报价单.png", True, True)
    ans = chat._unreadable_answer([_item("图标.png", "", img=True, why="文字识别没有读出内容"),
                                   _item("空白.pdf", "", why="PDF 里读不出文字层")])
    assert "这 2 份附件都读不出内容" in ans
    assert "1. 《图标.png》：文字识别没有读出内容" in ans and "2. 《空白.pdf》：PDF 里读不出文字层" in ans


# ---------- attach_* 工具挑附件 ----------

def _uploads(tmp_path, names):
    out = []
    for n, body in names:
        p = tmp_path / n
        p.write_text(body, encoding="utf-8")
        out.append(types.SimpleNamespace(filename=n, path=str(p)))
    return out


def test_attach_tools_pick_by_filename_only_when_unambiguous(tmp_path):
    files = _uploads(tmp_path, [("报价单.txt", "单价 386500 元，数量 2 台。"), ("合同样本.txt", "第一条 甲方购买下列产品。")])
    ctx = types.SimpleNamespace(user=None, file=files[0], files=files)
    assert run_async(file_tools._attach_src(ctx)) == ("单价 386500 元，数量 2 台。", "报价单.txt")      # 不指明：第一份
    assert run_async(file_tools._attach_src(ctx, "合同"))[1] == "合同样本.txt"
    _s, _f, err = run_async(file_tools._attach_call({"filename": "不存在的名字"}, ctx))
    assert json.loads(err)["error"].startswith("没有文件名含「不存在的名字」的附件；本轮的附件是：")
    _s, _f, err = run_async(file_tools._attach_call({"filename": ".txt"}, ctx))
    assert "有多份附件都对得上「.txt」" in json.loads(err)["error"]
    only = types.SimpleNamespace(user=None, file=files[0], files=files[:1])
    assert run_async(file_tools._attach_src(only, "名字对不上"))[1] == "报价单.txt"       # 只有一份：对不上也用它
    assert run_async(file_tools._attach_src(types.SimpleNamespace(user=None, file=None, files=[]))) == ("", "")
    assert run_async(file_tools._attach_call({}, types.SimpleNamespace(user=None, file=None, files=[])))[2] == file_tools._NO_ATTACH
    blank = _uploads(tmp_path, [("空白.txt", "短")])
    assert "没有可提取的文字层" in run_async(file_tools._attach_call({}, types.SimpleNamespace(file=None, files=blank)))[2]
