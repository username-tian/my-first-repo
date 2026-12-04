# -*- coding: utf-8 -*-
"""D39 专项 E2E：全局水印 / 历史内容搜索 / 技能包导入 / AI 起草 / 幽灵模型回落 / 离线隔离（子进程）。
直接跑在 dev 后端 127.0.0.1:8000；离线隔离用清空 HANHAI_ALLOW_EXTERNAL 的子进程验证判定逻辑。"""
import io
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
OK, FAIL = [], []


def call(method, path, body=None, token=None, timeout=120):
    req = urllib.request.Request(BASE + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]))


def login(u, p=None):
    p = creds.seed_pwd(u) if p is None else p
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (u, st, r)
    return r["token"]


def upload(token, path, filename, payload, ctype="application/zip"):
    bnd = "----hanhaid39"
    body = (f'--{bnd}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{filename}"\r\nContent-Type: {ctype}\r\n\r\n').encode() + payload \
           + f"\r\n--{bnd}--\r\n".encode()
    req = urllib.request.Request(BASE + path, method="POST", data=body)
    req.add_header("Content-Type", f"multipart/form-data; boundary={bnd}")
    req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def chat(token, body):
    req = urllib.request.Request(BASE + "/api/chat/stream", method="POST",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=180) as r:
        raw = r.read().decode("utf-8", "replace")
    deltas = [json.loads(ln[6:]) for ln in raw.splitlines() if ln.startswith("data: ")]
    return "".join(d.get("text", "") for d in deltas if d["type"] == "delta")


ISOLATION_SRC = r"""
import asyncio
import sys
from hanhai_server import config as cfg
from hanhai_server.routers.admin import load_llm_settings

allowed = len(sys.argv) > 1 and sys.argv[1] == "1"
asyncio.run(load_llm_settings())          # 从 Settings 表恢复注册表（与线上启动同路径）

def ck(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:200]))

ck(("O1a" if allowed else "O1") + " ALLOW_EXTERNAL " + ("放行=1" if allowed else "默认关"),
   cfg.ALLOW_EXTERNAL is allowed)
ck("O2 公网端点" + ("放行" if allowed else "判阻断"),
   cfg.model_blocked_offline({"base_url": "https://open.bigmodel.cn/api/paas/v4"}) is (not allowed))
ck("O3 内网端点始终放行(127/私网/裸主机/内网后缀)",
   cfg.model_blocked_offline({"base_url": "http://127.0.0.1:8081/v1"}) is False
   and cfg.model_blocked_offline({"base_url": "http://10.1.2.3:8000/v1"}) is False
   and cfg.model_blocked_offline({"base_url": "http://llm.internal:8080/v1"}) is False
   and cfg.model_blocked_offline({"base_url": "http://mygpu.corp:9000/v1"}) is False
   and cfg.model_blocked_offline({"base_url": "http://mygpu:9000/v1"}) is False
   and cfg.model_blocked_offline({"base_url": ""}) is False)
def _eff(m):
    # 有效端点：专属 base_url 为空则继承平台端点 LLM_BASE_URL（与 llm_target/model_blocked_offline 同口径）
    return (m.get("base_url") or "").rstrip("/") or cfg.LLM_BASE_URL

pub = [m["name"] for m in cfg.LLM_MODEL_ENTRIES
       if _eff(m) and not cfg._base_is_local(_eff(m))]
names = cfg.user_model_names("zhang")
if allowed:
    ck("O4a 放行时公网模型可用", (not pub) or all(cfg.llm_target(n)[0] for n in pub), pub)
    ck("O4b 放行时外联模型可见", (not pub) or any(n in pub for n in names), (names, pub))
else:
    ck("O4 公网模型 llm_target 视同未配置", bool(pub) and all(cfg.llm_target(n) == ("", "") for n in pub), pub)
    ck("O5 选择器隐藏外联模型", bool(pub) and all(n not in pub for n in names) and bool(names), (names, pub))
ck("O6 可见模型端点全部非空", all(cfg.llm_target(n)[0] for n in names), names)
"""


def isolation(allowed=False):
    """子进程跑隔离断言：默认清空 HANHAI_ALLOW_EXTERNAL（严格离线态），allowed=True 为开发机放行对照。"""
    env = {k: v for k, v in os.environ.items() if k != "HANHAI_ALLOW_EXTERNAL"}
    env["HANHAI_ALLOW_DEV"] = "1"          # 仅放行 JWT 默认密钥检查，与外联无关
    if allowed:
        env["HANHAI_ALLOW_EXTERNAL"] = "1"
    p = subprocess.run([sys.executable, "-c", ISOLATION_SRC, "1" if allowed else "0"],
                       capture_output=True, text=True,
                       cwd=os.path.join(os.path.dirname(__file__), "..", "server"),
                       env=env, timeout=60)
    lines = [ln for ln in (p.stdout or "").splitlines() if ln.startswith(("PASS ", "FAIL "))]
    for ln in lines:
        name = ln[5:].strip()
        if name.startswith("FAIL "):
            name = name[5:].strip()
        check(name, ln.startswith("PASS"))
    if not lines:
        check("O0 隔离子进程可运行", False, (p.returncode, (p.stderr or "")[-300:]))


