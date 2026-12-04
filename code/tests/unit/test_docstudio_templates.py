# -*- coding: utf-8 -*-
"""出稿子系统内置模板清单的两处落点（D164 接缝）：Word 引擎到 docstudio/templates/word/ 找参考文档（.docx）与外观参数
（look.json）；对外清单与产物详情按格式名读 docstudio/templates/docx/templates.json（render/base.py 的 templates(format)）。
两份 templates.json 都由 code/tools/docstudio_templates/make_word_templates.py 同一次运行写出，必须逐项一致——
手工加 / 改模板时两边都要动。把 word/ 改名成 docx/（引擎改成到 docx/ 找）统一成一处之后，删掉本用例与
docstudio/service.py 的 _TEMPLATE_DIR_ALIASES。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docstudio_templates.py -p no:cacheprovider -q -W ignore
"""
import json

from hanhai_server.docstudio import service
from hanhai_server.docstudio.render import base, templates
from hanhai_server.docstudio.render import word as W      # docstudio/__init__ 把同名的 render() 函数导出成了包属性，不能写 import …render.word


def _read(path) -> list | dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_public_word_listing_and_the_engine_directory_agree():
    """templates/docx/templates.json（对外清单）与 templates/word/templates.json（引擎目录里的那一份）逐项相同；
    清单里每个模板在 word/ 下都有参考文档和外观参数，word/ 下的参考文档也都在清单里；对外清单读到的就是它。"""
    public, engine = _read(base.TEMPLATES_DIR / "docx" / "templates.json"), _read(W._TEMPLATES / "templates.json")
    assert public and public == engine, "两份 templates.json 不一致：模板要两边一起加，或重跑 code/tools/docstudio_templates/make_word_templates.py"
    ids = [t["id"] for t in public]
    assert len(set(ids)) == len(ids) and ids == [t["id"] for t in templates("docx")] == [t["id"] for t in service.templates("docx")]
    assert sorted(p.stem for p in W._TEMPLATES.glob("*.docx")) == sorted(ids)        # 清单里的都有参考文档，参考文档都在清单里
    assert set(ids) <= set(_read(W._TEMPLATES / "look.json"))


def test_service_uses_the_public_listing_and_only_falls_back_when_it_is_missing(monkeypatch, tmp_path):
    """service._templates 的别名兜底（docx → word）只在该格式没有对外清单时生效；两边都有时以对外清单为准，
    没有别名的格式（pptx）只认自己那一份——清单与引擎各说各话时，对外说的是清单那份。"""
    root = tmp_path / "templates"
    for rel, items in (("docx/templates.json", [{"id": "public", "name": "对外", "note": ""}]),
                       ("word/templates.json", [{"id": "engine", "name": "引擎目录", "note": ""}]),
                       ("pptx/templates.json", [{"id": "deck", "name": "演示", "note": ""}])):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(base, "TEMPLATES_DIR", root)
    assert [t["id"] for t in service.templates("docx")] == ["public"]
    assert [t["id"] for t in service.templates("pdf")] == []                      # pdf 没有别名：读不到就是没有
    (root / "docx" / "templates.json").unlink()
    assert [t["id"] for t in service.templates("docx")] == ["engine"]             # 对外清单缺席：兜底读引擎目录那一份
