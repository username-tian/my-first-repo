# -*- coding: utf-8 -*-
"""D81 能力面板接真 E2E：文转图/视频/导航/上下文压缩/PPT/图转文(VL) 六链路 + 越权与审计。

环境：BASE(默认 127.0.0.1:8000)；业务号 chateval / PWD_EV；sys 号 sunlei / PWD_SYS。
护栏：模型注册表先快照、末尾还原（D30 dap_e2e 污染教训）；视频走 vidstub 测试桩
（tools/vidstub :8189）；t2i 走 imgserve(:8087)；VL 需先起 8086
（D101 起主力 = Qwen3VL-8B Q4_K_M + mmproj-Q8，model/vl-qwen3/；回退 vl-qwen2.5）。
"""
import json
import os
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
PWD_EV = creds.eval_pwd()
PWD_SYS = creds.sys_pwd()
OK, FAIL = [], []
_ONLY = [x.strip().upper() for x in os.environ.get("ONLY", "").split(",") if x.strip()]


def want(tag):
    """ONLY=T5,T6 只跑指定段；不设=全跑。"""
    return not _ONLY or tag in _ONLY


def call(m, p, b=None, t=None, timeout=600, raw=False):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
            data = r.read()
            return r.status, (data if raw else json.loads(data or b"{}")), r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read()), ""
        except Exception:
            return e.code, {}, ""


def login(u, p):
    st, r, _ = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (u, st, r)
    return r["token"]


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(f"  [{'PASS' if cond else 'FAIL'}] {name} {extra}")


def sse_events(body_bytes):
    """解析 chat/stream 的 SSE 全量响应 → 事件列表。"""
    evs = []
    for ln in body_bytes.decode("utf-8", "replace").splitlines():
        if ln.startswith("data: "):
            try:
                evs.append(json.loads(ln[6:]))
            except ValueError:
                pass
    return evs


