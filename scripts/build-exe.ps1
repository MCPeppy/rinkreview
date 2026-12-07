<#
.SYNOPSIS
  Build RinkReview.exe (the desktop window) into dist\RinkReview\ and put a shortcut on the Desktop.
.DESCRIPTION
  Uses PyInstaller (GPL-2.0 with the bootloader exception; build tool only, not shipped as a library).
  The exe uses the repo it sits in (games\, rinks\, config\) and ffmpeg/Kinovea from this PC,
  so keep it inside the repo folder. Re-run after pulling new code.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\build-exe.ps1
#>
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
uv sync --inexact   # plain `uv sync` would uninstall the CUDA torch that setup.ps1 -Gpu adds
uv run --with "pyinstaller>=6.10" pyinstaller --noconfirm --clean --windowed --name RinkReview `
  --distpath dist --workpath build\pyinstaller --specpath build `
  --collect-submodules rink --hidden-import scipy.signal `
  --exclude-module torch `
  scripts\rinkreview_ui.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
$exe = Join-Path $Root "dist\RinkReview\RinkReview.exe"
if (-not (Test-Path $exe)) { throw "build finished but $exe is missing" }

$lnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "RinkReview.lnk"
$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($lnk)
$s.TargetPath = $exe
$s.WorkingDirectory = $Root
$s.Save()
Write-Host "Built $exe"
Write-Host "Desktop shortcut: $lnk"
