# -*- coding: utf-8 -*-
"""路由守卫自检（2026-12-04 打分整改 4-2）：遍历 app 的真实路由表，让「没挂守卫的接口」不可能悄悄存在，
也让既有守卫不能悄悄松掉。

每条 /api 路由必须恰落入三张清单之一：
  1. 矩阵覆盖 —— test_permission_matrix.ENDPOINTS 有一行匹配（方法 + 路径按段通配），
     该行的 200/403 逐角色断言就是行为化的守卫钉子；
  2. 公开白名单 PUBLIC —— 3 条，每条写明为什么公开；断言它们真的没有任何登录守卫
     （若日后挂了守卫，必须从白名单摘掉，白名单不许留尸）；
  3. 暂未覆盖 DEFERRED —— 每条写明理由，并钉住期望的守卫链描述（hh_client.route_guards 展开
     Depends 得到的 "current_user + menu(...)/role(...)"）：守卫被删弱 / 降级成裸登录时这里直接红。

硬断言：
  - 三张清单两两不交，并集 = 全部 /api 路由（新加路由不表态 = 测试红）；
  - 非白名单路由的守卫链必须含 current_user（require_menu / require_role / _menu_user 递归展开）；
  - DEFERRED 每条恰匹配一条真实路由（防烂行）、守卫链与登记一致；
  - 非开发模式的 /docs /redoc /openapi.json 不在 /api 前缀内，不入本表（security_headers / spa_fallback 另测）。

维护口径：新加接口优先进权限矩阵（有行为断言）；确实暂不进矩阵的，一条一行加进 DEFERRED 并写理由；
理由消失之日（补了矩阵行）就删条目——这份清单只许缩短，不许膨胀。
"""
import pytest

from hanhai_server.main import app
from hh_client import route_guards
from test_permission_matrix import ENDPOINTS

# 公开白名单：无需登录的接口，逐条写明为什么公开
PUBLIC = [
    ("POST", "/api/auth/login",
     "登录入口：未登录者获取令牌的唯一通道（口令锁定 / 分布式爆破节流 / 审计在 security 与 auth 内部处理）"),
    ("POST", "/api/auth/logout",
     "登出：幂等吊销会话登记（无凭证 / 令牌无效都返回 ok，不泄露任何信息；审计只记真实吊销）"),
    ("POST", "/api/account-requests",
     "开户申请：登录页公开提交（netip 真实来源 IP 限流落 rate_hits；审批与建号是保密管理员的 sec 域接口）"),
]

