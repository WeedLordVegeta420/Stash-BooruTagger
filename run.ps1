# Starts Stash BooruTagger at http://127.0.0.1:7860 (creates the virtualenv on first run).
#
#   .\run.ps1                 start (first run installs the CPU build)
#   .\run.ps1 -Update         update to the latest version, then start (stop the app first)
#   .\run.ps1 -Gpu            use the NVIDIA GPU build (requirements-gpu.txt, ~1.6 GB of CUDA libraries)
#   .\run.ps1 -Cpu            switch back to the CPU build
#   .\run.ps1 -Port 8080
#
# The app has no login and full access to your Stash: keep the default host address 127.0.0.1
# (this computer only). Another -HostAddress, e.g. 0.0.0.0, opens it to your whole network.
#
# -Gpu / -Cpu only reinstall when the other build is installed; once switched, plain .\run.ps1 keeps it.
# Whenever the requirements change (e.g. after an update), the next start installs them.
param(
    [string]$HostAddress = "127.0.0.1",
    [int]$Port = 7860,
    [switch]$Gpu,
    [switch]$Cpu,
    [switch]$Update,
    # Where -Update looks for releases when this folder isn't a git clone.
    [string]$Repository = "WeedLordVegeta420/Stash-BooruTagger"
)
$ErrorActionPreference = "Stop"
$env:PIP_DISABLE_PIP_VERSION_CHECK = "1"
Set-Location -Path $PSScriptRoot

if ($Gpu -and $Cpu) { throw "Use either -Gpu or -Cpu, not both." }

function Get-AppVersion([string]$Folder) {
    $init = Join-Path $Folder "app\__init__.py"
    if ((Test-Path $init) -and ((Get-Content -Raw $init) -match '__version__\s*=\s*"([^"]+)"')) { return $Matches[1] }
    return "0"
}

# ---- -Update: get the newest code, then start this script again (the new copy of it) ----------
if ($Update) {
    $before = Get-AppVersion $PSScriptRoot
    if ((Test-Path (Join-Path $PSScriptRoot ".git")) -and (Get-Command git -ErrorAction SilentlyContinue)) {
        # A git clone: pull the branch it's on. Refuses (and changes nothing) if you edited files.
        Write-Host "Updating with git pull..."
        git pull --ff-only
        if ($LASTEXITCODE -ne 0) { throw "git pull failed: see above (files you changed locally stop an update)." }
    }
    else {
        # A downloaded copy: unpack the latest release over it. Your settings (config.json), data/,
        # models/ and .venv aren't in a release, so they're kept.
        $headers = @{ "User-Agent" = "Stash-BooruTagger-updater" }
        try {
            $tag = (Invoke-RestMethod -Headers $headers "https://api.github.com/repos/$Repository/releases/latest").tag_name
        }
        catch {  # no release page yet: the highest version tag
            $tag = (Invoke-RestMethod -Headers $headers "https://api.github.com/repos/$Repository/tags").name |
                Where-Object { $_ -match '^v\d+(\.\d+){1,3}$' } | Sort-Object { [version]$_.Substring(1) } | Select-Object -Last 1
        }
        if (-not $tag) { throw "No release of $Repository found." }
        if ([version]$tag.Substring(1) -le [version](Get-AppVersion $PSScriptRoot)) {
            Write-Host "Already up to date ($tag)."
        }
        else {
            Write-Host "Downloading $tag..."
            $temp = Join-Path ([IO.Path]::GetTempPath()) ("boorutagger-update-" + [guid]::NewGuid())
            New-Item -ItemType Directory $temp | Out-Null
            try {
                $zip = Join-Path $temp "release.zip"
                Invoke-WebRequest -Headers $headers -OutFile $zip "https://github.com/$Repository/archive/refs/tags/$tag.zip"
                Expand-Archive $zip (Join-Path $temp "x")
                $source = Get-ChildItem (Join-Path $temp "x") -Directory | Select-Object -First 1
                if (-not (Test-Path (Join-Path $source.FullName "app\__init__.py"))) { throw "The download doesn't look like this app." }
                # Code folders are replaced whole, so files a release removed don't linger.
                foreach ($folder in "app", "static", "tests", "tools", "docs") {
                    $path = Join-Path $PSScriptRoot $folder
                    if (Test-Path $path) { Remove-Item -Recurse -Force $path }
                }
                Copy-Item -Recurse -Force (Join-Path $source.FullName "*") $PSScriptRoot
            }
            finally { Remove-Item -Recurse -Force $temp -ErrorAction SilentlyContinue }
        }
    }
    $after = Get-AppVersion $PSScriptRoot
    if ($after -ne $before) { Write-Host "Updated from $before to $after. See CHANGELOG.md for what's new." }
    # Start the updated script, with the same options minus -Update.
    $options = @{} + $PSBoundParameters
    $options.Remove("Update")
    & (Join-Path $PSScriptRoot "run.ps1") @options
    exit $LASTEXITCODE
}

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

# Install the requirements again whenever they've changed since the last start (e.g. after an
# update), for whichever build is installed. A stamp in .venv remembers what was installed.
$requirements = if (Test-Package "onnxruntime-gpu") { "requirements-gpu.txt" } else { "requirements.txt" }
$stamp = Join-Path $PSScriptRoot ".venv\boorutagger-requirements.txt"
$wanted = "${requirements}:" + (Get-FileHash $requirements -Algorithm SHA256).Hash
if (-not (Test-Path $stamp) -or (Get-Content -Raw $stamp).Trim() -ne $wanted) {
    Write-Host "Checking the installed packages against $requirements..."
    Invoke-Pip install -q -r $requirements
    Set-Content -Path $stamp -Value $wanted
}

if ($HostAddress -notin @("127.0.0.1", "localhost", "::1")) {
    Write-Warning ("Listening on $HostAddress : anyone who can reach this address can change your Stash " +
                   "tags with no password. Use the default 127.0.0.1 unless you trust your whole network.")
}
Write-Host "Stash BooruTagger $(Get-AppVersion $PSScriptRoot): http://${HostAddress}:${Port}"
& $python -m uvicorn app.main:app --host $HostAddress --port $Port
