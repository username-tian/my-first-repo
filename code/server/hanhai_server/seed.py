"""建表 + 种子数据：5 个角色账号（密码统一 hanhai123）、3 个库、制度文档与切片、审计链。"""
import base64
import hashlib

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import EMBED_DIM
from .db import (AccountRequest, Agent, Approval, AuditLog, Chunk, Conversation,
                 Document, Friendship, KbGrant, KbShare, KbSpace,
                 Notification, Team, TeamMember, User)

USERS = [
    ("zhang", "张伟", "综合处", "user"),
    ("wang", "王强", "科研计划处", "scene"),
    ("zhaomin", "赵敏", "保密办", "sec"),
    ("qianjin", "钱进", "纪审部", "audit"),
    ("sunlei", "孙磊", "信息中心", "sys"),
]

DOCS = [
    # (库idx, 标题, 切片列表[(内容, 页码)])
    (0, "差旅管理办法", [
        ("差旅住宿标准按城市分档：处级及以下人员省会城市每人每天 450 元，北京上海 500 元；局级省会 550 元、北京上海 650 元。住宿按自然间计价，超标部分自理。",
         12),
        ("高铁出行标准：处级及以下对应二等座，局级可坐一等座；夜间乘车超过 6 小时可购硬卧。机票一律经济舱，需提前 3 天通过差旅系统预订。",
         8),
        ("外聘专家差旅参照职工标准执行；专家接待住宿原则上安排标间，接待用餐按接待管理办法执行。", 14),
    ]),
    (0, "会议费管理办法", [
        ("一类会议人均综合定额 550 元/天（住宿 340 + 伙食 130 + 其他 80）；二类会议 450 元/天。会议代表就地安排，不安排宴请，不得发放纪念品。",
         5),
    ]),
    (0, "招聘管理办法", [
        ("公开招聘信息发布至内网公告栏，报名截止后 5 个工作日内完成资格审查，面试名单公示 3 天。", 3),
    ]),
    (1, "财务报销管理细则", [
        ("报销单据须在费用发生后 30 日内提交，附件含发票原件、审批单；单张超过 5000 元需部门负责人与分管领导双签。", 6),
    ]),
    (2, "XX 型号试验大纲", [
        ("试验分三个阶段：方案论证、环境试验、外场验证；环境试验段延期需总师系统一审批并报计划处备案。", 9),
    ]),
]


def pseudo_vec(text: str) -> bytes:
    """确定性伪向量（哈希词袋），演示检索排序用；生产换 bge-m3 真向量。

    步长 1 滑窗取二元段：任意位置的词都能与查询对齐（早期步长 2 的位置采样
    会让查询与文本奇偶错位，明明原词命中也打 0 分）。
    """
    v = np.zeros(EMBED_DIM, dtype=np.float32)
    for i in range(0, max(1, len(text) - 1)):
        seg = text[i:i + 2]
        v[int(hashlib.md5(seg.encode()).hexdigest(), 16) % EMBED_DIM] += 1.0
    n = float(np.linalg.norm(v))
    if n > 0:
        v /= n
    return base64.b64encode(v.tobytes()).decode()


