<#
.SYNOPSIS
    Build the Smart-Truck Docker images and pack them into ONE .tar.gz to copy to the VM.

.DESCRIPTION
    Windows dev-machine equivalent of build.sh. Builds the backend + frontend
    images (optionally the heavy ML image), then `docker save`s them to
    dist\smart-truck-<tag>.tar. Compresses to .tar.gz with .NET GZip (no gzip.exe
    needed). Transfer that + docker-compose.yml + deploy.sh + .env.deploy.example
    to the VM and run ./deploy.sh there.

.PARAMETER Tag
    Image tag (default: latest). Set IMAGE_TAG to the same value in the VM .env.

.PARAMETER WithMl
    Also build the ML image (torch/xgboost/lightgbm - large, slow).

.PARAMETER BackendOnly
    Build & bundle ONLY the backend image (skip frontend). Matches a deploy
    where the frontend service is disabled in docker-compose.yml.

.PARAMETER NoGzip
    Leave the bundle as an uncompressed .tar (faster to produce, bigger to copy).
    deploy.sh accepts either .tar or .tar.gz (pass it with --file).

.PARAMETER OutputDir
    Where to write the bundle (default: dist).

.EXAMPLE
    ./build.ps1
.EXAMPLE
    ./build.ps1 -WithMl -Tag v1.0.0
#>
[CmdletBinding()]
param(
    [string]$Tag = '',
    [switch]$WithMl,
    [switch]$BackendOnly,
    [switch]$NoGzip,
    [string]$OutputDir = 'dist'
)

$ErrorActionPreference = 'Stop'
Set-Location -Path $PSScriptRoot

function Write-Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }
function Assert-LastExit($what) {
    if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)." }
}

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "docker not found on PATH. Start Docker Desktop and retry."
}

# Default tag = git commit, so every release keeps its own images and the
# previous one stays available for rollback on the VM (see DEPLOY.md).
if (-not $Tag) {
    $Tag = (git rev-parse --short HEAD 2>$null)
    if (-not $Tag) { $Tag = Get-Date -Format 'yyyyMMddHHmm' }
}
if (git status --porcelain --untracked-files=no 2>$null) {
    Write-Warning "Uncommitted changes - the image tag ($Tag) won't match the code exactly."
}
$BackendImg  = "smart-truck-backend:$Tag"
$FrontendImg = "smart-truck-frontend:$Tag"
$MlImg       = "smart-truck-ml:$Tag"
$ChatbotImg  = "smart-truck-chatbot:$Tag"

Write-Step "Building backend image  ($BackendImg)"
docker build -f docker/Dockerfile.backend -t $BackendImg .
Assert-LastExit 'backend build'

$images = @($BackendImg)
if (-not $BackendOnly) {
    Write-Step "Building frontend image ($FrontendImg)"
    docker build -f docker/Dockerfile.frontend -t $FrontendImg .
    Assert-LastExit 'frontend build'
    Write-Step "Building chatbot image ($ChatbotImg)"
    docker build -f docker/Dockerfile.chatbot -t $ChatbotImg .
    Assert-LastExit 'chatbot build'
    $images += $FrontendImg, $ChatbotImg
} else {
    Write-Step "Skipping frontend image (-BackendOnly)"
}
if ($WithMl) {
    Write-Step "Building ML image       ($MlImg)  [heavy]"
    docker build -f docker/Dockerfile.ml -t $MlImg .
    Assert-LastExit 'ml build'
    $images += $MlImg
}

# --- Save + compress ---------------------------------------------------------
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$tar = Join-Path $OutputDir "smart-truck-$Tag.tar"

Write-Step "Saving images -> $tar"
docker save @images -o $tar
Assert-LastExit 'docker save'

$bundle = $tar
if (-not $NoGzip) {
    $gz = "$tar.gz"
    Write-Step "Compressing -> $gz"
    $in = [System.IO.File]::OpenRead($tar)
    try {
        $out = [System.IO.File]::Create($gz)
        try {
            $gzip = New-Object System.IO.Compression.GZipStream($out, [System.IO.Compression.CompressionLevel]::Fastest)
            try { $in.CopyTo($gzip) } finally { $gzip.Dispose() }
        } finally { $out.Dispose() }
    } finally { $in.Dispose() }
    Remove-Item $tar -Force
    $bundle = $gz
}

$sizeMB = [math]::Round((Get-Item $bundle).Length / 1MB, 1)
Write-Host ""
Write-Host "Built:  $($images -join ', ')" -ForegroundColor Green
Write-Host "Bundle: $bundle  ($sizeMB MB)" -ForegroundColor Green
Write-Host ""
Write-Host "Next - copy these to the VM (same folder), then run ./deploy.sh there:" -ForegroundColor DarkGray
Write-Host "   $bundle"
Write-Host "   docker-compose.yml   deploy.sh   .env.deploy.example"
Write-Host ""
Write-Host "e.g.  scp $bundle docker-compose.yml deploy.sh .env.deploy.example user@VM:/opt/smart-truck/" -ForegroundColor DarkGray
