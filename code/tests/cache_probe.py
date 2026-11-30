# -*- coding: utf-8 -*-
"""D126 机制验证：chat_template_kwargs 是否打穿 llama.cpp slot 提示词缓存。
同一条 ~3k token 长提示词，四种姿势连打，看耗时分布。"""
import json
import time
import urllib.request

BASE = "http://127.0.0.1:8081"
SYS = "你是瀚海明微平台的智能助手。" + "平台规范与保密要求如下，请严格遵守：" + (
    "涉密内网环境不得外传任何会话内容；回答须基于检索引用；不得编造制度条款；"
    "引用时标注文档与段落；不确定时如实告知；礼貌简洁；使用简体中文；"
) * 60      # ~3k token 量级的系统提示词


def call(label, kwarg=None, think_mode=None):
    body = {
        "model": "p", "stream": False, "temperature": 0.1, "max_tokens": 8,
        "messages": [{"role": "system", "content": SYS},
                     {"role": "user", "content": "1+1=?只答数字"}],
    }
    if think_mode is not None:
        body["thinking"] = {"type": "enabled" if think_mode else "disabled"}
    if kwarg is not None:
        body["chat_template_kwargs"] = {"enable_thinking": kwarg}
    t0 = time.time()
    req = urllib.request.Request(BASE + "/chat/completions", json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=180) as r:
        r.read()
    print(f"[{label}] {time.time() - t0:.2f}s")


call("A 无kwargs（基线冷）")
call("B 无kwargs（缓存温）")
call("C kwarg=false（仅kwargs）")
call("D 平台think=False形态", kwarg=False, think_mode=False)
call("E 平台think=False形态（再来一次）", kwarg=False, think_mode=False)
call("F 平台think=True形态", think_mode=True)
call("G 平台think=False形态（第三次）", kwarg=False, think_mode=False)
