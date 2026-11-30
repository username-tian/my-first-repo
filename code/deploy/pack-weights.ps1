# L9 模型权重离线包（Windows 开发机运行）
# 产物：E:\hanhai\offline\hanhai-weights-<日期>.tar.gz（解到交付机 /opt/hanhai/weights/）
# 布局 = compose/install.sh 检查口径；来源 = tools/local-llm/model/（本机引擎同源，
# 两端一致性由「同一份文件拷贝」保证，不做二次转换）。
# 用法：powershell -File pack-weights.ps1 [-Skip30B] [-IncludeQwen25VL]
#   -Skip30B         跳过 30B（18.6GB，交付机内存 <48GB 时用）
#   -IncludeQwen25VL 附带 vl-qwen2.5 回退档（+6GB，默认不带——主力 vl-qwen3）
param([switch]$Skip30B, [switch]$IncludeQwen25VL)
$ErrorActionPreference = "Stop"
$ROOT  = "E:\hanhai"
$SRC   = "$ROOT\tools\local-llm\model"
$STAGE = "$ROOT\offline\build-weights"

# 布局映射：目标相对路径 → 源文件
$map = [ordered]@{
  "chat-4b\model.gguf"    = "$SRC\Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
  "embed-0.6b\model.gguf" = "$SRC\Qwen3-Embedding-0.6B-Q8_0.gguf"
  "rerank-bge\model.gguf" = "$SRC\bge-reranker-v2-m3-Q5_K_M.gguf"
  "vl-qwen3\model.gguf"   = "$SRC\vl-qwen3\model.gguf"
  "vl-qwen3\mmproj.gguf"  = "$SRC\vl-qwen3\mmproj.gguf"
  "sd15\sd15.gguf"        = "$SRC\sd15\sd15.gguf"
}
if (-not $Skip30B) {
  $map["chat-30b\model.gguf"] = "$SRC\Qwen3-30B-A3B-Instruct-2507-Q4_K_M.gguf"
}
if ($IncludeQwen25VL) {
  $map["vl-qwen2.5\model.gguf"]  = "$SRC\vl-qwen2.5\model.gguf"
  $map["vl-qwen2.5\mmproj.gguf"] = "$SRC\vl-qwen2.5\mmproj.gguf"
}

if (Test-Path $STAGE) { Remove-Item -Recurse -Force $STAGE }
$missing = @()
foreach ($kv in $map.GetEnumerator()) {
  if (-not (Test-Path $kv.Value)) { $missing += $kv.Value; continue }
  $dst = Join-Path $STAGE $kv.Key
  New-Item -ItemType Directory -Force -Path (Split-Path $dst) | Out-Null
  # 硬链接失败（跨卷/权限）自动回落拷贝
  if (-not (Test-Path $dst)) {
    try { $null = New-Item -ItemType HardLink -Path $dst -Target $kv.Value -ErrorAction Stop }
    catch { Copy-Item $kv.Value $dst }
  }
  $gb = [math]::Round((Get-Item $kv.Value).Length / 1GB, 2)
  Write-Host ("  + {0}  ({1} GB)" -f $kv.Key, $gb)
}
if ($missing) {
  Write-Warning "缺 $($missing.Count) 个源文件（见上），包不完整："
  $missing | ForEach-Object { Write-Host "    $_" }
  Write-Host "下载源（ModelScope，实测 22MB/s）：Qwen 系 unsloth/Qwen* 镜像；SD1.5 gpustack/stable-diffusion-v1-5-GGUF（Q8_0）"
  Write-Host "VL 权重也可从 E:\模型\02-视觉vision\ 取（并行线 11-16 备好同款）"
}

$stamp = Get-Date -Format "yyyyMMdd"
$OUT = "$ROOT\offline\hanhai-weights-$stamp.tar.gz"
if (Test-Path $OUT) { Remove-Item $OUT }
python "$ROOT\code\deploy\pack_tar.py" $OUT $STAGE
if ($LASTEXITCODE -ne 0) { throw "tar 打包失败" }
$hash = (Get-FileHash $OUT -Algorithm SHA256).Hash
"$hash  $(Split-Path $OUT -Leaf)" | Out-File "$OUT.sha256" -Encoding ascii
Write-Host ""
Write-Host "权重包：$OUT"
Write-Host "校验：$($hash.Substring(0,16))…  （$([math]::Round((Get-Item $OUT).Length/1GB,1)) GB）"
Write-Host "交付机：tar xzf hanhai-weights-$stamp.tar.gz -C /opt/hanhai/weights/"
