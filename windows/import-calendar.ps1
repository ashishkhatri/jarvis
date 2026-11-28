# Import a calendar export (Google's .zip or an .ics file) into Jarvis. Output also saved to import-log.txt.
param([string]$File)
$root = $PSScriptRoot
$log  = Join-Path $root 'import-log.txt'
$env:Path = "$(Join-Path $env:USERPROFILE '.local\bin');$env:Path"
$env:PYTHONUNBUFFERED = '1'
Set-Location (Join-Path $root 'jarvis')
Set-Content -Path $log -Value "Jarvis calendar import $(Get-Date -Format s)"
$cmd = @('run', 'jarvis', 'import-calendar')
if ($File) { $cmd += $File }
& uv @cmd 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append | Out-Host
