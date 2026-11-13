"""数据模型（SQLite 演示版；生产切 PG+pgvector，模型结构一致）。"""
import datetime as dt

from sqlalchemy import (Boolean, JSON, BigInteger, ForeignKey, Integer, SmallInteger,
                        String, Text, event)
from sqlalchemy.ext.asyncio import (AsyncSession, async_sessionmaker,
                                    create_async_engine)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .config import DB_PATH

engine = create_async_engine(f"sqlite+aiosqlite:///{DB_PATH}")


@event.listens_for(engine.sync_engine, "connect")
def _sqlite_pragma(dbapi_conn, _record):
    """WAL + 等待锁 + 外键：并发写不报 database is locked，FK 真正生效。"""
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA busy_timeout=5000")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.close()
async_session = async_sessionmaker(engine, class_=AsyncSession,
                                   expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[str] = mapped_column(String(64))
    dept: Mapped[str] = mapped_column(String(64), default="")
    role: Mapped[str] = mapped_column(String(16))          # user/data/scene/sec/audit/sys
    clearance: Mapped[int] = mapped_column(SmallInteger, default=1)  # 1公开..4机密
    pwd: Mapped[str] = mapped_column(String(128), default="")        # pbkdf2$iter$salt$dk
    status: Mapped[str] = mapped_column(String(16), default="active")
    pwd_changed_at: Mapped[int] = mapped_column(Integer, default=0)  # 早于此时间签发的 token 失效
    last_active: Mapped[int] = mapped_column(Integer, default=0)     # 最近活跃毫秒（登录/请求节流刷新；不活跃禁用依据）


class LoginFail(Base):
    """登录失败计数（落库替代进程 dict：多 worker / 重启后仍正确）。"""
    __tablename__ = "login_fails"
    username: Mapped[str] = mapped_column(String(64), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0)
    lock_until: Mapped[int] = mapped_column(Integer, default=0)


class Setting(Base):
    """运行配置持久化（LLM 端点等；改动写审计，重启不丢）。"""
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    updated_by: Mapped[str] = mapped_column(String(64), default="")


class KbSpace(Base):
    __tablename__ = "kb_spaces"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    scope: Mapped[str] = mapped_column(String(16))         # global/dept/personal
    max_classification: Mapped[int] = mapped_column(SmallInteger, default=2)
    note: Mapped[str] = mapped_column(String(256), default="")
    owner: Mapped[str] = mapped_column(String(64), default="")       # 个人库归属人
    org_id: Mapped[int] = mapped_column(Integer, default=0)          # 发布归属组织（0=无）
    pub_status: Mapped[str] = mapped_column(String(16), default="published")
    embed_model: Mapped[str] = mapped_column(String(64), default="")  # 向量化模型（空=系统默认）
    # private → pending_leader → pending_sec → published / rejected（个人库发布状态机）


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[int] = mapped_column(primary_key=True)
    kb_id: Mapped[int] = mapped_column(ForeignKey("kb_spaces.id"))
    title: Mapped[str] = mapped_column(String(256))
    classification: Mapped[int] = mapped_column(SmallInteger, default=1)
    status: Mapped[str] = mapped_column(String(16), default="active")  # active/deleted
    enabled: Mapped[bool] = mapped_column(default=True)   # 停用条目：保留可审计但不进检索
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[str] = mapped_column(String(32), default="")
    kind: Mapped[str] = mapped_column(String(16), default="doc")   # doc/table/link/file
    meta: Mapped[dict] = mapped_column(JSON, default=dict)         # url/csv/filename 等类型化元数据


class Chunk(Base):
    __tablename__ = "chunks"
    id: Mapped[int] = mapped_column(primary_key=True)
    doc_id: Mapped[int] = mapped_column(ForeignKey("documents.id"))
    chunk_no: Mapped[int] = mapped_column(Integer, default=1)
    content: Mapped[str] = mapped_column(Text)
    page_no: Mapped[int] = mapped_column(Integer, default=1)
    embedding: Mapped[bytes] = mapped_column(Text, default="")  # base64(伪向量)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"),
                                    primary_key=True, autoincrement=True)
    ts: Mapped[str] = mapped_column(String(32), default="")
    user: Mapped[str] = mapped_column(String(64), default="")
    action: Mapped[str] = mapped_column(String(32))
    object: Mapped[str] = mapped_column(String(128), default="")
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64), default="")
    hash: Mapped[str] = mapped_column(String(64))


