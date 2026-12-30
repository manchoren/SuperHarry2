param(
    [string]$ModelDirectory = "$env:LOCALAPPDATA\SuperHarry2\qwen4",
    [switch]$Register,
    [switch]$Cpu
)
$ErrorActionPreference = 'Stop'
$cudaServer = Join-Path $ModelDirectory 'dory-cuda\bin\llama-server.exe'
$useCuda = !$Cpu -and (Test-Path -LiteralPath $cudaServer)
$server = if ($useCuda) { $cudaServer } else { Join-Path $ModelDirectory 'dory-build\bin\llama-server.exe' }
$model = Join-Path $ModelDirectory 'NVIDIA-Nemotron-Labs-Dory2.0-4B-Q5_K_M.gguf'
$aliasName = 'dory2-4b-English-only'
$endpoint = 'http://127.0.0.1:18087/v1/models'
$names = foreach ($count in 1..4) {
    if ($count -eq 2) { $aliasName } else { "$aliasName-loops-$count" }
}
function Test-DoryServer {
    try {
        $catalog = Invoke-RestMethod $endpoint -TimeoutSec 3
        return @($names | Where-Object { $_ -notin $catalog.data.id }).Count -eq 0
    } catch { return $false }
}
if (Test-DoryServer) {
    $listener = Get-NetTCPConnection -LocalPort 18087 -State Listen -LocalAddress 127.0.0.1
    if ((Get-Process -Id $listener.OwningProcess).Path -ne $server) {
        throw 'Dory is already running with another build. Stop that server before changing builds.'
    }
} else {
    if (Get-NetTCPConnection -LocalPort 18087 -State Listen -ErrorAction SilentlyContinue) {
        throw 'Stop the existing Dory server before starting the loop router.'
    }
    $preset = Join-Path $ModelDirectory 'dory-loops.ini'
    $lines = foreach ($count in 1..4) {
        "[$($names[$count - 1])]"
        "model = $model"
        "override-kv = dory2.num_loops=int:$count,dory2.recurrent_kv_cache_mode=str:per_loop"
        'ctx-size = 16384'
        'threads = 6'
        'batch-size = 512'
        'parallel = 1'
        'reasoning = off'
        'no-context-shift = true'
        'jinja = true'
        'sleep-idle-seconds = 300'
        'load-on-startup = false'
        if ($useCuda) {
            'device = CUDA0'
            'gpu-layers = all'
            'flash-attn = on'
        }
    }
    [IO.File]::WriteAllLines($preset, [string[]]$lines, [Text.UTF8Encoding]::new($false))
    $arguments = @('--models-preset', ('"' + $preset + '"'), '--models-max', '1',
                   '--host', '127.0.0.1', '--port', '18087')
    $process = Start-Process -FilePath $server -ArgumentList $arguments -WindowStyle Hidden -PassThru -RedirectStandardError (Join-Path $ModelDirectory 'dory-error.log') -RedirectStandardOutput (Join-Path $ModelDirectory 'dory.log')
    $deadline = (Get-Date).AddMinutes(3)
    while (!(Test-DoryServer)) {
        if ($process.HasExited -or (Get-Date) -gt $deadline) {
            throw "Dory failed to start. See $ModelDirectory\dory-error.log"
        }
        Start-Sleep -Seconds 2
    }
}
Write-Output "Dory ready at $endpoint"
if ($Register) {
    $secrets = Join-Path $PSScriptRoot '..\.secrets'
    $payload = @{
        doryTrial = $true
        password = (Get-Content "$secrets\omniroute_initial_password" -Raw).Trim()
        inference = (Get-Content "$secrets\omniroute_api_key" -Raw).Trim()
        management = (Get-Content "$secrets\omniroute_management_token" -Raw).Trim()
    }
    $container = docker compose -f "$PSScriptRoot\..\compose.yaml" -f "$PSScriptRoot\..\compose.gateway.yaml" ps -q omniroute
    if (!$container) { throw 'OmniRoute is not running.' }
    $code = [Convert]::ToBase64String([IO.File]::ReadAllBytes("$PSScriptRoot\bootstrap-gateway.cjs"))
    $payload | ConvertTo-Json -Compress | docker exec -i $container node -e "eval(Buffer.from('$code','base64').toString())"
    if ($LASTEXITCODE) { throw 'Dory registration failed.' }
}
