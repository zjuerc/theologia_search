[CmdletBinding()]
param(
    [string]$PythonExe = 'python',
    [string]$IsccPath = '',
    [string]$LibraryDir = '',
    [string]$ModelsDir = ''
)

$ErrorActionPreference = 'Stop'
$InstallerDir = $PSScriptRoot
$ProjectRoot = Split-Path -Parent $InstallerDir
Set-Location -LiteralPath $ProjectRoot

if ((git branch --show-current) -ne 'master') {
    throw 'Build the public installer from master.'
}
if (!$LibraryDir) { $LibraryDir = Join-Path $ProjectRoot 'generated' }
if (!$ModelsDir) {
    $ModelsDir = & $PythonExe -c 'from library_pipeline.model_paths import models_directory; print(models_directory())'
    if ($LASTEXITCODE -ne 0) { throw 'Could not locate build-time Qwen snapshots. Pass -ModelsDir.' }
}
$ModelsDir = (Resolve-Path -LiteralPath $ModelsDir).Path

if (!$IsccPath) {
    $candidates = @(
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
    )
    $IsccPath = $candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
}
if (!$IsccPath -or !(Test-Path -LiteralPath $IsccPath -PathType Leaf)) {
    throw 'Inno Setup ISCC.exe was not found. Install Inno Setup 6.7 or pass -IsccPath.'
}

$version = & $PythonExe -c 'from build_index import DATASET_VERSION; print(DATASET_VERSION)'
if ($LASTEXITCODE -ne 0 -or $version -notmatch '^\d+\.\d+\.\d+$') {
    throw 'Could not read the public release version.'
}
$run = Join-Path $ProjectRoot ('build\public-installer\' + [guid]::NewGuid().ToString('N'))
$release = Join-Path $ProjectRoot ("release\public-v$version-" + (Get-Date -Format 'yyyyMMdd-HHmmss'))
$stage = Join-Path $run 'stage'
$dist = Join-Path $run 'dist'
$compiled = Join-Path $run 'setup'
New-Item -ItemType Directory -Path $stage,$compiled | Out-Null
Write-Host "Build staging: $run"

& $PythonExe (Join-Path $InstallerDir 'stage_public.py') $LibraryDir $stage --models-dir $ModelsDir
if ($LASTEXITCODE -ne 0) { throw 'Public library or model verification failed.' }

& $PythonExe -m PyInstaller --noconfirm --clean --distpath $dist --workpath (Join-Path $run 'freeze') (Join-Path $InstallerDir 'TheologiaSearch.spec')
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }

$payload = Join-Path $dist 'TheologiaSearch'
$resources = Join-Path $payload '_internal'
Copy-Item -LiteralPath (Join-Path $stage 'generated'),(Join-Path $stage 'model-receipts') -Destination $resources -Recurse
Copy-Item -LiteralPath (Join-Path $stage 'runtime-notices') -Destination (Join-Path $resources 'license') -Recurse

$packagedExe = Join-Path $payload 'TheologiaSearch.exe'
$oldBackend = $env:THEOLOGIA_SEARCH_BACKEND
$oldModels = $env:THEOLOGIA_MODELS_DIR
$oldAppData = $env:LOCALAPPDATA
$oldQt = $env:QT_QPA_PLATFORM
try {
    $env:LOCALAPPDATA = Join-Path $ProjectRoot ('build\smoke-' + [guid]::NewGuid().ToString('N').Substring(0,8))
    $env:QT_QPA_PLATFORM = 'offscreen'
    $env:THEOLOGIA_SEARCH_BACKEND = 'auto'
    $env:THEOLOGIA_MODELS_DIR = Join-Path $run 'no-models'
    $report = Join-Path $run 'smoke-regular.json'
    $process = Start-Process -FilePath $packagedExe -ArgumentList @('--self-test','--self-test-report',('"' + $report + '"')) -Wait -WindowStyle Hidden -PassThru
    if ($process.ExitCode -ne 0) { throw "Packaged regular search failed. See $report." }

    $env:THEOLOGIA_MODELS_DIR = $ModelsDir
    $report = Join-Path $run 'smoke-semantic.json'
    $process = Start-Process -FilePath $packagedExe -ArgumentList @('--self-test-semantic','--self-test-report',('"' + $report + '"'),'--self-test-query','forgiveness','--self-test-query','forgiveness') -Wait -WindowStyle Hidden -PassThru
    if ($process.ExitCode -ne 0) { throw "Packaged semantic search failed. See $report." }
    $audit = Get-Content -LiteralPath $report -Raw | ConvertFrom-Json
    if ($audit.runtime.embedding.calls -lt 1 -or !$audit.runtime.reranking.reranking -or $audit.runtime.reranking.policy.reranking -ne 'cpu') {
        throw "Packaged semantic search did not exercise both CPU models. See $report."
    }
} finally {
    $env:THEOLOGIA_SEARCH_BACKEND = $oldBackend
    $env:THEOLOGIA_MODELS_DIR = $oldModels
    $env:LOCALAPPDATA = $oldAppData
    $env:QT_QPA_PLATFORM = $oldQt
}

& $PythonExe (Join-Path $InstallerDir 'verify_package.py') $payload
if ($LASTEXITCODE -ne 0) { throw 'Packaged payload validation failed.' }

$manifest = Join-Path $stage 'qwen_downloads.iss'
$payloadBytes = [int64](Get-ChildItem -LiteralPath $payload -Recurse -File | Measure-Object -Sum Length).Sum
& $IsccPath "/O$compiled" "/DAppVersion=$version" "/DDistDir=$payload" "/DQwenDownloads=$manifest" "/DInstalledBytes=$payloadBytes" (Join-Path $InstallerDir 'TheologiaSearch.iss')
if ($LASTEXITCODE -ne 0) { throw 'Inno Setup failed.' }

$files = @(Get-ChildItem -LiteralPath $compiled -File | Sort-Object Name)
if (!$files -or ($files | Where-Object Length -ge 2GB)) { throw 'Installer output is missing or exceeds the release asset limit.' }
New-Item -ItemType Directory -Path $release | Out-Null
foreach ($file in $files) { Copy-Item -LiteralPath $file.FullName -Destination $release }
$checksums = $files | ForEach-Object {
    $hash = (Get-FileHash -LiteralPath (Join-Path $release $_.Name) -Algorithm SHA256).Hash.ToLowerInvariant()
    "$hash  $($_.Name)"
}
$checksums | Set-Content -LiteralPath (Join-Path $release 'SHA256SUMS.txt') -Encoding ascii
Write-Host "Created public installer: $release"