def main():
    # 护栏（D57 互踢）：chateval 可能被用户 GUI 占用——用独立临时账号跑业务侧
    t_sec = login("zhaomin", creds.sec_pwd())
    call("POST", "/api/admin/users",
         {"username": "d81tmp", "display_name": "D81测试", "dept": "测试部",
          "role": "user", "password": creds.tagged_pwd("81")}, t=t_sec)
    t_ev = login("d81tmp", "Hanhai81X")
    t_sys = login("sunlei", PWD_SYS)
    st, _mm, _ = call("GET", "/api/llm/models", t=t_ev)
    _M = {"model": _mm["models"][0]} if _mm.get("models") else {}   # 网页端默认档

    # ---- 注册表快照（结束还原）----
    st, cfg, _ = call("GET", "/api/llm/config", t=t_sys)
    snapshot = [dict(m) for m in cfg["models"]]
    base_url = cfg["base_url"]

    # ---- D87 生成菜单授权（开-测-还原）：gen 提交现受角色菜单闸门（gent2i/genvid），
    # user 角色默认不配——套件先由 sec 授权，结束还原原菜单，勿在环境里留痕 ----
    st, mx, _ = call("GET", "/api/roleperm/matrix", t=t_sec)
    user_menus = [r_["menu"] for r_ in mx["rows"] if r_["cells"].get("user")]
    _need = [m for m in ("gent2i", "genvid") if m not in user_menus]
    if _need:
        st_g, _, _ = call("POST", "/api/roleperm/menus",
                          {"role": "user", "menus": user_menus + _need}, t=t_sec)
        print(f"  [grant] user +{_need} -> {st_g}")

    def restore_menus(tag):
        st, _, _ = call("POST", "/api/roleperm/menus",
                        {"role": "user", "menus": user_menus}, t=t_sec)
        print(f"  [restore-menus:{tag}] {st}")

    def restore_registry(tag):
        st, r, _ = call("POST", "/api/llm/config",
                        {"base_url": base_url, "models": snapshot}, t=t_sys)
        print(f"  [restore:{tag}] {st}")

    try:
        if want("T1"):   # ONLY=T5 可单跑（8087/8189 未起时 T2/T3/T7 无法验证）
            # ---- T1 负向：无 image_gen 端点 → 400 ----
            print("T1 文生图负向（临时摘除 image_gen 条目）")
            noimg = [m for m in snapshot if m.get("type") != "image_gen"]
            call("POST", "/api/llm/config", {"base_url": base_url, "models": noimg}, t=t_sys)
            st, r, _ = call("POST", "/api/gen/t2i", {"prompt": "测试"}, t=t_ev)
            check("t2i 无端点 → 400", st == 400 and "未注册" in r.get("detail", ""), str(st))
            restore_registry("T1")
            # 指定不可用模型名 → 400
            st, r, _ = call("POST", "/api/gen/t2i", {"prompt": "测试", "model": "ghost"}, t=t_ev)
            check("t2i 幽灵模型名 → 400", st == 400, str(st))

        if want("T2"):
            # ---- T2 t2i 正向：imgserve 全链路（CPU 分钟级）----
            print("T2 文生图正向（imgserve·SD1.5，CPU 约 2-4 分钟）")
            st, r, _ = call("POST", "/api/gen/t2i",
                            {"prompt": "深蓝色科技感内网平台海报", "size": "512x512"}, t=t_ev)
            check("t2i 提交 200", st == 200 and r.get("job_id"), str(st))
            jid = r["job_id"]
            t0 = time.time()
            while time.time() - t0 < 420:
                st, j, _ = call("GET", f"/api/gen/jobs/{jid}", t=t_ev)
                if j.get("status") in ("done", "failed"):
                    break
                time.sleep(6)
            check("t2i 任务 done", j.get("status") == "done", j.get("error", "")[:60])
            st, data, ct = call("GET", f"/api/gen/jobs/{jid}/artifact", t=t_ev, raw=True)
            check("t2i 产物 PNG", st == 200 and data[:4] == b"\x89PNG" and "image/png" in ct,
                  f"{len(data)}B {ct[:20]}")

        if want("T3"):
            # ---- T3 vid 正向：vidstub 测试桩（~5s 渲染）----
            print("T3 视频制作正向（vidstub 管线桩）")
            st, r, _ = call("POST", "/api/gen/vid", {"prompt": "测试短片"}, t=t_ev)
            check("vid 提交 200", st == 200 and r.get("job_id"), str(st))
            vid = r["job_id"]
            t0 = time.time()
            while time.time() - t0 < 120:
                st, j, _ = call("GET", f"/api/gen/jobs/{vid}", t=t_ev)
                if j.get("status") in ("done", "failed"):
                    break
                time.sleep(3)
            check("vid 任务 done", j.get("status") == "done", j.get("error", "")[:60])
            st, data, ct = call("GET", f"/api/gen/jobs/{vid}/artifact", t=t_ev, raw=True)
            check("vid 产物 MP4", st == 200 and b"ftyp" in data[:32] and "video/mp4" in ct,
                  f"{len(data)}B")

        if want("T4"):
            # ---- T4 导航视窗 ----
            print("T4 导航视窗")
            st, r, _ = call("PUT", "/api/nav/sites",
                            {"sites": [{"name": "内网门户", "url": "http://portal.internal",
                                        "desc": "单位内网门户", "cat": "常用"},
                                       {"name": "共享目录", "url": "\\\\fileserver\\share",
                                        "desc": "公共共享", "cat": "共享"}]}, t=t_ev)
            check("业务号配置导航 → 403（预期拒绝）", st == 403, str(st))
            st, r, _ = call("PUT", "/api/nav/sites",
                            {"sites": [{"name": "内网门户", "url": "http://portal.internal",
                                        "desc": "单位内网门户", "cat": "常用"},
                                       {"name": "共享目录", "url": "\\\\fileserver\\share",
                                        "desc": "公共共享", "cat": "共享"}]}, t=t_sys)
            check("sys 配置导航 200", st == 200, str(st))
            st, r, _ = call("GET", "/api/nav/sites", t=t_ev)
            names = [s["name"] for s in r.get("sites", [])]
            check("业务号读到 2 条导航", st == 200 and "内网门户" in names and "共享目录" in names)

        if want("T5"):
            # ---- T5 上下文压缩（D127 手动档：按钮端点 + 落库摘要 + 可撤销）----
            print("T5 上下文压缩（手动端点 + 落库 + 撤销）")
            conv_id = None
            long_txt = "背景信息：" + "本单位制度体系覆盖差旅、会议、采购三大领域，各领域均有明确额度与审批要求。" * 30  # ~1500 字/轮（压缩要求早期内容 ≥300 字）
            for i in range(6):
                q = long_txt + f" 第{i+1}轮。请只回复：收到第{i+1}轮。"
                st, data, _ = call("POST", "/api/chat/stream",
                                   {"query": q, "conv_id": conv_id, "kb_ids": [],
                                    "think": False, **_M,
                                "caps": {"agent": False}}, t=t_ev, raw=True)
                evs = sse_events(data)
                for e in evs:
                    if e.get("type") == "meta":
                        conv_id = e["conv_id"]
            # 手动压缩（保留最近 4 条）→ 摘要落库
            st, r, _ = call("POST", f"/api/chat/convs/{conv_id}/ctx/compress",
                            {"keep_last": 4, **_M}, t=t_ev)
            check("手动压缩 200 且摘要落库", st == 200 and r.get("upto", 0) > 0
                  and r.get("summary_chars", 0) > 20 and r.get("compressed_msgs", 0) == 8,
                  f"{st} {str(r)[:80]}")   # 6 轮=12 条，保留最近 4 条 → 压 8 条
            # 压缩状态随 history 返回（前端分界卡数据源）
            st, h, _ = call("GET", f"/api/chat/history/{conv_id}", t=t_ev)
            check("history 返回 ctx 状态", st == 200 and h.get("ctx", {}).get("upto") == r.get("upto"),
                  str(h.get("ctx"))[:60])
            # 压缩后追问正常（流内走「摘要+ctx_upto 之后原文」路径；ctxcomp 事件已下线）
            st, data, _ = call("POST", "/api/chat/stream",
                               {"query": "请只回复：压缩测试完成。", "conv_id": conv_id,
                                "kb_ids": [], "think": False, **_M,
                                "caps": {"agent": False}}, t=t_ev, raw=True)
            evs = sse_events(data)
            answer = "".join(e.get("text", "") for e in evs if e.get("type") == "delta")
            check("压缩后回答正常", "压缩测试完成" in answer, answer[:30])
            check("自动压缩事件已下线", not any(e.get("type") == "ctxcomp" for e in evs))
            # 撤销压缩 → 截止位清零
            st, r2, _ = call("DELETE", f"/api/chat/convs/{conv_id}/ctx", t=t_ev)
            check("撤销压缩 200", st == 200 and r2.get("ok"), str(st))
            st, h2, _ = call("GET", f"/api/chat/history/{conv_id}", t=t_ev)
            check("撤销后 ctx 清零", h2.get("ctx", {}).get("upto") == 0, str(h2.get("ctx"))[:40])
            # 负向：过短会话压缩 → 400；越权压缩他人会话 → 404
            st, data, _ = call("POST", "/api/chat/stream",
                               {"query": "你好，只回复：好。", "conv_id": None,
                                "kb_ids": [], "think": False, **_M,
                                "caps": {"agent": False}}, t=t_ev, raw=True)
            short_conv = next(e["conv_id"] for e in sse_events(data) if e.get("type") == "meta")
            st, r3, _ = call("POST", f"/api/chat/convs/{short_conv}/ctx/compress", {}, t=t_ev)
            check("过短会话压缩 → 400", st == 400 and "不足" in r3.get("detail", ""), str(st))
            st, r4, _ = call("POST", f"/api/chat/convs/{conv_id}/ctx/compress", {}, t=t_sys)
            check("越权压缩他人会话 → 404", st == 404, str(st))

        if want("T6"):
            # ---- T6 PPT 制作 ----
            print("T6 导出 PPT（沙箱 chatppt）")
            # 复用 T5 会话：先问一个结构化问题拿到 msg_id
            st, data, _ = call("POST", "/api/chat/stream",
                               {"query": "用三段要点介绍差旅报销流程：标题用 # 差旅报销流程",
                                "conv_id": conv_id, "kb_ids": [], "think": False}, t=t_ev, raw=True)
            evs = sse_events(data)
            msg_id = next((e.get("msg_id") for e in evs if e.get("type") == "saved"), None)
            check("拿到回答 msg_id", msg_id is not None)
            if msg_id:
                st, r, _ = call("POST", "/api/chat/toppt", {"msg_id": msg_id}, t=t_ev)
                check("toppt 提交 200", st == 200 and r.get("id"), str(st))
                if not (st == 200 and r.get("id")):
                    raise SystemExit(1)
                pjob = r["id"]
                ppt = b""
                for i in range(20):
                    try:
                        st, ppt, ct = call("GET", f"/api/jobs/{pjob}/artifact", t=t_ev, raw=True)
                        if st == 200:
                            break
                    except Exception:
                        pass
                    time.sleep(1.5)
                check("pptx 下载成功", st == 200 and ppt[:2] == b"PK", f"{len(ppt)}B")
                open("d81_out.pptx", "wb").write(ppt)
                try:
                    from pptx import Presentation
                    prs = Presentation("d81_out.pptx")
                    texts = []
                    for sl in prs.slides:
                        for sh in sl.shapes:
                            if sh.has_text_frame:
                                texts.append(sh.text_frame.text)
                    joined = "\n".join(texts)
                    n_slides = len(list(prs.slides))
                    check("PPT ≥2 页", n_slides >= 2, f"{n_slides} 页")
                    check("PPT 含水印「内部」", "内部" in joined)
                    check("PPT 含正文要点", "差旅" in joined or "报销" in joined)
                except Exception as e:
                    check("pptx 可解析", False, str(e)[:60])

        if want("T7"):
            # ---- T7 图转文 VL（需 8086 VL 服务在跑）----
            print("T7 图转文 VL（:8086 当前主力档，未起则 SKIP≠通过）")
            vl_up = False
            try:
                urllib.request.urlopen("http://127.0.0.1:8086/health", timeout=3)
                vl_up = True
            except Exception:
                pass
            if vl_up:
                # D100 真值断言（防 OCR 回落假阳性）：直连 8086 引擎逐字提取。
                # 链路断言（下方 chat stream）在 vision_describe 失败时会静默回落
                # rapidocr，答案照样含编号也能 PASS——所以必须有一条绕开回落的证据。
                import base64 as _b64
                _b = _b64.b64encode(open(r"E:\模型\test_vision.png", "rb").read()).decode()
                _m = [{"role": "user", "content": [
                    {"type": "image_url",
                     "image_url": {"url": "data:image/png;base64," + _b}},
                    {"type": "text", "text": "提取图片编号，只答编号。"}]}]
                _rq = urllib.request.Request(
                    "http://127.0.0.1:8086/v1/chat/completions",
                    data=json.dumps({"model": "vl", "messages": _m,
                                     "temperature": 0.2, "max_tokens": 200}).encode(),
                    headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(_rq, timeout=180) as _r:
                    _vl_ans = json.loads(_r.read())["choices"][0]["message"]["content"]
                check("VL 引擎直连真值（非回落）", "HH-2026-118" in _vl_ans, _vl_ans[:80])
                # 注册 vision 条目
                withv = [dict(m) for m in snapshot]
                if not any(m.get("type") == "vision" for m in withv):
                    withv.append({"name": "qwen3-vl-8b", "type": "vision", "enabled": True,
                                  "is_default": False, "note": "D81 图转文测试",
                                  "allowed_users": [], "base_url": "http://127.0.0.1:8086/v1",
                                  "api_key_env": "", "context_len": 8192,
                                  "max_tokens": 0, "fallback": ""})
                    call("POST", "/api/llm/config", {"base_url": base_url, "models": withv}, t=t_sys)
                # 上传测试图
                boundary = "----d81bnd"
                png = open(r"E:\模型\test_vision.png", "rb").read()
                body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                        f"filename=\"test_vision.png\"\r\nContent-Type: image/png\r\n\r\n"
                        ).encode() + png + f"\r\n--{boundary}--\r\n".encode()
                req = urllib.request.Request(BASE + "/api/files", data=body, method="POST")
                req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
                req.add_header("Authorization", "Bearer " + t_ev)
                with urllib.request.urlopen(req, timeout=60) as r2:
                    up = json.loads(r2.read())
                fid = up.get("id") or up.get("file_id")
                check("图片附件上传", fid is not None, str(up)[:60])
                st, data, _ = call("POST", "/api/chat/stream",
                                   {"query": "附件图片里的编号是什么？只答编号。",
                                    "conv_id": None, "kb_ids": [], "file_id": fid,
                                    "caps": {"i2t": True}, "think": False}, t=t_ev, raw=True)
                evs = sse_events(data)
                ans = "".join(e.get("text", "") for e in evs if e.get("type") == "delta")
                check("VL 识别编号 HH-2026-118", "HH-2026-118" in ans, ans[:60])
                # 回落路径：caps.i2t=false → rapidocr 也能识别（D33 回归）
                st, data, _ = call("POST", "/api/chat/stream",
                                   {"query": "附件图片里的编号是什么？只答编号。",
                                    "conv_id": None, "kb_ids": [], "file_id": fid,
                                    "caps": {"i2t": False}, "think": False}, t=t_ev, raw=True)
                evs = sse_events(data)
                ans2 = "".join(e.get("text", "") for e in evs if e.get("type") == "delta")
                check("OCR 回落识别编号", "HH-2026-118" in ans2, ans2[:60])
            else:
                print("  [SKIP] VL 服务未启动（8086）——本轮 VL 链路未验证，不算通过")
    finally:
        restore_registry("final")
        restore_menus("final")       # D87：还原 user 角色菜单（撤销 gent2i/genvid 授权）

    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("user", username="d81tmp")   # 删号级联其会话/生成任务/附件
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n==== D81 结果：{len(OK)} PASS / {len(FAIL)} FAIL ====")
    for f in FAIL:
        print("  FAIL:", f)
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
