# -*- coding: utf-8 -*-
"""DAP 化改造回归：团队授权（使用/编辑）· 组织管理 · 运维四件套 · 导出登记制 · 去密级"""
import os
import json
import urllib.request
import urllib.error

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
PASS = [0, 0]


def call(m, p, b=None, t=None):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def login(u, p=None):
    p = creds.seed_pwd(u) if p is None else p
    return call("POST", "/api/auth/login", {"username": u, "password": p})[1]["token"]


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:200]))


tz = login("zhang")
twang = login("wang")
tsec = login("zhaomin")
taud = login("qianjin")

# ===== 1. 去密级 =====
st, me = call("GET", "/api/me", t=tz)
check("me 无 clearance", "clearance" not in me, me)
st, users = call("GET", "/api/admin/users", t=tsec)
check("用户列表无密级字段", users and all("clearance" not in u and "cls_label" not in u for u in users), users[:1])
st, aps = call("GET", "/api/approvals", t=taud)
check("审批中心无 level_down 单", all(a["kind"] != "level_down" for a in aps), [a["kind"] for a in aps])

# ===== 2. 组织管理（DAP：建组/换归属人/成员/解散 仅 sec）=====
st, tm = call("POST", "/api/org/teams", {"name": "DAP回归组", "owner": "zhang", "note": "回归测试"}, tsec)
check("sec 建组", st == 200, (st, tm))
st, _ = call("POST", "/api/org/teams", {"name": "越权组", "owner": "zhang"}, tz)
check("业务用户建组 403", st == 403, st)
st, r = call("PUT", f"/api/org/teams/{tm['id']}", {"owner": "wang"}, tsec)
check("sec 换归属人", st == 200, (st, r))
st, _ = call("PUT", f"/api/org/teams/{tm['id']}", {"owner": "zhang"}, tz)
check("业务用户换归属人 403", st == 403, st)
st, r = call("POST", f"/api/org/teams/{tm['id']}/members", {"usernames": ["qianjin", "zhang"]}, twang)
check("组长自行加成员", st == 200 and set(r["added"]) == {"qianjin", "zhang"}, (st, r))
st, _ = call("DELETE", f"/api/org/teams/{tm['id']}/members/qianjin", None, twang)
check("组长移除成员", st == 200, st)
st, _ = call("POST", f"/api/org/teams/{tm['id']}/members", {"usernames": ["sunlei"]}, tz)
check("非组长成员管理 403", st == 403, st)

# ===== 3. 知识库授权两维度 =====
st, kb = call("POST", "/api/kb/spaces", {"name": "授权回归库"}, tz)
check("建库仅传库名", st == 200, (st, kb))
# 3.1 未授权：wang 不可见
st, wkbs = call("GET", "/api/kb/spaces", t=twang)
check("授权前 wang 不可见", all(k["id"] != kb["id"] for k in wkbs))
# 3.2 使用授权：可见只读
st, r = call("POST", "/api/org/kb-grants", {"kb_id": kb["id"], "team_id": tm["id"], "can_edit": False}, tsec)
check("sec 授使用权", st == 200, (st, r))
st, wkbs = call("GET", "/api/kb/spaces", t=twang)
wv = next((k for k in wkbs if k["id"] == kb["id"]), None)
check("使用授权后可见且只读", wv and not wv["writable"], wv)
st, _ = call("POST", "/api/kb/documents", {"kb_id": kb["id"], "title": "x", "content": "y"}, twang)
check("只读上传 403", st == 403, st)
# 3.3 编辑授权：可维护
st, r = call("POST", "/api/org/kb-grants", {"kb_id": kb["id"], "team_id": tm["id"], "can_edit": True}, tsec)
check("调整为编辑授权", st == 200, (st, r))
st, doc = call("POST", "/api/kb/documents", {"kb_id": kb["id"], "title": "授权编辑入库",
                                             "content": "外场验证进场前须完成安全交底与设备点检。"}, twang)
check("编辑授权后可上传", st == 200, (st, doc))
# 3.4 组长身份随归属人流转（owner=wang 已生效）
st, wkbs = call("GET", "/api/kb/spaces", t=twang)
wv = next((k for k in wkbs if k["id"] == kb["id"]), None)
check("授权标签回显", wv and any(g["team"] == "DAP回归组" and g["can_edit"] for g in wv["grants"]), wv)

# ===== 4. 运维四件套 =====
# 4.1 检索测试
st, r = call("POST", f"/api/kb/spaces/{kb['id']}/test", {"query": "安全交底"}, twang)
check("检索测试命中", st == 200 and len(r["records"]) >= 1, (st, r))
# 4.2 停用 → 退出检索 → 启用恢复
st, _ = call("POST", f"/api/kb/documents/{doc['id']}/toggle", {"enabled": False}, twang)
st, r = call("POST", "/api/retrieval", {"query": "安全交底 外场验证", "kb_ids": [kb["id"]]}, twang)
check("停用后不进检索", len(r["records"]) == 0, r)
st, r = call("POST", f"/api/kb/documents/{doc['id']}/toggle", {"enabled": True}, twang)
st, r = call("POST", "/api/retrieval", {"query": "安全交底 外场验证", "kb_ids": [kb["id"]]}, twang)
check("启用后恢复检索", len(r["records"]) >= 1, r)
# 4.3 重解析（重建切片与向量）
st, r = call("POST", f"/api/kb/documents/{doc['id']}/reparse", None, twang)
check("重解析成功且版本+1", st == 200 and r["version"] == 2, (st, r))
# 4.4 状态可见（chunks 计数）
st, docs = call("GET", "/api/kb/documents", t=twang, ) if False else call("GET", f"/api/kb/documents?kb_id={kb['id']}", t=twang)
d0 = next((d for d in docs if d["id"] == doc["id"]), None)
check("状态列（切片数 + 启用位）", d0 and d0["chunks"] >= 1 and d0["enabled"], d0)

