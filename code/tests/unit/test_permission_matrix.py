# -*- coding: utf-8 -*-
"""角色 × 接口 权限矩阵（2026-12-03）：六种角色（user / data / scene / sec / audit / sys，见 db.User.role 与
config.ROLE_MENUS）各建一个账号，对 47 个代表性接口逐格断言 200 / 403，表格驱动，一行一个 (角色, 方法, 路径, 预期)。

预期的依据写在 ENDPOINTS 每行的「闸门 + 出处」里，共四类：
  login         只挂 current_user（登录即可）                         → 六个角色都 200
  role:A,B      require_role(...)（auth.py，403「当前角色无权访问该模块」） → 名单内 200，名单外 403
  menu:A,B      require_menu(...)（auth.py，403「未开通该功能菜单」；含 router 级 dependencies）
                与函数体内自写的同款判断                                  → 角色现行菜单（cfg.effective_menus）含任一键 200，否则 403
  admin         函数体内自写的「仅管理账号」判断（u.role in ADMIN_ROLES）     → 三员 200，业务角色 403
菜单类预期一律现算 cfg.effective_menus(role)，管理账号名单现算 cfg.ADMIN_ROLES，
不把菜单表再抄一份进断言——保密员改了默认菜单，这里跟着变。

覆盖面：知识库全生命周期（清单、建库、删库、入库、检索、共享名单、共享、撤回共享、发布、撤回发布）、对话历史、
出稿样式、出稿子系统（模板清单 / 产物详情 / 换模板 / 导出 / 改内容走对话菜单，系统开关仅 sys，别人的产物 404）、
助手（清单 / 创建双形态 / 上架 / 导出）、记忆、智能任务（列表 / 详情）、定时任务、生成类能力（受控开关）、
标书 / 代码工坊 / 科研（受控开关，含任务详情与导出）、好友、通讯录、组织与团队、库授权、角色矩阵（读 / 写）、
用户管理（查 / 建 / 改 / 删 / 重置口令）、审批（查 / 裁决）、审计（查询 / 链校验）、数据大屏、模型配置 / 清单、
系统状态 / 沙箱 / 备份恢复 / 导航 / MCP / 内置提示词、通知、授权状态、产物与附件下载、技能与专家卡片。

行级覆盖（2026-12-04 打分整改 4-2）：ENDPOINTS 每行可带第 6 个元素 {角色: 期望状态码}，覆盖该行的默认预期——
用于「过了闸门但卡在业务校验」的行（如 roleperm/menus 用缺字段体让 sec 落 422，不真写矩阵配置；
sys/restore 用不存在的备份名让 sys 落 404）；没有第 6 元素的行按闸门类型现算。哪几行该补、补什么，
以 test_route_guards 的路由自检为准（每条 /api 路由必须在矩阵、公开白名单、暂未覆盖三张清单之一）。

两处口径（2026-12-03 主线定，此前是缺口）：
  - 知识库生命周期接口（social.py 的建库 / 删库 / 共享名单 / 共享 / 撤回共享 / 发布 / 撤回发布）补了 require_menu("kb")
    ——此前只挂登录校验，三员账号、被保密员关掉「知识库」菜单的账号都能经接口直接操作。矩阵里这些格子对三员用的是
    他们自己名下的库（夹具给每个角色都建了库）：拦在菜单闸门（403），不是「库不存在」（404）。
  - 库清单接口只认「知识库」菜单（此前还认 chat / bid / research / sched / org，其中 org / sched 是业务角色的恒有菜单，
    关了知识库菜单照样列得出库名）；另放行保密管理员——它没有业务菜单，但组织页给团队授权前要在这里选库。"""
import os
import secrets
import shutil
import tempfile
from types import SimpleNamespace

import pytest
from sqlalchemy import select

import hh_client
from hanhai_server import config as cfg
from hanhai_server import db, sandbox
from hanhai_server.main import app
from hh_client import ROLES, call, run, wipe_kb_rows

FRIEND, PAL = "pm_friend", "pm_pal"     # 每个角色账号各有一位「已确认好友」：FRIEND 还没共享过（共享用），PAL 已共享（撤回用）
VICTIM_DEL, VICTIM_RESET = "pm_delme", "pm_resetme"   # 删号 / 重置口令用的一次性业务账号（sec 一格真实执行，其余 403）


