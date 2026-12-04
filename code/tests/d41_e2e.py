# -*- coding: utf-8 -*-
"""D41 专项 E2E：附件多轮对话——同一附件多轮随问（前端每轮重发 file_id），第三轮不带附件
不得泄露附件内容（按轮注入的诚实边界）。直接跑在 dev 后端 127.0.0.1:8000。"""
import os
import json
import urllib.error
import urllib.request
import uuid

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
OK, FAIL = [], []


def call(m, p, b=None, t=None, timeout=180, raw=False):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
            data = r.read()
            return r.status, (data if raw else json.loads(data or b"{}"))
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


def chat(t, body):
    st, raw = call("POST", "/api/chat/stream", body, t, raw=True)
    raw = raw.decode("utf-8", "replace")
    ds = [json.loads(ln[6:]) for ln in raw.splitlines() if ln.startswith("data: ")]
    ans = "".join(d.get("text", "") for d in ds if d["type"] == "delta")
    meta = next((d for d in ds if d["type"] == "meta"), {})
    return st, ans, meta.get("conv_id")


def upload_txt(t, filename, content):
    bnd = uuid.uuid4().hex
    body = (f'--{bnd}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{filename}"\r\nContent-Type: text/plain\r\n\r\n').encode() + content.encode() \
           + f"\r\n--{bnd}--\r\n".encode()
    req = urllib.request.Request(BASE + "/api/files", method="POST", data=body)
    req.add_header("Content-Type", f"multipart/form-data; boundary={bnd}")
    req.add_header("Authorization", "Bearer " + t)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def main():
    tz = login("zhang")
    r = upload_txt(tz, "值班手册.txt",
                   "《瀚海值班手册》第3条：值班电话 010-88886666。第7条：库房钥匙保管人为李工。"
                   "第9条：备用邮箱 backup@hanhai.local。")
    fid = r.get("id") or r.get("file_id")
    check("F0 附件上传", bool(fid) and r.get("text_chars", 0) > 20, r)

    # 第 1 轮：带附件问事实 A
    st, a1, cid = chat(tz, {"query": "值班电话是多少？", "kb_ids": [], "file_id": fid})
    check("F1 第1轮命中附件事实（88886666）", st == 200 and "88886666" in a1, a1[:140])
    # 第 2 轮：同会话同附件问事实 B（多轮随问）
    st, a2, _ = chat(tz, {"query": "那库房钥匙保管人是谁？", "kb_ids": [], "file_id": fid, "conv_id": cid})
    check("F2 第2轮仍引用附件事实（李工）", st == 200 and "李工" in a2, a2[:140])
    # 第 3 轮：同会话但不带附件——问历史里从未出现过的文件事实（备用邮箱），
    # 按轮注入：文件内容不得凭空出现（此前问过的号码经会话历史复述属正常多轮记忆）
    st, a3, _ = chat(tz, {"query": "备用邮箱是多少？", "kb_ids": [], "conv_id": cid})
    check("F3 未带附件不出历史外文件事实（诚实边界）",
          st == 200 and "backup@hanhai.local" not in a3, a3[:140])

    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("convs", owner="zhang", since=_CU_T0)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n===== d41_e2e：{len(OK)} 通过 / {len(FAIL)} 失败 =====")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