# ===== 5. 导出登记制 =====
import urllib.request as uu
req = uu.Request(BASE + "/api/kb/export", json.dumps({"doc_ids": [doc["id"]]}).encode(),
                 {"Content-Type": "application/json", "Authorization": "Bearer " + twang})
with uu.urlopen(req, timeout=30) as resp:
    ok_zip = "zip" in (resp.headers.get("content-type") or "")
check("导出直接返回 zip（无审批单）", ok_zip)
st, ex = call("GET", "/api/kb/exports", t=twang)
check("导出记录从审计链回读", any("份" in e["obj"] for e in ex), ex[:2])

# ===== 6. 组长守卫：删号须先换归属人 =====
st, _ = call("DELETE", "/api/admin/users/wang", None, tsec)
check("删组长被拒(400)", st == 400, st)

# ===== 7. 收尾：解组（授权/成员一并回收）=====
st, _ = call("DELETE", f"/api/org/teams/{tm['id']}", None, tsec)
check("解散团队", st == 200, st)
st, wkbs = call("GET", "/api/kb/spaces", t=twang)
check("解组后授权回收不可见", all(k["id"] != kb["id"] for k in wkbs))
call("DELETE", f"/api/kb/spaces/{kb['id']}", None, tz)

# ===== 8. 三员边界不回归 =====
st, me = call("GET", "/api/me", t=tsec)
_m = me.get("menus", me.get("role_menus", [])) if isinstance(me, dict) else []
check("sec 菜单含四项职能页",
      all(k in _m for k in ["approval", "org", "usersec", "roleperm"]), _m)
st, _ = call("GET", "/api/audit/logs", None, tz)
check("业务用户查审计 403", st == 403, st)

# ===== 9. 模型配置（DAP：注册表 + 库/助手绑定）=====
tsys = login("sunlei")
_, _ORIG_CFG = call("GET", "/api/llm/config", None, tsys)  # 快照在产 LLM 配置（结束时还原）
entries = [
    {"name": "qwen2.5-32b", "type": "chat", "enabled": True, "is_default": True, "note": "日常"},
    {"name": "deepseek-r1", "type": "chat", "enabled": True, "is_default": False, "note": "推理"},
    {"name": "bge-m3", "type": "embedding", "enabled": True, "is_default": False, "note": "向量"},
]
st, r = call("POST", "/api/llm/config", {"base_url": "", "models": entries}, tsys)
check("sys 保存模型注册表", st == 200 and r.get("model") == "qwen2.5-32b", (st, r))
st, r = call("GET", "/api/llm/config", t=tsys)
check("注册表回读 3 条", len(r["models"]) == 3, r)
st, r = call("GET", "/api/llm/models?type=embedding", t=tz)
check("向量化模型派生列表", r["models"] == ["bge-m3"], r)
st, r = call("POST", "/api/llm/config", {"base_url": "", "models": entries + [entries[2]]}, tsys)
check("重名模型拒绝", st == 400, (st, r))
st, kb_m = call("POST", "/api/kb/spaces", {"name": "模型绑定库", "embed_model": "bge-m3"}, tz)
st, kbs_m = call("GET", "/api/kb/spaces", t=tz)
check("库绑定向量化模型", next(k for k in kbs_m if k["id"] == kb_m["id"])["embed_model"] == "bge-m3")
call("DELETE", f"/api/kb/spaces/{kb_m['id']}", None, tz)
st, ag_m = call("POST", "/api/agents", {"kind": "assistant", "name": "模型绑定回归", "desc": "d",
                                        "prompt": "你是模型绑定回归助手，简洁回答。", "model": "deepseek-r1"}, tz)
st, ags_m = call("GET", "/api/agents?kind=assistant", t=tz)
check("助手绑定模型", next(a for a in ags_m if a["id"] == ag_m["id"])["model"] == "deepseek-r1")
# 还原运行前快照的注册表（此前写死默认 chat-main 会覆盖在产配置——已修）
if _ORIG_CFG and _ORIG_CFG.get("models"):
    call("POST", "/api/llm/config",
         {"base_url": _ORIG_CFG.get("base_url", ""), "model": _ORIG_CFG.get("model", ""),
          "models": _ORIG_CFG["models"]}, tsys)

print(f"\n{PASS[0]} PASS / {PASS[1]} FAIL")
exit(1 if PASS[1] else 0)