ENDPOINTS = [
    # (方法, 路径, 请求体（None 或 (ctx, role) → dict）, 闸门, 依据)；路径里的 {own} {pub} {pal} 按角色替换成他自己的库 / 好友
    # —— 知识库：清单与生命周期（同一道菜单闸门）——
    ("GET", "/api/kb/spaces", None, "menu:kb,roleperm",
     "routers/kb.py spaces：require_menu('kb','roleperm')——知识库菜单；roleperm 是保密管理员专有的治理菜单"
     "（组织与团队页给团队授权前要在这里选库）"),
    ("POST", "/api/kb/spaces", lambda c, r: {"name": f"矩阵库-{r}"}, "menu:kb",
     "routers/social.py kb_create：require_menu('kb')（2026-12-03 补，此前只挂登录校验）"),
    ("DELETE", "/api/kb/spaces/{own}", None, "menu:kb",
     "routers/social.py kb_delete：require_menu('kb')（库主删自己的私有库）"),
    ("GET", "/api/kb/spaces/{own}/shares", None, "menu:kb", "routers/social.py share_list：require_menu('kb')"),
    ("POST", "/api/kb/spaces/{own}/share", lambda c, r: {"username": FRIEND}, "menu:kb",
     "routers/social.py share_add：require_menu('kb')（共享给已确认好友）"),
    ("DELETE", "/api/kb/spaces/{own}/share/{pal}", None, "menu:kb",
     "routers/social.py share_del：require_menu('kb')（撤回给好友的共享）"),
    ("POST", "/api/kb/spaces/{own}/publish", lambda c, r: {"target": "global"}, "menu:kb",
     "routers/social.py kb_publish：require_menu('kb')（私有库申请全局发布 → 待保密审）"),
    ("POST", "/api/kb/spaces/{pub}/unpublish", None, "menu:kb",
     "routers/social.py kb_unpublish：require_menu('kb')（撤回自己已发布的库）"),
    # —— 知识库：条目与检索 ——
    ("GET", "/api/kb/documents", None, "menu:kb", "routers/kb.py documents：require_menu('kb')"),
    ("POST", "/api/kb/documents", lambda c, r: {"kb_id": c.own_kb[r], "title": f"矩阵文档-{r}", "content": "矩阵入库的正文。"},
     "menu:kb", "routers/kb.py add_document：require_menu('kb')（库主本人的私有库可写）"),
    ("POST", "/api/retrieval", lambda c, r: {"query": "矩阵", "top_k": 3}, "menu:kb,chat",
     "routers/kb.py retrieval：require_menu('kb','chat')"),
    # —— 对话 / 出稿 ——
    ("GET", "/api/chat/history", None, "menu:chat", "routers/chat.py history：require_menu('chat')"),
    ("GET", "/api/styles", None, "login", "routers/chat.py styles：Depends(current_user)（样式包清单，不含业务内容）"),
    # —— 出稿子系统（D164）：五个业务接口挂对话菜单（产物是在对话里出的，与 /chat/todoc 同一道闸门）。过了闸门的格子用
    #    夹具给的旧版产物（没有源）：模板清单不带 format、三个动作碰上旧版产物，都卡在业务校验落 400——行为细节在
 #    test_docstudio_api；别人的产物 404 见 test_docstudio_actions_only_reach_your_own_products。系统开关两个接口仅 sys ——
    ("GET", "/api/docstudio/templates", None, "menu:chat", {"user": 400, "data": 400, "scene": 400},
     "routers/docstudio.py docstudio_templates：require_menu('chat')（D164；不带 format 过闸门后 400）"),
    ("GET", "/api/docs/{job}", None, "menu:chat",
     "routers/docstudio.py doc_info：require_menu('chat')；本人名下的产物回详情（夹具里是旧版产物，source_kind = legacy）"),
    ("POST", "/api/docstudio/restyle", lambda c, r: {"job_id": c.job[r], "template": "zhidu"}, "menu:chat",
     {"user": 400, "data": 400, "scene": 400},
     "routers/docstudio.py doc_restyle：require_menu('chat')；旧版产物没有源，过闸门后 400（不调模型、不进沙箱）"),
    ("POST", "/api/docstudio/export", lambda c, r: {"job_id": c.job[r], "format": "pdf"}, "menu:chat",
     {"user": 400, "data": 400, "scene": 400}, "routers/docstudio.py doc_export：require_menu('chat')；旧版产物 400"),
    ("POST", "/api/docstudio/revise", lambda c, r: {"job_id": c.job[r], "feedback": "补上报销要附的单据"}, "menu:chat",
     {"user": 400, "data": 400, "scene": 400},
     "routers/docstudio.py doc_revise：require_menu('chat')；旧版产物在调用模型之前就被拒（400），不调模型"),
    ("GET", "/api/agents", None, "menu:assistant,chat,sysset",
     "routers/agents.py list：require_menu('assistant','chat','sysset')（系统管理员在系统设置里管技能）"),
    ("POST", "/api/agents", lambda c, r: {"kind": "skill", "name": f"矩阵建-{r}", "desc": "矩阵",
                                          "prompt": "矩阵技能的提示词，超过十个字。", "as_global": r == "sys"},
     "menu:assistant,sysset",
     "routers/agents.py agent_create：require_menu('assistant','sysset')；业务角色建个人技能（assistant 菜单），"
     "系统管理员只能走 as_global=true 的全局技能上架（系统设置「技能上架」卡）——sysset 闸门为上架保留"),
    ("POST", "/api/agents", lambda c, r: {"kind": "skill", "name": f"矩阵个人-{r}", "desc": "矩阵",
                                          "prompt": "矩阵技能的提示词，超过十个字。", "as_global": False},
     "menu:assistant,sysset", {"sys": 403},
     "routers/agents.py agent_create 函数体（2026-12-04 整改 5-8）：系统管理员对助手只有上架与查看——"
     "sys 带 as_global=false 走个人创建分支 → 403；此前 sysset 能建个人助手"),
    ("GET", "/api/agents/{ag}/export", None, "menu:assistant",
     "routers/agents.py agent_export：require_menu('assistant')（2026-12-04 整改 5-8：闸门去掉 sysset，"
     "系统管理员不能导出专家包——包里是提示词正文，三员不碰业务内容；只有创建者本人能导）"),
    ("POST", "/api/agents/{gag}/shelve", None, "role:sys",
     "routers/agents.py agent_shelve：require_role('sys')（全局技能上架 / 下架开关，只对 owner 为空的全局条目）"),
    ("GET", "/api/memory", None, "menu:memory", "routers/memory.py：router 级 dependencies=[require_menu('memory')]"),
    # —— 任务 ——
    ("GET", "/api/agent/tasks", None, "menu:agenttasks", "routers/agent_tasks.py：require_menu('agenttasks')"),
    ("GET", "/api/agent/tasks/{tid}", None, "menu:agenttasks",
     "routers/agent_tasks.py agent_task_one：router 级 require_menu('agenttasks')；详情只回本人任务（他人 404）"),
    ("GET", "/api/sched", None, "menu:sched", "routers/sched.py：router 级 require_menu('sched')"),
    ("POST", "/api/sched", lambda c, r: {"name": f"矩阵定时-{r}", "query": "今天有什么通知", "kb_id": c.own_kb[r],
                                          "rule": {"kind": "interval", "hours": 1}, "enabled": False},
     "menu:sched", "routers/sched.py create_task：router 级 require_menu('sched')；再校验库可见"),
    # —— 受控开关（默认任何角色都不开）——
    ("POST", "/api/gen/t2i", lambda c, r: {"prompt": "一只猫", "size": "512x512"}, "menu:gent2i",
     "routers/gen.py _submit：_need_menu 函数体内判 effective_menus 含 gent2i，否则 403（D87）"),
    ("POST", "/api/gen/vid", lambda c, r: {"prompt": "城市延时", "seconds": 2}, "menu:genvid",
     "routers/gen.py _submit：同 t2i，菜单键 genvid（2026-12-04 整改 4-2 补行；默认全关 → 六角色 403）"),
    ("GET", "/api/gen/jobs", None, "menu:gent2i,genvid",
     "routers/gen.py list_jobs：2026-12-04 整改 4-2 起同一道菜单闸门——带 kind 判 gent2i / genvid，"
     "不带 kind 须两菜单任一在册（前端只有 Gen.vue 调它；数据大屏读 screen.py 汇总不经此）"),
    ("GET", "/api/gen/jobs/{gjob}", None, "menu:gent2i,genvid",
     "routers/gen.py job_status：2026-12-04 整改 4-2 起挂菜单闸门——两菜单都不在册先 403（探不到任务存在性），"
     "有任一菜单才落资源 404，再按任务自身 kind 细判"),
    ("GET", "/api/gen/jobs/{gjob}/artifact", None, "menu:gent2i,genvid",
     "routers/gen.py job_artifact：2026-12-04 整改 4-2 起同 job_status 口径（产物下载写审计不变）"),
    ("GET", "/api/bid/tasks", None, "menu:bid", "routers/bid.py：router 级 require_menu('bid')（D119）"),
    ("GET", "/api/bid/tasks/{bt}", None, "menu:bid",
     "routers/bid.py bid_task：router 级 require_menu('bid')（任务详情只回本人；菜单默认全关，六角色 403）"),
    ("POST", "/api/bid/tasks/{bt}/export", None, "menu:bid",
     "routers/bid.py bid_export：router 级 require_menu('bid')（偏离表 / 成稿导出，只回本人任务）"),
    ("GET", "/api/codelab/runtimes", None, "menu:codelab", "routers/codelab.py _menu_user：函数体内判 codelab 菜单（D120）"),
    ("GET", "/api/research/tasks", None, "menu:research", "routers/research.py _menu_user：函数体内判 research 菜单（D123）"),
    ("GET", "/api/research/tasks/{rt}", None, "menu:research",
     "routers/research.py research_task：_menu_user 函数内闸门（任务详情只回本人；菜单默认全关，六角色 403）"),
    ("POST", "/api/research/tasks/{rt}/export", None, "menu:research",
     "routers/research.py research_export：_menu_user（意见表 / 成册导出，只回本人任务）"),
    # —— 好友 / 组织 / 授权 / 治理 ——
    ("GET", "/api/friends", None, "menu:friends",
     "routers/social.py friends：require_menu('friends')（2026-12-04 整改 5-8：通讯录面对三员与被关菜单的账号关闭；"
     "共享选人弹窗两处调用点均 try/except 回落空列表）"),
    ("GET", "/api/users/directory", None, "menu:friends",
     "routers/social.py directory：require_menu('friends')（2026-12-04 整改 5-8：加好友 / 共享选人用的通讯录检索，"
     "空查询返回空列表；三员无 friends 菜单 → 403）"),
    ("POST", "/api/friends/requests", lambda c, r: {"username": c.accounts["audit"].username}, "menu:friends",
     "routers/social.py friend_request：dependencies=[require_menu('friends')]"),
    ("GET", "/api/org/teams", None, "role:sec,user,data,scene",
     "routers/admin.py teams：require_role('sec','user','data','scene')（组织页对业务角色开放）"),
    ("POST", "/api/org/teams", lambda c, r: {"name": f"矩阵组-{secrets.token_hex(3)}", "owner": c.accounts["user"].username},
     "role:sec", "routers/admin.py team_create：require_role('sec')"),
    ("POST", "/api/org/kb-grants", lambda c, r: {"kb_id": c.global_kb, "team_id": c.team, "can_edit": False},
     "role:sec", "routers/admin.py grant_add：require_role('sec')（授权即监督；私有个人库不得授权，见 test_kb_visibility）"),
    ("GET", "/api/roleperm/matrix", None, "role:sec", "routers/admin.py matrix：require_role('sec')"),
    ("POST", "/api/roleperm/menus", lambda c, r: {"role": "user"}, "role:sec", {"sec": 422},
     "routers/admin.py set_menus：require_role('sec')；用缺 menus 字段的请求体——FastAPI 先解依赖后验体，"
     "sec 过闸门落 422（不真写矩阵配置污染进程内 ROLE_MENU_OVERRIDES），其余角色闸门 403"),
    ("GET", "/api/session/policy", None, "role:sec", "routers/admin.py session_policy_get：require_role('sec')"),
    ("GET", "/api/admin/users", None, "role:sec", "routers/admin.py users：require_role('sec')"),
    ("POST", "/api/admin/users", lambda c, r: {"username": f"pm_{secrets.token_hex(4)}", "display_name": "矩阵建号",
                                               "role": "user", "password": secrets.token_urlsafe(10) + "1"},
     "role:sec", "routers/admin.py user_create：require_role('sec')"),
    ("POST", "/api/admin/users/patch", lambda c, r: {"username": FRIEND}, "role:sec",
     "routers/admin.py user_patch：require_role('sec')（不带 active/role 字段 = 无变更的空操作，只验闸门与目标合法性）"),
    ("DELETE", "/api/admin/users/{victim}", None, "role:sec",
     "routers/admin.py user_delete：require_role('sec')（删号即回收；sec 一格对一次性业务账号真实执行，其余角色闸门 403）"),
    ("POST", "/api/admin/users/reset_pwd", lambda c, r: {"username": VICTIM_RESET,
                                                         "new_password": secrets.token_urlsafe(10) + "1"},
     "role:sec", "routers/admin.py user_reset_pwd：require_role('sec')（重置后账号置 reset，须先改口令；"
     "口令是随机串，不是可用凭据字面量）"),
    ("GET", "/api/approvals", None, "login", "routers/admin.py list_approvals：Depends(current_user)（只回轮到本人处理的单）"),
    ("POST", "/api/approvals/verdict", lambda c, r: {"id": c.appr[r], "approve": True}, "login",
     "routers/admin.py verdict：Depends(current_user)；函数体内只放行 assignee（按用户 / 按角色）且禁止自审自批——"
     "夹具给每个角色一张 assignee=role:<角色> 的待办单（申请人另有其人），各自裁决自己的 → 200"),
    # —— 审计 / 大屏 ——
    ("GET", "/api/audit/logs", None, "role:audit", "routers/audit.py：require_role('audit')"),
    ("GET", "/api/audit/verify", None, "role:audit", "routers/audit.py：require_role('audit')"),
    ("GET", "/api/screen/metrics", None, "admin",
     "routers/screen.py metrics：函数体内判 u.role in screen.ADMIN_ROLES（403「数据大屏为治理视角，仅管理账号可见」，D17）"),
    # —— 系统设置 / 模型 ——
    ("GET", "/api/llm/config", None, "role:sys", "routers/admin.py：require_role('sys')"),
    ("GET", "/api/sys/status", None, "role:sys", "routers/admin.py sys_status：require_role('sys')"),
    ("POST", "/api/sys/backup", None, "role:sys",
     "routers/admin.py sys_backup：require_role('sys')（临时 SQLite 上做在线一致性备份，文件落临时库目录）"),
    ("POST", "/api/sys/restore", lambda c, r: {"file": "矩阵不存在的备份.db"}, "role:sys", {"sys": 404},
     "routers/admin.py sys_restore：require_role('sys')；备份名不存在 → 过闸门后 404（真实恢复只在重启窗执行，不在此触发）"),
    ("GET", "/api/sys/sandbox", None, "role:sys", "routers/sbox.py：require_role('sys')"),
    ("PUT", "/api/nav/sites", lambda c, r: {"sites": []}, "role:sys", "routers/nav.py set_sites：require_role('sys')"),
    ("GET", "/api/mcp/servers", None, "role:sys", "routers/admin.py：require_role('sys')"),
    ("GET", "/api/admin/builtin-prompt", None, "role:sys", "routers/admin.py：require_role('sys')（D146）"),
    ("GET", "/api/admin/docstudio-settings", None, "role:sys",
     "routers/docstudio.py docstudio_settings_get：require_role('sys')（D164 新出稿开关，默认关）"),
    ("POST", "/api/admin/docstudio-settings", lambda c, r: {"enabled": False}, "role:sys",
     "routers/docstudio.py docstudio_settings_set：require_role('sys')（写开关并审计 docstudio_settings_set；这里写回默认的关）"),
    ("GET", "/api/llm/models", None, "login", "routers/admin.py：Depends(current_user)（按人过滤后的模型清单）"),
    ("GET", "/api/license", None, "admin",
     "routers/admin.py license_status：函数体内判 u.role in config.ADMIN_ROLES（403「授权状态仅三员可见」，D97）"),
    # —— 全员工具类 ——
    ("GET", "/api/jobs/{job}/artifact", None, "login",
     "sandbox.py download：Depends(current_user)（产物下载；夹具给每角色一个 done 状态带真实产物文件的任务，本人 200）"),
    ("GET", "/api/files/{file}", None, "login",
     "sandbox.py download_file：Depends(current_user)（附件原件回取；夹具给每角色一条带真实文件的登记，本人 200）"),
    ("GET", "/api/skills", None, "login", "skills.py：Depends(current_user)"),
    ("GET", "/api/experts", None, "login", "experts.py：Depends(current_user)（卡片不含提示词）"),
    ("GET", "/api/notifications", None, "login", "routers/admin.py：Depends(current_user)（只回本人的通知）"),
    ("GET", "/api/sandbox/usage", None, "login", "routers/sbox.py：Depends(current_user)（不含用户名）"),
]


