# Watchdog 24/7: chay `python -m app.main`, neu thoat/crash thi tu chay lai sau vai giay.
# Token doc tu $env:BOT_TOKEN hoac data\bot_token.txt (data/ nam trong .gitignore, KHONG commit).
# Dung tay: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\watchdog.ps1
# Dung han: Stop-Process -Id (Get-Content data\watchdog.pid); Stop-Process -Id (Get-Content data\bot.pid)
param(
    [int]$Port = 8080,
    [string]$AdminIds = "",
    [string]$DataDir = "",
    [int]$RestartDelaySec = 5
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $DataDir) { $DataDir = Join-Path $root "data" }
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

$pidFile = Join-Path $DataDir "bot.pid"
$wdPidFile = Join-Path $DataDir "watchdog.pid"
$tokenFile = Join-Path $DataDir "bot_token.txt"
$logFile = Join-Path $DataDir "watchdog.log"

function Write-Log([string]$message) {
    try {
        Add-Content -Path $logFile -Value ("[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $message) -Encoding UTF8
    } catch { }
}

function Get-LiveBotPid {
    if (-not (Test-Path $pidFile)) { return 0 }
    $raw = Get-Content -Path $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1
    $n = 0
    if (-not [int]::TryParse([string]$raw, [ref]$n)) { return 0 }
    if ($n -le 0) { return 0 }
    $proc = Get-Process -Id $n -ErrorAction SilentlyContinue
    if ($proc -and $proc.ProcessName -match "python") { return $n }
    return 0
}

# Mot watchdog duy nhat: neu watchdog.pid con song thi thoat.
if (Test-Path $wdPidFile) {
    $oldRaw = Get-Content -Path $wdPidFile -ErrorAction SilentlyContinue | Select-Object -First 1
    $old = 0
    if ([int]::TryParse([string]$oldRaw, [ref]$old) -and $old -gt 0 -and $old -ne $PID) {
        $p = Get-Process -Id $old -ErrorAction SilentlyContinue
        if ($p -and $p.ProcessName -match "powershell|pwsh") {
            Write-Log "watchdog khac dang chay pid=$old - thoat"
            return
        }
    }
}
$PID | Set-Content -Path $wdPidFile -Encoding ASCII

if (-not $AdminIds) {
    $AdminIds = if ($env:ADMIN_IDS) { $env:ADMIN_IDS } else { "8249205817,8898990568" }
}
$token = $env:BOT_TOKEN
if (-not $token -and (Test-Path $tokenFile)) {
    $token = (Get-Content -Path $tokenFile -Raw -ErrorAction SilentlyContinue)
    if ($token) { $token = $token.Trim() }
}
if (-not $token) {
    Write-Log "thieu BOT_TOKEN (env hoac data\bot_token.txt) - dung"
    Remove-Item -Path $wdPidFile -ErrorAction SilentlyContinue
    exit 1
}

$env:BOT_TOKEN = $token
$env:ADMIN_IDS = $AdminIds
$env:PORT = "$Port"
$env:DATA_DIR = $DataDir
Remove-Item Env:PUBLIC_URL -ErrorAction SilentlyContinue
Remove-Item Env:RENDER_EXTERNAL_URL -ErrorAction SilentlyContinue
# Bo proxy env tam (vd HTTP_PROXY=127.0.0.1:42987) de bot goi Telegram truc tiep, khong bi ReadTimeout.
foreach ($proxyVar in @("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")) {
    Remove-Item -Path ("Env:" + $proxyVar) -ErrorAction SilentlyContinue
}

$outLog = Join-Path $DataDir "bot.log"
$errLog = Join-Path $DataDir "bot.err.log"
Write-Log "watchdog start pid=$PID port=$Port data=$DataDir"

try {
    while ($true) {
        $live = Get-LiveBotPid
        if ($live -gt 0) {
            Write-Log "bot da chay san pid=$live - doi no thoat"
            $proc = Get-Process -Id $live -ErrorAction SilentlyContinue
            if ($proc) { try { $proc.WaitForExit() } catch { } }
            Write-Log "bot pid=$live da thoat - khoi dong lai sau ${RestartDelaySec}s"
            Start-Sleep -Seconds $RestartDelaySec
            continue
        }
        try {
            $proc = Start-Process -FilePath "python" -ArgumentList "-m", "app.main" `
                -WorkingDirectory $root `
                -RedirectStandardOutput $outLog -RedirectStandardError $errLog `
                -PassThru -WindowStyle Hidden
            $proc.Id | Set-Content -Path $pidFile -Encoding ASCII
            Write-Log "bot started pid=$($proc.Id)"
            $proc.WaitForExit()
            Write-Log "bot exited pid=$($proc.Id) code=$($proc.ExitCode) - restart sau ${RestartDelaySec}s"
        } catch {
            Write-Log ("loi khoi dong bot: " + $_.Exception.Message)
        }
        Start-Sleep -Seconds $RestartDelaySec
    }
} finally {
    Remove-Item -Path $wdPidFile -ErrorAction SilentlyContinue
}
