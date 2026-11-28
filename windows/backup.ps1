# Save Jarvis's memory to jarvis-backup.zip in this folder (safe while Jarvis is running).
$root = $PSScriptRoot
$env:Path = "$(Join-Path $env:USERPROFILE '.local\bin');$env:Path"
Set-Location (Join-Path $root 'jarvis')
& uv run jarvis backup (Join-Path $root 'jarvis-backup.zip')