# 暂未覆盖：有守卫但权限矩阵还没有逐角色行为断言的接口。(方法, 路径, 期望守卫链, 理由)
DEFERRED = [
    # —— 知识库条目级操作（同一道 require_menu('kb')；矩阵以清单 / 建库 / 删库 / 入库 / 检索代表行钉闸门）——
    ("POST", "/api/kb/documents/batch", "current_user + menu(('kb',))", "批量入库（结构化解析同单条入库链）"),
    ("GET", "/api/kb/ingest/{job_id}", "current_user + menu(('kb',))", "入库任务进度轮询"),
    ("POST", "/api/kb/documents/{doc_id}/toword", "current_user + menu(('kb',))", "条目转 Word 导出（走导出登记）"),
    ("GET", "/api/kb/documents/{doc_id}/chunks", "current_user + menu(('kb',))", "切片预览（kb_doc_preview 留痕，test_kb_preview_audit 有行为断言）"),
    ("DELETE", "/api/kb/documents/{doc_id}", "current_user + menu(('kb',))", "条目软删（status=deleted）"),
    ("POST", "/api/kb/documents/{doc_id}/toggle", "current_user + menu(('kb',))", "条目启停"),
    ("POST", "/api/kb/documents/{doc_id}/reparse", "current_user + menu(('kb',))", "条目重新解析"),
    ("POST", "/api/kb/spaces/{kb_id}/reindex", "current_user + menu(('kb',))", "按库重建切片索引（互斥在进程内）"),
    ("GET", "/api/kb/spaces/{kb_id}/reindex", "current_user + menu(('kb',))", "重建进度轮询"),
    ("POST", "/api/kb/spaces/{kb_id}/test", "current_user + menu(('kb',))", "库内试检索"),
    ("POST", "/api/kb/export", "current_user + menu(('kb',))", "批量导出（登记制 D52）"),
    ("GET", "/api/kb/exports", "current_user + menu(('kb',))", "本人的导出记录清单"),
    # —— 对话（同一道 require_menu('chat')；矩阵以 history 代表行钉闸门）——
    ("POST", "/api/chat/stream", "current_user + menu(('chat',))", "对话主接口（行为断言在 test_chat_* 全家族）"),
    ("POST", "/api/chat/cancel", "current_user + menu(('chat',))", "取消本人在途对话"),
    ("POST", "/api/chat/todoc", "current_user + menu(('chat',))", "对话转文档"),
    ("POST", "/api/chat/toppt", "current_user + menu(('chat',))", "对话转演示"),
    ("POST", "/api/chat/skillify", "current_user + menu(('chat',))", "对话转技能草稿"),
    ("PATCH", "/api/chat/convs/{conv_id}", "current_user + menu(('chat',))", "会话重命名（本人会话）"),
    ("POST", "/api/chat/convs/{conv_id}/ctx/compress", "current_user + menu(('chat',))", "手动压缩上下文（D127）"),
    ("DELETE", "/api/chat/convs/{conv_id}/ctx", "current_user + menu(('chat',))", "撤销压缩分界（D127）"),
    ("GET", "/api/chat/search", "current_user + menu(('chat',))", "会话内搜索"),
    ("GET", "/api/chat/history/{conv_id}", "current_user + menu(('chat',))", "单个会话历史（本人会话）"),
    # —— 审计 ——
    ("GET", "/api/audit/export", "current_user + role(('audit',))", "审计导出（与 /audit/logs 同一道 require_role('audit')）"),
    # —— 组织与团队 ——
    ("POST", "/api/org/team-apply", "current_user", "入组申请：任何登录用户向公开团队提交，函数体内校验团队可见性"),
    ("PUT", "/api/org/teams/{team_id}", "current_user + role(('sec',))", "改组信息（sec；成员管理另两接口是 login+组长自校验）"),
    ("DELETE", "/api/org/teams/{team_id}", "current_user + role(('sec',))", "解散团队（sec；归属人有成员时拦截）"),
    ("POST", "/api/org/teams/{team_id}/members", "current_user", "加成员：login 后函数体内只放行组长本人"),
    ("DELETE", "/api/org/teams/{team_id}/members/{username}", "current_user", "移成员：login 后函数体内只放行组长本人"),
    ("DELETE", "/api/org/kb-grants", "current_user + role(('sec',))", "收回团队库授权（与 POST 同一道 require_role('sec')）"),
    ("POST", "/api/session/policy", "current_user + role(('sec',))", "写会话策略（与 GET 同一道 require_role('sec')）"),
    ("POST", "/api/roleperm/roles", "current_user + role(('sec',))", "新建自定义角色"),
    ("DELETE", "/api/roleperm/roles/{key}", "current_user + role(('sec',))", "删除自定义角色（有用户在用时拦截）"),
    # —— sys：模型 / 治理配置（同一道 require_role('sys')；矩阵以 llm/config、builtin-prompt 读代表）——
    ("POST", "/api/admin/wm", "current_user + role(('sys',))", "屏幕水印开关（doc_wm 同）"),
    ("POST", "/api/admin/docwm", "current_user + role(('sys',))", "产物水印三态（D139）"),
    ("POST", "/api/admin/builtin-prompt", "current_user + role(('sys',))", "写内置提示词（D146；读接口已在矩阵）"),
    ("GET", "/api/admin/kb-scope-mode", "current_user + role(('sys',))", "读选库口径（D149）"),
    ("POST", "/api/admin/kb-scope-mode", "current_user + role(('sys',))", "写选库口径"),
    ("GET", "/api/admin/docgen-settings", "current_user + role(('sys',))", "读出稿分工（D159 二）"),
    ("POST", "/api/admin/docgen-settings", "current_user + role(('sys',))", "写出稿分工"),
    ("POST", "/api/llm/config", "current_user + role(('sys',))", "写模型配置（与读同一道；模型注册表保存有单默认约束）"),
    ("POST", "/api/admin/license", "current_user + role(('sys',))", "写坐席授权（读 /api/license 已在矩阵）"),
    ("PUT", "/api/mcp/servers", "current_user + role(('sys',))", "写 MCP 白名单（D67；保存经 command_problem 校验）"),
    ("POST", "/api/llm/test_model", "current_user + role(('sys',))", "注册表条目连通性真调用"),
    ("POST", "/api/llm/test", "current_user + role(('sys',))", "临时端点连通性真调用"),
    ("GET", "/api/sys/chatstats", "current_user + role(('sys',))", "对话负载观测（D137）"),
    ("GET", "/api/sys/backups", "current_user + role(('sys',))", "备份清单（与 POST /sys/backup 同一道）"),
    ("POST", "/api/sys/sandbox-limits", "current_user + role(('sys',))", "写沙箱限额（D150）"),
    ("POST", "/api/sys/sandbox/sweep", "current_user + role(('sys',))", "立即清扫沙箱工作目录"),
    # —— 通知 / 附件 / 产物 / 本人 ——
    ("POST", "/api/notifications/read", "current_user", "标已读：只动本人通知（读接口已在矩阵）"),
    ("GET", "/api/files/{file_id}/preview", "current_user", "附件在线预览（_own_file：本人或 sec 监督并留痕）"),
    ("GET", "/api/jobs/{job_id}/preview", "current_user", "产物在线预览（同上；转换走 sbox，429 语义）"),
    ("POST", "/api/files", "current_user", "上传对话附件（上限读 + 白名单解析；读接口 /files/{id} 已在矩阵）"),
    ("POST", "/api/me/password", "current_user", "本人改口令（改密吊销旧会话，security.change_pwd）"),
    # —— 好友剩余动作（同一道 require_menu('friends')；矩阵以清单 / 发申请 / 通讯录代表）——
    ("POST", "/api/friends/requests/{rid}/accept", "current_user + menu(('friends',))", "通过好友申请（只处理发给自己的）"),
    ("POST", "/api/friends/requests/{rid}/reject", "current_user + menu(('friends',))", "拒绝好友申请"),
    ("DELETE", "/api/friends/{username}", "current_user + menu(('friends',))", "解除好友（双向撤销库共享授权）"),
    # —— 开户审批（sec 域；公开的只有 POST /api/account-requests 提交口）——
    ("GET", "/api/account-requests", "current_user + role(('sec',))", "开户申请列表"),
    ("POST", "/api/account-requests/{rid}/verdict", "current_user + role(('sec',))", "开户审批裁决（批则建号置 reset）"),
    # —— 定时任务剩余动作（同一道 require_menu('sched')；矩阵以清单 / 建任务代表）——
    ("POST", "/api/sched/{task_id}/toggle", "current_user + menu(('sched',))", "启停本人任务"),
    ("POST", "/api/sched/{task_id}/run", "current_user + menu(('sched',))", "立即执行本人任务"),
    ("DELETE", "/api/sched/{task_id}", "current_user + menu(('sched',))", "删除本人任务"),
    ("GET", "/api/sched/{task_id}/runs", "current_user + menu(('sched',))", "本人任务执行记录"),
    # —— 标书剩余动作（同一道 require_menu('bid')；矩阵以任务列表 / 详情 / 导出代表）——
    ("POST", "/api/bid/review", "current_user + menu(('bid',))", "发起审查（批处理 + 产物经 sandbox）"),
    ("POST", "/api/bid/draft", "current_user + menu(('bid',))", "发起制作（双管线 D71）"),
    # —— 助手 / 技能剩余动作（个人创建与流转同一道 require_menu('assistant')；矩阵钉创建双形态 / 上架 / 导出）——
    ("GET", "/api/agents/{aid}", "current_user + menu(('assistant', 'chat', 'sysset'))", "单条详情（提示词只给创建者；列表读已在矩阵）"),
    ("POST", "/api/agents/import", "current_user + menu(('assistant',))", "导入专家包（只解析不落库，写审计）"),
    ("POST", "/api/agents/draft", "current_user + menu(('assistant',))", "AI 起草提示词（审计动作由主线另行整改，此处只钉守卫）"),
    ("POST", "/api/agents/{aid}/update", "current_user + menu(('assistant',))", "编辑本人助手（已发布的自动下线待重审）"),
    ("DELETE", "/api/agents/{aid}", "current_user + menu(('assistant',))", "删除本人助手"),
    ("GET", "/api/agents/{aid}/shares", "current_user + menu(('assistant',))", "本人助手的共享名单"),
    ("POST", "/api/agents/{aid}/share", "current_user + menu(('assistant',))", "共享给已确认好友（只读）"),
    ("DELETE", "/api/agents/{aid}/share/{username}", "current_user + menu(('assistant',))", "撤回共享"),
    ("POST", "/api/agents/{aid}/publish", "current_user + menu(('assistant',))", "发起双审发布（与知识库同构）"),
    # —— 导航 / 记忆 / 智能任务剩余动作 ——
    ("GET", "/api/nav/sites", "current_user", "内网站点注册表全员读（写已挂 sys，矩阵有行）"),
    ("POST", "/api/memory", "current_user + menu(('memory',))", "新增记忆（router 级菜单闸门；读已在矩阵）"),
    ("PATCH", "/api/memory/{mid}", "current_user + menu(('memory',))", "改记忆（按 username 过滤）"),
    ("DELETE", "/api/memory/{mid}", "current_user + menu(('memory',))", "删记忆"),
    ("POST", "/api/memory/auto", "current_user + menu(('memory',))", "自动蒸馏开关"),
    ("POST", "/api/agent/run", "current_user + menu(('agenttasks',))", "发起长程任务（会占引擎跑模型，矩阵只钉列表 / 详情，发起行为留给 d118/d158 端到端）"),
    # —— 代码工坊 / 科研（受控开关，_menu_user 函数内闸门；矩阵各有列表代表行）——
    ("GET", "/api/codelab/sandbox", "current_user + menu_user_fn", "沙箱等级如实回报（D120/D121）"),
    ("POST", "/api/codelab/run", "current_user + menu_user_fn", "运行代码（sbox.track；隔离边界 codelab_isolation 端到端）"),
    ("GET", "/api/codelab/files", "current_user + menu_user_fn", "工作区文件树"),
    ("GET", "/api/codelab/file", "current_user + menu_user_fn", "读工作区文件（防穿越 _safe_rel）"),
    ("POST", "/api/codelab/save", "current_user + menu_user_fn", "保存工作区文件"),
    ("DELETE", "/api/codelab/file", "current_user + menu_user_fn", "删工作区文件"),
    ("DELETE", "/api/codelab/project", "current_user + menu_user_fn", "删工作区项目"),
    ("POST", "/api/codelab/import", "current_user + menu_user_fn", "导入 zip 项目（zip-slip 四重限制）"),
    ("POST", "/api/codelab/ai", "current_user + menu_user_fn", "工坊 AI 助手"),
    ("POST", "/api/research/review", "current_user + menu_user_fn", "立项 / 结题审查（D123）"),
    ("POST", "/api/research/compile", "current_user + menu_user_fn", "申报成册"),
    # —— 本人信息 ——
    ("GET", "/api/me", "current_user", "本人信息与菜单回显（登录即可；user_info 只回本人）"),
]