def main():
    tz = login("zhang")            # 业务用户
    ts = login("sunlei")           # 系统管理员
    ta = login("qianjin")          # 审计员

    # ===== W 水印 =====
    st, me = call("GET", "/api/me", token=tz)
    wm0 = me.get("wm")
    check("W1 /api/me 含 wm 字段", st == 200 and isinstance(wm0, bool), (st, me))
    st, _ = call("POST", "/api/admin/wm", {"on": False}, tz)
    check("W2 非 sys 关水印被拒 403", st == 403, st)
    st, _ = call("POST", "/api/admin/wm", {"on": False}, ts)
    st2, me = call("GET", "/api/me", token=tz)
    check("W3 sys 关水印生效", st == 200 and me.get("wm") is False, (st, me.get("wm")))
    st, logs = call("GET", "/api/audit/logs?limit=20", token=ta)
    check("W4 开关动作入审计 wm_set", any(ln["action"] == "wm_set" for ln in logs),
          [ln["action"] for ln in logs[:8]])
    call("POST", "/api/admin/wm", {"on": True}, ts)   # 恢复默认开
    st, me = call("GET", "/api/me", token=tz)
    check("W5 恢复默认开", me.get("wm") is True, me.get("wm"))

    # ===== S 历史内容搜索 =====
    probe = "瀚海D39搜索探针"
    ans = chat(tz, {"query": f"请原样复述这串字符：{probe}", "kb_ids": []})
    st, hits = call("GET", "/api/chat/search?q=" + urllib.request.quote(probe), token=tz)
    hit = next((h for h in hits if probe in json.dumps(h, ensure_ascii=False)), None)
    check("S1 内容搜索命中正文关键词", st == 200 and hit is not None, (st, str(hits)[:180]))
    check("S2 命中含片段 snippet", hit is not None and hit.get("snippet"), hit)
    st, r = call("GET", "/api/chat/search?q=", token=tz)
    check("S3 空关键词返回空", st == 200 and r == [], (st, r))
    st, r = call("GET", "/api/chat/search?q=" + urllib.request.quote(probe), token=login("wang"))
    check("S4 他人会话不串搜（wang 无此探针）", st == 200 and not any(probe in json.dumps(h, ensure_ascii=False) for h in r), r)

    # ===== I 技能包导入 =====
    skill_md = ("---\nname: 纪要行动清单\ndescription: 把会议纪要整理成行动项清单\n---\n\n"
                "你是会议纪要助手。把给定纪要整理为：事项/负责人/期限 三列表格。").encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("SKILL.md", skill_md)
        z.writestr("examples/demo.md", "示例：\n| 事项 | 负责人 | 期限 |")
    st, r = upload(tz, "/api/agents/import", "skill.zip", buf.getvalue())
    check("I1 SKILL.md 解析回填草稿", st == 200 and r.get("name") == "纪要行动清单"
          and r.get("desc") and r.get("prompt"), (st, r))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../evil.md", "evil")
        z.writestr("SKILL.md", skill_md)
    st, r = upload(tz, "/api/agents/import", "slip.zip", buf.getvalue())
    check("I2 穿越条目被跳过（只解析不落盘）", st == 200 and r.get("files") == 1
          and r.get("name") == "纪要行动清单", (st, r))
    st, r = upload(tz, "/api/agents/import", "notzip.txt", b"hello", ctype="text/plain")
    check("I3 非 zip 拒绝", st == 400, (st, r))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("README.md", "no skill")
    st, r = upload(tz, "/api/agents/import", "noskill.zip", buf.getvalue())
    check("I4 缺 SKILL.md 拒绝", st == 400, (st, r))

    # ===== F 幽灵模型回落（chat 链降级不报错） =====
    ans = chat(tz, {"query": "1+1 等于几？只回答数字", "kb_ids": [], "model": "__ghost__"})
    check("F1 幽灵模型自动回落默认", len(ans.strip()) > 0, ans[:120])

    # ===== D AI 起草（真模型，非思考 900 tok） =====
    st, r = call("POST", "/api/agents/draft", {"desc": "帮我写一个把会议纪要整理成行动清单的技能"}, tz,
                 timeout=180)
    check("D1 AI 起草回填 name/desc/prompt", st == 200 and r.get("name") and r.get("prompt"), (st, r))
    st, r = call("POST", "/api/agents/draft", {"desc": "短"}, tz)
    check("D2 过短需求拒绝", st == 400, (st, r))

    # ===== O 离线隔离（子进程：严格离线态 + 开发机放行对照） =====
    isolation(allowed=False)
    isolation(allowed=True)

    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("agent_rows", owner="zhang", name="纪要行动清单")
        _cu.register("convs", owner="zhang", since=_CU_T0)
        _cu.register("convs", owner="wang", since=_CU_T0)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n===== d39_e2e：{len(OK)} 通过 / {len(FAIL)} 失败 =====")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
