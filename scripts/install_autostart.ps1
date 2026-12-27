# Cai autostart khi dang nhap Windows: Scheduled Task goi scripts\watchdog.ps1 (an cua so).
# Scheduled Task chay duoi Task Scheduler (svchost) nen khong bi kill khi dong OpenCode/terminal.
# Chay 1 lan: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_autostart.ps1
# Go autostart: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_autostart.ps1 -Remove
param(
    [switch]$Remove,
    [int]$Port = 8080,
    [string]$TaskName = "TikTokBoostBot"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$startup = [Environment]::GetFolderPath("Startup")
$lnkPath = Join-Path $startup "TikTokBoostBot.lnk"

if ($Remove) {
    try { Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop } catch { }
    if (Test-Path $lnkPath) { Remove-Item $lnkPath -Force }
    Write-Host "[autostart] da go Scheduled Task $TaskName + shortcut cu (neu co)"
    return
}

$watchdog = Join-Path $root "scripts\watchdog.ps1"
if (-not (Test-Path $watchdog)) { throw "Khong thay $watchdog" }

$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$watchdog`" -Port $Port" `
    -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Description "TikTok Boost Bot watchdog (24/7)" -Force | Out-Null

# Go shortcut Startup cu de khong co 2 watchdog cung luc.
if (Test-Path $lnkPath) { Remove-Item $lnkPath -Force }

Write-Host "[autostart] da tao Scheduled Task: $TaskName (AtLogOn $user)"
Write-Host "[autostart] se tu chay watchdog moi lan dang nhap Windows (token lay tu data\bot_token.txt)"
