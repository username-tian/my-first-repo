"""运行配置：默认本机演示，预留生产切换。"""
import os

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

EMBED_DIM = 256  # 演示用伪向量（滑窗词袋）；生产 pgvector 1024 维真模型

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
    "audit": ["audit", "approval", "screen", "appearance"],   # 审计员复核密级下调（监督职能）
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
