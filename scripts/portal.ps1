<#
.SYNOPSIS
  Start / stop / inspect Agent Portal (Windows PowerShell 5.1+).

.EXAMPLE
  .\scripts\portal.ps1 start          # infra + migrations + seed + api + worker + frontend
  .\scripts\portal.ps1 stop           # stop app processes and docker containers (data kept)
  .\scripts\portal.ps1 stop -KeepInfra
  .\scripts\portal.ps1 start -NoInfra   # Postgres/Redis managed elsewhere (not Docker)
  .\scripts\portal.ps1 status
  .\scripts\portal.ps1 logs api       # last 50 lines; add -Follow to stream
#>
param(
    [Parameter(Position = 0)][ValidateSet("start", "stop", "restart", "status", "logs")]
    [string]$Command = "status",
    [Parameter(Position = 1)][ValidateSet("api", "worker", "frontend", "")]
    [string]$Service = "",
    [switch]$KeepInfra,
    [switch]$NoInfra,
    [switch]$Follow,
    [int]$Lines = 50
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Backend = Join-Path $Root "backend"
$Frontend = Join-Path $Root "frontend"
$Compose = Join-Path $Root "infra\docker-compose.yml"
$EnvFile = Join-Path $Root ".env"
$Python = Join-Path $Backend ".venv\Scripts\python.exe"

function Write-Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }
function Write-Ok($msg) { Write-Host "    $msg" -ForegroundColor Green }
function Write-Warn2($msg) { Write-Host "    $msg" -ForegroundColor Yellow }

function Read-DotEnv {
    $vals = @{}
    if (-not (Test-Path $EnvFile)) {
        throw ".env not found. Run .\scripts\dev-setup.ps1 (or copy .env.example to .env)."
    }
    foreach ($line in Get-Content $EnvFile) {
        $t = $line.Trim()
        if ($t -eq "" -or $t.StartsWith("#") -or -not $t.Contains("=")) { continue }
        $i = $t.IndexOf("=")
        $vals[$t.Substring(0, $i).Trim()] = $t.Substring($i + 1).Trim().Trim('"').Trim("'")
    }
    return $vals
}

function Get-Setting($cfg, $key, $default) {
    if ($cfg.ContainsKey($key) -and $cfg[$key] -ne "") { return $cfg[$key] }
    return $default
}

$Cfg = Read-DotEnv
$RunDir = Get-Setting $Cfg "RUN_DIR" "./.run"
if (-not [System.IO.Path]::IsPathRooted($RunDir)) { $RunDir = Join-Path $Root $RunDir }
$RunDir = [System.IO.Path]::GetFullPath($RunDir)
$LogDir = Join-Path $RunDir "logs"
New-Item -ItemType Directory -Force $LogDir | Out-Null

$ApiHost = Get-Setting $Cfg "API_HOST" "127.0.0.1"
$ApiPort = Get-Setting $Cfg "API_PORT" "8000"
$FeHost = Get-Setting $Cfg "FRONTEND_HOST" "127.0.0.1"
$FePort = Get-Setting $Cfg "FRONTEND_PORT" "3000"

function Get-PidFile($name) { Join-Path $RunDir "$name.pid" }

function Get-ServicePid($name) {
    $f = Get-PidFile $name
    if (-not (Test-Path $f)) { return $null }
    $procId = [int](Get-Content $f -Raw).Trim()
    if (Get-Process -Id $procId -ErrorAction SilentlyContinue) { return $procId }
    Remove-Item $f -Force
    return $null
}

function Test-PortFree($port) {
    $c = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    return ($null -eq $c)
}

