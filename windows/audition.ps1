# Install the new voice engine (first time) and play each British voice.
$root = $PSScriptRoot
$log  = Join-Path $root 'audition-log.txt'
$env:Path = "$(Join-Path $env:USERPROFILE '.local\bin');$env:Path"
$env:PYTHONUNBUFFERED = '1'
Set-Location (Join-Path $root 'jarvis')
Set-Content -Path $log -Value "Jarvis audition $(Get-Date -Format s)"
"Updating libraries (first time downloads the new voice engine)..." | Out-Host
& uv sync --extra dev --extra voice 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append | Out-Host
"`nPlaying 4 voices. The first run downloads the voice model (~330 MB)." | Out-Host
& uv run jarvis audition 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append | Out-Host
