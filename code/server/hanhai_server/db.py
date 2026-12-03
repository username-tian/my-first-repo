"""数据模型（D80 起模拟生产：PostgreSQL 为主，SQLite 为无 PG 环境回落；模型结构一致）。"""
import datetime as dt

from sqlalchemy import (Boolean, JSON, BigInteger, Float, ForeignKey, Index, Integer, SmallInteger,
                        String, Text, event)
from sqlalchemy.ext.asyncio import (AsyncSession, async_sessionmaker,
                                    create_async_engine)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .config import DB_PATH, PG_URL

IS_PG = bool(PG_URL)
# 模拟生产（D80）：.env.pg / HANHAI_PG_URL 在 → PostgreSQL(asyncpg)；否则 SQLite 演示回落
# D83 连接池扩容（高并发标准）：11-14 压测 P0-1 实锤——默认池 5+10=15 连接、池等待
# 30s，登录风暴 200 并发 0/200 全灭（一次登录短持 1-2 连接，PBKDF2 期间占用主连接）。
# PG 下按 200 在线目标扩池；SQLite 单写者不受益，维持默认（进程内单测口径不变）。
_engine_kwargs = {"pool_pre_ping": True}
if IS_PG:
    _engine_kwargs.update(pool_size=32, max_overflow=64, pool_timeout=10,
                          pool_recycle=1800)
engine = create_async_engine(PG_URL if IS_PG else f"sqlite+aiosqlite:///{DB_PATH}",
                             **_engine_kwargs)


if not IS_PG:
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
    clearance: Mapped[int] = mapped_column(SmallInteger, default=1)  # 【已废弃】密级体系已放弃（D129），无代码读写；列暂留以免库迁移
    pwd: Mapped[str] = mapped_column(String(128), default="")        # pbkdf2$iter$salt$dk
    status: Mapped[str] = mapped_column(String(16), default="active")
    pwd_changed_at: Mapped[int] = mapped_column(BigInteger, default=0)  # 早于此时间签发的 token 失效（毫秒，PG 需 bigint）
    last_active: Mapped[int] = mapped_column(BigInteger, default=0)     # 最近活跃毫秒（登录/请求节流刷新；不活跃禁用依据）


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
    max_classification: Mapped[int] = mapped_column(SmallInteger, default=2)  # 【已废弃】同 User.clearance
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
    classification: Mapped[int] = mapped_column(SmallInteger, default=1)  # 【已废弃】同 User.clearance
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
    # D157 结构化切片的上下文行（「文档 › 章节 › 页码」）：向量化 / 词法索引 / 送模型时拼在正文前，
    # 正文本身保持干净（重解析把切片拼回全文不受影响）；存量与非结构化切片为空
    ctx: Mapped[str] = mapped_column(Text, default="")


class ChunkTerm(Base):
    """D152 词法倒排：切片的二元组 / 英文词 → 切片 id（大库窄候选的词法腿做索引查找，见 lexindex.py）。
    删切片由外键级联删词项；复合主键 (term, chunk_id) 即按词项查找的索引。"""
    __tablename__ = "chunk_terms"
    __table_args__ = (Index("ix_chunk_terms_chunk_id", "chunk_id"),)
    term: Mapped[str] = mapped_column(String(64), primary_key=True)
    chunk_id: Mapped[int] = mapped_column(ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True)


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
    """知识库共享授权（只读）：可见性 = 库级授权（共享 / 部门 / 个人归属），见 kb.visible_kbs；
    不按内容再过滤（密级体系已放弃，D129）。"""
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
    # D156：绑定的知识库——用这个专家 / 技能时对话自动在这些库里检索。kb_mode：basis=依据（库内没有就明说、
    # 出稿要有依据，等同用户选了库）/ ref=参考（检索到的内容当写作素材，没检索到也照常完成）
    kb_ids: Mapped[list] = mapped_column(JSON, default=list)
    kb_mode: Mapped[str] = mapped_column(String(16), default="ref")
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
    job_type: Mapped[str] = mapped_column(String(32))   # fill/watermark/convert/chatdoc/bidcheck（annotate 随 D79 标注模块下线）
    input_name: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued/running/done/failed
    owner: Mapped[str] = mapped_column(String(64))
    artifact: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[str] = mapped_column(String(32), default="")


