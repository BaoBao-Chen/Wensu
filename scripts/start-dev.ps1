#Requires -Version 7.0
<#
.SYNOPSIS
  启动文溯 WenSu 开发环境（FastAPI 8000 + Vite 5173）。
.DESCRIPTION
  - 后端：优先使用 backend\.venv，其次环境变量 $env:WENSU_PYTHON，最后 PATH 上的 python。
  - 前端：pnpm dev；未安装 node_modules 时先 pnpm install。
  - 日志写在 .run\ 下，PID 写入 .run\pids.json，供 stop-dev.ps1 回收。
.EXAMPLE
  pwsh -File scripts\start-dev.ps1
  pwsh -File scripts\start-dev.ps1 -BackendPort 8010 -FrontendPort 5174
#>
[CmdletBinding()]
param(
    [int]$BackendPort = 8000,
    [int]$FrontendPort = 5173,
    [string]$Python = "",
    [switch]$BackendOnly
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$backendDir = Join-Path $root 'backend'
$frontendDir = Join-Path $root 'frontend'
$runDir = Join-Path $root '.run'
New-Item -ItemType Directory -Force -Path $runDir | Out-Null

function Test-PortBusy([int]$Port) {
    $null -ne (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
}

function Resolve-Python {
    param([string]$Explicit)
    if ($Explicit) {
        if (-not (Test-Path -LiteralPath $Explicit)) { throw "指定的 Python 不存在: $Explicit" }
        return (Resolve-Path -LiteralPath $Explicit).Path
    }
    $venv = Join-Path $backendDir '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venv) { return $venv }
    if ($env:WENSU_PYTHON -and (Test-Path -LiteralPath $env:WENSU_PYTHON)) { return $env:WENSU_PYTHON }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw "找不到 Python。请在 backend 下建 venv，或用 -Python 指定解释器，或设置 `$env:WENSU_PYTHON。"
}

if (-not (Test-Path -LiteralPath (Join-Path $backendDir 'app\main.py'))) {
    throw "找不到 backend\app\main.py，请确认仓库结构完整。"
}
if (-not $BackendOnly -and -not (Test-Path -LiteralPath (Join-Path $frontendDir 'package.json'))) {
    throw "找不到 frontend\package.json，请确认仓库结构完整。"
}

if (Test-PortBusy $BackendPort) { throw "端口 $BackendPort 已被占用。换端口：-BackendPort 8010" }
if (-not $BackendOnly -and (Test-PortBusy $FrontendPort)) { throw "端口 $FrontendPort 已被占用。换端口：-FrontendPort 5174" }

$pythonExe = Resolve-Python -Explicit $Python
Write-Host "[WenSu] Python : $pythonExe"
Write-Host "[WenSu] 后端日志: .run\backend.log"

$backendLog = Join-Path $runDir 'backend.log'
$backendErr = Join-Path $runDir 'backend.err.log'
$backendProc = Start-Process -FilePath $pythonExe `
    -ArgumentList @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', "$BackendPort") `
    -WorkingDirectory $backendDir `
    -RedirectStandardOutput $backendLog -RedirectStandardError $backendErr `
    -PassThru -WindowStyle Hidden

$state = [ordered]@{ backend = $backendProc.Id; frontend = $null; backendPort = $BackendPort; frontendPort = $FrontendPort }
$state | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runDir 'pids.json') -Encoding utf8

# 等后端起来（health 200 视为就绪，最多 60s）
$ready = $false
for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Seconds 1
    if ($backendProc.HasExited) { break }
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$BackendPort/api/health" -TimeoutSec 2 -UseBasicParsing
        if ($r.StatusCode -eq 200) { $ready = $true; break }
    } catch { }
}
if (-not $ready) {
    Write-Warning "后端 60 秒内未就绪，请查看 .run\backend.err.log（进程仍保留，端口 $BackendPort）"
} else {
    Write-Host "[WenSu] 后端就绪: http://127.0.0.1:$BackendPort/api/health  (Swagger: /docs)"
}

if ($BackendOnly) {
    Write-Host "[WenSu] 仅启动后端。停止：pwsh -File scripts\stop-dev.ps1"
    return
}

if (-not (Test-Path -LiteralPath (Join-Path $frontendDir 'node_modules'))) {
    Write-Host "[WenSu] 首次运行，安装前端依赖（pnpm install）..."
    & pnpm --dir $frontendDir install
    if ($LASTEXITCODE -ne 0) { throw "pnpm install 失败，请先手动处理依赖" }
}

$frontendLog = Join-Path $runDir 'frontend.log'
$frontendErr = Join-Path $runDir 'frontend.err.log'
# Get-Command pnpm 在 PowerShell 7 里通常解析到 pnpm.ps1（ExternalScript），
# Start-Process 不能直接执行 .ps1，会卡住；优先换用同目录的 pnpm.CMD。
$pnpmCmd = (Get-Command pnpm -ErrorAction Stop).Source
if ($pnpmCmd -like '*.ps1') {
    $candidate = [System.IO.Path]::ChangeExtension($pnpmCmd, '.cmd')
    if (Test-Path -LiteralPath $candidate) { $pnpmCmd = $candidate }
}
$frontendProc = Start-Process -FilePath $pnpmCmd `
    -ArgumentList @('--dir', $frontendDir, 'dev', '--port', "$FrontendPort", '--strictPort') `
    -RedirectStandardOutput $frontendLog -RedirectStandardError $frontendErr `
    -PassThru -WindowStyle Hidden `
    -Environment @{ VITE_PROXY_TARGET = "http://127.0.0.1:$BackendPort" }

$state.frontend = $frontendProc.Id
$state | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runDir 'pids.json') -Encoding utf8

Start-Sleep -Seconds 3
if ($frontendProc.HasExited) {
    Write-Warning "前端进程已退出，请查看 .run\frontend.err.log"
} else {
    Write-Host "[WenSu] 前端: http://127.0.0.1:$FrontendPort  (代理 /api -> $BackendPort)"
}
Write-Host "[WenSu] 停止：pwsh -File scripts\stop-dev.ps1"