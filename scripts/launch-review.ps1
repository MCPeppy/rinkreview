<#
.SYNOPSIS
  Open a game's pano and tracked proxies side by side in Kinovea.
.EXAMPLE
  scripts\launch-review.ps1 2026-12-06_chisago_main
#>
param([Parameter(Mandatory=$true)][string]$Game)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$gdir = Join-Path $Root "games\$Game"
if (-not (Test-Path "$gdir\game.json")) { throw "No game.json in $gdir (run: uv run rink ingest ...)" }
$pano = Join-Path $gdir "derived\proxies\pano_full.mp4"
$trk  = Join-Path $gdir "derived\proxies\trk_full.mp4"
foreach ($f in @($pano, $trk)) { if (-not (Test-Path $f)) { throw "Missing proxy $f (run: uv run rink proxies $Game)" } }

$exe = $env:KINOVEA_EXE
if (-not $exe) {
  $exe = Get-ChildItem (Join-Path $Root "kinovea-rink") -Recurse -Filter Kinovea.exe -ErrorAction SilentlyContinue |
         Where-Object { $_.FullName -match "Release" } | Select-Object -First 1 -ExpandProperty FullName
}
if (-not $exe) { $exe = "${env:ProgramFiles}\Kinovea\Kinovea.exe" }
if (-not (Test-Path $exe)) { throw "Kinovea.exe not found. Build it (scripts\setup.ps1 -Kinovea) or set KINOVEA_EXE." }

# Same-named .kva beside each proxy carries period/goal keyframes once the KVA writer exists (needs the M0 golden KVA).
foreach ($f in @($pano, $trk)) {
  $kva = [IO.Path]::ChangeExtension($f, ".kva")
  if (-not (Test-Path $kva)) { Write-Host "note: no $kva yet; open annotations with File > Load annotations once generated" }
}
& $exe -video $pano -video2 $trk
