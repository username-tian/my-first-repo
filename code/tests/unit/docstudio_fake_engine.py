# -*- coding: utf-8 -*-
"""出稿子系统单测用的假渲染引擎（不是测试文件）：登记进 docstudio.render 的登记表后，worker 的 docstudio 分派会调到它。

不依赖 pandoc / LibreOffice / 排版引擎——单测只钉「源 → 渲染层 → 产物」这条链路与失败时的收口。
产物文件的内容就是它收到的参数（JSON），用例据此断言 worker 把源的标题 / 模板 / 选项 / 水印 / 任务所有者
原样传给了渲染层。三个开关由用例改模块全局（引擎实例每次调用现读）：
- FAIL      非空 = 写了半截文件后抛 RenderError（message = FAIL）
- VANISH    True = 回报成功却不留文件（引擎自身出错的那种）
"""
import json
import os

FAIL = ""
VANISH = False
CALLS = []


class Fake:
    format = "docx"

    def render(self, markdown, out_path, *, title="", template="", options=None, style_params=None):
        from hanhai_server.docstudio.render import RenderError, RenderResult
        CALLS.append({"markdown": markdown, "out_path": out_path, "title": title, "template": template,
                      "options": dict(options or {}), "style_params": style_params})
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(CALLS[-1], f, ensure_ascii=False)          # 失败分支停在这一步：工作目录里留下的是半截文件
            f.flush()
            if FAIL:
                raise RenderError(FAIL, reason="fake engine told to fail")
        if VANISH:
            os.remove(out_path)
        # 引擎在产物旁边留一个中间文件：worker 必须把它随暂存目录一起清掉
        with open(out_path + ".html", "w", encoding="utf-8") as f:
            f.write("<html>中间文件</html>")
        return RenderResult(path=out_path, engine="fake", warnings=["第一条告警", "第二条告警"], pages=3)
