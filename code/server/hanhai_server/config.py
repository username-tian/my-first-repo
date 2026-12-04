"""运行配置：默认本机演示，预留生产切换。"""
import os
import re


def _load_llm_keys() -> None:
    """外联模型密钥文件（.llm_keys，gitignored，不入库不回显）。

    每行 KEY=VALUE，# 注释；加载进 os.environ（setdefault：已有环境变量优先）。
    候选位置：code/server/.llm_keys（开发机）与进程工作目录（Linux 部署可放 /etc/hanhai/keys）。
    """
    import pathlib
    for cand in (pathlib.Path(__file__).resolve().parent.parent / ".llm_keys",
                 pathlib.Path.cwd() / ".llm_keys"):
        try:
            if cand.is_file():
                for ln in cand.read_text(encoding="utf-8").splitlines():
                    ln = ln.strip()
                    if ln and not ln.startswith("#") and "=" in ln:
                        k, _, v = ln.partition("=")
                        os.environ.setdefault(k.strip(), v.strip())
                break
        except OSError:
            continue


def _load_pg_url() -> str:
    """数据库 URL（D80 模拟生产）：.env.pg 存在 → PostgreSQL（asyncpg 驱动）；
    否则回落 SQLite 演示版（进程内单测/无 PG 环境用）。文件同为 gitignored
    （.gitignore 的 **/.env.* 覆盖 .env.pg），值不回显。"""
    import pathlib
    url = os.environ.get("HANHAI_PG_URL", "")
    if url:
        return url
    # D129：进程内测试 / CI 显式要求临时 SQLite。包放在 code/server 下时，下面按包路径就能
    # 读到真实 .env.pg——不设这道开关，任何「先 import 再换库」的自测都会先绑上真实库
    # （11-25 上传轮实锤）。仅开发模式生效；HANHAI_PG_URL 已显式给出时以它为准。
    if (os.environ.get("HANHAI_FORCE_SQLITE") == "1"
            and os.environ.get("HANHAI_ALLOW_DEV") == "1"):
        return ""
    for cand in (pathlib.Path(__file__).resolve().parent.parent / ".env.pg",
                 pathlib.Path.cwd() / ".env.pg"):
        try:
            if cand.is_file():
                for ln in cand.read_text(encoding="utf-8").splitlines():
                    ln = ln.strip()
                    if ln.startswith("HANHAI_PG_URL="):
                        return ln.partition("=")[2].strip()
                break
        except OSError:
            continue
    return ""


_load_llm_keys()

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 模拟生产（D80）：优先 PostgreSQL；无 .env.pg / 环境变量时回落 SQLite（仅开发模式）
PG_URL = _load_pg_url()
# 开发模式显式开关：三条生产启动闸共用（JWT 弱密钥放行 / SQLite 回落 / 种子演示数据）
DEV_MODE = os.environ.get("HANHAI_ALLOW_DEV") == "1"
# 生产基线：数据库连接缺失不得静默回落 SQLite。此前读不到 PG 地址就悄悄用本地文件，
# 启动无任何提示——交付形态下数据落进容器可写层，登录与种子照样通过，问题要到
# 丢数据时才暴露（D104 实锤，一直只靠交付指引里人工查表兜着）。与下方 JWT 弱密钥
# 闸同口径：非开发模式缺连接直接拒绝启动
if not PG_URL and not DEV_MODE:
    raise RuntimeError(
        "拒绝启动：未配置 PostgreSQL 连接。正式环境必须使用 PostgreSQL——请设置环境变量 "
        "HANHAI_PG_URL（或放置 .env.pg）；本机演示时设置 HANHAI_ALLOW_DEV=1 显式放行 SQLite 回落。")
