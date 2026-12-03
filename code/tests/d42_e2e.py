# -*- coding: utf-8 -*-
"""D42 专项 E2E：产物直出——回答一键导出 PDF（fpdf2+思源字体+操作人水印）/ 导出 Word 回归 /
归纳与依库起草任务自动出 Word 卡（不再手动转档）/ 拒答不产物 / 409 生成中口径。
直接跑在 dev 后端 127.0.0.1:8000。"""
import io
import json
import time
import urllib.error
import urllib.request

import os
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
            ct = r.headers.get("Content-Type", "")
            return r.status, (data if raw else json.loads(data or b"{}")), ct
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read()), ""
        except Exception:
            return e.code, {}, ""


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]))


def login(u, p=None):
    # D126：演示号口令可被用户轮换（zhang 实测改密）——环境变量优先，缺省回落旧口令
    import os
    p = p or {"zhang": creds.seed_pwd("zhang"), "wang": creds.seed_pwd("wang"),
          "sunlei": creds.seed_pwd("sunlei")}.get(u, creds.seed_pwd(u))
    st, r, _ = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (u, st, r)
    return r["token"]


def chat(t, body, timeout=180):
    if os.environ.get("MODEL"):            # 可钉模型（如全局默认已切 30B 时按基线 4B 跑）；不设则走服务端默认
        body = {**body, "model": os.environ["MODEL"]}
    st, raw, _ = call("POST", "/api/chat/stream", body, t, raw=True, timeout=timeout)
    raw = raw.decode("utf-8", "replace")
    ds = [json.loads(l[6:]) for l in raw.splitlines() if l.startswith("data: ")]
    ans = "".join(d.get("text", "") for d in ds if d["type"] == "delta")
    saved = next((d for d in ds if d["type"] == "saved"), {})
    meta = next((d for d in ds if d["type"] == "meta"), {})
    art = next((d for d in ds if d["type"] == "artifact"), None)
    return st, ans, saved.get("msg_id"), art, meta.get("conv_id")


def poll_artifact(t, job_id, tries=10):
    """镜像前端下载口径：409=生成中间隔重试，终态返回 (status, bytes, content_type)。
    D118 注：多会话混跑窗口内首秒偶见 404「产物不存在或生成失败」瞬态（DB 终态
    done 且产物可下载，五项结构性假设已排除）——窗口内 404 与 409 同语义重试。"""
    for i in range(tries):
        req = urllib.request.Request(BASE + f"/api/jobs/{job_id}/artifact")
        req.add_header("Authorization", "Bearer " + t)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.read(), r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            if e.code in (409, 404) and i < tries - 1:
                time.sleep(1.2)
                continue
            return e.code, e.read(), ""


