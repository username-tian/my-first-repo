@echo off
rem 汉海平台一键启动（端口固定 8000 · 局域网可访问 · 崩溃自动重启）
rem 前置：已 pip install -r code\server\requirements.txt；前端为构建产物（server\static）

rem 已在运行则不重复启动（固定端口的幂等启动）
netstat -ano | findstr ":8000" | findstr "LISTENING" >nul 2>&1
if %errorlevel%==0 (
    echo 汉海平台已在运行（端口 8000 被监听），无需重复启动。
    start http://127.0.0.1:8000
    goto :end
)

rem 持久 JWT 密钥：首次生成后落盘复用（重启不再导致全员登录失效）
set "SECRET_FILE=E:\hanhai\code\server\.jwt_secret"
if not exist "%SECRET_FILE%" (
    powershell -NoProfile -Command "[guid]::NewGuid().ToString('N')+[guid]::NewGuid().ToString('N') | Out-File -Encoding ascii -NoNewline \"%SECRET_FILE%\"" >nul
)

rem 取本机局域网 IP（供提示）
for /f %%i in ('powershell -NoProfile -Command "(Get-NetIPAddress -AddressFamily IPv4 | Where-Object {$_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*'} | Select-Object -First 1 -ExpandProperty IPAddress)"') do set LANIP=%%i

echo 后端启动中（0.0.0.0:8000 固定端口，崩溃 3 秒后自动重启）...
start "hanhai-api" /min cmd /c E:\hanhai\code\deploy\run-api.cmd

timeout /t 6 >nul
start http://127.0.0.1:8000
echo.
echo 本机访问：   http://127.0.0.1:8000
echo 局域网访问： http://%LANIP%:8000  （同网段设备直接打开）
echo 首次部署需放行防火墙（管理员执行一次）：
echo   netsh advfirewall firewall add rule name="汉海平台LAN访问" dir=in action=allow protocol=TCP localport=8000
echo 演示账号：zhang / wang / zhaomin / qianjin / sunlei（密码均为 hanhai123）

:end
