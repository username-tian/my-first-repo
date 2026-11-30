# 瀚海明微离线交付包打包脚本（在 Windows 开发机上运行）
# 产物：E:\hanhai\offline\hanhai-offline-<日期>.tar.gz（内含后端源码+前端构建产物+Linux wheels+install.sh）
# 目标服务器上只需：tar xzf + sudo bash install.sh，全程离线。
$ErrorActionPreference = "Stop"
$ROOT = "E:\hanhai"
$NODE = "$ROOT\tools\node-v22.14.0-win-x64"
$SRV  = "$ROOT\code\server"
$PRTL = "$ROOT\code\portal"
$BUILD= "$ROOT\offline\build"
$env:PATH = "$NODE;$env:PATH"

Write-Host "== [1/5] 前端构建（vite build）==" -ForegroundColor Cyan
Push-Location $PRTL
npm run build
if ($LASTEXITCODE -ne 0) { throw "前端构建失败" }
Pop-Location

Write-Host "== [2/5] 组装目录 ==" -ForegroundColor Cyan
if (Test-Path $BUILD) { Remove-Item -Recurse -Force $BUILD }
New-Item -ItemType Directory -Force -Path "$BUILD\app" | Out-Null
Copy-Item -Recurse "$SRV\hanhai_server" "$BUILD\app\hanhai_server"
Copy-Item "$SRV\requirements.txt" "$BUILD\app\"
Copy-Item -Recurse "$PRTL\dist" "$BUILD\app\static"          # 前端产物 → 后端单进程托管
# 裸机包装的是裸机安装脚本：此前拷的是同名的 Docker 版 install.sh（查 docker、load 镜像、
# compose up）——在没有 Docker 的目标机上第一步就报「未安装 docker」。包内统一叫 install.sh
Copy-Item "$ROOT\code\deploy\install-baremetal.sh" "$BUILD\install.sh"
Get-ChildItem -Recurse "$BUILD\app" -Include __pycache__,*.pyc -Force |
  Where-Object { $_.PSIsContainer -or $_.Name -like "*.pyc" } |
  Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

Write-Host "== [3/5] 下载 Linux x86_64 wheels（覆盖目标机 Python 3.11 与 3.12）==" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path "$BUILD\wheels" | Out-Null
# pip wheel：最小化系统（无 ensurepip）时 venv 自举必需
pip download pip --no-deps -d "$BUILD\wheels"
if ($LASTEXITCODE -ne 0) { throw "pip wheel 下载失败" }
foreach ($pyver in 311, 312) {
  pip download -r "$SRV\requirements.txt" `
    --platform manylinux2014_x86_64 --platform manylinux_2_28_x86_64 --python-version $pyver --only-binary=:all: `
    -d "$BUILD\wheels"
  pip download python-docx lxml uvloop `
    --platform manylinux2014_x86_64 --platform manylinux_2_28_x86_64 --python-version $pyver --only-binary=:all: `
    -d "$BUILD\wheels"
  # uvloop 单列的原因：uvicorn[standard] 对它的依赖带 sys_platform!='win32' 标记，
  # pip download 在 Windows 宿主上按宿主平台求值会静默跳过（2026-11-10 首次部署踩坑）
  if ($LASTEXITCODE -ne 0) { throw "wheel 下载失败（python $pyver）" }
}

Write-Host "== [4/5] 打包 tar.gz + SHA256 ==" -ForegroundColor Cyan
$stamp = Get-Date -Format "yyyyMMdd"
$OUT = "$ROOT\offline\hanhai-offline-$stamp.tar.gz"
if (Test-Path $OUT) { Remove-Item $OUT }
python "$ROOT\code\deploy\pack_tar.py" "$OUT" "$BUILD"
if ($LASTEXITCODE -ne 0) { throw "tar 打包失败" }
$hash = (Get-FileHash $OUT -Algorithm SHA256).Hash
"$hash  $(Split-Path $OUT -Leaf)" | Out-File "$OUT.sha256" -Encoding ascii
Remove-Item -Recurse -Force $BUILD

Write-Host "== [5/5] 完成 ==" -ForegroundColor Green
Write-Host "离线包：$OUT"
Write-Host "校验：$($hash.Substring(0,16))…"
Write-Host ""
Write-Host "服务器部署：将 tar.gz 拷到服务器后执行："
Write-Host "  tar xzf hanhai-offline-$stamp.tar.gz && sudo bash install.sh"