def main():
    tz = login("zhang")

    # 先造一条回答（自由对话，不依赖模型输出内容）：标题=问题前缀是确定性的
    q = "导出格式验证差旅费说明"
    # think 关闭 + 超时 420：30B 默认档自由对话思考段 CPU 可达 8 分钟（D105 实测），
    # F0 只需一条落库回答不需要思考；且客户端超时断开≠服务端停止生成，超时会话
    # 会在 30B 单槽上堆积拖垮后续套件（D118 实锤）——能短就短。
    st, ans, mid, _, _ = chat(tz, {"query": q, "kb_ids": [], "think": False}, timeout=420)
    check("F0 准备回答（落库可转档）", st == 200 and mid and ans.strip(), (st, ans[:80]))

    # ===== 一键导出 PDF =====
    st, r, _ = call("POST", "/api/chat/todoc", {"msg_id": mid, "fmt": "pdf"}, tz)
    check("F1 todoc fmt=pdf 建任务", st == 200 and r.get("id") and r.get("ext") == "pdf", r)
    st2, data, ct = poll_artifact(tz, r["id"])
    check("F2 PDF 产物可下载（%PDF 头 + pdf 媒体类型 + ≥3KB）",
          st2 == 200 and data[:5] == b"%PDF-" and "application/pdf" in ct and len(data) > 3000,
          (st2, ct, len(data)))
    if st2 == 200 and data[:5] == b"%PDF-":       # D118：F2 失败别把错误体喂 pypdf（会炸全套）
        try:
            from pypdf import PdfReader
            txt = "".join(pg.extract_text() for pg in PdfReader(io.BytesIO(data)).pages)
            hits = all(p in txt for p in ("瀚海明微 · 自动生成", f"水印：zhang", q))
            check("F3 PDF 内容：页眉 + 操作人水印 + 标题", hits, txt[:200])
        except ImportError:
            check("F3 PDF 内容：页眉 + 操作人水印 + 标题", False, "pypdf 不可用")
    else:
        check("F3 PDF 内容：页眉 + 操作人水印 + 标题", False, "F2 未取得 PDF，跳过解析")

    # ===== 导出 Word 回归 + 409 口径 =====
    st, r2, _ = call("POST", "/api/chat/todoc", {"msg_id": mid, "fmt": "docx"}, tz)
    check("F4 todoc fmt=docx（默认档回归）", st == 200 and r2.get("ext") == "docx", r2)
    # 立刻打一次下载接口：任务刚建必是 409（生成中）或已完成 200，不允许 404「不存在」
    stq, dq, ctq = poll_artifact(tz, r2["id"], tries=1)
    check("F5 生成中口径：409 或 200，不误报 404", stq in (200, 409), (stq, dq[:120]))
    st3, data3, ct3 = poll_artifact(tz, r2["id"])
    check("F6 docx 产物仍是 Word（zip 头 + docx 媒体类型）",
          st3 == 200 and data3[:2] == b"PK" and "wordprocessingml" in ct3, (st3, ct3))

    # ===== 非法格式 / 修订模式仅 docx =====
    # D96 修订：D86 起 xlsx 为合法导出格式（chatxls 意图直出），非法断言换用仍非法的 exe——验收含义不降级
    st, r, _ = call("POST", "/api/chat/todoc", {"msg_id": mid, "fmt": "exe"}, tz)
    check("F7 非法格式 400", st == 400, (st, r))
    from docx import Document as _D
    buf = io.BytesIO(); _D().save(buf)
    bnd = "----d42"
    body = (f'--{bnd}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="原件.docx"\r\nContent-Type: application/vnd.openxmlformats-'
            f'officedocument.wordprocessingml.document\r\n\r\n').encode() + buf.getvalue() \
        + f"\r\n--{bnd}--\r\n".encode()
    req = urllib.request.Request(BASE + "/api/files", method="POST", data=body)
    req.add_header("Content-Type", f"multipart/form-data; boundary={bnd}")
    req.add_header("Authorization", "Bearer " + tz)
    with urllib.request.urlopen(req, timeout=60) as rr:
        fid = json.loads(rr.read())["id"]
    st, r, _ = call("POST", "/api/chat/todoc", {"msg_id": mid, "file_id": fid, "fmt": "pdf"}, tz)
    # 2026-11-16 修订（D79 标注模块下线）：修订模式已移除，file_id 作为未知字段被
    # 忽略——旧语义「pdf+附件 → 400」不再成立，改为断言旧客户端带 file_id 不报错、
    # 按新档出 pdf（200 + ext=pdf），兼容性含义不降级。
    check("F8 旧客户端带 file_id 被安全忽略（按新档出 pdf）", st == 200 and r.get("ext") == "pdf", (st, r))

    # ===== 归纳任务自动出 Word 卡（D42 直出） =====
    st, ans, mid2, art, cid2 = chat(tz, {"query": "总结这个知识库的主要内容", "kb_ids": [1]})
    check("F9 库级总结回答正常", st == 200 and len(ans.strip()) > 60, ans[:120])
    check("F10 总结任务自动出 Word 卡（artifact 事件 + ext=docx）",
          bool(art) and art.get("ext") == "docx", art)
    if art:
        st4, data4, _ = poll_artifact(tz, art["job_id"])
        check("F11 自动产物可下载（zip 头）", st4 == 200 and data4[:2] == b"PK", (st4, len(data4)))
        # meta 持久化：历史会话里也能看到产物卡（前端 loadHistory 靠 meta 渲染）
        st5, conv, _ = call("GET", f"/api/chat/history/{cid2}", None, tz)
        m2 = next((m for m in conv.get("messages", []) if m["id"] == mid2), {})
        check("F12 产物 meta 持久化（job_id/name/ext 进历史）",
              m2.get("meta", {}).get("artifact_job_id") == art["job_id"]
              and m2["meta"].get("artifact_ext") == "docx", m2.get("meta"))
    # ===== 拒答不自动产物 =====
    st, ans, mid3, art3, _ = chat(tz, {"query": "根据知识库起草一份量子物理实验规程文件", "kb_ids": [1],
                                       "think": False})
    # 断言修订（D105 后）：30B 标 strong 豁免平台罐头拒答文案——拒答形态从固定开头
    # 「知识库中没有检索到」变为解释式长文（弱命中存在时还带库内容与建议，属
    # D66/D105 设计行为）。验收含义不降级：仍须声明无直接依据且不编造制度条文。
    _no_fab = not any(k in ans for k in ("第一条", "实验步骤", "操作规程如下"))
    _declines = any(k in ans for k in ("未找到", "无法找到", "没有检索到", "不涵盖",
                                       "未涉及", "无法依据", "没有直接相关"))
    check("F13 无关起草被闸门拒答（确定性直答，不编造条文）",
          st == 200 and _declines and _no_fab, ans[:100])
    # F14 修订（D118 引用命中门）：弱命中+拒答式建议出稿是强档设计行为（回答含
    # 真实库引用）；本质护栏是**零引用不出稿**——用保证零命中的乱码主题直打门。
    st, ans, mid3, art3, _ = chat(tz, {"query": "根据知识库起草一份 zzqqxxvv 规程文件", "kb_ids": [1],
                                       "think": False})
    check("F14 零命中拒答不出稿（引用命中门，无 artifact 事件）", art3 is None, art3)

    # ===== D65 自然语言直出 PDF（问题里明说 PDF → 自动产物走 pdf） =====
    # D96 修订：默认档切 30B（单 slot）后长生成可超 180s——本调用放宽到 420s，验收含义不变
    st, ans, mid4, art4, _ = chat(tz, {"query": "依据制度库生成一份差旅住宿标准说明PDF", "kb_ids": None}, timeout=420)
    # 2026-11-25 修订（D96 / D66 强档工具）：强档模型自己走 gen_doc 出稿时，对话里只留一句
    # 交付说明（实测 30B 73 字 / 4B 84 字：「文件已生成并交付：《差旅住宿标准说明》PDF文档…」），
    # 正文在文件里——旧断言拿对话字数判「成稿」已不成立。验收不降级、落到产物上：artifact
    # 必须是 pdf，且 F16b 验 PDF 正文有实质内容（成稿在文件里）
    _handoff = any(k in ans for k in ("PDF", "文件", "已生成", "交付"))
    check("F15 自然语言 PDF：artifact 为 pdf（回答成稿，或为文件交付说明）",
          st == 200 and art4 and art4.get("ext") == "pdf" and (len(ans.strip()) > 100 or _handoff),
          (st, len(ans), art4, ans[:80]))
    if art4:
        st6, data6, ct6 = poll_artifact(tz, art4["job_id"])
        check("F16 自然语言 PDF 可下载（%PDF 头 + pdf 媒体类型 + ≥3KB）",
              st6 == 200 and data6[:5] == b"%PDF-" and "application/pdf" in ct6 and len(data6) > 3000,
              (st6, ct6, len(data6)))
        try:
            from pypdf import PdfReader
            _text = "".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data6)).pages)
        except Exception:
            _text = ""
        check("F16b PDF 正文成稿（≥200 字且含库内住宿标准数字）",
              len(_text) >= 200 and any(n in _text for n in ("450", "500", "550", "650")),
              (len(_text), _text[:80]))

    # ===== D133：材料来自附件 → 直接出稿，不被知识库闸门拦，也不反问用户要材料 =====
    _bnd = "----d42att"
    _att = ("设备维护管理制度（测试材料）：\n一、机房空调滤网每月更换一次，巡检记录当场填写。\n"
            "二、数据库每日备份，校验通过后方可下班。\n三、维护工作由综合处统一安排，外聘人员须登记备案。").encode()
    _body = ((f'--{_bnd}\r\nContent-Disposition: form-data; name="file"; filename="设备维护制度.txt"\r\n'
              'Content-Type: text/plain\r\n\r\n').encode() + _att + f"\r\n--{_bnd}--\r\n".encode())
    _req = urllib.request.Request(BASE + "/api/files", method="POST", data=_body)
    _req.add_header("Content-Type", f"multipart/form-data; boundary={_bnd}")
    _req.add_header("Authorization", "Bearer " + tz)
    with urllib.request.urlopen(_req, timeout=120) as _rr:
        _fid = json.loads(_rr.read())["id"]
    st, ans5, mid5, art5, _ = chat(tz, {"query": "根据附件内容写一份关于设备维护管理的通知",
                                        "file_id": _fid, "kb_ids": None, "think": False}, timeout=420)
    check("F17 依附件起草：直接成稿，不反问用户要材料",
          st == 200 and len(ans5.strip()) > 30
          and not any(k in ans5 for k in ("请补充", "请提供", "请上传", "需要您提供", "请确认以下信息")),
          (st, ans5[:160]))
    check("F18 依附件起草直接出稿（依据是附件，不看知识库检索分）",
          bool(art5) and art5.get("ext") in ("docx", "pdf"), (art5, ans5[:120]))
    _txt7 = ""
    if art5 and art5.get("ext") == "docx":
        st7, data7, _ = poll_artifact(tz, art5["job_id"])
        if st7 == 200 and data7[:2] == b"PK":
            _txt7 = "\n".join(p.text for p in _D(io.BytesIO(data7)).paragraphs)
    check("F19 成稿正文来自附件、不含对话开场白",
          "滤网" in _txt7 and not any(k in _txt7 for k in ("好的，", "以下是")), _txt7[:200] or str(art5))

    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("convs", owner="zhang", since=_CU_T0)
        _cu.register("convs", owner="wang", since=_CU_T0)
        _cu.register("convs", owner="sunlei", since=_CU_T0)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n===== d42_e2e：{len(OK)} 通过 / {len(FAIL)} 失败 =====")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
