# Runs the bot 24/7 on Windows with automatic restart.
# Usage (Administrator PowerShell):
#   .\deploy\install-windows-service.ps1
# Requires NSSM: https://nssm.cc/download  (put nssm.exe in PATH or pass -NssmPath)

param(
    [string]$ServiceName = "TelegramNewsBot",
    [string]$NssmPath = "nssm.exe"
)

$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $ProjectDir ".venv\Scripts\python.exe"

if (-not (Test-Path $Python)) {
    throw "Python venv not found at $Python. Create it first: python -m venv .venv"
}

$nssm = Get-Command $NssmPath -ErrorAction SilentlyContinue
if (-not $nssm) {
    throw "nssm.exe not found. Download NSSM and add it to PATH, or pass -NssmPath C:\nssm\win64\nssm.exe"
}

$existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "Service $ServiceName already exists; updating configuration."
} else {
    & $nssm.Source install $ServiceName $Python "-m app.main"
}

& $nssm.Source set $ServiceName AppDirectory $ProjectDir
& $nssm.Source set $ServiceName DisplayName "Telegram News Bot"
& $nssm.Source set $ServiceName Description "Publishes rewritten news from monitored Telegram channels."
& $nssm.Source set $ServiceName Start SERVICE_AUTO_START
& $nssm.Source set $ServiceName AppStdout (Join-Path $ProjectDir "logs\service-stdout.log")
& $nssm.Source set $ServiceName AppStderr (Join-Path $ProjectDir "logs\service-stderr.log")
& $nssm.Source set $ServiceName AppRotateFiles 1
& $nssm.Source set $ServiceName AppRotateBytes 5242880
& $nssm.Source set $ServiceName AppExit Default Restart
& $nssm.Source set $ServiceName AppRestartDelay 5000

if ($existing) {
    & $nssm.Source restart $ServiceName
} else {
    & $nssm.Source start $ServiceName
}

Write-Host "Done. Service: $ServiceName"
Write-Host "Check status: Get-Service $ServiceName"
