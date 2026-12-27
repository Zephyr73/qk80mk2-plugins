$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$CargoToml = Join-Path $Root "app\Cargo.toml"
$TargetDir = Join-Path $Root "app\target\release"
$OutDir = Join-Path $Root "dist\portable"

$cargoText = Get-Content -Path $CargoToml -Raw
if ($cargoText -match '(?ms)\[workspace\.package\][^\[]*?version\s*=\s*"([^"]+)"') {
    $AppVersion = $Matches[1]
} else {
    throw "Could not parse [workspace.package] version from $CargoToml"
}
$ZipName = "qk80-live-v$AppVersion-windows-x64.zip"
$ZipPath = Join-Path $Root "dist\$ZipName"
$SumsPath = Join-Path $Root "dist\SHA256SUMS.txt"

if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
    if (Test-Path "$env:USERPROFILE\.cargo\bin") {
        $env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"
    }
}

Write-Host "Building release binaries..."
cargo build --release --manifest-path $CargoToml
if ($LASTEXITCODE -ne 0) {
    throw "cargo build --release failed with exit code $LASTEXITCODE"
}

if (Test-Path $OutDir) {
    Remove-Item -Recurse -Force $OutDir
}
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

Copy-Item (Join-Path $TargetDir "qk80.exe") $OutDir
Copy-Item (Join-Path $TargetDir "qk80-app.exe") $OutDir
Copy-Item (Join-Path $Root "LICENSE") $OutDir
Set-Content -Path (Join-Path $OutDir "portable.txt") -Value "Portable mode enabled: all config, plugins, caches, and runtime files are stored in ./data/"

@'
QK80 MK2 Live Display — Portable Windows Bundle
===============================================

Files:
  qk80-app.exe   Native GUI + system tray daemon (pass --tray to start minimized)
  qk80.exe       Full-parity CLI tool (works standalone or controls qk80-app)
  portable.txt   Enables portable ./data/ storage beside these executables

Quick Start:
  1. Ensure your QK80 MK2 is flashed with qk80mk2-custom-firmware and set to Themes -> Live.
  2. Double-click qk80-app.exe (or run `qk80.exe run hello` from PowerShell).
  3. Browse Marketplace -> Install plugins -> Configure themes live!

Python plugins require either `uv` (recommended: https://docs.astral.sh/uv/)
or Python 3.11+ available on PATH.
'@ | Set-Content -Path (Join-Path $OutDir "PORTABLE_README.txt")

if (Test-Path $ZipPath) {
    Remove-Item -Force $ZipPath
}
Compress-Archive -Path "$OutDir\*" -DestinationPath $ZipPath

$hash = (Get-FileHash -Path $ZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
@(
    "# QK80 MK2 Live Display Portable App — v$AppVersion"
    "$hash  $ZipName"
) | Set-Content -Path $SumsPath -Encoding UTF8

Get-ChildItem $OutDir | Select-Object Name, Length | Format-Table -AutoSize
$zipSize = (Get-Item $ZipPath).Length / 1MB
Write-Host ("Created {0} ({1:N2} MB, SHA-256: {2})" -f $ZipPath, $zipSize, $hash)
