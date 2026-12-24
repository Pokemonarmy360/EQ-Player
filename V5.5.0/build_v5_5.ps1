# EQ Player v5.5 — One-Command Build Script (PyInstaller --onedir + Inno Setup 6)
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

Write-Host "==> Step 1/2: Building --onedir bundle via PyInstaller..." -ForegroundColor Cyan
python -m PyInstaller --clean --noconfirm "EQPlayer_v5_5.spec"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed (exit $LASTEXITCODE)" }

$IsccPaths = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
)
$Iscc = $IsccPaths | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Iscc) {
    throw "Inno Setup 6 ISCC.exe not found! Install via: winget install --id JRSoftware.InnoSetup -e"
}

Write-Host "==> Step 2/2: Compiling Windows Setup installer via Inno Setup..." -ForegroundColor Cyan
& $Iscc "EQPlayer_Setup.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup compilation failed (exit $LASTEXITCODE)" }

Write-Host "==> DONE! Output installer is in: $Root\installer_out\" -ForegroundColor Green