def expected(gate, role, overrides=None):
    """按闸门类型与角色现算预期状态码；行级 overrides（第 6 元素）优先——
    用于「过了闸门但卡在业务校验」的行（见模块头注释）。"""
    if overrides and role in overrides:
        return overrides[role]
    kind, _, arg = gate.partition(":")
    if kind == "login":
        return 200
    if kind == "role":
        return 200 if role in arg.split(",") else 403
    if kind == "admin":
        return 200 if role in cfg.ADMIN_ROLES else 403
    if kind == "menu":
        return 200 if set(arg.split(",")) & set(cfg.effective_menus(role)) else 403
    raise AssertionError(f"未知的闸门类型 {gate!r}")


ROWS = [(role, i) for i in range(len(ENDPOINTS)) for role in ROLES]


@pytest.fixture
def ctx(clean_db, monkeypatch):
    """六角色账号（每人：一个私有库、一个已发布的库、两位已确认好友（一位已有共享）、
    一个自建技能、一条智能任务、一个带真实产物文件的出稿任务、一条带真实文件的附件登记、
    一张 assignee=role:<角色> 的待办审批单）+ 一个全局公开库 + 一支团队 + 一条全局技能
    + 删号 / 重置口令用的两个一次性业务账号。开头结尾各清一次。"""
    wipe_kb_rows()
    accounts = run(hh_client.seed_users("pm"))
    run(hh_client.seed_accounts([(FRIEND, "user"), (PAL, "user"),
                                 (VICTIM_DEL, "user"), (VICTIM_RESET, "user")]))
    tmpdir = tempfile.mkdtemp(prefix="hh_perm_")
    # D164：出稿子系统的产物详情与三个动作会按任务号去找「源」与旧规格（uploads/sources、uploads/specs）。指到临时目录——
    # 夹具的任务号很小，不指的话会去线上真实的 uploads 里找同号文件（还顺手在那里建目录），线上的源一存在这几行就不确定了
    monkeypatch.setattr(sandbox, "SOURCE_DIR", os.path.join(tmpdir, "sources"))
    monkeypatch.setattr(sandbox, "SPEC_DIR", os.path.join(tmpdir, "specs"))

    def _tmpfile(name):
        p = f"{tmpdir}/{name}"
        with open(p, "w", encoding="utf-8") as f:
            f.write("矩阵下载用的占位内容\n")
        return p

    async def seed():
        async with db.async_session() as s:
            own, pub, ag, tid_t, job, file, appr = {}, {}, {}, {}, {}, {}, {}
            for role in ROLES:
                me = accounts[role].username
                k = db.KbSpace(name=f"私有库-{role}", scope="personal", owner=me, pub_status="private", embed_model="")
                g = db.KbSpace(name=f"已发布库-{role}", scope="global", owner=me, pub_status="published", embed_model="")
                s.add(k)
                s.add(g)
                await s.flush()
                own[role], pub[role] = k.id, g.id
                for pal in (FRIEND, PAL):
                    s.add(db.Friendship(requester=me, addressee=pal, status="accepted", ts="t"))
                s.add(db.KbShare(kb_id=k.id, to_user=PAL, granted_by=me, ts="t"))
                a = db.Agent(kind="skill", name=f"矩阵技能-{role}", prompt="矩阵技能的提示词，超过十个字。",
                             owner=me, ts="t")
                s.add(a)
                at = db.AgentTask(username=me, goal="矩阵目标", status="done")
                s.add(at)
                dj = db.DocJob(job_type="chatdoc", input_name=f"矩阵产物-{role}.txt", status="done",
                               owner=me, artifact=_tmpfile(f"job_{role}.txt"), created_at="t")
                s.add(dj)
                fu = db.FileUpload(owner=me, filename=f"矩阵附件-{role}.txt",
                                   path=_tmpfile(f"file_{role}.txt"), size=30, ts="t")
                s.add(fu)
                ap = db.Approval(kind="matrix_probe", obj=f"矩阵待办-{role}", applicant=FRIEND,
                                 note="", ts="t", stage=2, assignee=f"role:{role}", status="pending")
                s.add(ap)
                await s.flush()
                ag[role], tid_t[role] = a.id, at.id
                job[role], file[role], appr[role] = dj.id, fu.id, ap.id
            gag = db.Agent(kind="skill", name="矩阵全局技能", prompt="全局技能的提示词，超过十个字。",
                           owner="", pub_status="published", ts="t")
            g = db.KbSpace(name="矩阵用的全局库", scope="global", owner="", pub_status="published", embed_model="")
            t = db.Team(name="矩阵测试组", owner=accounts["user"].username)
            s.add(gag)
            s.add(g)
            s.add(t)
            await s.flush()
            gid, gtid = g.id, gag.id
            teamid = t.id
            await s.commit()
            return own, pub, gid, teamid, ag, gtid, tid_t, job, file, appr
    own, pub, gid, tid, ag, gag, tid_t, job, file, appr = run(seed())
    try:
        yield SimpleNamespace(app=app, accounts=accounts, own_kb=own, pub_kb=pub, global_kb=gid, team=tid,
                              ag=ag, gag=gag, task=tid_t, job=job, file=file, appr=appr)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        wipe_kb_rows()
        run(_drop_setting("nav_sites"))
        run(_drop_setting("docstudio_enabled"))     # POST /api/admin/docstudio-settings 那一格写过的开关


