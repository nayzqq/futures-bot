$ErrorActionPreference = 'Stop'
$path = Join-Path $PSScriptRoot '..\last_keepalive.json'
$payload = @{ updated_at = (Get-Date).ToUniversalTime().ToString('o'); purpose = 'keep GitHub Actions schedule enabled' } |
    ConvertTo-Json -Compress
Set-Content -LiteralPath $path -Value $payload -Encoding utf8
Write-Output "Updated $path"
