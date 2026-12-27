# Chay bot 24/7 tren may Windows nay (an nen, tu khoi dong lai neu crash).
# Token: truyen -BotToken / $env:BOT_TOKEN, hoac doc san tu data\bot_token.txt (khong nam trong repo).
# Dung:
#   .\scripts\start_local.ps1
#   .\scripts\start_local.ps1 -BotToken "<token BotFather>"
# Dung han: xem cuoi script hoac README.
param(
    [string]$BotToken = $env:BOT_TOKEN,
    [string]$AdminIds = "8249205817,8898990568",
    [int]$Port = 8080,
    [string]$DataDir = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $DataDir) { $DataDir = Join-Path $root "data" }
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

$tokenFile = Join-Path $DataDir "bot_token.txt"
if (-not $BotToken -and (Test-Path $tokenFile)) {
    $BotToken = (Get-Content -Path $tokenFile -Raw).Trim()
}
if (-not $BotToken) {
    throw "Thieu BOT_TOKEN: dat `$env:BOT_TOKEN, truyen -BotToken, hoac tao data\bot_token.txt (khong commit)."
}
# Luu token vao data\ (da .gitignore) de watchdog/autostart doc lai khi reboot.
Set-Content -Path $tokenFile -Value $BotToken -Encoding ASCII -NoNewline

# Dung watchdog cu (neu co) va bot cu de tranh 2 poller cung token (Telegram 409).
$wdPidFile = Join-Path $DataDir "watchdog.pid"
if (Test-Path $wdPidFile) {
    $wp = 0
    if ([int]::TryParse([string]((Get-Content $wdPidFile | Select-Object -First 1)), [ref]$wp) -and $wp -gt 0) {
        $proc = Get-Process -Id $wp -ErrorAction SilentlyContinue
        if ($proc -and $proc.ProcessName -match "powershell|pwsh") {
            Stop-Process -Id $wp -Force -ErrorAction SilentlyContinue
        }
    }
    Remove-Item $wdPidFile -ErrorAction SilentlyContinue
}
$pidFile = Join-Path $DataDir "bot.pid"
if (Test-Path $pidFile) {
    $bp = 0
    if ([int]::TryParse([string]((Get-Content $pidFile | Select-Object -First 1)), [ref]$bp) -and $bp -gt 0 -and $bp -ne 2136) {
        $proc = Get-Process -Id $bp -ErrorAction SilentlyContinue
        if ($proc -and $proc.ProcessName -match "python") {
            Stop-Process -Id $bp -Force -ErrorAction SilentlyContinue
        }
    }
    Remove-Item $pidFile -ErrorAction SilentlyContinue
}

$env:BOT_TOKEN = $BotToken
$env:ADMIN_IDS = $AdminIds
$env:PORT = "$Port"
$env:DATA_DIR = $DataDir
Remove-Item Env:PUBLIC_URL -ErrorAction SilentlyContinue
Remove-Item Env:RENDER_EXTERNAL_URL -ErrorAction SilentlyContinue
# Bo proxy env tam (vd HTTP_PROXY=127.0.0.1:42987) de bot goi Telegram truc tiep, khong bi ReadTimeout.
foreach ($proxyVar in @("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")) {
    Remove-Item -Path ("Env:" + $proxyVar) -ErrorAction SilentlyContinue
}

$script = Join-Path $PSScriptRoot "watchdog.ps1"
$taskName = "TikTokBoostBot"
$useTask = $false
try {
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) { $useTask = $true }
} catch { }
if ($useTask) {
    # Chay duoi Task Scheduler (svchost) de watchdog khong bi kill khi dong terminal/OpenCode.
    Start-ScheduledTask -TaskName $taskName
    $wdLabel = "task=$taskName"
} else {
    $wd = Start-Process -FilePath "powershell.exe" `
        -ArgumentList "-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass", "-File", $script, "-Port", $Port, "-AdminIds", $AdminIds, "-DataDir", $DataDir `
        -WorkingDirectory $root -PassThru -WindowStyle Hidden
    $wdLabel = "pid=$($wd.Id)"
}

$deadline = (Get-Date).AddSeconds(15)
while ((Get-Date) -lt $deadline) {
    if (Test-Path $pidFile) {
        Start-Sleep -Milliseconds 300
        break
    }
    Start-Sleep -Milliseconds 500
}

Write-Host "[start_local] watchdog $wdLabel port=$Port data=$DataDir"
if (Test-Path $pidFile) {
    Write-Host "[start_local] bot pid=$(Get-Content $pidFile)"
}
Write-Host "[start_local] health=http://localhost:$Port/healthz"
Write-Host "[start_local] log=$DataDir\bot.log · watchdog log=$DataDir\watchdog.log"
Write-Host "[start_local] dung han: Stop-Process -Id (Get-Content `"$wdPidFile`"); Stop-Process -Id (Get-Content `"$pidFile`")"