async def _drop_setting(key):
    async with db.async_session() as s:
        row = await s.get(db.Setting, key)
        if row is not None:
            await s.delete(row)
            await s.commit()


def _row_id(role, i):
    m, path, _b, _g, _why = ENDPOINTS[i][:5]
    dup = sum(1 for j in range(i) if ENDPOINTS[j][:2] == (m, path))   # 同一接口两行（POST /api/agents 双形态）时加序号
    return f"{role}-{m}-{path}" + (f"#{dup + 1}" if dup else "")


def _go(ctx, role, method, path, body):
    path = path.format(own=ctx.own_kb[role], pub=ctx.pub_kb[role], pal=PAL, victim=VICTIM_DEL,
                       ag=ctx.ag[role], gag=ctx.gag, tid=ctx.task[role],
                       bt=0, rt=0, gjob=0, job=ctx.job[role], file=ctx.file[role], appr=ctx.appr[role])
    return call(ctx.app, method, path, ctx.accounts[role].token,
                json_body=body(ctx, role) if callable(body) else body)


@pytest.mark.parametrize(("role", "i"), ROWS, ids=[_row_id(r, i) for r, i in ROWS])
def test_permission_matrix(ctx, role, i):
    row = ENDPOINTS[i]
    method, path, body, gate = row[:4]
    if len(row) > 5:                       # 6 元素行：(方法, 路径, 请求体, 闸门, {角色: 覆盖}, 依据)
        overrides, basis = row[4], row[5]
    else:
        overrides, basis = None, row[4]
    r = _go(ctx, role, method, path, body)
    want = expected(gate, role, overrides)
    if r.status != want:
        menus = cfg.effective_menus(role)
        raise AssertionError(f"{role} {method} {path}：预期 {want}，实际 {r.status}。依据：{basis}；"
                             f"{role} 的现行菜单 = {menus}；响应：{r.text[:300]}")
    if want == 200:
        assert "text/html" not in r.headers.get("content-type", ""), f"{method} {path} 200 但回的是页面不是接口数据"


