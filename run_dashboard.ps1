$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$settings = Get-Content -Raw (Join-Path $projectRoot "config\settings.json") | ConvertFrom-Json
Set-Location $projectRoot
& $settings.runtime.python -m streamlit run dashboard\app.py `
    --server.address 127.0.0.1 `
    --server.port 8501 `
    --server.headless true `
    --browser.gatherUsageStats false
exit $LASTEXITCODE

