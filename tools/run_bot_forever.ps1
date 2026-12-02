$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root 'venv\Scripts\python.exe'
$log = Join-Path $root 'logs\autostart.log'

if (-not (Test-Path $python)) {
    throw "Python environment not found: $python"
}

Set-Location $root
New-Item -ItemType Directory -Force -Path (Join-Path $root 'logs') | Out-Null

while ($true) {
    Add-Content -Path $log -Value "[$(Get-Date -Format o)] starting futures-bot"
    & $python main.py *>> $log
    $exitCode = $LASTEXITCODE
    Add-Content -Path $log -Value "[$(Get-Date -Format o)] bot exited with code $exitCode; restarting in 15 seconds"
    Start-Sleep -Seconds 15
}