def test_matrix_covers_six_roles_and_the_representative_interfaces(ctx):
    """自检：矩阵别被改空——六种角色、至少 60 个接口，四类闸门都有代表；知识库生命周期七个接口、
    打分整改 4-2 点名的用户管理 / 审批裁决 / 备份恢复 / 角色菜单 / 产物与附件下载都在表里。"""
    from hanhai_server.routers import screen
    assert len({r for r, _i in ROWS}) == 6 and len(ENDPOINTS) >= 60
    kinds = {g.partition(":")[0] for row in ENDPOINTS for g in [row[3]]}
    assert kinds == {"login", "role", "menu", "admin"}, kinds
    paths = {(row[0], row[1]) for row in ENDPOINTS}
    assert {("POST", "/api/kb/spaces"), ("DELETE", "/api/kb/spaces/{own}"), ("POST", "/api/kb/spaces/{own}/share"),
            ("DELETE", "/api/kb/spaces/{own}/share/{pal}"), ("POST", "/api/kb/spaces/{own}/publish"),
            ("POST", "/api/kb/spaces/{pub}/unpublish")} <= paths
    # 2026-12-04 打分整改 4-2 点名的接口族：用户管理（改/删/重置）、审批裁决、备份恢复、角色菜单（写）、产物与附件下载
    assert {("POST", "/api/admin/users/patch"), ("DELETE", "/api/admin/users/{victim}"),
            ("POST", "/api/admin/users/reset_pwd"), ("POST", "/api/approvals/verdict"),
            ("POST", "/api/sys/backup"), ("POST", "/api/sys/restore"), ("POST", "/api/roleperm/menus"),
            ("GET", "/api/jobs/{job}/artifact"), ("GET", "/api/files/{file}"),
            ("GET", "/api/agent/tasks/{tid}"), ("GET", "/api/bid/tasks/{bt}"),
            ("POST", "/api/bid/tasks/{bt}/export"), ("GET", "/api/research/tasks/{rt}"),
            ("POST", "/api/research/tasks/{rt}/export")} <= paths
    # 「仅管理账号」的依据：数据大屏自带一份 ADMIN_ROLES，必须与 config 的一致（分叉了 admin 类预期就不成立）
    assert tuple(screen.ADMIN_ROLES) == tuple(cfg.ADMIN_ROLES) == ("sec", "audit", "sys")
    # 未登录一律 401
    assert call(ctx.app, "GET", "/api/kb/spaces", None).status == 401
    assert call(ctx.app, "GET", "/api/sys/status", None).status == 401
    assert call(ctx.app, "GET", "/api/me", None).status == 401
    assert call(ctx.app, "GET", "/api/docstudio/templates", None).status == 401       # D164：出稿子系统的两类接口同样要登录
    assert call(ctx.app, "GET", "/api/admin/docstudio-settings", None).status == 401


