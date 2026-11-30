# -*- coding: utf-8 -*-
"""代码工坊的路径与语言识别（纯函数）：工作区相对路径防穿越、语言四层识别。"""
import pytest
from fastapi import HTTPException

from hanhai_server.routers import codelab


@pytest.mark.parametrize("bad", ["../x.py", "/etc/passwd", "C:/win.ini", "a/../../b.py", "a//b.py", "./x.py",
                                 "_lab_main.py", "x\x00y", "", "   ", "a:b"])
def test_safe_rel_rejects_traversal(bad):
    with pytest.raises(HTTPException) as e:
        codelab._safe_rel(bad)
    assert e.value.status_code == 400


def test_safe_rel_normalises_separators():
    assert codelab._safe_rel("proj\\pkg\\util.py") == "proj/pkg/util.py"
    assert codelab._safe_rel(" main.py ") == "main.py"


@pytest.mark.parametrize("bad", ["..", ".", "", "  ", "_lab_main.py", "/tmp/_lab_x"])
def test_safe_name_rejects(bad):
    with pytest.raises(HTTPException):
        codelab._safe_name(bad)


def test_safe_name_keeps_only_the_basename():
    """目录部分一律剥掉——只当一级目录名用，天然不可能穿越。"""
    assert codelab._safe_name("../x") == "x" and codelab._safe_name("a/b/c") == "c"


def test_lang_detection_layers():
    assert codelab._lang_of("x.PY") == "Python" and codelab._lang_of("notes.txt") == "文本"
    assert codelab._lang_of("Makefile") == "Makefile" and codelab._lang_of("Dockerfile") == "Dockerfile"
    assert codelab._lang_of("deploy", "#!/bin/bash\necho hi") == "Shell"       # 无后缀：看 shebang
    assert codelab._lang_of("noext", "def f():\n    pass") == "Python"          # 再不行：内容特征打分
    assert codelab._lang_of("x.unknownext") == ""


def test_runtime_lookup_by_extension():
    assert codelab._rt_for_path("a/b/main.py") is codelab.RUNTIMES["python"]
    assert codelab._rt_for_path("x.sh") is None


def test_zip_import_limits_are_declared():
    assert codelab.IMP_MAX_FILES == 500 and codelab.IMP_MAX_FILE == 2 * 1024 * 1024
    assert codelab.IMP_MAX_TOTAL == 20 * 1024 * 1024 and codelab.IMP_MAX_DEPTH == 8
