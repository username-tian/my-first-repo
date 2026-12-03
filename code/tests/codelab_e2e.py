# -*- coding: utf-8 -*-
"""代码工坊 E2E（D34/D35 形态，D120 恢复适配）：zip 项目导入 / 语言四层识别 / 子目录工作区 /
入口运行 / AI 语言与上下文 / 路径穿越 / 菜单受控开关（快照-开-测-还原，d87 范式）。
账号：chateval 专用巡检号（D57 护栏，勿占演示号）；菜单开关用 sec。"""
import io
import json
import os
import urllib.error
import urllib.request
import zipfile

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化（可指向隔离实例）
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
OK, FAIL = [], []


def call(method, path, body=None, token=None):
    req = urllib.request.Request(BASE + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def upload_zip(token, filename, payload, ctype="application/zip"):
    bnd = "----hanhaie2e"
    body = (f'--{bnd}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{filename}"\r\nContent-Type: {ctype}\r\n\r\n').encode() + payload \
           + f"\r\n--{bnd}--\r\n".encode()
    req = urllib.request.Request(BASE + "/api/codelab/import", method="POST", data=body)
    req.add_header("Content-Type", f"multipart/form-data; boundary={bnd}")
    req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:200]))


PWD_SEC = creds.sec_pwd()
USER, PASS = "chateval", creds.eval_pwd()      # 专用巡检号（D57 护栏）


def login(u, p):
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (u, st, r)
    return r["token"]


def main():
    # D120 受控开关：默认关断言 → sec 开菜单（快照-开-测-还原，d87 范式）
    t_sec = login("zhaomin", PWD_SEC)
    st, mx = call("GET", "/api/roleperm/matrix", token=t_sec)
    user_menus = [r_["menu"] for r_ in mx["rows"] if r_["cells"].get("user")]
    check("T0 codelab 默认不对 user 开放（受控开关）", "codelab" not in user_menus, user_menus)
    st, r = call("POST", "/api/roleperm/menus", token=t_sec,
                 body={"role": "user", "menus": user_menus + ["codelab"]})
    assert st == 200, ("菜单开通失败", st, r)
    try:
        return _suite(login(USER, PASS))      # D129：把套件结果带回给 SystemExit（此前失败也退出 0）
    finally:
        call("POST", "/api/roleperm/menus", token=t_sec,
             body={"role": "user", "menus": user_menus})   # 还原（环境不留授权痕）
        print("  [restore] user 菜单已还原")


