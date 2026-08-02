param(
    [string]$SecretPath = ""
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
if (-not $SecretPath) {
    $SecretPath = Join-Path $projectRoot ".secrets\smtp_password.dpapi"
}

$secretDirectory = Split-Path -Parent $SecretPath
New-Item -ItemType Directory -Path $secretDirectory -Force | Out-Null
$secure = Read-Host "SMTP app password" -AsSecureString
$secure | ConvertFrom-SecureString | Set-Content -LiteralPath $SecretPath -Encoding ascii -Force
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
icacls $SecretPath /inheritance:r /grant:r "$identity`:(F)" | Out-Null
Write-Output "SMTP credential encrypted with Windows DPAPI for $identity."