class SandboxJob(Base):
    """沙箱任务登记（D150 统一执行器 sbox）：每一次渲染 / 转换 / 模型脚本 / 代码运行都落一行——谁、哪一类、
    排了多久、跑了多久、内存峰值、为什么结束。进程内登记是权威（重启即失效），这张表用于重启后的僵尸恢复
    与事后核对；时间列是本地时间字符串（与 doc_jobs 同口径），清扫任务删 30 天前的行。"""
    __tablename__ = "sandbox_jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))       # render / convert / script / codelab
    owner: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(160), default="")
    status: Mapped[str] = mapped_column(String(16), default="queued")   # queued/running/done/failed/cancelled/expired
    created_at: Mapped[str] = mapped_column(String(32), default="")
    started_at: Mapped[str] = mapped_column(String(32), default="")
    finished_at: Mapped[str] = mapped_column(String(32), default="")
    queue_wait_ms: Mapped[int] = mapped_column(Integer, default=0)
    elapsed_ms: Mapped[int] = mapped_column(Integer, default=0)
    peak_mb: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(String(200), default="")


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(128))
    body: Mapped[str] = mapped_column(String(256), default="")
    ts: Mapped[str] = mapped_column(String(32), default="")
    is_read: Mapped[int] = mapped_column(Integer, default=0)   # D118 通知已读（账号级）


class BidTask(Base):
    """标书任务（D71）：审查（招标×投标逐条比对→偏离表）/ 制作（大纲→分章起草→合并稿）。
    result 存 JSON：审查=要求明细+统计；制作=大纲+各章要点+产物 DocJob 指针。"""
    __tablename__ = "bid_tasks"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))          # review / draft
    owner: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued/running/done/failed
    progress: Mapped[str] = mapped_column(String(128), default="")
    result: Mapped[str] = mapped_column(Text, default="")
    input_name: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[str] = mapped_column(String(32), default="")


class ResearchTask(Base):
    """科研任务（D123，四方股份蓝图第一批）：立项审查 lixiang / 结题审查 jieti /
    申报成册 chengce。result 存 JSON：审查=申报信息卡+逐维意见；成册=材料清单+产物 DocJob 指针。"""
    __tablename__ = "research_tasks"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))          # lixiang / jieti / chengce
    owner: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued/running/done/failed
    progress: Mapped[str] = mapped_column(String(128), default="")
    result: Mapped[str] = mapped_column(Text, default="")
    input_name: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[str] = mapped_column(String(32), default="")