class Team(Base):
    __tablename__ = "teams"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    owner: Mapped[str] = mapped_column(String(64))
    note: Mapped[str] = mapped_column(String(256), default="")
    libs: Mapped[str] = mapped_column(String(256), default="")


class TeamMember(Base):
    __tablename__ = "team_members"
    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    username: Mapped[str] = mapped_column(String(64))


class KbGrant(Base):
    """知识库 → 团队授权（DAP 式两维度）：存在即「使用」（可检索引用），
    can_edit=True 叠加「编辑」（上传/删除/停用/重新解析）。
    授权人是保密管理员（sec），授权本身就是监督动作，无需再走审批。"""
    __tablename__ = "kb_grants"
    id: Mapped[int] = mapped_column(primary_key=True)
    kb_id: Mapped[int] = mapped_column(ForeignKey("kb_spaces.id"))
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    can_edit: Mapped[bool] = mapped_column(default=False)
    granted_by: Mapped[str] = mapped_column(String(64), default="")
    ts: Mapped[str] = mapped_column(String(32), default="")


class Approval(Base):
    __tablename__ = "approvals"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))      # skill/kbspace/export/level/kbspace_pub
    obj: Mapped[str] = mapped_column(String(128))
    applicant: Mapped[str] = mapped_column(String(64))
    note: Mapped[str] = mapped_column(String(256), default="")
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending/approved/rejected
    ts: Mapped[str] = mapped_column(String(32), default="")
    stage: Mapped[int] = mapped_column(Integer, default=1)   # 双审：1=内容审 2=保密审
    assignee: Mapped[str] = mapped_column(String(64), default="")  # 审批人：用户名 或 'role:sec'；空=旧数据默认 sec


class Friendship(Base):
    """好友关系（双向确认；仅作为知识库共享的授权载体，不做社交功能）。"""
    __tablename__ = "friendships"
    id: Mapped[int] = mapped_column(primary_key=True)
    requester: Mapped[str] = mapped_column(String(64))   # 发起方
    addressee: Mapped[str] = mapped_column(String(64))   # 接收方
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending/accepted
    ts: Mapped[str] = mapped_column(String(32), default="")


class KbShare(Base):
    """知识库共享授权（只读）：好友密级不足时内容仍按密级过滤，共享不破密级。"""
    __tablename__ = "kb_shares"
    id: Mapped[int] = mapped_column(primary_key=True)
    kb_id: Mapped[int] = mapped_column(ForeignKey("kb_spaces.id"))
    to_user: Mapped[str] = mapped_column(String(64))
    granted_by: Mapped[str] = mapped_column(String(64), default="")
    ts: Mapped[str] = mapped_column(String(32), default="")


class AccountRequest(Base):
    """开户申请：登录页自助提交 → 安全保密管理员审批开通。"""
    __tablename__ = "account_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64))
    display_name: Mapped[str] = mapped_column(String(64))
    dept: Mapped[str] = mapped_column(String(64), default="")
    reason: Mapped[str] = mapped_column(String(256), default="")
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending/approved/rejected
    handled_by: Mapped[str] = mapped_column(String(64), default="")
    handled_at: Mapped[str] = mapped_column(String(32), default="")
    ts: Mapped[str] = mapped_column(String(32), default="")


class FileUpload(Base):
    """对话附件（沙箱改文件的输入；仅本人与沙箱任务可读）。"""
    __tablename__ = "file_uploads"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner: Mapped[str] = mapped_column(String(64))
    filename: Mapped[str] = mapped_column(String(256))
    path: Mapped[str] = mapped_column(Text, default="")
    size: Mapped[int] = mapped_column(Integer, default=0)
    ts: Mapped[str] = mapped_column(String(32), default="")


class Agent(Base):
    """技能 / 助手专家（用户自建，与知识库同构的生命周期：
    private → 好友只读共享 → 组织双审发布（组长内容审 + sec 保密审）/ 全局保密审发布）。"""
    __tablename__ = "agents"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))            # skill / assistant
    name: Mapped[str] = mapped_column(String(64))
    desc: Mapped[str] = mapped_column(String(128), default="")
    prompt: Mapped[str] = mapped_column(Text, default="")    # 系统提示词 / 人格设定
    chips: Mapped[list] = mapped_column(JSON, default=list)  # 建议问题（助手用）
    owner: Mapped[str] = mapped_column(String(64), default="")
    pub_status: Mapped[str] = mapped_column(String(16), default="private")
    org_id: Mapped[int] = mapped_column(Integer, default=0)
    model: Mapped[str] = mapped_column(String(64), default="")     # 绑定的对话模型（空=用户自选）
    ts: Mapped[str] = mapped_column(String(32), default="")


