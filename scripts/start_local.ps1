# Chay bot Telegram + bang web lien tuc tren may nay (Windows), dang nen.
# Yeu cau: $env:BOT_TOKEN = "<token BotFather>" — KHONG ghi token vao file/repo.
# Dung:
#   $env:BOT_TOKEN = "<token>"; .\scripts\start_local.ps1
# Dung bot: Stop-Process -Id (Get-Content .\data\bot.pid)
param(
    [string]$BotToken = $env:BOT_TOKEN,
    [string]$AdminIds = "8249205817,8898990568",
    [int]$Port = 8080,
    [string]$DataDir = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $DataDir) { $DataDir = Join-Path $root "data" }
if (-not $BotToken) {
    throw "Thieu BOT_TOKEN: dat `$env:BOT_TOKEN truoc khi chay (token BotFather, khong commit)."
}
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

$env:BOT_TOKEN = $BotToken
$env:ADMIN_IDS = $AdminIds
$env:PORT = "$Port"
$env:DATA_DIR = $DataDir
Remove-Item Env:PUBLIC_URL -ErrorAction SilentlyContinue
Remove-Item Env:RENDER_EXTERNAL_URL -ErrorAction SilentlyContinue

$out = Join-Path $DataDir "bot.log"
$err = Join-Path $DataDir "bot.err.log"
$proc = Start-Process -FilePath "python" -ArgumentList "-m", "app.main" `
    -WorkingDirectory $root `
    -RedirectStandardOutput $out -RedirectStandardError $err `
    -PassThru -WindowStyle Hidden
$proc.Id | Set-Content (Join-Path $DataDir "bot.pid")

Write-Host "[start_local] pid=$($proc.Id) port=$Port data=$DataDir"
Write-Host "[start_local] log=$out"
Write-Host "[start_local] health=http://localhost:$Port/healthz"
Write-Host "[start_local] panel=http://localhost:$Port/ (ma trong data\panel.json hoac /panel tren bot)"
