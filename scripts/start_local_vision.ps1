param(
    [string]$ModelDirectory = "$env:LOCALAPPDATA\SuperHarry2\qwen4",
    [string]$PolicyFile = "$PSScriptRoot\..\.local-vision\policy.json"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$model = Join-Path $ModelDirectory "Qwen3.5-4B.gguf"
$mmproj = Join-Path $ModelDirectory "Qwen3.5-mmproj.gguf"
$server = Join-Path $ModelDirectory "llama.cpp-b13146\llama-server.exe"
if (-not (Test-Path -LiteralPath $model)) { throw "Local vision model is missing: $model" }
if (-not (Test-Path -LiteralPath $mmproj)) { throw "Local vision projector is missing: $mmproj" }
if (-not (Test-Path -LiteralPath $server)) { throw "llama.cpp server is missing: $server" }

$maxActive = 1
$idleSeconds = 300
if (Test-Path -LiteralPath $PolicyFile) {
    $policy = Get-Content -LiteralPath $PolicyFile -Raw | ConvertFrom-Json
    if ($policy.max_active -lt 1 -or $policy.max_active -gt 16) { throw "Invalid local vision policy." }
    if ($policy.idle_seconds -lt 1 -or $policy.idle_seconds -gt 86400) { throw "Invalid local vision policy." }
    $maxActive = [int]$policy.max_active
    $idleSeconds = [int]$policy.idle_seconds
}

Set-Location $root
& python -m scripts.local_vision_runtime `
    --host 127.0.0.1 `
    --port 18085 `
    --backend-port 18086 `
    --model $model `
    --mmproj $mmproj `
    --llama-server $server `
    --context-window 8192 `
    --max-active $maxActive `
    --max-queue 16 `
    --idle-seconds $idleSeconds `
    --chat-reservation-mib 4096 `
    --log-file (Join-Path $ModelDirectory "vision.log")
exit $LASTEXITCODE