# HANHAI_DB_PATH：容器部署用——数据库挪到挂载卷（SQLite 的 WAL/-shm 伴生文件
# 必须与库同目录可写，单文件挂载会丢 WAL，故整目录挂载+路径指向卷内）
DB_PATH = os.environ.get("HANHAI_DB_PATH") or os.path.join(BASE_DIR, "hanhai.db")
JWT_SECRET = os.environ.get("HANHAI_JWT_SECRET", "")
JWT_TTL_MIN = int(os.environ.get("HANHAI_JWT_TTL_MIN", "60"))  # 涉密基线 ≤60min
# 可信代理（D104）：逗号分隔的 IP/CIDR 列表（交付拓扑=front 容器固定 IP）。
# 非空时 peer 命中列表才采信 X-Forwarded-For（取最左非可信位为真实客户端 IP）；
# 留空则一律直连 peer——头可被任意客户端伪造，未部署反代时绝不能配。
TRUSTED_PROXY = [s.strip() for s in os.environ.get("HANHAI_TRUSTED_PROXY", "").split(",")
                 if s.strip()]

# 安全基线：拒绝默认/空密钥启动。本机演示须显式设置 HANHAI_ALLOW_DEV=1 放行
# （start.bat 会自动生成随机密钥，一般无需关心）
if not JWT_SECRET or JWT_SECRET == "dev-secret-change-me":
    if DEV_MODE:
        JWT_SECRET = "dev-secret-change-me"
    else:
        raise RuntimeError(
            "拒绝启动：JWT 密钥未设置或为默认弱值。"
            "请设置环境变量 HANHAI_JWT_SECRET（≥32 位随机串），"
            "或本机演示时设置 HANHAI_ALLOW_DEV=1 显式放行。")

# 配置了 OpenAI 兼容端点就走真模型；留空则用内置模拟（本机无 GPU 演示用）
LLM_BASE_URL = os.environ.get("HANHAI_LLM_BASE_URL", "")
LLM_API_KEY = os.environ.get("HANHAI_LLM_API_KEY", "")
LLM_MODEL = os.environ.get("HANHAI_LLM_MODEL", "chat-main")
LLM_MODELS = [m.strip() for m in os.environ.get("HANHAI_LLM_MODELS", "").split(",") if m.strip()]

# 模型注册表（DAP 式：模型是受管理的资源条目，不再是一串逗号分隔的名字）。
# 运行时状态：[{name, type: chat|embedding, enabled, is_default, note}]，启动时从 Settings 恢复；
# LLM_MODELS / LLM_MODEL 由注册表派生（启用的 chat 模型 / 默认 chat 模型），保持旧代码兼容。
LLM_MODEL_ENTRIES: list[dict] = []


def sync_llm_models_from_entries() -> None:
    """从注册表派生 LLM_MODELS（启用 chat 列表）与 LLM_MODEL（默认）。"""
    global LLM_MODELS, LLM_MODEL
    chats = [m["name"] for m in LLM_MODEL_ENTRIES
             if m.get("type") == "chat" and m.get("enabled", True)]
    if chats:
        LLM_MODELS = chats
        default = next((m["name"] for m in LLM_MODEL_ENTRIES
                        if m.get("type") == "chat" and m.get("enabled", True)
                        and m.get("is_default")), None)
        LLM_MODEL = default or chats[0]

# 模型目录（D21）：平台可配置的模型类型——不止对话与向量化
MODEL_TYPES: dict[str, str] = {
    "chat":       "对话模型（大语言）",
    "vision":     "视觉理解（图转文）",
    "image_gen":  "图像生成（文转图）",
    "video_gen":  "视频生成",
    "asr":        "语音识别（音转文）",
    "tts":        "语音合成（文转音）",
    # 知识检索流水线（系统调用，业务用户无需理解与选择）
    "embedding":  "向量化模型（建库/检索）",
    "rerank":     "重排模型（检索精排）",
    "parser":     "文档解析/切片模型（PDF→文本）",
}


def model_entry(name: str) -> dict:
    """按名取模型条目（无则空字典）。"""
    for m in LLM_MODEL_ENTRIES:
        if m.get("name") == name:
            return m
    return {}


# 模型密钥环境变量名的禁用前缀：平台自身的连接密钥/签名密钥/库口令绝不进模型调用链
_KEY_ENV_BLOCKED_PREFIXES = ("PG", "JWT", "SECRET", "LLM_API_KEY", "POSTGRES")


