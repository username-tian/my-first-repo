#!/bin/sh
# 启用提交前钩子（一次性）。在仓库任意位置执行：bash code/tools/install_hooks.sh
#
# 做三件事：
#   1. git config core.hooksPath .githooks —— 只写本仓库的 .git/config，不动全局配置；
#   2. 给 .githooks/pre-commit 补执行位 —— 仓库里按普通文件（100644）跟踪时，Linux / macOS 检出后
#      git 会「静默忽略」不可执行的钩子（只在 commit 时给一行 hint）；
#   3. 自检 —— git 确实指向了钩子目录，并提示 ruff 是否可用（钩子跑 ruff + 语法编译，见 .githooks/pre-commit）。
#
# 撤销：git config --unset core.hooksPath
set -u
cd "$(git rev-parse --show-toplevel)" 2>/dev/null || { echo "不在 git 仓库里，无法启用钩子。"; exit 1; }
if [ ! -f .githooks/pre-commit ]; then
    echo "找不到 .githooks/pre-commit（请在仓库根目录结构完整的检出里执行）。"
    exit 1
fi
git config core.hooksPath .githooks || exit 1
chmod +x .githooks/pre-commit 2>/dev/null || echo "提示：无法修改执行位（Windows 上正常，Git for Windows 不要求执行位）。"
echo "已启用提交前钩子：core.hooksPath = $(git config core.hooksPath)"
if command -v ruff >/dev/null 2>&1; then
    echo "ruff：$(command -v ruff)"
else
    PY=$(command -v python || command -v python3 || true)
    if [ -n "$PY" ] && "$PY" -m ruff --version >/dev/null 2>&1; then
        echo "ruff：$($PY -m ruff --version)（经 python -m ruff 调用）"
    else
        echo "提示：没有找到 ruff。钩子会拒绝提交——先装开发依赖：pip install -r code/server/requirements-dev.txt"
    fi
fi