class GenJob(Base):
    """生成类任务（D81 能力面板接真）：文转图 t2i / 视频制作 vid。
    与 DocJob 同范式（留痕+通知+产物白名单），但产物类型 png/mp4、执行在
    推理端点（llm_client 唯一出口），不经沙箱 worker。"""
    __tablename__ = "gen_jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))            # t2i / vid
    model: Mapped[str] = mapped_column(String(64), default="")
    prompt: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued/running/done/failed
    owner: Mapped[str] = mapped_column(String(64))
    artifact: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(String(256), default="")
    created_at: Mapped[str] = mapped_column(String(32), default="")


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(256), default="")
    created_at: Mapped[str] = mapped_column(String(32), default="")
    # D127 手动上下文压缩：早期轮次摘要 + 截止消息 id（id ≤ ctx_upto 的消息不再送模型，
    # 原文保留可随时撤销；0=未压缩）
    ctx_summary: Mapped[str] = mapped_column(Text, default="")
    ctx_upto: Mapped[int] = mapped_column(Integer, default=0)
    # D140 对话协议（借 Octop 轮次状态机）：idle / streaming / awaiting_tools / compacting / cancelling
    # ——轮次开始置 streaming、结束回 idle；另一标签页 / 崩溃恢复据此判断会话是否有轮次在途
    phase: Mapped[str] = mapped_column(String(16), default="idle")


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    conv_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"))
    role: Mapped[str] = mapped_column(String(16))       # user/assistant
    content: Mapped[str] = mapped_column(Text, default="")
    meta: Mapped[dict] = mapped_column(JSON, default=dict)  # artifact（对话生成文档）等扩展信息
    # D140 轮次结构化字段（meta 保留兼容）：seq=会话内单调序号（插入时 MAX(seq)+1）；
    # blocks=助手消息的内容块 [{type:text|tool|citations|chart|artifact,...}]；
    # status=done/error/truncated/cancelled（半截回答可识别）；parent_id=所属提问 id（预留 regen 分支链）
    seq: Mapped[int] = mapped_column(Integer, default=0)
    blocks: Mapped[list | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="done")
    parent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class SchedTask(Base):
    """定时任务：到点以创建人身份跑一条知识库问答（授权运行时复核，见 routers/sched.py）"""
    __tablename__ = "sched_tasks"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(64), default="")
    query: Mapped[str] = mapped_column(Text, default="")
    kb_id: Mapped[int] = mapped_column(ForeignKey("kb_spaces.id"))
    # D158：多库——kb_ids 是完整清单，kb_id 恒等于其首个（外键与旧数据兼容）；model 空 = 该账号默认
    kb_ids: Mapped[list] = mapped_column(JSON, default=list)
    model: Mapped[str] = mapped_column(String(64), default="")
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
    scene: Mapped[str] = mapped_column(String(16), default="chat")      # chat/draft/sched（codelab 场景随 D79 下线）
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String(8), default="est")       # api/est
    conv_id: Mapped[int] = mapped_column(Integer, default=0)


class RateHit(Base):
    """限流计数（L8，D99）：按域+键的窗口限流 DB 化——多实例共享、重启不清零。
    scope=限流域（apply 开户申请等），key=通常 IP，ts_ms=毫秒时间戳。"""
    __tablename__ = "rate_hits"
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"),
                                    primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(32), index=True)
    key: Mapped[str] = mapped_column(String(64), index=True)
    ts_ms: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"),
                                       default=0)


class Memory(Base):
    """用户记忆（F-B，D98）：偏好/事实/经验/事件四类，让 agent 越用越好用。
    涉密红线：记忆随人走（username 过滤，不跨账号）；scope 预留库/助手域绑定；
    内容不进审计链（沿「对话内容不进审计」口径），审计只记动作 meta。"""
    __tablename__ = "memories"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), index=True)
    scope: Mapped[str] = mapped_column(String(16), default="personal")   # personal / kb / assistant
    scope_key: Mapped[str] = mapped_column(String(128), default="")     # kb:{id} / assistant:{id}
    kind: Mapped[str] = mapped_column(String(16), default="fact")       # pref/fact/exp/event
    content: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column(Float, default=0.8)
    hits: Mapped[int] = mapped_column(Integer, default=0)               # 注入命中次数（反馈信号）
    source_conv: Mapped[int] = mapped_column(Integer, default=0)        # 来源会话（蒸馏追溯）
    ts: Mapped[str] = mapped_column(String(32), default="")


class LoginSession(Base):
    """登录会话登记（D47b）：JWT 无状态，并发会话上限/顶号踢旧需要一张登记表。
    只存 token 哈希不存明文；revoked=1 即踢（改密吊销仍走 pwd_changed_at 全量失效）。"""
    __tablename__ = "login_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)    # sha256(token)
    iat: Mapped[int] = mapped_column(BigInteger, default=0)             # 签发毫秒（PG bigint）
    exp: Mapped[int] = mapped_column(BigInteger, default=0)             # 过期毫秒（PG bigint）
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    revoked_by: Mapped[str] = mapped_column(String(64), default="")     # 踢出原因标记
    ts: Mapped[str] = mapped_column(String(32), default="")