def api_key_env_ok(name: str) -> bool:
    """模型密钥环境变量名是否可取（保存与取用两处同口径）。

    安全基线：密钥按「环境变量名」取值——名字若可任意填，持有系统管理员角色者就能把
    变量名指向 HANHAI_JWT_SECRET / HANHAI_PG_URL 等平台配置，再让「测试连接」把值随
    请求头发往自己可控的端点（等于读出签名密钥与库口令，三员分立被突破）。规则：
    - 只认两种专用密钥变量：以 XXX_KEY / XXX_TOKEN 结尾的，或平台既有约定前缀
      HANHAI_KEY_ 加模型名（界面提示的示例即 HANHAI_KEY_DEEPSEEK）；
    - 其余平台配置前缀（HANHAI_ 下的其它变量、PG/JWT/SECRET 等）一律不可用。"""
    n = (name or "").strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{2,62}", n):
        return False
    if not (n.endswith(("_KEY", "_TOKEN")) or n.startswith("HANHAI_KEY_")):
        return False
    if n.startswith("HANHAI_") and not n.startswith("HANHAI_KEY_"):
        return False
    return not n.startswith(_KEY_ENV_BLOCKED_PREFIXES)


def llm_target(model_name: str) -> tuple[str, str]:
    """解析某模型的实际调用目标：(base_url, api_key)。
    专属端点优先（D21 联网 API 模型），否则回退平台统一端点；
    key 一律经环境变量注入，永不落库/回显；
    离线基线（D39）：外联公网端点视同未配置，返回空串。"""
    e = model_entry(model_name)
    base = (e.get("base_url") or "").rstrip("/") or LLM_BASE_URL
    if not ALLOW_EXTERNAL and base and not _base_is_local(base):
        return "", ""
    _kenv = e.get("api_key_env") or ""
    key = (os.environ.get(_kenv) if _kenv and api_key_env_ok(_kenv) else "") or LLM_API_KEY
    return base, key


# ---------- 涉密离线基线（D39）：不能联网的部署环境，外联功能割掉 ----------
# 默认阻断公网端点：模型选择器自动隐藏、直呼模型名也视同未配置；
# 仅开发/演示机可设 HANHAI_ALLOW_EXTERNAL=1 放行（run-api.cmd 设置；交付包 install.sh 不设）
ALLOW_EXTERNAL = os.environ.get("HANHAI_ALLOW_EXTERNAL", "") == "1"


def _base_is_local(base: str) -> bool:
    """端点是否内网/本机：localhost/127.*、裸主机名（内网服务名）、私网 IPv4、内网后缀域名。"""
    from urllib.parse import urlparse
    h = (urlparse(base or "").hostname or "").lower()
    if not h:
        return False
    if h in ("localhost", "::1") or h.startswith("127."):
        return True
    if "." not in h:
        return True
    p = h.split(".")
    if len(p) == 4 and all(x.isdigit() and 0 <= int(x) <= 255 for x in p):
        a, b = int(p[0]), int(p[1])
        return a == 10 or (a == 192 and b == 168) or (a == 172 and 16 <= b <= 31)
    return h.endswith((".local", ".lan", ".internal", ".corp"))


def model_blocked_offline(m: dict) -> bool:
    """该模型条目在离线基线下是否被阻断（生效端点为公网域名）。"""
    base = (m.get("base_url") or "").rstrip("/") or LLM_BASE_URL
    return (not ALLOW_EXTERNAL) and bool(base) and not _base_is_local(base)


def user_model_names(username: str, kind: str = "chat") -> list[str]:
    """按账号可用的模型名（D20 按人开放）：enabled 且（名单为空=全员 或 账号在名单内）；
    离线基线（D39）：外联端点被阻断的模型自动隐藏。"""
    return [m["name"] for m in LLM_MODEL_ENTRIES
            if m.get("type") == kind and m.get("enabled", True)
            and not model_blocked_offline(m)
            and (not m.get("allowed_users") or username in m["allowed_users"])]


def user_default_model(username: str) -> str:
    """该账号实际生效的默认对话模型：全局默认可用则用之，否则回落到第一个可用；无可用返回空串。"""
    allowed = user_model_names(username, "chat")
    if not allowed:
        return ""
    return LLM_MODEL if LLM_MODEL in allowed else allowed[0]


