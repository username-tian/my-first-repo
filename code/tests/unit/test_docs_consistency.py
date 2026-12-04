# -*- coding: utf-8 -*-
"""文档与代码一致性（2026-12-03）：把「文档说了、代码就得是」的几条固化成单测。

背景：评审抽查发现 README 写口令哈希 12 万次（代码 D130 起是 60 万）、还在介绍 0.9.44 就下线的能力面板、
决策记录停在 D129（已到 D159）。文档漂移没有护栏就一定会再发生——这里守六件事，每条失败信息都写清
「文档哪一行说了什么 / 代码现在是什么」：

  a) 版本号：main.APP_VERSION == portal/package.json 的 version == CHANGELOG 最上面一个版本号
     （admin.py /sys/status 里的字面量若还在，也一并核对）；
  b) 口令哈希迭代数：README / SECURITY / business-logic / 模块说明里声明的 PBKDF2 迭代数 == security._ITER，
     且 hash_pwd 实际产出的哈希串里就是这个数；
  c) 样式包：文档里点名的样式包 id 都在 styles.STYLE_PACKS 里，「N 套内置包（甲 / 乙 / …）」的 N 与名单
     都和注册表一致（「N 套内置皮肤」另对 portal/src/theme.js 的 SKINS）；
  d) 接口路径：文档里点名的 /api/... 路径都能在应用真实路由表里找到（按段前缀匹配，参数段当通配）；
  e) 模块地图：docs/模块说明.md 三张表里点名的文件 / 目录都存在；后端目录下的模块都写进了后端表；
  f) 数字类声明：README / 模块说明里的几个具体数字（锁定次数与时长、token 时长、附件上限、PG 版本、
     运行 uid、技能与专家个数）与代码常量逐一对表；README 文档索引里的链接都指向存在的文件。
  g) 安全口径（2026-12-04 纠偏）：三处部署文档都写明加反代必须配 HANHAI_TRUSTED_PROXY；「审计链查不出的
     三类」在 README / SECURITY / 模块说明 / audit.py 是同一份清单；SECURITY「已知边界」含 SQLite 恢复备份
     与开发模式签名密钥两条；MCP 条写明无隔离边界与脚本参数白名单；README 三员表述带监督通道例外。

文档改了口径而代码没跟上（或反过来）时，这里红——先分清哪边是真值（decisions.md > CHANGELOG > README），
再改另一边，不要为了让这条测试变绿去改断言里的数字。"""
import json
import pathlib
import re

import pytest

from hh_client import iter_routes, path_matches

ROOT = pathlib.Path(__file__).resolve().parents[3]          # code/tests/unit → 仓库根


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def lines(rel):
    return read(rel).splitlines()


# ---------- a) 版本号 ----------
def _changelog_versions():
    """CHANGELOG 里按出现顺序的二级标题版本列表（跳过 Unreleased）。"""
    heads = re.findall(r"^##\s*\[([^\]]+)\]", read("CHANGELOG.md"), flags=re.M)
    return [h for h in heads if h.lower() != "unreleased"]


def test_version_is_identical_in_changelog_main_and_portal():
    from hanhai_server.main import APP_VERSION
    pkg = json.loads(read("code/portal/package.json"))["version"]
    cl = _changelog_versions()
    assert cl, "CHANGELOG.md 里没有「## [x.y.z]」形式的版本标题"
    top = cl[0]
    # admin.py /sys/status 里若还写着版本字面量（而不是引用 APP_VERSION），也必须一致
    admin_literals = re.findall(r'"version":\s*"(\d+\.\d+\.\d+)"', read("code/server/hanhai_server/routers/admin.py"))
    places = {"CHANGELOG.md 最上面一个版本号": top, "main.APP_VERSION": APP_VERSION,
              "portal/package.json 的 version": pkg}
    for i, lit in enumerate(admin_literals):
        places[f"routers/admin.py 第 {i + 1} 处 \"version\" 字面量"] = lit
    if len(set(places.values())) != 1:
        raise AssertionError("版本号没有对齐（升版本时三处一起改，见 docs/开发规范.md §6）：\n  " +
                             "\n  ".join(f"{k} = {v}" for k, v in places.items()))
    # CHANGELOG 的版本号应递增（最上面最大）：防止新条目插错位置
    def key(v):
        return tuple(int(x) for x in v.split("."))
    assert all(key(a) >= key(b) for a, b in zip(cl, cl[1:])), f"CHANGELOG 版本标题不是自上而下递减的：{cl[:6]}…"


