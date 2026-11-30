# D80：清理 run_server 守护重复实例并单实例重启（外联放行在 run_server.py 内 setdefault）
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -match 'run_server' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Output ("killed " + $_.ProcessId) }
Start-Sleep -Seconds 2
Start-Process -FilePath 'C:\Users\LSNL\AppData\Local\Programs\Python\Python312\python.exe' `
  -ArgumentList 'E:\hanhai\code\server\run_server.py' `
  -WorkingDirectory 'E:\hanhai\code\server' -WindowStyle Hidden
Write-Output 'relaunched'