# D96 能力档位目录（模型无关性口径 A）：注册表 tier 字段取值；空=端点位置启发式兜底
MODEL_TIERS = ("standard", "strong", "flagship")
_TIER_ORDER = {"standard": 0, "strong": 1, "flagship": 2}


def model_tier(name: str) -> str:
    """模型能力档（D66 起；D96 元数据化）：注册表 tier 字段优先（系统管理员在
    模型服务页标注），未标注回落端点位置启发式（D66 历史口径的过渡兜底：外联=
    strong、本地=standard——本地 llama-server 对 OpenAI tools 兼容性不稳）。
    模型无关性口径 A：交付场景本地 vLLM 旗舰标 strong/flagship 即解锁编排松绑
    （自由对话不套紧箍咒、免平台罐头拒答、免 12 字缓冲），平台代码零改动。
    离线基线下外联端点本就被阻断（llm_target 返回空 → 进不了调用链），档位自然回落 standard。"""
    e = model_entry(name)
    tier = (e.get("tier") or "").strip().lower()
    if tier in _TIER_ORDER:
        return tier
    base = (e.get("base_url") or "").rstrip("/") or LLM_BASE_URL
    return "strong" if (base and ALLOW_EXTERNAL and not _base_is_local(base)) else "standard"


def tier_at_least(name: str, min_tier: str = "strong") -> bool:
    """档位比较（口径 C：闸门跟档位走）：flagship 视同 ≥strong——消费点一律用
    本函数判断，避免历史 `== "strong"` 写法把管理员标注的旗舰档漏掉。"""
    return _TIER_ORDER.get(model_tier(name), 0) >= _TIER_ORDER.get(min_tier, 1)


# D164 出稿能力（出稿子系统）：模型注册表条目的 docgen_level 字段，说明的是「写稿能力」，不是能不能挂工具——
# 不复用上面的 tier（本地模型为了解锁工具调用都标成了 strong）。auto 自动（成稿先过校验器，不过再转重型路径）/
# strong 强模型（校验只做格式修正、不做质量门槛）/ weak 已知偏弱（一开始就走重型路径）。默认 auto
DOCGEN_LEVELS = ("auto", "strong", "weak")


def model_docgen_level(name: str) -> str:
    """模型的出稿能力档（D164）：注册条目 docgen_level 归一（去空白、小写）后在取值范围里才算；
    没标注 / 非法值 / 没有这个条目一律 auto——不因为一项标注让出稿失败。"""
    level = str(model_entry(name).get("docgen_level") or "").strip().lower()
    return level if level in DOCGEN_LEVELS else "auto"


EMBED_DIM = 2048  # 演示用伪向量（滑窗词袋）维度：256 时哈希碰撞噪声盖过信号（千切片库实测
                  # 不相关切片也稳定 0.09 分），2048 将噪声压到 ~0.03 以下；真向量仍挂 P1（bge-m3）

# 会话与账号策略（D47b）：保密管理员可调，启动从 Settings 恢复。
# max_sessions：单账号并发登录会话上限（超出挤掉最旧并审计；0=不限制）
# D57 默认 1＝同账号单点在线互斥（新登录顶掉旧设备）——涉密基线：防账号共用无从察觉；
# 可用性优先的场景由保密管理员在「用户管理 → 会话策略」放宽到 2-10
# inactive_days：连续未活跃自动停用天数（0=关闭——演示/交付默认关，避免误伤）
SESSION_POLICY: dict = {"max_sessions": 1, "inactive_days": 0}

# 是否写入种子演示数据：默认关。种子账号是固定口令（含三员），交付/生产绝不能默认带出；
# 本机演示由开发机启动器（run_server.py / run-api.cmd）或 HANHAI_SEED=1 显式开启。
# 空库的第一个管理账号走部署初始化命令：python -m hanhai_server.bootstrap（见 bootstrap.py）
SEED = os.environ.get("HANHAI_SEED", "0") == "1"