def test_controlled_switches_open_only_after_the_sec_grants_the_menu(ctx, monkeypatch):
    """受控开关（代码工坊 / 标书 / 科研 / 文转图）默认全关；保密员给 user 角色开放后立刻放行，别的角色照旧。"""
    user = ctx.accounts["user"].token
    data = ctx.accounts["data"].token
    gates = [("GET", "/api/codelab/runtimes"), ("GET", "/api/bid/tasks"), ("GET", "/api/research/tasks")]
    for m, p in gates:
        assert call(ctx.app, m, p, user).status == 403, f"默认应关：{p}"
    monkeypatch.setattr(cfg, "ROLE_MENU_OVERRIDES",
                        {"user": ["dash", "codelab", "bid", "research", "gent2i", "genvid"]})
    for m, p in gates:
        assert call(ctx.app, m, p, user).status == 200, f"开放后应放行：{p}"
        assert call(ctx.app, m, p, data).status == 403, f"没给 data 开放：{p}"
    r = call(ctx.app, "POST", "/api/gen/t2i", user, json_body={"prompt": "一只猫", "size": "512x512"})
    assert r.status == 400 and "图像生成" in r.json["detail"], r.text        # 过了菜单闸门，卡在没登记图像生成端点
    # 生成类列表 / 详情 / 产物同一道菜单（2026-12-04 整改 4-2）：开放后放行本人，未开放的角色照旧 403；
    # 详情按任务自身 kind 判菜单——闸门过了才轮到「任务不存在」404
    assert call(ctx.app, "GET", "/api/gen/jobs", user).status == 200
    assert call(ctx.app, "GET", "/api/gen/jobs", data).status == 403
    assert call(ctx.app, "GET", "/api/gen/jobs/0", user).status == 404
    assert call(ctx.app, "GET", "/api/gen/jobs/0/artifact", user).status == 404
    assert call(ctx.app, "GET", "/api/gen/jobs/0", data).status == 403
    assert call(ctx.app, "GET", "/api/gen/jobs/0/artifact", data).status == 403
    r = call(ctx.app, "POST", "/api/gen/vid", user, json_body={"prompt": "城市延时", "seconds": 2})
    assert r.status == 400 and "视频生成" in r.json["detail"], r.text   # 过了 genvid 闸门，卡在没登记视频端点


