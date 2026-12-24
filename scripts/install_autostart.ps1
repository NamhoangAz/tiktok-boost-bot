# Cai autostart khi dang nhap Windows: shortcut trong Startup goi scripts\watchdog.ps1 (an cua so).
# Chay 1 lan: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_autostart.ps1
# Go autostart: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_autostart.ps1 -Remove
param(
    [switch]$Remove,
    [int]$Port = 8080
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$startup = [Environment]::GetFolderPath("Startup")
$lnkPath = Join-Path $startup "TikTokBoostBot.lnk"

if ($Remove) {
    if (Test-Path $lnkPath) { Remove-Item $lnkPath -Force }
    Write-Host "[autostart] da go: $lnkPath"
    return
}

$watchdog = Join-Path $root "scripts\watchdog.ps1"
if (-not (Test-Path $watchdog)) { throw "Khong thay $watchdog" }

$shell = New-Object -ComObject WScript.Shell
$lnk = $shell.CreateShortcut($lnkPath)
$lnk.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$lnk.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$watchdog`" -Port $Port"
$lnk.WorkingDirectory = $root
$lnk.WindowStyle = 7
$lnk.Description = "TikTok Boost Bot watchdog (24/7)"
$lnk.Save()
Write-Host "[autostart] da tao: $lnkPath"
Write-Host "[autostart] se tu chay watchdog moi lan dang nhap Windows (token lay tu data\bot_token.txt)"
