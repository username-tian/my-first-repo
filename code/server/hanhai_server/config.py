"""运行配置：默认本机演示，预留生产切换。"""
import os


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


_load_llm_keys()

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "hanhai.db")
JWT_SECRET = os.environ.get("HANHAI_JWT_SECRET", "")
JWT_TTL_MIN = int(os.environ.get("HANHAI_JWT_TTL_MIN", "60"))  # 涉密基线 ≤60min

# 安全基线：拒绝默认/空密钥启动。本机演示须显式设置 HANHAI_ALLOW_DEV=1 放行
# （start.bat 会自动生成随机密钥，一般无需关心）
if not JWT_SECRET or JWT_SECRET == "dev-secret-change-me":
    if os.environ.get("HANHAI_ALLOW_DEV") == "1":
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


def llm_target(model_name: str) -> tuple[str, str]:
    """解析某模型的实际调用目标：(base_url, api_key)。
    专属端点优先（D21 联网 API 模型），否则回退平台统一端点；
    key 一律经环境变量注入，永不落库/回显；
    离线基线（D39）：外联公网端点视同未配置，返回空串。"""
    e = model_entry(model_name)
    base = (e.get("base_url") or "").rstrip("/") or LLM_BASE_URL
    if not ALLOW_EXTERNAL and base and not _base_is_local(base):
        return "", ""
    key = (os.environ.get(e["api_key_env"]) if e.get("api_key_env") else "") or LLM_API_KEY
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


EMBED_DIM = 2048  # 演示用伪向量（滑窗词袋）维度：256 时哈希碰撞噪声盖过信号（千切片库实测
                  # 不相关切片也稳定 0.09 分），2048 将噪声压到 ~0.03 以下；真向量仍挂 P1（bge-m3）

# 会话与账号策略（D47b）：保密管理员可调，启动从 Settings 恢复。
# max_sessions：单账号并发登录会话上限（超出挤掉最旧并审计；0=不限制）
# D57 默认 1＝同账号单点在线互斥（新登录顶掉旧设备）——涉密基线：防账号共用无从察觉；
# 可用性优先的场景由保密管理员在「用户管理 → 会话策略」放宽到 2-10
# inactive_days：连续未活跃自动停用天数（0=关闭——演示/交付默认关，避免误伤）
SESSION_POLICY: dict = {"max_sessions": 1, "inactive_days": 0}

# 是否写入种子演示数据（离线交付/生产置 0，且不再无条件 DROP 业务表）
SEED = os.environ.get("HANHAI_SEED", "1") == "1"

# 角色 -> 可见前端模块（与 portal-design IA v5 一致；演示把三员收窄）
# 业务岗含 friends（好友共享）与 approval（作为组织组长处理内容审）
ROLE_MENUS = {
    "user":  ["dash", "chat", "kb", "assistant", "friends", "approval", "appearance", "sched", "codelab"],
    "data":  ["dash", "chat", "kb", "assistant", "friends", "approval", "appearance", "sched", "codelab"],
    "scene": ["dash", "chat", "kb", "assistant", "friends", "approval", "appearance", "sched", "codelab"],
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
ASSIGNABLE_MENUS = ("chat", "kb", "assistant", "friends", "approval")
# 运行时状态（启动时从 Settings 表恢复）
ROLE_MENU_OVERRIDES: dict = {}
CUSTOM_ROLES: dict = {}          # key -> 显示名


def effective_menus(role: str) -> list:
    if role in ADMIN_ROLES:
        return list(ROLE_MENUS.get(role, []))
    if role in ROLE_MENU_OVERRIDES:
        return list(ROLE_MENU_OVERRIDES[role])
    return list(ROLE_MENUS.get(role, ["dash"]))


def role_label(role: str) -> str:
    if role in CUSTOM_ROLES:
        return "自定义 · " + CUSTOM_ROLES[role]
    return ROLE_LABELS.get(role, role)