class KbIngestJob(Base):
    """知识库批量入库异步任务（D109）：deep VL 图纸解析慢（10-30s/张）超出
    同步接口承受——上传即返回 job，后台逐文件入库，进度可查，完成站内通知。
    文本/OCR 快路径仍走同步端点（实测 50×txt=1s，不异步化）。"""
    __tablename__ = "kb_ingest_jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    kb_id: Mapped[int] = mapped_column(Integer, default=0)
    username: Mapped[str] = mapped_column(String(64))
    total: Mapped[int] = mapped_column(Integer, default=0)
    done: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="running")   # running/done
    results: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[str] = mapped_column(String(32), default="")
    finished_at: Mapped[str] = mapped_column(String(32), default="")
    kind: Mapped[str] = mapped_column(String(16), default="ingest")      # ingest=批量入库 / reindex=D152 按库重建切片索引


class AgentTask(Base):
    """长程智能体任务（D107）：丢一个目标后台自主跑——工具循环复用插件注册表，
    每轮步骤增量落库（前端轮询进度），完成/失败站内通知。防失控：轮数/时长/
    连续失败三闸与 chat 工具轮同口径。"""
    __tablename__ = "agent_tasks"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64))
    goal: Mapped[str] = mapped_column(Text, default="")                 # 目标（自然语言）
    status: Mapped[str] = mapped_column(String(16), default="running")  # running/done/failed
    steps: Mapped[list] = mapped_column(JSON, default=list)             # [{round,tool,label,ok,brief}]
    answer: Mapped[str] = mapped_column(Text, default="")               # 最终交付（全文）
    artifact_id: Mapped[int] = mapped_column(Integer, default=0)        # 产物 job（可多个时存 steps）
    # D158：发起时限定的知识库（空 = 不限定）与指定模型（空 = 该账号默认）
    kb_ids: Mapped[list] = mapped_column(JSON, default=list)
    model: Mapped[str] = mapped_column(String(64), default="")
    err: Mapped[str] = mapped_column(String(256), default="")
    created_at: Mapped[str] = mapped_column(String(32), default="")
    finished_at: Mapped[str] = mapped_column(String(32), default="")


# ---------- sandbox_jobs 的两条维护操作（D150）：先查后逐行改 / 删，全程 ORM，不拼 SQL ----------

async def sandbox_jobs_mark_stale(reason: str) -> int:
    """启动时把上次进程遗留的 queued / running 登记行改成 failed，返回改了几行。"""
    from sqlalchemy import select
    async with async_session() as s:
        rows = (await s.execute(
            select(SandboxJob).where(SandboxJob.status.in_(("queued", "running"))))).scalars().all()
        for r in rows:
            r.status, r.reason = "failed", reason[:200]
        await s.commit()
        return len(rows)


async def sandbox_jobs_prune(days: int) -> int:
    """删掉 days 天前的登记行，返回删了几行。"""
    from sqlalchemy import select
    cutoff = (dt.date.today() - dt.timedelta(days=days)).strftime("%Y-%m-%d")
    async with async_session() as s:
        rows = (await s.execute(
            select(SandboxJob.id).where(SandboxJob.created_at < cutoff))).scalars().all()
        for rid in rows:
            r = await s.get(SandboxJob, rid)
            if r is not None:
                await s.delete(r)
        await s.commit()
        return len(rows)


async def sandbox_jobs_latest() -> tuple:
    """最近一条登记行的 (kind, status, peak_mb, elapsed_ms, reason)；表空时返回空元组。"""
    from sqlalchemy import select
    async with async_session() as s:
        r = (await s.execute(
            select(SandboxJob.kind, SandboxJob.status, SandboxJob.peak_mb, SandboxJob.elapsed_ms, SandboxJob.reason)
            .order_by(SandboxJob.id.desc()).limit(1))).first()
        return tuple(r) if r else ()


async def notifications_delete_for(username: str) -> int:
    """删掉某人的全部站内通知，返回删了几条（测试收尾用；删号回收在 admin.py 里另有一套）。"""
    from sqlalchemy import select
    async with async_session() as s:
        rows = (await s.execute(
            select(Notification).where(Notification.username == username))).scalars().all()
        for r in rows:
            await s.delete(r)
        await s.commit()
        return len(rows)