# 角色 -> 可见前端模块（与 portal-design IA v5 一致；演示把三员收窄）
# 业务岗含 friends（好友共享）与 approval（作为组织组长处理内容审）
# D119：bid（标书工作台）改受控开关——默认不配任何角色，保密管理员在「角色与权限」
# 矩阵按角色开放（与 D87 生成菜单同款形态；此前 MENU_ROWS 也没有它=想开都开不了）
ROLE_MENUS = {
    "user":  ["dash", "chat", "kb", "assistant", "friends", "approval", "memory",
              "agenttasks", "org", "appearance", "sched"],
    "data":  ["dash", "chat", "kb", "assistant", "friends", "approval", "memory",
              "agenttasks", "org", "appearance", "sched"],
    "scene": ["dash", "chat", "kb", "assistant", "friends", "approval", "memory",
              "agenttasks", "org", "appearance", "sched"],
    # 安全保密管理员不配业务功能菜单（分保要求：不得直接操作业务数据）；
    # 三员不配工作台（业务仪表对其无意义，登录直落各自职能页）
    "sec":   ["approval", "org", "usersec", "roleperm", "screen", "appearance"],
    # D43 三员去交叉：审批单只有组长内容审（业务用户）与保密审/开户（sec）两类，
    # 从没有任何轮到审计员的单据——不挂审批中心（空页即废弃入口）；
    # 审计员职能 = 审计链 + 治理大屏（监督视角）
    "audit": ["audit", "screen", "appearance"],
    "sys":   ["sysset", "screen", "appearance"],
}
ROLE_LABELS = {
    "user": "业务账号 · 普通用户", "data": "业务账号 · 数据管理员",
    "scene": "业务账号 · 场景管理员", "sec": "管理账号 · 安全保密管理员",
    "audit": "管理账号 · 审计员", "sys": "管理账号 · 系统管理员",
}

# ---------- 角色 / 菜单配置（业务与自定义角色可由保密管理员调整；三员边界制度固定） ----------
ADMIN_ROLES = ("sec", "audit", "sys")
BUSINESS_PRESET = ("user", "data", "scene")
# 可分配菜单池：治理与系统页不进池，防止业务/自定义角色拿到管理入口
# D87 生成菜单（文转图/视频制作）入池：默认任何角色都不配（ROLE_MENUS 未含），
# 由保密管理员在「角色与权限」矩阵按角色开放——生成属受控业务能力，非全员默认
ASSIGNABLE_MENUS = ("chat", "kb", "assistant", "friends", "approval",
                    "gent2i", "genvid", "memory",       # memory=F-B 我的记忆（D98，业务功能入池）
                    "agenttasks",                        # D118 智能任务（个人工作区能力）
                    "bid",                               # D119 标书工作台（受控开关，同 D87 形态）
                    "codelab",                           # D120 代码工坊（受控开关，同 D87/D119 形态；默认全关）
                    "research")                          # D123 科研工作台（受控开关，四方蓝图第一批；默认全关）
# 运行时状态（启动时从 Settings 表恢复）
ROLE_MENU_OVERRIDES: dict = {}
CUSTOM_ROLES: dict = {}          # key -> 显示名
# 业务预设角色恒有、不进矩阵也不可关的菜单：组织与团队 / 外观 / 定时任务（在 ROLE_MENUS 默认表
# 里，但既不在可分配池、也不在矩阵行）。D129：保存矩阵写出的 override 只含「dash + 可分配项」，
# 这三项被整组丢掉——线上 user 角色保存过一次矩阵后，普通用户的「定时任务」「组织与团队」
# 就从导航里消失了。读取时合并补齐，存量配置无需迁移。
FIXED_BUSINESS_MENUS = ("org", "appearance", "sched")


def effective_menus(role: str) -> list[str]:
    if role in ADMIN_ROLES:
        return list(ROLE_MENUS.get(role, []))
    if role in ROLE_MENU_OVERRIDES:
        menus = list(ROLE_MENU_OVERRIDES[role])
    else:
        menus = list(ROLE_MENUS.get(role, ["dash"]))
    if role in BUSINESS_PRESET:
        menus += [m for m in FIXED_BUSINESS_MENUS if m not in menus]
    return menus


def role_label(role: str) -> str:
    if role in CUSTOM_ROLES:
        return "自定义 · " + CUSTOM_ROLES[role]
    return ROLE_LABELS.get(role, role)
