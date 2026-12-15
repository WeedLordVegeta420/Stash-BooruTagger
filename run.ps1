# Starts Stash BooruTagger at http://127.0.0.1:7860 (creates the virtualenv on first run).
#
#   .\run.ps1                 start (first run installs the CPU build)
#   .\run.ps1 -Gpu            use the NVIDIA GPU build (requirements-gpu.txt, ~1.6 GB of CUDA libraries)
#   .\run.ps1 -Cpu            switch back to the CPU build
#   .\run.ps1 -Port 8080
#
# The app has no login and full access to your Stash: keep the default host address 127.0.0.1
# (this computer only). Another -HostAddress, e.g. 0.0.0.0, opens it to your whole network.
#
# -Gpu / -Cpu only reinstall when the other build is installed; once switched, plain .\run.ps1 keeps it.
param(
    [string]$HostAddress = "127.0.0.1",
    [int]$Port = 7860,
    [switch]$Gpu,
    [switch]$Cpu
)
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

if ($Gpu -and $Cpu) { throw "Use either -Gpu or -Cpu, not both." }

function Invoke-Pip {
    & $python -m pip @args
    if ($LASTEXITCODE -ne 0) { throw "pip $($args -join ' ') failed." }
}

function Test-Package([string]$Name) {
    & $python -m pip show -q $Name *> $null
    return $LASTEXITCODE -eq 0
}

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Creating virtual environment..."
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Could not create .venv - is Python on PATH?" }
    $requirements = if ($Gpu) { "requirements-gpu.txt" } else { "requirements.txt" }
    Write-Host "Installing $requirements..."
    Invoke-Pip install -r $requirements
}
elseif ($Gpu -and -not (Test-Package "onnxruntime-gpu")) {
    # The CPU and GPU builds both provide the "onnxruntime" module, so remove one before the other.
    Write-Host "Switching to the GPU build of onnxruntime..."
    if (Test-Package "onnxruntime") { Invoke-Pip uninstall -y onnxruntime }
    Invoke-Pip install -r requirements-gpu.txt
}
elseif ($Cpu -and (Test-Package "onnxruntime-gpu")) {
    Write-Host "Switching to the CPU build of onnxruntime..."
    Invoke-Pip uninstall -y onnxruntime-gpu
    Invoke-Pip install -r requirements.txt
}

if ($HostAddress -notin @("127.0.0.1", "localhost", "::1")) {
    Write-Warning ("Listening on $HostAddress : anyone who can reach this address can change your Stash " +
                   "tags with no password. Use the default 127.0.0.1 unless you trust your whole network.")
}
Write-Host "Stash BooruTagger: http://${HostAddress}:${Port}"
& $python -m uvicorn app.main:app --host $HostAddress --port $Port
