# Creates the virtual environment, installs dependencies and prepares .env.
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup.ps1 [-WithBrowser]
param(
    [switch]$WithBrowser
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "Auren setup in $Root"

$python = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3.12 --version *> $null
    if ($LASTEXITCODE -eq 0) { $python = @("py", "-3.12") }
}
if (-not $python) {
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $ver = & python --version 2>&1
        if ($ver -match "3\.1[2-9]|3\.[2-9][0-9]") { $python = @("python") }
    }
}
if (-not $python) {
    Write-Error "Python 3.12 or newer was not found. Install it from https://www.python.org/downloads/ and run this script again."
    exit 1
}

$venvPython = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "Creating .venv ..."
    & $python[0] $python[1..($python.Length - 1)] -m venv .venv
    if ($LASTEXITCODE -ne 0) { Write-Error "Could not create the virtual environment."; exit 1 }
}

& $venvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { Write-Error "pip upgrade failed."; exit 1 }

& $venvPython -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { Write-Error "Dependency install failed."; exit 1 }

if (-not (Test-Path (Join-Path $Root ".env"))) {
    Copy-Item (Join-Path $Root ".env.example") (Join-Path $Root ".env")
    Write-Host "Created .env from .env.example. Open .env and add your GEMINI_API_KEY."
} else {
    Write-Host ".env already exists. It was not changed."
}

if ($WithBrowser) {
    Write-Host "Installing the Playwright Chromium browser (optional, about 150 MB) ..."
    & $venvPython -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { Write-Warning "Playwright browser install failed. Auren will try Chrome or Edge instead." }
} else {
    Write-Host "Browser automation uses your installed Chrome or Edge. For the bundled Chromium run setup.ps1 -WithBrowser."
}

Write-Host "Setup complete. Next: scripts\run.ps1"
