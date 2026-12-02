$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$runner = Join-Path $root 'tools\run_bot_forever.ps1'
$taskName = 'FuturesBot'

if (-not (Test-Path $runner)) {
    throw "Runner not found: $runner"
}

try {
    $action = New-ScheduledTaskAction `
        -Execute 'powershell.exe' `
        -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runner`""
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
    $settings = New-ScheduledTaskSettingsSet `
        -StartWhenAvailable `
        -RestartCount 999 `
        -RestartInterval (New-TimeSpan -Minutes 1)

    Register-ScheduledTask `
        -TaskName $taskName `
        -Action $action `
        -Trigger $trigger `
        -Settings $settings `
        -Description 'Run futures-bot continuously and restart it after failures' `
        -Force | Out-Null

    Write-Host "Installed scheduled task: $taskName"
    Write-Host "Start now with: Start-ScheduledTask -TaskName $taskName"
}
catch {
    # Some restricted Windows environments block Task Scheduler's CIM API.
    # Try the per-user Run key first, then the Startup folder.
    try {
        $runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
        $command = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runner`""
        New-Item -Path $runKey -Force | Out-Null
        Set-ItemProperty -Path $runKey -Name $taskName -Value $command
        Write-Host "Scheduled Task unavailable; installed per-user Run startup instead."
    }
    catch {
        $startup = [Environment]::GetFolderPath('Startup')
        $vbs = Join-Path $startup 'FuturesBot.vbs'
        @"
Set shell = CreateObject("WScript.Shell")
shell.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""$runner""", 0, False
"@ | Set-Content -Path $vbs -Encoding ASCII
        Write-Host "Run key unavailable; installed Startup-folder launcher: $vbs"
    }
}