def _suite(tok):
    files_before = {f["name"] for f in call("GET", "/api/codelab/files", token=tok)[1]}

    # 1) 子目录保存 + 非法路径拒绝
    st, r = call("POST", "/api/codelab/save", {"name": "projA/main.py", "content": "print('a')\n"}, tok)
    check("保存子目录路径", st == 200 and r.get("name") == "projA/main.py", (st, r))
    for bad in ("../x.py", "a/../b.py", "/abs.py", "projA/../evil.py", "c:x.py"):
        st, _ = call("POST", "/api/codelab/save", {"name": bad, "content": "x"}, tok)
        check(f"拒绝非法路径 {bad}", st == 400, st)
    st, _ = call("GET", "/api/codelab/file?name=" + urllib.request.quote("../.jwt_secret"), token=tok)
    check("拒绝越权读取 ../.jwt_secret", st == 400, st)

    # 2) 造一个混合语言项目 zip（含 GBK 老编码、二进制、zip-slip 项）
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("projB/app.py", "from pkg.util import hello\n\nif __name__ == '__main__':\n    print(hello())\n")
        z.writestr("projB/pkg/util.py", "def hello():\n    return 'hello from pkg'\n")
        z.writestr("projB/static/app.js", "const nums = [1, 2, 3].map(x => x * 2);\nconsole.log(nums.join(','));\nfunction greet(name) { return `hi ${name}`; }\n")
        z.writestr("projB/run.sh", "#!/usr/bin/env bash\necho deploy\n")
        z.writestr("projB/Makefile", "all:\n\tpython app.py\n")
        z.writestr("projB/README.md", "# projB\n示例项目\n")
        z.writestr("projB/data/gbk.c", "/* 中文注释 */\n#include <stdio.h>\nint main(void){return 0;}\n".encode("gbk"))
        z.writestr("projB/.gitignore", "node_modules/\n__pycache__/\n")
        z.writestr("projB/logo.png", b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4)
        z.writestr("../evil.txt", "evil")
    st, r = upload_zip(tok, "projB.zip", buf.getvalue())
    check("zip 导入成功", st == 200 and r.get("ok") and r.get("project", "").startswith("projB"), (st, r))
    proj = r.get("project", "projB")          # 重跑累积会得 projB-N，后续断言用实际目录
    check("导入计数（8 收 / 2 跳过）", r.get("files") == 8 and r.get("skipped") == 2, r)
    check("zip-slip 未逃逸工作区", not os.path.exists("E:/hanhai/code/server/uploads/codelab/evil.txt")
          and not os.path.exists("E:/hanhai/code/server/uploads/evil.txt"))

    # 3) 文件树 + 语言识别（后缀 / 专用名 / shebang / GBK 转码）
    st, fl = call("GET", "/api/codelab/files", token=tok)
    names = {f["name"]: f for f in fl}
    check("文件树含子目录文件", f"{proj}/pkg/util.py" in names and "projA/main.py" in names, sorted(names)[:8])
    check("语言识别 Python/JS/Shell/Makefile/C",
          names.get("projB/pkg/util.py", {}).get("lang") == "Python"
          and names.get("projB/static/app.js", {}).get("lang") == "JavaScript"
          and names.get("projB/run.sh", {}).get("lang") == "Shell"
          and names.get("projB/Makefile", {}).get("lang") == "Makefile"
          and names.get("projB/data/gbk.c", {}).get("lang") == "C",
          {k: v.get("lang") for k, v in names.items() if k.startswith("projB")})
    st, r = call("GET", "/api/codelab/file?name=" + urllib.request.quote(f"{proj}/data/gbk.c"), token=tok)
    check("GBK 文件已转 UTF-8", st == 200 and "中文注释" in r.get("content", ""), (st, r))
    st, r = call("GET", "/api/codelab/file?name=" + urllib.request.quote(f"{proj}/run.sh"), token=tok)
    check("读取子目录文件", st == 200 and "bash" in r.get("content", "") and r.get("lang") == "Shell", (st, r))

    # 4) 下载（子目录路径）
    req = urllib.request.Request(BASE + "/api/codelab/file?name=" + urllib.request.quote(f"{proj}/pkg/util.py")
                                 + "&download=1")
    req.add_header("Authorization", "Bearer " + tok)
    with urllib.request.urlopen(req) as resp:
        disp = resp.headers.get("Content-Disposition", "")
        data = resp.read()
    check("下载子目录文件", b"hello from pkg" in data and "util.py" in disp, disp)

    # 5) 入口运行：编辑器内容写回 projB/app.py 并以项目入口执行（兄弟包 import 生效）
    code = ("from pkg.util import hello\n\n"
            "if __name__ == '__main__':\n"
            "    print(hello())\n"
            "    print('entry-run-ok')\n")
    st, r = call("POST", "/api/codelab/run", {"code": code, "entry": f"{proj}/app.py"}, tok)
    check("入口运行 + 兄弟包 import", st == 200 and r.get("exit") == 0
          and "hello from pkg" in r.get("stdout", "") and "entry-run-ok" in r.get("stdout", ""), (st, r))
    st, r = call("GET", "/api/codelab/file?name=" + urllib.request.quote(f"{proj}/app.py"), token=tok)
    check("运行时内容已写回入口文件", st == 200 and "entry-run-ok" in r.get("content", ""), (st, r))
    st, r = call("POST", "/api/codelab/run", {"code": "x", "entry": f"{proj}/run.sh"}, tok)
    check("非 .py 入口拒绝", st == 400, (st, r))

    # 6) AI：语言跟随 + 参考文件 + 幽灵模型回退
    st, r = call("POST", "/api/codelab/ai", {
        "code": "function greet(name) { return `hi ${name}`; }\nconsole.log(greet('瀚海'));",
        "question": "这个函数用的什么模板语法？一句话。",
        "model": "qwen2.5-1.5b", "path": "projB/static/app.js",
        "context": ["projB/pkg/util.py"]}, tok)
    check("AI 识别为 JavaScript 并返回", st == 200 and r.get("live") and r.get("lang") == "JavaScript",
          (st, r))
    st, r = call("POST", "/api/codelab/ai", {
        "code": "print('hi')", "model": "__ghost__", "path": "x.py"}, tok)
    check("幽灵模型回退默认", st == 200 and r.get("model") != "__ghost__", (st, r))
    st, r = call("POST", "/api/codelab/ai", {"code": "#!/bin/bash\necho hi", "path": "deploy"}, tok)
    check("无后缀按 shebang 识别 Shell", st == 200 and r.get("lang") == "Shell", (st, r))

    # 7) 非 zip / 重名项目
    st, r = upload_zip(tok, "notzip.txt", b"hello", ctype="text/plain")
    check("非 zip 拒绝", st == 400, (st, r))
    buf2 = io.BytesIO()
    with zipfile.ZipFile(buf2, "w") as z:
        z.writestr("projB/only.py", "print(1)\n")
    st, r = upload_zip(tok, "projB.zip", buf2.getvalue())
    check("重名项目自动后缀", st == 200 and r.get("project", "") != proj and r.get("project", "").startswith("projB"), (st, r))

    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("codelab_prefix", owner=USER, prefix="proj")
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n===== codelab_e2e：{len(OK)} 通过 / {len(FAIL)} 失败 =====")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