# ---------- b) 口令哈希迭代数 ----------
_PWD_DOCS = ("README.md", "SECURITY.md", "docs/business-logic.md", "docs/模块说明.md")


def _pbkdf2_claims(text):
    """文档里声明的 PBKDF2 迭代数（整数）——两种写法：「60 万次迭代」「PBKDF2(600k」。"""
    out = []
    for m in re.finditer(r"PBKDF2", text):
        seg = text[m.start():m.start() + 90]               # 只看提到 PBKDF2 之后的一小段
        out += [int(float(n) * 10000) for n in re.findall(r"(\d+(?:\.\d+)?)\s*万次", seg)]
        out += [int(float(n) * 1000) for n in re.findall(r"(\d+(?:\.\d+)?)k(?![A-Za-z])", seg)]
    return out


@pytest.mark.parametrize("rel", _PWD_DOCS)
def test_pbkdf2_iteration_count_in_docs_equals_code(rel):
    from hanhai_server import security
    claims = _pbkdf2_claims(read(rel))
    assert claims, (f"{rel} 里找不到口令哈希迭代数的声明（写法：「60 万次迭代」或「PBKDF2(600k）」）——"
                    "安全基线文档必须写明强度；若是有意删掉这句，请同步把它从本用例的文档清单里移除")
    bad = [c for c in claims if c != security._ITER]
    assert not bad, (f"{rel} 声明的 PBKDF2 迭代数 {claims} 与代码 security._ITER = {security._ITER} 不一致"
                     f"（不一致的：{bad}）。D130 起代码是 60 万次；改文档，不要改代码常量来迁就旧文档")


def test_hash_pwd_uses_the_documented_iteration_count():
    """代码行为本身：hash_pwd 产出的哈希串里带的就是 _ITER，needs_rehash 认得旧强度的哈希。"""
    import secrets

    from hanhai_server import security
    stored = security.hash_pwd(secrets.token_urlsafe(12))
    scheme, it, salt, dk = stored.split("$")
    assert scheme == "pbkdf2" and int(it) == security._ITER, ("pbkdf2", security._ITER)
    assert security.needs_rehash(stored) is False
    assert security.needs_rehash(f"pbkdf2${security._ITER // 5}${salt}${dk}") is True   # 旧强度 → 要重哈希


# ---------- c) 样式包 / 皮肤 ----------
_CN = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_num(word):
    return int(word) if word.isdigit() else _CN[word]


def _skin_count():
    t = read("code/portal/src/theme.js")
    i, j = t.index("export const SKINS"), t.index("]", t.index("export const SKINS"))
    return len(re.findall(r"\{\s*id:", t[i:j]))


_ID = re.compile(r"(?<![A-Za-z0-9_-])([a-z]+-[a-z]+)(?![A-Za-z0-9_-])")
_PACK_LINE = re.compile(r"样式包|版式包|内置包|STYLE_PACKS")
_PACK_COUNT = re.compile(r"([0-9一二三四五六七八九十两]+)\s*套(?:内置|样式|版式)?包[（(]([^（）()]+)[）)]")


def test_style_pack_ids_and_counts_named_in_docs_match_registry():
    from hanhai_server.styles import STYLE_PACKS
    names = {v["name"] for v in STYLE_PACKS.values()}
    problems, checked = [], 0
    for rel in ("README.md", "docs/模块说明.md", "docs/开发规范.md", "docs/business-logic.md", "docs/architecture.md"):
        for n, line in enumerate(lines(rel), 1):
            if not _PACK_LINE.search(line):
                continue
            checked += 1
            for tok in _ID.findall("`" + "`".join(re.findall(r"`([^`]+)`", line)) + "`"):
                if tok in STYLE_PACKS or ("不在" in line and "包" in line):
                    continue                                  # 在注册表里；或文档明说了它「不在 styles.py 的包里」
                problems.append(f"{rel}:{n} 点名的样式包 id「{tok}」不在 styles.STYLE_PACKS 里（现有 id：{sorted(STYLE_PACKS)}）")
            m = _PACK_COUNT.search(line)
            if m:
                cnt, listed = _cn_num(m.group(1)), [s.strip() for s in re.split(r"[/／、]", m.group(2)) if s.strip()]
                if cnt != len(STYLE_PACKS):
                    problems.append(f"{rel}:{n} 写「{m.group(1)}套内置包」，代码 styles.STYLE_PACKS 里有 {len(STYLE_PACKS)} 套")
                if set(listed) != names:
                    problems.append(f"{rel}:{n} 列的包名 {listed} 与注册表的包名 {sorted(names)} 对不上")
    assert checked >= 3, "文档里扫到提到样式包的行太少——扫描规则或文档结构变了，先核对再改这里的规则"
    assert not problems, "样式包文档与 styles.STYLE_PACKS 不一致：\n  " + "\n  ".join(problems)


