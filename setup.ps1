# Zero-footprint portable bootstrapper wrapper for Windows PowerShell 5.1 / 7+
# Runs setup.py strictly inside this folder without installing anything globally.
param(
    [switch]$SkipBinaries,
    [switch]$SkipVenv,
    [switch]$Force,
    [switch]$VerifyOnly
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ScriptDir

$PythonExe = $null
if (Get-Command python -ErrorAction SilentlyContinue) {
    $PythonExe = (Get-Command python).Source
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    $PythonExe = (Get-Command py).Source
}

if (-not $PythonExe) {
    Write-Host "[TIDM SETUP] Python 3.10+ is required to create the isolated .venv." -ForegroundColor Red
    Write-Host "Please install Python 3.10+ from https://www.python.org/downloads/ and re-run setup.ps1."
    exit 1
}

$SetupArgs = @((Join-Path $ScriptDir "setup.py"))
if ($SkipBinaries) { $SetupArgs += "--skip-binaries" }
if ($SkipVenv)     { $SetupArgs += "--skip-venv" }
if ($Force)        { $SetupArgs += "--force" }
if ($VerifyOnly)   { $SetupArgs += "--verify-only" }

Write-Host "[TIDM SETUP] Starting portable setup inside: $ScriptDir" -ForegroundColor Cyan
Write-Host "[TIDM SETUP] Nothing will be added to your global OS PATH or installed globally." -ForegroundColor DarkGray

& $PythonExe @SetupArgs
exit $LASTEXITCODE
