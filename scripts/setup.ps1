<#
.SYNOPSIS
  One-time setup for RinkReview on Shockwave (Windows 11 x64, RTX 4080 SUPER).  Milestone M0.
.DESCRIPTION
  Installs/validates: uv + Python 3.11, ffmpeg with h264_nvenc, NVIDIA driver, VS 2022 (.NET 4.8 + C++/CLI),
  then syncs the engine and (optionally) clones + builds Kinovea into kinovea-rink\.
  Safe to re-run. Nothing here touches your game videos.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -Gpu -Kinovea
#>
param(
  [switch]$Gpu,        # also install torch with CUDA (needed from M3)
  [switch]$Kinovea,    # clone and build Kinovea into kinovea-rink\
  [string]$KinoveaRepo = "https://github.com/Kinovea/Kinovea.git"
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
function Ok($m)   { Write-Host "[OK]   $m" -ForegroundColor Green }
function Warn($m) { Write-Host "[WARN] $m" -ForegroundColor Yellow }
function Step($m) { Write-Host "`n== $m" -ForegroundColor Cyan }
function Have($c) { [bool](Get-Command $c -ErrorAction SilentlyContinue) }

Step "uv + Python 3.11"
if (-not (Have uv)) {
  if (Have winget) { winget install --id astral-sh.uv -e --accept-source-agreements --accept-package-agreements }
  else { powershell -ExecutionPolicy Bypass -c "irm https://astral.sh/uv/install.ps1 | iex" }
  $env:Path = [Environment]::GetEnvironmentVariable("Path","User") + ";" + [Environment]::GetEnvironmentVariable("Path","Machine")
}
uv python install 3.11
Ok "uv $(uv --version)"

Step "ffmpeg with NVENC"
if (-not (Have ffmpeg)) {
  # Gyan's full build includes h264_nvenc. It's an external program (not linked into the engine).
  winget install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements
  $env:Path = [Environment]::GetEnvironmentVariable("Path","User") + ";" + [Environment]::GetEnvironmentVariable("Path","Machine")
}
$enc = ffmpeg -hide_banner -encoders 2>$null | Select-String "h264_nvenc"
if ($enc) { Ok "ffmpeg has h264_nvenc" } else { Warn "ffmpeg lacks h264_nvenc: install a full build (winget install Gyan.FFmpeg)" }

Step "NVIDIA driver"
if (Have nvidia-smi) { Ok (nvidia-smi --query-gpu=name,driver_version --format=csv,noheader) } else { Warn "nvidia-smi not found" }

Step "Engine (uv sync)"
uv sync
if ($Gpu) {
  # CUDA build of torch (RTX 4080 SUPER). Not in the lock file: installed from the PyTorch index.
  uv pip install torch --index-url https://download.pytorch.org/whl/cu128
}
Ok "engine installed"

Step "Visual Studio 2022 (.NET 4.8 targeting pack + C++/CLI)"
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$msbuild = $null
if (Test-Path $vswhere) {
  $vs = & $vswhere -latest -products * -requires Microsoft.Component.MSBuild -property installationPath
  if ($vs) {
    $msbuild = Join-Path $vs "MSBuild\Current\Bin\MSBuild.exe"
    Ok "VS at $vs"
    $cli = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.CLI.Support -property installationPath
    if (-not $cli) { Warn "C++/CLI support missing: VS Installer > Modify > Desktop C++ > 'C++/CLI support'" }
  }
}
if (-not $msbuild) {
  Warn "VS 2022 not found. Install with:"
  Write-Host '  winget install Microsoft.VisualStudio.2022.Community --override "--add Microsoft.VisualStudio.Workload.ManagedDesktop --add Microsoft.VisualStudio.Workload.NativeDesktop --add Microsoft.VisualStudio.Component.VC.CLI.Support --add Microsoft.Net.Component.4.8.TargetingPack --includeRecommended --passive"'
}

if ($Kinovea) {
  Step "Kinovea fork"
  if (-not (Test-Path "kinovea-rink\.git")) {
    if (Test-Path ".git") { git submodule add $KinoveaRepo kinovea-rink } else { git clone $KinoveaRepo kinovea-rink }
  }
  $sln = Get-ChildItem kinovea-rink -Recurse -Filter "Kinovea.VS2019.sln" | Select-Object -First 1
  if (-not $sln) { throw "Kinovea.VS2019.sln not found under kinovea-rink" }
  if (-not $msbuild) { throw "MSBuild not available; install VS 2022 first" }
  & $msbuild $sln.FullName /restore /m /p:Configuration=Release /p:Platform=x64 /v:minimal
  if ($LASTEXITCODE -ne 0) { throw "Kinovea build failed" }
  $exe = Get-ChildItem kinovea-rink -Recurse -Filter Kinovea.exe | Where-Object { $_.FullName -match "Release" } | Select-Object -First 1
  if ($exe) { Ok "Kinovea built: $($exe.FullName)"; [Environment]::SetEnvironmentVariable("KINOVEA_EXE", $exe.FullName, "User") }
}

Step "rink doctor"
uv run rink doctor
