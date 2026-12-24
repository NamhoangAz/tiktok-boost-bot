#Requires -Version 5.1
<#
.SYNOPSIS
  Tạo Web Service "tiktok-boost-bot" trên Render bằng Render API (tuỳ chọn).
.DESCRIPTION
  Cách khuyến nghị vẫn là Render Blueprint (render.yaml) — xem README.md.
  Script này dành cho ai muốn tạo service bằng 1 lệnh, cần Render API key
  (Dashboard Render -> Account Settings -> API Keys).

.EXAMPLE
  .\scripts\deploy_render.ps1 -RenderApiKey "rnd_xxx" -BotToken "123456:ABC..." -PanelToken "ma-tu-dat"
#>
param(
  [Parameter(Mandatory = $true)][string]$RenderApiKey,
  [Parameter(Mandatory = $true)][string]$BotToken,
  [string]$PanelToken = "",
  [string]$ServiceName = "tiktok-boost-bot",
  [string]$RepoUrl = "https://github.com/NamhoangAz/tiktok-boost-bot",
  [string]$Branch = "main",
  [string]$AdminIds = "8249205817,8898990568",
  [string]$Region = "singapore"
)

$ErrorActionPreference = "Stop"
$ApiBase = "https://api.render.com/v1"
$Headers = @{ Authorization = "Bearer $RenderApiKey"; Accept = "application/json" }

function Invoke-Render {
  param([string]$Method, [string]$Path, $Body = $null)
  $req = @{ Method = $Method; Uri = "$ApiBase$Path"; Headers = $Headers }
  if ($null -ne $Body) {
    $req["ContentType"] = "application/json; charset=utf-8"
    $req["Body"] = [System.Text.Encoding]::UTF8.GetBytes(($Body | ConvertTo-Json -Depth 12))
  }
  try {
    return Invoke-RestMethod @req
  } catch {
    $detail = $_.Exception.Message
    if ($_.ErrorDetails -and $_.ErrorDetails.Message) { $detail = $_.ErrorDetails.Message }
    throw "Render API $Method $Path lỗi: $detail"
  }
}

Write-Host "[1/3] Lấy ownerId..." -ForegroundColor Cyan
$owners = Invoke-Render GET "/owners?limit=1"
$firstOwner = @($owners)[0]
$ownerId = if ($firstOwner.owner) { $firstOwner.owner.id } else { $firstOwner.id }
if (-not $ownerId) { throw "Không lấy được ownerId từ Render API." }

Write-Host "[2/3] Kiểm tra service '$ServiceName' đã tồn tại chưa..." -ForegroundColor Cyan
$existing = @()
try { $existing = @(Invoke-Render GET "/services?name=$ServiceName&limit=20") } catch { $existing = @() }
foreach ($row in $existing) {
  $svc = if ($row.service) { $row.service } else { $row }
  if ($svc.name -eq $ServiceName) {
    Write-Host "Service da ton tai — khong tao moi." -ForegroundColor Yellow
    Write-Host ("Dashboard : https://dashboard.render.com/web/" + $svc.id)
    if ($svc.serviceDetails.url) { Write-Host ("URL       : " + $svc.serviceDetails.url) }
    exit 0
  }
}

$envVars = @(
  @{ key = "PYTHON_VERSION"; value = "3.12.7" },
  @{ key = "BOT_TOKEN"; value = $BotToken },
  @{ key = "ADMIN_IDS"; value = $AdminIds },
  @{ key = "DATA_DIR"; value = "./data" }
)
if ($PanelToken) { $envVars += @{ key = "PANEL_TOKEN"; value = $PanelToken } }

Write-Host "[3/3] Tao web service ($Region, plan free)..." -ForegroundColor Cyan
$payload = @{
  type           = "web_service"
  name           = $ServiceName
  ownerId        = $ownerId
  repo           = $RepoUrl
  branch         = $Branch
  autoDeploy     = "yes"
  serviceDetails = @{
    runtime         = "python"
    plan            = "free"
    region          = $Region
    healthCheckPath = "/healthz"
    buildCommand    = "pip install -r requirements.txt"
    startCommand    = "python -m app.main"
    envVars         = $envVars
  }
}

$created = Invoke-Render POST "/services" $payload
$svc = if ($created.service) { $created.service } else { $created }
Write-Host "Da tao service." -ForegroundColor Green
Write-Host ("Dashboard : https://dashboard.render.com/web/" + $svc.id)
if ($svc.serviceDetails.url) { Write-Host ("URL       : " + $svc.serviceDetails.url) }
Write-Host "Deploy dau chay nen tren Render — xem log trong dashboard. Kiem tra: GET <URL>/healthz -> ok"