def test_builtin_skin_count_in_readme_matches_theme_js():
    m = re.search(r"(\d+)\s*套内置皮肤", read("README.md"))
    assert m, "README「皮肤与外观」一行找不到「N 套内置皮肤」"
    assert int(m.group(1)) == _skin_count(), f"README 写 {m.group(1)} 套内置皮肤，portal/src/theme.js 的 SKINS 里有 {_skin_count()} 套"


# ---------- d) 接口路径 ----------
# 只扫「现状类」文档；decisions / CHANGELOG / 迭代报告是历史记录，里面的路径不拿来对表
_API_DOCS = ("README.md", "SECURITY.md", "CONTRIBUTING.md", "docs/模块说明.md", "docs/开发规范.md",
             "docs/architecture.md", "docs/business-logic.md", "docs/portal-design.md", "docs/docgen-spec.md")
_API_PATH = re.compile(r"/api/[A-Za-z0-9_/{}.:-]*[A-Za-z0-9_}]")


def test_api_paths_named_in_docs_exist_in_the_route_table():
    from hanhai_server.main import app
    routes = iter_routes(app)
    assert len(routes) > 100, f"路由表只展开出 {len(routes)} 条——iter_routes 对这版 FastAPI 失效了"
    known = {path for _m, path, _r in routes}
    missing, total = [], 0
    for rel in _API_DOCS:
        if not (ROOT / rel).exists():
            continue
        for n, line in enumerate(lines(rel), 1):
            for p in _API_PATH.findall(line):
                total += 1
                if not any(path_matches(p.rstrip("."), r) for r in known):
                    near = sorted(r for r in known if r.startswith(p.rstrip(".")[: max(p.rfind("/"), 5)]))[:6]
                    missing.append(f"{rel}:{n} 写了 {p}，路由表里没有（同前缀的真实路由：{near}）")
    assert total >= 10, f"文档里只扫到 {total} 处 /api/ 路径——扫描规则失效或文档被搬走了，先核对"
    assert not missing, "文档点名的接口路径在应用里找不到：\n  " + "\n  ".join(missing)


# ---------- e) 模块地图 ----------
_SECTIONS = {"后端": "code/server/hanhai_server", "前端": "code/portal/src", "构建与交付辅助": "code/tools"}


def _module_rows():
    """docs/模块说明.md 三张表里的 (章节, 行号, 首列反引号名字列表)。"""
    out, section = [], None
    for n, line in enumerate(lines("docs/模块说明.md"), 1):
        h = re.match(r"^## (.+?)\s+code/", line)
        if h:
            section = h.group(1).strip() if h.group(1).strip() in _SECTIONS else None
            continue
        if line.startswith("## "):
            section = None
        if section and line.startswith("| `"):
            cell = line.split("|")[1]
            out.append((section, n, re.findall(r"`([^`]+)`", cell)))
    return out


def _exists_exact(path) -> bool:
    """文件或目录存在，且**最后一级的名字大小写与磁盘上一致**。交付环境是 Linux：文档里把文件名大小写写错
    （如 Usersec.vue）在 Windows 上 exists() 照样为真，以前只有 CI 才红。上级目录按真实路径解析，所以
    `views/X.vue`、`docgen/`、`../server/run_server.py` 这几种写法都认。"""
    path = pathlib.Path(path)
    try:
        parent = path.parent.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    return path.name in {p.name for p in parent.iterdir()}


def test_files_named_in_module_map_exist():
    problems = []
    rows = _module_rows()
    assert len(rows) >= 30, "docs/模块说明.md 的三张表没解析出来——表头格式变了，先核对本用例的解析规则"
    for section, n, tokens in rows:
        base = ROOT / _SECTIONS[section]
        for tok in tokens:
            target = base / tok
            if _exists_exact(target):
                continue
            if section == "前端" and "/" not in tok and _exists_exact(base / "views" / tok):
                continue                                  # 「`views/Kb.vue` `Assistant.vue`」这种省略目录的写法
            wrong_case = sorted(p.name for p in target.parent.iterdir()
                                if p.name.lower() == target.name.lower())[:1] if target.parent.is_dir() else []
            hint = f"（大小写不一致？实际是 {wrong_case[0]}）" if wrong_case else ""
            problems.append(f"docs/模块说明.md:{n}（{section}表）点名了 {tok}，但 {_SECTIONS[section]} 下不存在{hint}")
    assert not problems, "模块地图里的文件名与仓库不符（模块改名 / 删除后要同步 docs/模块说明.md）：\n  " + "\n  ".join(problems)