def test_menu_gate_follows_the_sec_s_matrix_when_menus_are_taken_away(ctx, monkeypatch):
    """保密员把 user 角色的对话 / 知识库菜单关掉：库清单与整个生命周期、条目、检索、对话、助手跟着 403——
    库是自己名下的也一样（拦在菜单闸门）；恒有菜单（组织 / 外观 / 定时任务）关不掉；按角色放行的接口不受菜单影响。"""
    user = ctx.accounts["user"].token
    monkeypatch.setattr(cfg, "ROLE_MENU_OVERRIDES", {"user": ["dash"]})
    assert cfg.effective_menus("user") == ["dash", "org", "appearance", "sched"]
    own = ctx.own_kb["user"]
    closed = [("GET", "/api/kb/spaces", None), ("POST", "/api/kb/spaces", {"name": "关了菜单还想建"}),
              ("DELETE", f"/api/kb/spaces/{own}", None), ("GET", f"/api/kb/spaces/{own}/shares", None),
              ("POST", f"/api/kb/spaces/{own}/share", {"username": FRIEND}),
              ("DELETE", f"/api/kb/spaces/{own}/share/{PAL}", None),
              ("POST", f"/api/kb/spaces/{own}/publish", {"target": "global"}), ("POST", f"/api/kb/spaces/{own}/unpublish", None),
              ("GET", "/api/kb/documents", None), ("POST", "/api/retrieval", {"query": "矩阵", "top_k": 3}),
              ("GET", "/api/chat/history", None), ("GET", "/api/agents", None), ("GET", "/api/memory", None),
              ("GET", "/api/agent/tasks", None)]
    for m, p, body in closed:
        assert call(ctx.app, m, p, user, json_body=body).status == 403, f"关了知识库 / 对话菜单后应 403：{m} {p}"
    assert call(ctx.app, "GET", "/api/sched", user).status == 200                      # 定时任务：业务预设角色的恒有菜单
    assert call(ctx.app, "GET", "/api/org/teams", user).status == 200                  # 按 require_role 放行，不看菜单

    async def state():
        async with db.async_session() as s:
            kb = await s.get(db.KbSpace, own)
            mine = [n for (n,) in (await s.execute(
                select(db.KbSpace.name).where(db.KbSpace.owner == ctx.accounts["user"].username))).all()]
            return kb.pub_status, kb.scope, sorted(mine)
    # 对照：闸门在函数体之前——刚才的删库 / 发布 / 建库一下都没执行
    assert run(state()) == ("private", "personal", ["已发布库-user", "私有库-user"])


