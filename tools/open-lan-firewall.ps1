# 瀚海明微 · 局域网放行脚本（一次性）
# 作用：其他电脑访问本机 8000 端口（瀚海平台）不再被 Windows 防火墙拦截。
# 用法：右键本文件 →「使用 PowerShell 以管理员身份运行」（或在管理员 PowerShell 里执行）。
# 已存在同名规则时幂等跳过；删除本规则用：
#   Remove-NetFirewallRule -DisplayName "Hanhai 8000 (lan)"

$ErrorActionPreference = 'Stop'
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
        ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "请以管理员身份运行本脚本（右键 → 使用 PowerShell 以管理员身份运行）" -ForegroundColor Yellow
    exit 1
}

$existing = Get-NetFirewallRule -DisplayName "Hanhai 8000 (lan)" -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "规则已存在：Hanhai 8000 (lan)（无需重复添加）" -ForegroundColor Green
} else {
    New-NetFirewallRule -DisplayName "Hanhai 8000 (lan)" -Direction Inbound `
        -Protocol TCP -LocalPort 8000 -Action Allow | Out-Null
    Write-Host "已添加入站放行规则：Hanhai 8000 (lan) —— 局域网其他电脑现在可以访问 http://<本机IP>:8000" -ForegroundColor Green
}
Write-Host ""
Write-Host "本机局域网地址（在其他电脑浏览器里访问其中一个）："
Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } |
    ForEach-Object { Write-Host ("  http://{0}:8000" -f $_.IPAddress) }
Read-Host "按回车关闭"
