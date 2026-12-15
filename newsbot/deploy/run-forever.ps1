# Fallback for Windows without NSSM: keeps restarting the bot forever.
# Start it from an Administrator PowerShell at boot (Task Scheduler can launch it).
$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectDir

while ($true) {
    & ".\.venv\Scripts\python.exe" -m app.main
    Write-Host "Bot stopped. Restarting in 5 seconds..."
    Start-Sleep -Seconds 5
}