def _match(mpath, rpath):
    """矩阵 / 清单路径与真实路由按段比对：段数必须相等，{参数} 段两侧都当通配。"""
    ds, rs = mpath.strip("/").split("/"), rpath.strip("/").split("/")
    if len(ds) != len(rs):
        return False
    return all(a.startswith("{") or b.startswith("{") or a == b for a, b in zip(ds, rs))


GUARDS = route_guards(app)
MATRIX_PATHS = [(row[0], row[1]) for row in ENDPOINTS]


def test_every_api_route_is_accounted_for():
    """三张清单两两不交、并集覆盖全部 /api 路由；清单条目必须匹配到真实路由（防烂行）。"""
    defer_routes, defer_seen = [], set()
    for m, p, _g, _why in DEFERRED:
        hits = [(m2, p2) for m2, p2, _g2 in GUARDS if m2 == m and _match(p, p2)]
        assert len(hits) == 1, f"暂未覆盖条目 {m} {p} 应恰匹配一条真实路由，实际 {hits}"
        key = hits[0]
        assert key not in defer_seen, f"暂未覆盖条目重复登记：{key}"
        defer_seen.add(key)
        defer_routes.append(key)
    public_routes = []
    for m, p, _why in PUBLIC:
        hits = [(m2, p2) for m2, p2, _g2 in GUARDS if m2 == m and _match(p, p2)]
        assert len(hits) == 1, f"公开白名单条目 {m} {p} 应恰匹配一条真实路由，实际 {hits}"
        public_routes.append(hits[0])
    matrix_routes = [(m2, p2) for m2, p2, _g2 in GUARDS
                     if any(m1 == m2 and _match(p1, p2) for m1, p1 in MATRIX_PATHS)]
    for m, p in MATRIX_PATHS:
        assert any(m1 == m and _match(p1, p) for m1, p1, _g in GUARDS), f"矩阵行 {m} {p} 匹配不到任何真实路由"
    assert not (set(matrix_routes) & set(public_routes)), "公开白名单与矩阵重叠"
    assert not (set(matrix_routes) & set(defer_routes)), "暂未覆盖清单与矩阵重叠（补了矩阵行就删 DEFERRED 条目）"
    assert not (set(public_routes) & set(defer_routes)), "公开白名单与暂未覆盖清单重叠"
    assert set(matrix_routes) | set(public_routes) | set(defer_routes) == \
        {(m, p) for m, p, _g in GUARDS}, "有 /api 路由没进任何一张清单（新接口必须三选一表态）"


