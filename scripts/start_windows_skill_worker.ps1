param(
    [Parameter(Mandatory = $true)]
    [string]$SpoolDirectory
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$env:SKILL_SPOOL_DIRECTORY = $SpoolDirectory

Set-Location $root
$dockerReady = $false
for ($attempt = 0; $attempt -lt 60; $attempt++) {
    docker info *> $null
    if ($LASTEXITCODE -eq 0) {
        $dockerReady = $true
        break
    }
    Start-Sleep -Seconds 2
}

if (-not $dockerReady) {
    Write-Error "Docker Desktop did not become ready before the skill worker startup timeout."
    exit 1
}

python -m scripts.deploy
exit $LASTEXITCODE
