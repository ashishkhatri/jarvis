# Re-run the model check (finds the thinking on/off switch). Output also saved to check-log.txt.
$root = $PSScriptRoot
$log  = Join-Path $root 'check-log.txt'
$env:Path = "$(Join-Path $env:USERPROFILE '.local\bin');$env:Path"
$env:PYTHONUNBUFFERED = '1'
Set-Location (Join-Path $root 'jarvis')
Set-Content -Path $log -Value "Jarvis check $(Get-Date -Format s)"
& uv run pytest -q 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append | Out-Host
& uv run jarvis check 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append | Out-Host
