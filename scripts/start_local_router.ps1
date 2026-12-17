param(
    [string]$ModelDirectory = "$env:LOCALAPPDATA\SuperHarry2\qwen4",
    [string]$PolicyFile = "$PSScriptRoot\..\.local-router\policy.json"
)
$ErrorActionPreference = 'Stop'
$startup = 'large'
$minutes = 15
if (Test-Path -LiteralPath $PolicyFile) {
    $policy = Get-Content -LiteralPath $PolicyFile -Raw | ConvertFrom-Json
    if ($policy.startup -notin 'large','small','none' -or
        $policy.minutes -notin 0,5,10,15,30,60) {
        throw 'Invalid local model policy.'
    }
    $startup = $policy.startup
    $minutes = [int]$policy.minutes
}
$seconds = if ($minutes -eq 0) { -1 } else { $minutes * 60 }
$source = Join-Path $ModelDirectory 'router.ini'
$preset = Join-Path $ModelDirectory 'router-active.ini'
$lines = foreach ($line in Get-Content -LiteralPath $source -Encoding UTF8) {
    if ($line -match '^\s*(load-on-startup|sleep-idle-seconds)\s*=') { continue }
    $line
    if ($line -match '^\s*\[(large|small)\]\s*$') {
        "load-on-startup = $(($Matches[1] -eq $startup).ToString().ToLowerInvariant())"
        "sleep-idle-seconds = $seconds"
    }
}
[IO.File]::WriteAllLines($preset, [string[]]$lines, [Text.UTF8Encoding]::new($false))
$server = Join-Path $ModelDirectory 'llama.cpp-b13146\llama-server.exe'
& $server --models-preset $preset --models-max 1 --host 127.0.0.1 --port 18084 --log-file (Join-Path $ModelDirectory 'router.log')
exit $LASTEXITCODE
