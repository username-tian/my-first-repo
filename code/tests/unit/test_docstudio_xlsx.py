# -*- coding: utf-8 -*-
"""Excel 引擎（hanhai_server/docstudio/render/xlsx.py，D164）的单测。

钉住：引擎登记与模板清单（default / color 两套）；源的 markdown 字段装规格 JSON 的约定——合法规格出文件、
坏 JSON / 缺 sheets / sheets 不是对象列表各回中文 RenderError；同一输入两次出同一文件（docProps 时间与 ZIP 条目
时间钉死）；模板不认识回默认并给提示；模板样式参数（color 的青绿表头）真的落在表头底色上；
调用方显式 style_params 盖过模板；成品读回是 xlsx（PK 头、openpyxl 读得回工作表与公式）。不连库、不调模型。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docstudio_xlsx.py -p no:cacheprovider -q -W ignore
"""
import importlib
import json

import openpyxl
import pytest
from docgen_samples import xlsx_dict

ds_render = importlib.import_module("hanhai_server.docstudio.render")
ds_base = importlib.import_module("hanhai_server.docstudio.render.base")
ds_service = importlib.import_module("hanhai_server.docstudio.service")
xlsx = importlib.import_module("hanhai_server.docstudio.render.xlsx")

SPEC = xlsx_dict()
SPEC_JSON = json.dumps(SPEC, ensure_ascii=False)


def _sheets(path):
    wb = openpyxl.load_workbook(path, data_only=False)
    return wb, list(wb.sheetnames)


def test_engine_is_registered_and_templates_are_listed():
    assert "xlsx" in ds_base._REGISTRY and ds_service._engine_ready("xlsx") is True
    ids = {t["id"] for t in ds_service.templates("xlsx")}
    assert ids == set(xlsx._LOOKS) == {"default", "color"}


def test_render_the_sample_spec_and_read_it_back(tmp_path):
    out = tmp_path / "out.xlsx"
    r = xlsx.XlsxRenderer().render(SPEC_JSON, str(out), title=SPEC["title"], template="default",
                                   options={"owner": "张三", "today": "2026-12-04"})
    assert out.is_file() and out.read_bytes()[:2] == b"PK" and r.engine == "xlsx_layouts" and not r.warnings
    wb, names = _sheets(out)
    assert names == ["目标分解", "占比", "说明"] or names[:2] == ["目标分解", "占比"]
    formulas = sum(1 for ws in wb.worksheets for row in ws.iter_rows() for c in row
                   if isinstance(c.value, str) and c.value.startswith("="))
    assert formulas >= 10 and any(ws._charts for ws in wb.worksheets)          # 活公式与原生图表都在
    from hanhai_server.xlsx_layouts import audit_xlsx
    assert audit_xlsx(str(out)) == []


def test_same_input_renders_the_same_bytes(tmp_path):
    xlsx.XlsxRenderer().render(SPEC_JSON, str(tmp_path / "a.xlsx"), title=SPEC["title"], options={"owner": "张三"})
    xlsx.XlsxRenderer().render(SPEC_JSON, str(tmp_path / "b.xlsx"), title=SPEC["title"], options={"owner": "张三"})
    a, b = tmp_path / "a.xlsx", tmp_path / "b.xlsx"
    assert a.read_bytes() == b.read_bytes()                                    # docProps 时间与 ZIP 条目时间已钉死


def test_bad_sources_fail_in_chinese_and_leave_no_file(tmp_path):
    out = tmp_path / "out.xlsx"
    for bad, why in (("不是JSON", "规格"), ("[1,2]", "规格"), (json.dumps({"title": "没有工作表"}), "工作表"),
                     (json.dumps({"sheets": ["行"]}), "工作表")):
        with pytest.raises(xlsx.RenderError) as e:
            xlsx.XlsxRenderer().render(bad, str(out), options={})
        assert "规格" in e.value.message and not out.exists(), bad


def test_unknown_template_falls_back_with_a_note_and_color_template_takes_effect(tmp_path):
    out = tmp_path / "note.xlsx"
    r = xlsx.XlsxRenderer().render(SPEC_JSON, str(out), title=SPEC["title"], template="没有这套", options={"owner": "张三"})
    assert any("没有叫" in w for w in r.warnings) and out.is_file()

    out2 = tmp_path / "color.xlsx"
    xlsx.XlsxRenderer().render(SPEC_JSON, str(out2), title=SPEC["title"], template="color", options={"owner": "张三"})
    wb = openpyxl.load_workbook(out2)
    ws = wb["目标分解"]
    fill = ws.cell(row=2, column=1).fill                                       # 表头在第 2 行（第 1 行是表名）
    assert (fill.fgColor.rgb or "").endswith("1F6F5C")                          # 青绿表头真的落在底色上

    out3 = tmp_path / "override.xlsx"
    xlsx.XlsxRenderer().render(SPEC_JSON, str(out3), title=SPEC["title"], template="color",
                               options={"owner": "张三"}, style_params={"head_fill": "5B9BD5"})
    wb = openpyxl.load_workbook(out3)
    assert (wb["目标分解"].cell(row=2, column=1).fill.fgColor.rgb or "").endswith("5B9BD5")   # 显式参数盖过模板
