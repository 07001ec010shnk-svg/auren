# Builds dist\Auren\Auren.exe with PyInstaller (one folder, no console window).
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build.ps1
param(
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$venvPython = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Error "No .venv found. Run scripts\setup.ps1 first."
    exit 1
}

if (-not $SkipTests) {
    Write-Host "Running the test suite before the build ..."
    & $venvPython -m pytest -q
    if ($LASTEXITCODE -ne 0) { Write-Error "Tests failed. Build stopped."; exit 1 }
}

Write-Host "Building dist\Auren\Auren.exe ..."
& $venvPython -m PyInstaller `
    --noconfirm --clean --windowed `
    --name Auren `
    --distpath (Join-Path $Root "dist") `
    --workpath (Join-Path $Root "build\pyinstaller") `
    --specpath (Join-Path $Root "build") `
    --collect-submodules comtypes `
    --collect-submodules keyring.backends `
    --collect-submodules crawl4ai `
    --collect-data crawl4ai `
    --collect-data playwright `
    --hidden-import comtypes.client `
    --hidden-import comtypes.gen `
    --hidden-import comtypes.stream `
    --hidden-import win32timezone `
    --hidden-import win32ctypes.core `
    --exclude-module pytest `
    --exclude-module _pytest `
    --exclude-module tkinter `
    --exclude-module pywinauto `
    --exclude-module scipy `
    --exclude-module nltk `
    --exclude-module hf_xet `
    --exclude-module tokenizers `
    --exclude-module litellm `
    --exclude-module unclecode_litellm `
    --exclude-module pandas `
    --exclude-module matplotlib `
    --exclude-module IPython `
    --exclude-module notebook `
    --exclude-module jupyter `
    --exclude-module patchright `
    --exclude-module patchright.async_api `
    --exclude-module patchright.sync_api `
    --exclude-module playwright_stealth `
    --exclude-module PIL.AvifImagePlugin `
    --exclude-module PIL.WebPImagePlugin `
    --exclude-module PIL.Jpeg2KImagePlugin `
    --exclude-module PIL.IcnsImagePlugin `
    --exclude-module PIL.TiffImagePlugin `
    --exclude-module PySide6.QtQml `
    --exclude-module PySide6.QtQuick `
    --exclude-module PySide6.QtPdf `
    --exclude-module PySide6.QtNetwork `
    --exclude-module PySide6.QtOpenGL `
    --exclude-module PySide6.QtSvg `
    --exclude-module PySide6.QtVirtualKeyboard `
    (Join-Path $Root "main.py")
if ($LASTEXITCODE -ne 0) { Write-Error "PyInstaller build failed."; exit 1 }

$distDir = Join-Path $Root "dist\Auren"
$exe = Join-Path $distDir "Auren.exe"
if (-not (Test-Path $exe)) { Write-Error "Auren.exe was not created."; exit 1 }

# The browser driver Auren needs must be in the package.
$pwNode = Join-Path $distDir "_internal\playwright\driver\node.exe"
if (-not (Test-Path $pwNode)) { Write-Error "The Playwright driver is missing from the package."; exit 1 }

# Remove files Auren never uses at runtime (defensive: hooks can copy them back).
$internal = Join-Path $distDir "_internal"
$unusedFiles = @(
    "patchright",
    "PySide6\opengl32sw.dll",
    "PySide6\translations",
    "PySide6\Qt6Quick.dll",
    "PySide6\Qt6Qml.dll",
    "PySide6\Qt6QmlMeta.dll",
    "PySide6\Qt6QmlModels.dll",
    "PySide6\Qt6QmlWorkerScript.dll",
    "PySide6\Qt6Pdf.dll",
    "PySide6\Qt6OpenGL.dll",
    "PySide6\Qt6Svg.dll",
    "PySide6\Qt6VirtualKeyboard.dll",
    "PySide6\Qt6Network.dll",
    "PySide6\QtNetwork.pyd",
    "PySide6\plugins\platforms\qdirect2d.dll",
    "PySide6\plugins\platforms\qoffscreen.dll",
    "PySide6\plugins\tls",
    "PySide6\plugins\networkinformation",
    "PySide6\plugins\platforminputcontexts",
    "PySide6\plugins\iconengines",
    "PySide6\plugins\imageformats\qicns.dll",
    "PySide6\plugins\imageformats\qpdf.dll",
    "PySide6\plugins\imageformats\qsvg.dll",
    "PySide6\plugins\imageformats\qtga.dll",
    "PySide6\plugins\imageformats\qtiff.dll",
    "PySide6\plugins\imageformats\qwbmp.dll",
    "PySide6\plugins\imageformats\qwebp.dll",
    "pythonwin",
    "PIL\_avif.cp312-win_amd64.pyd",
    "PIL\_webp.cp312-win_amd64.pyd",
    "PIL\_imagingtk.cp312-win_amd64.pyd",
    "playwright\driver\package\types",
    "playwright\driver\package\README.md",
    "playwright\driver\package\lib\tools"
)
foreach ($rel in $unusedFiles) {
    $target = Join-Path $internal $rel
    if (Test-Path $target) { Remove-Item $target -Recurse -Force }
}

# Never ship a real .env or local data with the package.
foreach ($secret in @(".env", "api_keys.env", "auren.db", "auren.log")) {
    $candidate = Join-Path $distDir $secret
    if (Test-Path $candidate) {
        Remove-Item $candidate -Force -Recurse
        Write-Host "Removed $secret from the package."
    }
}

if (Test-Path (Join-Path $Root "README.md")) {
    Copy-Item (Join-Path $Root "README.md") (Join-Path $distDir "README.md") -Force
}
Copy-Item (Join-Path $Root ".env.example") (Join-Path $distDir ".env.example") -Force
Remove-Item (Join-Path $distDir "_internal\.env.example") -Force -ErrorAction SilentlyContinue

$size = [math]::Round((Get-ChildItem $distDir -Recurse -File | Measure-Object Length -Sum).Sum / 1MB, 1)
Write-Host "Build complete: $exe ($size MB)"
Write-Host "Run it with: dist\Auren\Auren.exe --check"
