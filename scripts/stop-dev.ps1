#Requires -Version 7.0
<#
.SYNOPSIS
  停止由 start-dev.ps1 启动的进程。
.DESCRIPTION
  优先读取 .run\pids.json；缺失时按端口兜底（仅停止监听 8000/5173 的进程，动前会打印进程名）。
#>
[CmdletBinding()]
param(
    [int]$BackendPort = 8000,
    [int]$FrontendPort = 5173
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$stateFile = Join-Path $root '.run\pids.json'

function Stop-Tree([int]$ProcessId, [string]$Label) {
    if (-not $ProcessId) { return }
    $p = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if (-not $p) { Write-Host "[WenSu] $Label 已不在运行 (PID $ProcessId)"; return }
    Write-Host "[WenSu] 停止 $Label : $($p.ProcessName) (PID $ProcessId)"
    # pnpm 会派生子进程，先杀树
    & taskkill.exe /PID $ProcessId /T /F | Out-Null
}

$state = $null
if (Test-Path -LiteralPath $stateFile) {
    $state = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
    Stop-Tree ([int]$state.frontend) '前端'
    Stop-Tree ([int]$state.backend) '后端'
    Remove-Item -LiteralPath $stateFile -Force
} else {
    Write-Host "[WenSu] 没有 .run\pids.json，按端口兜底"
    foreach ($port in @($BackendPort, $FrontendPort)) {
        $conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
        foreach ($c in $conn) {
            $proc = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue
            if ($proc) {
                Write-Host "[WenSu] 端口 $port 被 $($proc.ProcessName) (PID $($proc.Id)) 占用，停止它"
                & taskkill.exe /PID $proc.Id /T /F | Out-Null
            }
        }
    }
}
Write-Host "[WenSu] 已停止"