def test_no_unguarded_api_route_and_whitelist_stays_public():
    """没挂守卫的接口不可能悄悄存在：非白名单路由守卫链必须含 current_user；
    白名单路由必须真的没有登录守卫（挂了守卫就从白名单摘掉）。"""
    public = {(m, p) for m, p, _why in PUBLIC}
    for m, p, g in GUARDS:
        if (m, p) in public:
            assert g == "PUBLIC", f"白名单接口 {m} {p} 挂上了守卫（{g}）：功能变了，请把它移出白名单并进矩阵"
            continue
        assert "current_user" in g, f"{m} {p} 没有任何登录守卫（守卫链 = {g!r}）——新接口必须挂闸门或进公开白名单并写理由"


def test_deferred_entries_keep_their_guards():
    """暂未覆盖接口的守卫不能悄悄松掉：守卫链描述与登记一致（删 require_role / require_menu 即红）。"""
    for m, p, guard, _why in DEFERRED:
        actual = next(g for m2, p2, g in GUARDS if m2 == m and _match(p, p2))
        assert actual == guard, f"{m} {p} 的守卫链变了：登记 {guard!r}，实际 {actual!r}。若是有意收紧请更新本表；若是删弱请恢复守卫"


# D164 出稿子系统的七条新路由：全部进权限矩阵（矩阵行逐角色断言 200 / 403 / 400），这里再钉住守卫链本身——
# 降级成裸登录、把系统开关换到菜单闸门、把业务接口换到角色白名单，都直接红
DOCSTUDIO_GUARDS = {
    "current_user + menu(('chat',))": [
        ("GET", "/api/docstudio/templates"), ("GET", "/api/docs/{job_id}"),
        ("POST", "/api/docstudio/restyle"), ("POST", "/api/docstudio/export"), ("POST", "/api/docstudio/revise")],
    "current_user + role(('sys',))": [
        ("GET", "/api/admin/docstudio-settings"), ("POST", "/api/admin/docstudio-settings")],
}


def test_docstudio_routes_keep_their_guards_and_stay_in_the_matrix():
    """出稿子系统（D164）：五个业务接口挂对话菜单（require_menu('chat')，与 /chat/todoc 同一道闸门——三员 403），
    两个系统开关接口仅系统管理员（require_role('sys')）；七条都已在权限矩阵里有一行（行为断言在那边）。"""
    table = {(m, p): g for m, p, g in GUARDS}
    for guard, routes in DOCSTUDIO_GUARDS.items():
        for key in routes:
            assert table.get(key) == guard, f"{key} 的守卫链应为 {guard!r}，实际 {table.get(key)!r}"
            assert any(m == key[0] and _match(p, key[1]) for m, p in MATRIX_PATHS), f"{key} 应在权限矩阵 ENDPOINTS 里有一行"


@pytest.mark.parametrize(("m", "p", "why"), PUBLIC, ids=[f"{m} {p}" for m, p, _w in PUBLIC])
def test_public_endpoints_are_public_on_purpose(m, p, why):
    """白名单接口当前确实无守卫（理由 why 仅作文档；真正的断言在 test_no_unguarded_api_route）。"""
    assert why.strip(), "白名单条目必须写明公开理由"
