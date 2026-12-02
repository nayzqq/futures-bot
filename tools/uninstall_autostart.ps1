$ErrorActionPreference = 'Stop'
Unregister-ScheduledTask -TaskName 'FuturesBot' -Confirm:$false -ErrorAction SilentlyContinue
Remove-ItemProperty `
    -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' `
    -Name 'FuturesBot' `
    -ErrorAction SilentlyContinue
Remove-Item `
    -Path (Join-Path ([Environment]::GetFolderPath('Startup')) 'FuturesBot.vbs') `
    -Force `
    -ErrorAction SilentlyContinue
Write-Host 'Removed scheduled task: FuturesBot'
