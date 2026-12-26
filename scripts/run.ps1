# Starts Auren from the project virtual environment.
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run.ps1
#         powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run.ps1 --check
#         powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run.ps1 --task "List my PDF files"
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$AurenArgs
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$venvPython = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Error "No .venv found. Run scripts\setup.ps1 first."
    exit 1
}

& $venvPython (Join-Path $Root "main.py") @AurenArgs
exit $LASTEXITCODE
