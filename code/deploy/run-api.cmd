@echo off
rem 瀚海明微 API 守护循环：固定 0.0.0.0:8000；进程退出 3 秒后自动重启
rem .llm_keys：外联模型密钥（每行 KEY=VALUE，# 注释；gitignored，仅本机注入，不入库不入 git）
rem HANHAI_ALLOW_EXTERNAL=1：本机开发/演示放行外联端点（D39 离线基线默认阻断；交付部署不设此变量）
cd /d E:\hanhai\code\server
set /p HANHAI_JWT_SECRET=<".jwt_secret"
set HANHAI_ALLOW_EXTERNAL=1
rem dev-mode gates (hanhai_server/config.py): SQLite fallback + demo seed data on the dev machine only
set HANHAI_ALLOW_DEV=1
set HANHAI_SEED=1
if exist ".llm_keys" (for /f "usebackq eol=# tokens=1,* delims==" %%a in (".llm_keys") do set "%%a=%%b")
:R
python -m uvicorn hanhai_server.main:app --host 0.0.0.0 --port 8000
timeout /t 3 >nul
goto R
