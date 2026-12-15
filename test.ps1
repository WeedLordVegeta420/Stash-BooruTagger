# Runs the test suite (installs pytest into .venv the first time).
#
#   .\test.ps1                          run every test
#   .\test.ps1 tests\test_rules.py      one file
#   .\test.ps1 -k undo                  tests whose name contains "undo"
#   .\test.ps1 -x --lf                  stop at the first failure; rerun only last run's failures
#
# Anything after .\test.ps1 is passed to pytest as is (see .\test.ps1 --help).
# Exits with pytest's exit code (0 = all passed), so it can gate a commit or CI step.
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    # run.ps1 decides between the CPU and GPU builds; the tests work with either.
    throw "No .venv yet: run .\run.ps1 once (it creates it), then .\test.ps1 again."
}

& $python -c "import pytest" *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing test tools (requirements-dev.txt)..."
    & $python -m pip install -q -r requirements-dev.txt
    if ($LASTEXITCODE -ne 0) { throw "Could not install requirements-dev.txt." }
}

& $python -m pytest @args
exit $LASTEXITCODE
