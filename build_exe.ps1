param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:PIP_CACHE_DIR = Join-Path $PSScriptRoot '.build-cache\pip'
$env:PYINSTALLER_CONFIG_DIR = Join-Path $PSScriptRoot '.build-cache\pyinstaller'
New-Item -ItemType Directory -Force $env:PIP_CACHE_DIR,$env:PYINSTALLER_CONFIG_DIR | Out-Null
& $Python -m venv .build-env
if ($LASTEXITCODE -ne 0) { throw 'venv failed' }
$buildPython = Join-Path $PSScriptRoot '.build-env\Scripts\python.exe'
& $buildPython -m pip install -r requirements-build.txt
if ($LASTEXITCODE -ne 0) { throw 'dependency install failed' }
& $buildPython -m PyInstaller --noconfirm --workpath .build-cache\work --distpath dist GBStandards.spec
if ($LASTEXITCODE -ne 0) { throw 'EXE build failed' }
Write-Output (Join-Path $PSScriptRoot 'dist\GBStandards\GBStandards.exe')