async def seed_social(session: AsyncSession) -> None:
    """社交与共享演示数据（幂等）：好友一对 + 个人库 + 只读共享 + 开户申请示例。"""
    from sqlalchemy import func
    if (await session.execute(select(func.count(Friendship.id)))).scalar() == 0:
        session.add(Friendship(requester="zhang", addressee="wang",
                               status="accepted", ts="11-08"))
    if not (await session.execute(
            select(KbSpace).where(KbSpace.scope == "personal").limit(1))).first():
        kb = KbSpace(name="张伟的工作库", scope="personal", owner="zhang",
                     pub_status="private", note="个人库 · 张伟")
        session.add(kb)
        await session.flush()
        doc = Document(kb_id=kb.id, title="周例会要点",
                       updated_at="11-06", kind="doc", meta={})
        session.add(doc)
        await session.flush()
        content = ("周例会要点：三季度试验任务按期推进，B 型外场验证 11 月中旬进场；"
                   "差旅报销须在费用发生后 30 日内完成单据提交。")
        session.add(Chunk(doc_id=doc.id, chunk_no=1, page_no=1,
                          content=content, embedding=pseudo_vec(content)))
        session.add(KbShare(kb_id=kb.id, to_user="wang", granted_by="zhang", ts="11-08"))
        # 演示双审第一环：zhang 申请把个人库发布到「制度编写组」（组长 wang 内容审）
        team = (await session.execute(
            select(Team).where(Team.name == "制度编写组").limit(1))).scalar_one_or_none()
        if team:
            session.add(Approval(
                kind="kbspace_pub", obj=f"「{kb.name}」→ {team.name}",
                applicant="zhang", note=f"kb_id={kb.id};org_id={team.id};target=org",
                ts="昨天", stage=1, assignee=team.owner))
            kb.pub_status = "pending_leader"
        session.add(Notification(username="wang", title="发布待审（内容审）",
                                 body="张伟 申请将「张伟的工作库」发布到 制度编写组，请审批",
                                 ts="昨天"))
    if (await session.execute(select(func.count(AccountRequest.id)))).scalar() == 0:
        session.add(AccountRequest(username="lilei", display_name="李雷",
                                   dept="综合处",
                                   reason="新入职，需要使用制度问答与公文起草功能",
                                   ts="11-09"))
    # 自建技能/助手演示数据（幂等）
    if (await session.execute(select(func.count(Agent.id)))).scalar() == 0:
        session.add(Agent(kind="skill", name="公文风格润色",
                          desc="把文字调整为正式公文语体",
                          prompt="你是公文语言润色助手。将输入调整为庄重、精炼的正式公文语体："
                                 "多用短句与规范表述，去除口语化词汇，保留原意；输出润色后的全文"
                                 "并用一句话说明主要改动。",
                          owner="zhang", ts="11-09"))
        session.add(Agent(kind="assistant", name="试验调度助手",
                          desc="试验计划与进度问答",
                          prompt="你是试验调度助手，回答试验计划、进度与排期问题，"
                                 "给出结论时同时给出对应的计划日期与状态。",
                          chips=["各型号试验完成率", "进行中的试验"],
                          owner="zhang", ts="11-09"))
    await session.commit()


async def _ensure_trials() -> None:
    """业务数据表（数据问答 NL2SQL 白名单查询对象）——幂等建表补数。
    D80 巡检实锤：老库分支提前 return 会跳过建表，切 PG 迁移库直接让
    scene=data 白名单 SQL 500（trials 不存在）——两个分支都必须走到这里。"""
    from sqlalchemy import text
    from .db import engine, IS_PG
    async with engine.begin() as conn:
        exists = (await conn.execute(text(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_name = 'trials'" if IS_PG else
            "SELECT name FROM sqlite_master WHERE type='table' AND name='trials'"))).first()
        if not exists:
            # 方言差异：SQLite 的 INTEGER PRIMARY KEY 隐式 rowid 自增，PG 必须显式 SERIAL
            id_col = "id SERIAL PRIMARY KEY" if IS_PG else "id INTEGER PRIMARY KEY"
            await conn.execute(text(f"""CREATE TABLE trials (
                {id_col}, model TEXT, plan_date TEXT, status TEXT)"""))
            rows = [("A 型", "2026-08-15", "完成"), ("A 型", "2026-09-02", "完成"),
                    ("A 型", "2026-09-20", "完成"), ("B 型", "2026-08-30", "完成"),
                    ("B 型", "2026-09-18", "完成"), ("B 型", "2026-10-09", "进行中"),
                    ("C 型", "2026-08-22", "完成"), ("C 型", "2026-09-25", "完成"),
                    ("C 型", "2026-10-15", "进行中"), ("C 型", "2026-10-28", "进行中"),
                    ("A 型", "2026-08-01", "完成"), ("B 型", "2026-07-28", "完成")]
            for r in rows:
                await conn.execute(text(
                    "INSERT INTO trials (model, plan_date, status) VALUES (:m,:d,:s)"),
                    {"m": r[0], "d": r[1], "s": r[2]})