class AgentShare(Base):
    """技能/助手的好友共享授权（只读使用，不可编辑；与知识库共享同构）。"""
    __tablename__ = "agent_shares"
    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agents.id"))
    to_user: Mapped[str] = mapped_column(String(64))
    granted_by: Mapped[str] = mapped_column(String(64), default="")
    ts: Mapped[str] = mapped_column(String(32), default="")


class DocJob(Base):
    __tablename__ = "doc_jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    job_type: Mapped[str] = mapped_column(String(32))   # fill/annotate/watermark/convert
    input_name: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued/running/done/failed
    owner: Mapped[str] = mapped_column(String(64))
    artifact: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[str] = mapped_column(String(32), default="")


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(128))
    body: Mapped[str] = mapped_column(String(256), default="")
    ts: Mapped[str] = mapped_column(String(32), default="")


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(256), default="")
    created_at: Mapped[str] = mapped_column(String(32), default="")


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    conv_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"))
    role: Mapped[str] = mapped_column(String(16))       # user/assistant
    content: Mapped[str] = mapped_column(Text, default="")
    meta: Mapped[dict] = mapped_column(JSON, default=dict)  # artifact（对话生成文档）等扩展信息


class SchedTask(Base):
    """定时任务：到点以创建人身份跑一条知识库问答（授权运行时复核，见 routers/sched.py）"""
    __tablename__ = "sched_tasks"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(64), default="")
    query: Mapped[str] = mapped_column(Text, default="")
    kb_id: Mapped[int] = mapped_column(ForeignKey("kb_spaces.id"))
    rule: Mapped[dict] = mapped_column(JSON, default=dict)   # {kind: daily|weekly|interval, time, weekdays, hours}
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    next_run: Mapped[str] = mapped_column(String(32), default="")
    last_run: Mapped[str] = mapped_column(String(32), default="")
    last_status: Mapped[str] = mapped_column(String(16), default="")
    created_at: Mapped[str] = mapped_column(String(32), default="")


class SchedRun(Base):
    """定时任务运行记录（保留最近若干次；answer 全文 + 命中引用）"""
    __tablename__ = "sched_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("sched_tasks.id"))
    ts: Mapped[str] = mapped_column(String(32), default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    answer: Mapped[str] = mapped_column(Text, default="")
    records: Mapped[dict] = mapped_column(JSON, default=list)   # 命中引用（doc/page/score/content）
    err: Mapped[str] = mapped_column(String(256), default="")


class UsageLog(Base):
    """模型 token 用量（D47a）：一次模型调用一行。高频写，独立于审计哈希链
    （审计链只记治理动作，用量是计量数据不入链）。source=api 端点回执 / est 字符估算。"""
    __tablename__ = "usage_logs"
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"),
                                    primary_key=True, autoincrement=True)
    ts: Mapped[str] = mapped_column(String(32), default="")
    day: Mapped[str] = mapped_column(String(10), default="")            # YYYY-MM-DD（聚合键）
    username: Mapped[str] = mapped_column(String(64), default="")
    model: Mapped[str] = mapped_column(String(64), default="")
    scene: Mapped[str] = mapped_column(String(16), default="chat")      # chat/draft/codelab/sched
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String(8), default="est")       # api/est
    conv_id: Mapped[int] = mapped_column(Integer, default=0)


class LoginSession(Base):
    """登录会话登记（D47b）：JWT 无状态，并发会话上限/顶号踢旧需要一张登记表。
    只存 token 哈希不存明文；revoked=1 即踢（改密吊销仍走 pwd_changed_at 全量失效）。"""
    __tablename__ = "login_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)    # sha256(token)
    iat: Mapped[int] = mapped_column(Integer, default=0)                # 签发毫秒
    exp: Mapped[int] = mapped_column(Integer, default=0)                # 过期毫秒
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    revoked_by: Mapped[str] = mapped_column(String(64), default="")     # 踢出原因标记
    ts: Mapped[str] = mapped_column(String(32), default="")
