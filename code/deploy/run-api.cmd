@echo off
rem 汉海 API 守护循环：固定 0.0.0.0:8000；进程退出 3 秒后自动重启
cd /d E:\hanhai\code\server
set /p HANHAI_JWT_SECRET=<".jwt_secret"
:R
python -m uvicorn hanhai_server.main:app --host 0.0.0.0 --port 8000
timeout /t 3 >nul
goto R
