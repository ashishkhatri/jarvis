# Jarvis PC setup: unpack, install, test. Everything is logged to setup-log.txt.
$ErrorActionPreference = 'Continue'
$root = $PSScriptRoot
$log  = Join-Path $root 'setup-log.txt'
Set-Content -Path $log -Value "Jarvis setup log $(Get-Date -Format s)`r`n"

function Log($text) { $text | Tee-Object -FilePath $log -Append | Out-Host }
function Step($title) { Log "`r`n===== $title =====" }
function Run([string]$exe, [string[]]$cmdArgs) {
    Log "> $exe $($cmdArgs -join ' ')"
    & $exe @cmdArgs 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append | Out-Host
    Log "(exit code $LASTEXITCODE)"
}

Step 'Unpack'
$zip = Join-Path $root 'jarvis.zip'
if (Test-Path $zip) {
    Expand-Archive -Path $zip -DestinationPath $root -Force
    Log "Unpacked to $root\jarvis"
} else { Log "No jarvis.zip found" }
$proj = Join-Path $root 'jarvis'
Set-Location $proj

Step 'uv'
$uvBin = Join-Path $env:USERPROFILE '.local\bin'
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    if (-not (Test-Path (Join-Path $uvBin 'uv.exe'))) {
        Log 'Installing uv...'
        powershell -NoProfile -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex" 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append | Out-Host
    }
    $env:Path = "$uvBin;$env:Path"
}
Run 'uv' @('--version')

Step 'LM Studio'
$model = ''
try {
    $resp = Invoke-RestMethod -Uri 'http://localhost:1234/v1/models' -TimeoutSec 10
    $ids = @($resp.data | ForEach-Object { $_.id })
    Log "Models: $($ids -join ', ')"
    $model = ($ids | Where-Object { $_ -match 'qwen3\.6' } | Select-Object -First 1)
    if (-not $model) { $model = ($ids | Where-Object { $_ -notmatch 'embed' } | Select-Object -First 1) }
    Log "Using model: $model"
} catch { Log "LM Studio not reachable on localhost:1234: $($_.Exception.Message)" }

Step '.env'
$envFile = Join-Path $proj '.env'
if (-not (Test-Path $envFile)) {
    $text = Get-Content (Join-Path $proj '.env.example') -Raw
    $text = $text -replace 'LLM_BASE_URL=.*', 'LLM_BASE_URL=http://localhost:1234/v1'
    if ($model) { $text = $text -replace 'LLM_MODEL=\S*', "LLM_MODEL=$model" }
    Set-Content -Path $envFile -Value $text -Encoding UTF8
    Log 'Created .env'
} else { Log '.env already exists, left as is' }
Get-Content $envFile | Where-Object { $_ -match '^(LLM_BASE_URL|LLM_MODEL|STT_|TTS_|AUDIO_)' } | ForEach-Object { Log "  $_" }

Step 'Install (first time downloads Python and libraries; a few minutes)'
Run 'uv' @('sync', '--extra', 'dev', '--extra', 'voice')

Step 'Tests'
Run 'uv' @('run', 'pytest', '-q')

Step 'Model check'
Run 'uv' @('run', 'jarvis', 'check')

Step 'Audio devices'
Run 'uv' @('run', 'jarvis', 'voice', '--list-devices')

Step 'Done'
Log 'Setup finished. Tell Claude it is done.'
