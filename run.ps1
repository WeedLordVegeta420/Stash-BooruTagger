# Starts Stash BooruTagger at http://127.0.0.1:7860 (creates the virtualenv on first run).
param(
    [string]$HostAddress = "127.0.0.1",
    [int]$Port = 7860
)
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Creating virtual environment..."
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Could not create .venv - is Python on PATH?" }
    & $python -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw "Installing requirements failed." }
}

Write-Host "Stash BooruTagger: http://${HostAddress}:${Port}"
& $python -m uvicorn app.main:app --host $HostAddress --port $Port