async def seed(session: AsyncSession) -> None:
    from .config import SEED
    if not SEED:
        return  # 生产/离线交付：不写任何演示数据
    if (await session.execute(select(User).limit(1))).first():
        await _ensure_trials()       # 老库也要保证 trials 在（D80：迁移库缺表曾致数据问答 500）
        await seed_social(session)   # 老库：仅补社交演示数据（幂等）
        return
    import datetime as dt
    for uname, name, dept, role in USERS:
        from .security import hash_pwd
        session.add(User(username=uname, display_name=name, dept=dept,
                         role=role, pwd=hash_pwd("hanhai123")))
    kbs = [KbSpace(name="制度库", scope="global",
                   note="全局 · 制度文件"),
           KbSpace(name="财务制度库", scope="dept",
                   note="部门 · 财务制度"),
           KbSpace(name="科研课题库", scope="dept",
                   note="部门 · 科研课题")]
    session.add_all(kbs)
    await session.flush()
    for kb_idx, title, chunks in DOCS:
        doc = Document(kb_id=kbs[kb_idx].id, title=title,
                       updated_at="11-02")
        session.add(doc)
        await session.flush()
        for no, (content, page) in enumerate(chunks, 1):
            session.add(Chunk(doc_id=doc.id, chunk_no=no, content=content,
                              page_no=page, embedding=pseudo_vec(content)))
    # 审计链种子：按升级前的旧规则写（无密钥 sha256 + 旧格式内容串；ts 含日期并参与 hash）。
    # 这三条先于签名起点（第一次 audit.write 时在 settings 记 audit_sig_since），校验时按旧规则验。
    from .audit import _hash, _payload
    prev = ""
    seed_ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for user, action, obj in [("system", "init", "database"),
                              ("zhang", "retrieval", "制度库"),
                              ("wang", "ingest", "差旅管理办法")]:
        h = _hash(prev, _payload(user, action, obj, {}, seed_ts))
        session.add(AuditLog(ts=seed_ts, user=user, action=action, object=obj,
                             detail={}, prev_hash=prev, hash=h))
        prev = h
    # 团队（授权与知悉范围载体）
    teams = [Team(name="试验评审组", owner="wang", note="跨部门 · 型号试验评审",
                  libs="使用：制度库 / 编辑：科研课题库"),
             Team(name="标书编制组", owner="zhang", note="跨部门 · 投标文件编制",
                  libs="使用：制度库 / 编辑：财务制度库"),
             Team(name="制度编写组", owner="wang", note="制度文件起草维护",
                  libs="编辑：制度库")]
    session.add_all(teams)
    await session.flush()
    for t, mems in [(0, ["wang"]), (1, ["zhang"]), (2, ["wang", "zhang"])]:
        for m in mems:
            session.add(TeamMember(team_id=teams[t].id, username=m))
    # 知识库 → 团队授权（DAP：使用/编辑两维度，sec 授予）
    # 试验评审组可维护科研课题库；标书编制组可维护财务制度库；制度编写组可维护制度库
    session.add_all([
        KbGrant(kb_id=kbs[2].id, team_id=teams[0].id, can_edit=True,
                granted_by="zhaomin", ts="11-08"),
        KbGrant(kb_id=kbs[1].id, team_id=teams[1].id, can_edit=True,
                granted_by="zhaomin", ts="11-08"),
        KbGrant(kb_id=kbs[0].id, team_id=teams[2].id, can_edit=True,
                granted_by="zhaomin", ts="11-08")])
    # 审批待办由 seed_social 的 kbspace_pub 演示单承担（导出已改登记制，无导出审批）
    # 通知
    for uname, t, b in [("zhang", "密码提醒", "密码将于 7 天后到期"),
                        ("zhaomin", "审批待办", "张伟 的库发布申请待处理（可在审批中心查看）")]:
        session.add(Notification(username=uname, title=t, body=b, ts="10:24"))
    # 演示会话
    session.add(Conversation(username="zhang", title="差旅住宿标准",
                             created_at="今天 09:12"))
    # 业务数据表（数据问答 NL2SQL 白名单查询对象）
    # 注意：不再无条件 DROP —— 表已存在时仅补数据，避免毁真实数据（建表逻辑见 _ensure_trials）
    await session.commit()
    await _ensure_trials()
    await seed_social(session)   # 新库同样补社交演示数据