function Start-Service2($name, $exe, $argList, $workDir, $port) {
    if (Get-ServicePid $name) { Write-Ok "$name already running"; return }
    if ($port -and -not (Test-PortFree $port)) {
        throw "Port $port is already in use; cannot start $name. Change it in .env or stop the other process."
    }
    $out = Join-Path $LogDir "$name.log"
    $err = Join-Path $LogDir "$name.err.log"
    $p = Start-Process -FilePath $exe -ArgumentList $argList -WorkingDirectory $workDir `
        -RedirectStandardOutput $out -RedirectStandardError $err -WindowStyle Hidden -PassThru
    Set-Content -Path (Get-PidFile $name) -Value $p.Id -Encoding ascii
    Write-Ok "$name started (pid $($p.Id)), logs: $out"
}

function Stop-Service2($name) {
    $procId = Get-ServicePid $name
    if (-not $procId) { Write-Ok "$name not running"; return }
    # /T kills the whole process tree (npm/node workers, uvicorn children).
    & taskkill.exe /PID $procId /T /F | Out-Null
    Remove-Item (Get-PidFile $name) -Force -ErrorAction SilentlyContinue
    Write-Ok "$name stopped"
}

function Wait-Http($url, $seconds) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $r = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 3
            if ($r.StatusCode -lt 500) { return $true }
        } catch { }
        Start-Sleep -Milliseconds 700
    }
    return $false
}

function Assert-Docker {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw "docker not found. Install Docker Desktop and make sure it is running."
    }
    & docker info *> $null
    if ($LASTEXITCODE -ne 0) { throw "Docker is installed but not running. Start Docker Desktop." }
}

function Invoke-Compose([string[]]$composeArgs) {
    & docker compose --env-file $EnvFile -f $Compose @composeArgs
    if ($LASTEXITCODE -ne 0) { throw "docker compose $($composeArgs -join ' ') failed" }
}

function Start-All {
    if (-not (Test-Path $Python)) { throw "Backend venv missing. Run .\scripts\dev-setup.ps1 first." }
    if (-not (Test-Path (Join-Path $Frontend "node_modules"))) {
        throw "Frontend dependencies missing. Run .\scripts\dev-setup.ps1 first."
    }

    if ($NoInfra) {
        Write-Step "Infra skipped (-NoInfra): expecting Postgres + Redis from .env to be running"
    } else {
        Write-Step "Infra (Postgres + Redis)"
        Assert-Docker
        Invoke-Compose @("up", "-d", "--wait")
        Write-Ok "postgres :$(Get-Setting $Cfg 'POSTGRES_PORT' '5433')  redis :$(Get-Setting $Cfg 'REDIS_PORT' '6380')"
    }

    Write-Step "Database migrations + seed"
    Push-Location $Backend
    try {
        & $Python -m alembic upgrade head
        if ($LASTEXITCODE -ne 0) { throw "alembic upgrade failed" }
        & $Python -m app.seed
        if ($LASTEXITCODE -ne 0) { throw "seeding failed" }
    } finally { Pop-Location }

    Write-Step "App processes"
    Start-Service2 "api" $Python @("-m", "uvicorn", "app.api.main:app", "--host", $ApiHost, "--port", $ApiPort) $Backend $ApiPort
    Start-Service2 "worker" $Python @("-m", "app.worker.main") $Backend $null
    $nextBin = Join-Path $Frontend "node_modules\next\dist\bin\next"
    $node = (Get-Command node).Source
    Start-Service2 "frontend" $node @("`"$nextBin`"", "dev", "-H", $FeHost, "-p", $FePort) $Frontend $FePort

    Write-Step "Waiting for services"
    if (Wait-Http "http://${ApiHost}:${ApiPort}/health" 45) { Write-Ok "API      http://${ApiHost}:${ApiPort}/docs" }
    else { Write-Warn2 "API did not answer yet - see $(Join-Path $LogDir 'api.err.log')" }
    if (Wait-Http "http://${FeHost}:${FePort}/" 90) { Write-Ok "Frontend http://${FeHost}:${FePort}" }
    else { Write-Warn2 "Frontend did not answer yet - see $(Join-Path $LogDir 'frontend.log')" }
}

function Stop-All {
    Write-Step "App processes"
    foreach ($s in @("frontend", "worker", "api")) { Stop-Service2 $s }
    if (-not ($KeepInfra -or $NoInfra)) {
        Write-Step "Infra"
        if (Get-Command docker -ErrorAction SilentlyContinue) {
            & docker info *> $null
            if ($LASTEXITCODE -eq 0) { Invoke-Compose @("stop"); Write-Ok "containers stopped (data kept)" }
            else { Write-Ok "docker not running" }
        }
    }
}

function Show-Status {
    Write-Step "App processes"
    foreach ($s in @("api", "worker", "frontend")) {
        $procId = Get-ServicePid $s
        if ($procId) { Write-Ok ("{0,-9} running (pid {1})" -f $s, $procId) }
        else { Write-Warn2 ("{0,-9} stopped" -f $s) }
    }
    Write-Step "Infra"
    if (Get-Command docker -ErrorAction SilentlyContinue) {
        & docker compose --env-file $EnvFile -f $Compose ps --format "table {{.Service}}\t{{.Status}}"
    } else { Write-Warn2 "docker not installed" }
    Write-Step "Health"
    try {
        $h = Invoke-RestMethod -Uri "http://${ApiHost}:${ApiPort}/health" -TimeoutSec 5
        Write-Ok ($h | ConvertTo-Json -Compress)
    } catch { Write-Warn2 "API not reachable" }
}

function Show-Logs {
    $names = if ($Service) { @($Service) } else { @("api", "worker", "frontend") }
    foreach ($n in $names) {
        foreach ($f in @("$n.log", "$n.err.log")) {
            $path = Join-Path $LogDir $f
            if (-not (Test-Path $path)) { continue }
            Write-Step $f
            if ($Follow -and $names.Count -eq 1) { Get-Content $path -Tail $Lines -Wait }
            else { Get-Content $path -Tail $Lines }
        }
    }
}

switch ($Command) {
    "start" { Start-All }
    "stop" { Stop-All }
    "restart" { Stop-All; Start-All }
    "status" { Show-Status }
    "logs" { Show-Logs }
}
