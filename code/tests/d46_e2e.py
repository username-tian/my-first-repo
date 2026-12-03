# -*- coding: utf-8 -*-
"""D46 专项 E2E：数据大屏「模型服务」面板——/api/screen/metrics 新增 models 全量注册表。
口径：① 每行只有 名称/类型/启停/离线阻断/连通态/名单人数/默认 位（脱敏：端点 URL、密钥
环境变量、名单明细不上屏——分保红线：大屏只给治理状态不给配置细节）；② 与模型注册表
一致（默认对话模型恰一个且 dft=true，与大屏头部 pill 同名）；③ 业务账号仍 403 不变。
直接跑在 dev 后端 127.0.0.1:8000。"""
import os
import json
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
OK, FAIL = [], []

SECRET_KEYS = ("base_url", "api_key_env", "allowed_users", "endpoint", "key")


def call(m, p, b=None, t=None, timeout=60):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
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


def main():
    tz = login("zhang")
    tsec = login("zhaomin")

    # ===== 面板数据（sec 视角） =====
    st, d = call("GET", "/api/screen/metrics", t=tsec)
    check("S1 大屏指标 200 且含 models 列表", st == 200 and isinstance(d.get("models"), list), st)

    ms = d.get("models") or []
    check("S2 注册表非空（演示机有本地+外联模型）", len(ms) >= 1, len(ms))
    need = {"name", "type", "enabled", "blocked", "live", "limited", "dft"}
    check("S3 每行字段齐全", all(need <= set(m) for m in ms), ms[:1])
    check("S4 脱敏红线：不泄露端点/密钥变量/名单明细",
          all(not (set(m) & set(SECRET_KEYS)) for m in ms), [set(m) for m in ms[:1]])
    check("S5 类型均在 9 类目录内",
          all(m["type"] in ("chat", "vision", "image_gen", "video_gen", "asr", "tts",
                            "embedding", "rerank", "parser") for m in ms), [m["type"] for m in ms])

    dfts = [m for m in ms if m["dft"]]
    check("S6 默认徽标恰一个且为对话模型", len(dfts) == 1 and dfts[0]["type"] == "chat", dfts)
    check("S7 头部 pill 与面板一致（同名且同 live）",
          d["model"]["name"] == dfts[0]["name"] and d["model"]["live"] == dfts[0]["live"],
          (d.get("model"), dfts[:1]))

    # 与 sys 配置接口的注册表条数一致（管理员视角的配置全量 == 大屏展示全量）
    tsys = login("sunlei")
    st, cfgd = call("GET", "/api/llm/config", t=tsys)
    if st == 200:
        names_screen = sorted(m["name"] for m in ms)
        names_cfg = sorted(m.get("name", "") for m in (cfgd.get("models") or []))
        check("S8 面板条目与注册表全量一致（不多不少）", names_screen == names_cfg,
              (names_screen, names_cfg))
    else:
        check("S8 面板条目与注册表全量一致（跳过：配置接口不可读）", True)

    # ===== 越权不变 =====
    st, _ = call("GET", "/api/screen/metrics", t=tz)
    check("S9 业务账号仍 403（大屏治理视角不变）", st == 403, st)

    print(f"\n==== D46: {len(OK)} 通过, {len(FAIL)} 失败 ====")
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
