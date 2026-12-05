<#
.SYNOPSIS
  One-time setup: checks prerequisites, creates .env, backend venv and frontend deps.
  Safe to re-run (e.g. after pulling new dependencies).
#>
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Backend = Join-Path $Root "backend"
$Frontend = Join-Path $Root "frontend"

function Write-Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }
function Write-Ok($msg) { Write-Host "    OK   $msg" -ForegroundColor Green }
function Write-Bad($msg) { Write-Host "    MISS $msg" -ForegroundColor Yellow }

Write-Step "Prerequisites"
$missing = 0

# Python 3.12 (prefer the py launcher so other Python versions don't interfere)
$py = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3.12 --version *> $null
    if ($LASTEXITCODE -eq 0) { $py = @("py", "-3.12") }
}
if (-not $py -and (Get-Command python -ErrorAction SilentlyContinue)) {
    $v = & python --version 2>&1
    if ("$v" -match "Python 3\.12\.") { $py = @("python") }
}
if ($py) { Write-Ok "Python 3.12" } else { Write-Bad "Python 3.12 (https://www.python.org/downloads/)"; $missing++ }

if (Get-Command node -ErrorAction SilentlyContinue) {
    $nv = (& node --version).TrimStart("v")
    if ([version]$nv -ge [version]"20.9.0") { Write-Ok "Node $nv" } else { Write-Bad "Node >= 20.9 (found $nv)"; $missing++ }
} else { Write-Bad "Node.js >= 20.9 (https://nodejs.org)"; $missing++ }

if (Get-Command git -ErrorAction SilentlyContinue) { Write-Ok "git" } else { Write-Bad "git"; $missing++ }

if (Get-Command docker -ErrorAction SilentlyContinue) { Write-Ok "Docker" }
else { Write-Bad "Docker Desktop (needed to start Postgres + Redis)" }

if (Get-Command claude -ErrorAction SilentlyContinue) { Write-Ok "Claude Code CLI" }
else { Write-Bad "Claude Code CLI on PATH (needed from Phase 2; or set CLAUDE_BIN in .env)" }

if ($missing -gt 0) { throw "Install the missing prerequisites above, then re-run this script." }

Write-Step ".env"
$envFile = Join-Path $Root ".env"
if (Test-Path $envFile) { Write-Ok ".env exists (not modified)" }
else {
    Copy-Item (Join-Path $Root ".env.example") $envFile
    Write-Ok "created .env from .env.example - review POSTGRES_PASSWORD and ports"
}

Write-Step "Backend venv"
$venvPy = Join-Path $Backend ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    $exe = $py[0]; $rest = @($py | Select-Object -Skip 1)
    & $exe @rest -m venv (Join-Path $Backend ".venv")
    if ($LASTEXITCODE -ne 0) { throw "venv creation failed" }
}
& $venvPy -m pip install --upgrade pip --quiet
& $venvPy -m pip install -e "$Backend[dev]" --progress-bar off
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
Write-Ok "backend dependencies installed"
# Headless Chromium for demo screenshots (optional: demos work without screenshots).
& $venvPy -m playwright install chromium --only-shell
if ($LASTEXITCODE -ne 0) { Write-Host "  Playwright browser not installed: demos will have no screenshots" -ForegroundColor Yellow }

Write-Step "Frontend dependencies"
Push-Location $Frontend
try {
    & npm ci --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw "npm ci failed" }
} finally { Pop-Location }
Write-Ok "frontend dependencies installed"

Write-Host ""
Write-Host "Setup complete. Start everything with:  .\scripts\portal.ps1 start" -ForegroundColor Green
