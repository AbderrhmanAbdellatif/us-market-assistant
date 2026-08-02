$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$settings = Get-Content -Raw (Join-Path $projectRoot "config\settings.json") | ConvertFrom-Json
Set-Location $projectRoot
& $settings.runtime.python -m alert_engine.service
exit $LASTEXITCODE