def _untracked(rel_path):
    """git 里还没跟踪的文件 / 目录（没 git add 过）= 正在进行的新模块：本地不逼现在就写文档；
    提交之后（CI 的检出里一切都是已跟踪的）必须写进模块地图。git 不可用时按「已跟踪」处理（从严）。"""
    import subprocess
    try:
        r = subprocess.run(["git", "ls-files", "--error-unmatch", "--", rel_path],
                           cwd=str(ROOT), capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode != 0


def test_backend_modules_are_all_in_the_module_map():
    """反向：hanhai_server 目录下的模块与 routers/*.py 都得出现在后端表里——新加模块必须同步模块地图
    （docs/开发规范.md §4）。还没 git add 的新模块本地先放过，提交后这里会红：往后端表加一行即可。"""
    tokens = {tok for _s, _n, toks in _module_rows() if _s == "后端" for tok in toks}
    pkg = ROOT / "code" / "server" / "hanhai_server"
    entries = sorted(p.name for p in pkg.iterdir()
                     if p.name not in ("__pycache__", "__init__.py", "routers")
                     and (p.is_dir() or p.suffix == ".py"))
    entries += sorted(f"routers/{p.name}" for p in (pkg / "routers").glob("*.py") if p.name != "__init__.py")
    missing = [e for e in entries
               if e not in tokens and e + "/" not in tokens
               and not _untracked(f"code/server/hanhai_server/{e}")]
    assert not missing, (f"这些后端模块没写进 docs/模块说明.md 的后端表（新增 / 拆分模块时同步本表）：{missing}；"
                         f"表里现有的名字：{sorted(tokens)}")


# ---------- f) 数字类声明 ----------
def test_number_claims_in_readme_match_code():
    from hanhai_server import config as cfg, security
    from hanhai_server.routers import chat
    readme = read("README.md")
    rows = [
        ("登录失败锁定（次数 / 分钟）", r"登录失败\s*(\d+)\s*次锁\s*(\d+)\s*分钟",
         (security.MAX_FAILS, security.LOCK_SEC // 60), "security.MAX_FAILS / security.LOCK_SEC"),
        ("token 时长（分钟）", r"token\s*(\d+)\s*分钟", (cfg.JWT_TTL_MIN,), "config.JWT_TTL_MIN（环境变量未设时的基线）"),
        ("一轮最多带几份附件", r"最多\s*(\d+)\s*份", (chat.MAX_ATTACH,), "routers.chat.MAX_ATTACH"),
    ]
    problems = []
    for label, pattern, expected, source in rows:
        m = re.search(pattern, readme)
        if not m:
            problems.append(f"README 里找不到「{label}」这句话（{pattern}）")
            continue
        got = tuple(int(x) for x in m.groups())
        if got != expected:
            problems.append(f"README 写{label} = {got}，代码 {source} = {expected}")
    m = re.search(r"PostgreSQL\s*(\d+)", readme)
    pg = re.search(r"image:\s*pgvector/pgvector:pg(\d+)", read("code/deploy/docker-compose.yml"))
    if m and pg and m.group(1) != pg.group(1):
        problems.append(f"README 写 PostgreSQL {m.group(1)}，交付 compose 用的是 pgvector/pgvector:pg{pg.group(1)}")
    m = re.search(r"固定 uid (\d+)", readme)
    uid = re.search(r"useradd -u (\d+)", read("code/deploy/docker/Dockerfile.app"))
    if m and uid and m.group(1) != uid.group(1):
        problems.append(f"README 写固定 uid {m.group(1)}，Dockerfile.app 建的是 uid {uid.group(1)}")
    assert not problems, "README 的数字类声明与代码不符：\n  " + "\n  ".join(problems)


def test_number_claims_in_module_map_match_code():
    from hanhai_server import experts, skills
    problems = []
    skill_rows = [ln for ln in lines("docs/模块说明.md") if ln.startswith("| `skills.py` |")]
    m = re.search(r"技能\s*\d+\s*→\s*(\d+)", skill_rows[0]) if skill_rows else None
    if not m:
        problems.append("docs/模块说明.md 的 skills.py 行里找不到「技能 N → M」的条数声明")
    elif int(m.group(1)) != len(skills.SKILLS):
        problems.append(f"模块说明写技能 {m.group(1)} 个，skills.SKILLS 里有 {len(skills.SKILLS)} 个")
    expert_rows = [ln for ln in lines("docs/模块说明.md") if ln.startswith("| `experts.py` |")]
    m = re.search(r"(\d+)\s*个专家", expert_rows[0]) if expert_rows else None
    if not m:
        problems.append("docs/模块说明.md 的 experts.py 行里找不到「N 个专家」的条数声明")
    elif int(m.group(1)) != len(experts.EXPERTS):
        problems.append(f"模块说明写 {m.group(1)} 个专家，experts.EXPERTS 里有 {len(experts.EXPERTS)} 个")
    assert not problems, "模块地图里的条数与代码不符：\n  " + "\n  ".join(problems)


def test_doc_links_in_readme_point_to_existing_files():
    links = re.findall(r"\]\(((?:docs|code)/[^)#]+)\)", read("README.md"))
    assert links, "README 里没扫到相对链接——扫描规则失效"
    missing = sorted({link for link in links if not (ROOT / link).exists()})
    assert not missing, f"README 里有链接指向不存在的文件：{missing}"


# ---------- g) 安全口径（2026-12-04 文档纠偏）----------
def test_trusted_proxy_is_named_in_all_deployment_docs():
    """加反向代理必须配 HANHAI_TRUSTED_PROXY——三处部署文档都要写。不配时来源 IP 全是反代地址：
    审计登录 IP 失真、登录硬锁定（按「用户名 + 来源 IP」计）退化成按用户名计。"""
    missing = [rel for rel in ("README.md", "code/deploy/README.md", "docs/升级与迁移.md")
               if "HANHAI_TRUSTED_PROXY" not in read(rel)]
    assert not missing, (f"这些部署文档没有写「加反代必须配 HANHAI_TRUSTED_PROXY」：{missing}"
                         "（README 上线四件事 / deploy README 拓扑节 / 升级与迁移 §6 各一处）")


_AUDIT_GAP_KEYS = ("截掉链尾", "密钥泄露", "重算并删")


def test_audit_chain_gap_list_is_the_same_three_items_everywhere():
    """「审计链查不出什么」以 SECURITY.md「已知边界」的三类为准（截尾 / 密钥泄露伪造 / 整链旧规则
    重算并删起点标记），各处文本都要含同样三个要点——评审 7-3 扣分点就是四处说法不一。"""
    problems = []
    for rel in ("SECURITY.md", "README.md", "docs/模块说明.md", "code/server/hanhai_server/audit.py"):
        missing = [k for k in _AUDIT_GAP_KEYS if k not in read(rel)]
        if missing:
            problems.append(f"{rel} 的「查不出」清单缺 {missing}（以 SECURITY.md「已知边界」三类为准）")
    assert not problems, "审计链「查不出」的清单各文档说法不一：\n  " + "\n  ".join(problems)


def test_security_known_boundaries_cover_sqlite_restore_and_dev_key():
    """SECURITY.md「已知边界」要写明两条残余边界：SQLite 部署下「恢复备份」重启时整库替换（等于
    功能截掉链尾）；开发模式没配 JWT 密钥时签名密钥派生自公开默认值（签名不构成防护）。"""
    boundary = read("SECURITY.md").split("## 已知边界", 1)[-1]
    for key in ("恢复备份", "整库替换", "开发模式"):
        assert key in boundary, f"SECURITY.md「已知边界」缺「{key}」这条边界（评审 5-5 的文档部分）"


def test_mcp_boundary_and_script_args_declared_in_security_md():
    """SECURITY.md 的 MCP 条要写明边界与校验范围：子进程无文件系统 / 网络隔离、以服务账号权限运行；
    脚本类文件参数也在目录白名单校验范围内（评审 5-6）。"""
    line = next((ln for ln in read("SECURITY.md").splitlines() if "MCP" in ln), "")
    assert line, "SECURITY.md 里找不到 MCP 一条（「已知边界」的 MCP 服务）"
    for key in ("服务账号", "文件系统", "脚本"):
        assert key in line, f"SECURITY.md 的 MCP 条缺「{key}」（无隔离边界 / 脚本参数白名单）"


def test_readme_three_role_claim_carries_the_supervision_exception():
    """README「三员不接触业务数据」必须带保密管理员经审计的监督通道例外——sec 可按编号回查任意
    用户的产物 / 附件（sandbox.py 的 sec_artifact_inspect 审计），绝对化表述与代码不符（评审 7-4）。"""
    line = next((ln for ln in lines("README.md") if "不接触业务数据" in ln), "")
    assert line, "README 里找不到「三员不接触业务数据」的治理模型句"
    assert "监督" in line, "README 的三员表述缺「监督通道例外」：sec 有经审计的产物 / 附件回查通道"
