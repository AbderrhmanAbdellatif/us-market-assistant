param(
    [Parameter(Mandatory = $true)]
    [string]$SecretPath
)

$ErrorActionPreference = "Stop"
$encrypted = (Get-Content -Raw -LiteralPath $SecretPath).Trim()
$secure = ConvertTo-SecureString $encrypted
$credential = [System.Management.Automation.PSCredential]::new("smtp", $secure)
[Console]::Out.Write($credential.GetNetworkCredential().Password)
