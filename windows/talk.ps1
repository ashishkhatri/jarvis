# Start Jarvis voice on the PC. Output is also saved to voice-log.txt for Claude to read.
$ErrorActionPreference = 'Continue'
$root = $PSScriptRoot
$log  = Join-Path $root 'voice-log.txt'
$env:Path = "$(Join-Path $env:USERPROFILE '.local\bin');$env:Path"
$env:PYTHONUNBUFFERED = '1'
Set-Location (Join-Path $root 'jarvis')
Set-Content -Path $log -Value "Jarvis voice log $(Get-Date -Format s)"

function Run([string[]]$cmdArgs) {
    & uv @cmdArgs 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append | Out-Host
}

& uv sync --extra dev --extra voice 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append | Out-Host
"`n--- Loading... when Jarvis greets you, say 'Hey Jarvis'. Close this window to stop. ---" | Tee-Object -FilePath $log -Append | Out-Host
Run @('run', 'jarvis', 'voice')
