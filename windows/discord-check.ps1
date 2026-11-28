# Connect Jarvis to Discord (authorize once) and watch your mute state. Output also saved to discord-log.txt.
$root = $PSScriptRoot
$log  = Join-Path $root 'discord-log.txt'
$env:Path = "$(Join-Path $env:USERPROFILE '.local\bin');$env:Path"
$env:PYTHONUNBUFFERED = '1'
Set-Location (Join-Path $root 'jarvis')
Set-Content -Path $log -Value "Jarvis Discord check $(Get-Date -Format s)"
$cmd = @('run', 'jarvis', 'discord')
& uv @cmd 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append | Out-Host