def test_library_list_needs_the_kb_menu_except_for_the_sec_who_grants_teams(ctx, monkeypatch):
    """库清单 2026-12-03 起只认「知识库」菜单：对话、定时任务、标书、科研菜单都打不开它（此前 org / sched 是恒有菜单，
    关了知识库菜单照样列得出库名）；保密管理员例外——组织页给团队授权前要选库；审计员、系统管理员照旧 403。"""
    user = ctx.accounts["user"].token
    monkeypatch.setattr(cfg, "ROLE_MENU_OVERRIDES", {"user": ["dash", "chat", "bid", "research"]})
    assert "kb" not in cfg.effective_menus("user") and "org" in cfg.effective_menus("user")
    assert call(ctx.app, "GET", "/api/kb/spaces", user).status == 403, "没有知识库菜单就不该列出库"
    monkeypatch.setattr(cfg, "ROLE_MENU_OVERRIDES", {"user": ["dash", "kb"]})
    assert call(ctx.app, "GET", "/api/kb/spaces", user).status == 200
    assert call(ctx.app, "GET", "/api/kb/spaces", ctx.accounts["sec"].token).status == 200      # 组织页授权选库
    assert call(ctx.app, "GET", "/api/kb/documents", ctx.accounts["sec"].token).status == 403   # 但保密员读不了内容
    for who in ("audit", "sys"):
        assert call(ctx.app, "GET", "/api/kb/spaces", ctx.accounts[who].token).status == 403, who


def test_custom_role_gets_exactly_its_menus_and_no_admin_surfaces(ctx, monkeypatch):
    """自定义角色（保密员经角色矩阵建）：菜单类闸门按它的菜单放行；按角色白名单放行的接口与全部治理面都进不去。"""
    monkeypatch.setitem(cfg.CUSTOM_ROLES, "viewer", "只读访客")
    monkeypatch.setitem(cfg.ROLE_MENU_OVERRIDES, "viewer", ["chat", "kb"])
    tok = run(hh_client.seed_accounts([("pm_viewer", "viewer")]))["pm_viewer"].token
    assert cfg.effective_menus("viewer") == ["chat", "kb"]
    assert call(ctx.app, "GET", "/api/kb/spaces", tok).status == 200
    assert call(ctx.app, "POST", "/api/retrieval", tok, json_body={"query": "矩阵", "top_k": 3}).status == 200
    assert call(ctx.app, "GET", "/api/chat/history", tok).status == 200
    for m, p in (("GET", "/api/org/teams"), ("GET", "/api/admin/users"), ("GET", "/api/roleperm/matrix"),
                 ("GET", "/api/audit/logs"), ("GET", "/api/screen/metrics"), ("GET", "/api/sys/status"),
                 ("GET", "/api/sched"), ("GET", "/api/codelab/runtimes")):
        assert call(ctx.app, m, p, tok).status == 403, f"自定义角色不该进得去：{p}"


def test_docstudio_actions_only_reach_your_own_products(ctx):
    """出稿子系统（D164）的产物详情与三个动作只认产物所有者：别人的产物一律 404，响应与「不存在」逐字相同——
    不泄露存在性。本人的旧版产物（没有源）过得了所有权检查、卡在业务校验（400），说明 404 确实发生在所有权这一步。
    保密管理员没有对话菜单，先被闸门拦下（403），连存在性都探不到——它的监督通道是 /api/jobs/{id}/artifact
    （矩阵另有行），不在这几个接口上。被拒的请求不建任务、不落审计。"""
    user, sec = ctx.accounts["user"].token, ctx.accounts["sec"].token
    mine, theirs, ghost = ctx.job["user"], ctx.job["data"], 987654321
    calls = [("GET", "/api/docs/{j}", None),
             ("POST", "/api/docstudio/restyle", {"job_id": 0, "template": "zhidu"}),
             ("POST", "/api/docstudio/export", {"job_id": 0, "format": "pdf"}),
             ("POST", "/api/docstudio/revise", {"job_id": 0, "feedback": "补上报销要附的单据"})]

    def go(token, jid, method, path, body):
        return call(ctx.app, method, path.format(j=jid), token, json_body={**body, "job_id": jid} if body else None)

    for method, path, body in calls:
        foreign, missing = go(user, theirs, method, path, body), go(user, ghost, method, path, body)
        assert foreign.status == 404 and missing.status == 404, (method, path, foreign.text, missing.text)
        assert foreign.json == missing.json == {"detail": "产物不存在"}, (method, path, foreign.text)
        own = go(user, mine, method, path, body)                 # 本人：详情照回（旧版产物 source_kind = legacy）；动作 400
        assert own.status == (200 if method == "GET" else 400), (method, path, own.text)
        assert go(sec, mine, method, path, body).status == 403, (method, path)   # 保密员：没有对话菜单，闸门先拦
    assert go(user, mine, "GET", "/api/docs/{j}", None).json["source_kind"] == "legacy"

    def state():
        async def go_():
            async with db.async_session() as s:
                acts = [r.action for r in (await s.execute(select(db.AuditLog))).scalars().all()
                        if str(r.action).startswith("doc_")]
                jobs = [j.id for j in (await s.execute(select(db.DocJob))).scalars().all()]
                return acts, jobs
        return run(go_())
    acts, jobs = state()
    assert acts == [] and len(jobs) == len(ROLES), (acts, jobs)     # 被拒的请求：不落审计、不建任务（夹具的六条产物任务原样）
