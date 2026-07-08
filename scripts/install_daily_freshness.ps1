<#
.SYNOPSIS
    Register (or remove) a Windows Scheduled Task that runs JobSprout's
    daily freshness check independently of the Streamlit app.

.PARAMETER Action
    install (default) | uninstall

.PARAMETER Time
    Trigger time of day (default "7am"). Accepts anything New-ScheduledTaskTrigger -At parses.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\install_daily_freshness.ps1
    powershell -ExecutionPolicy Bypass -File scripts\install_daily_freshness.ps1 -Time "6:30am"
    powershell -ExecutionPolicy Bypass -File scripts\install_daily_freshness.ps1 -Action uninstall

.NOTES
    Runs as the current user (no admin needed). Uses the project venv's
    python directly so it works without 'uv' on PATH. Re-running -install
    is idempotent (replaces any existing task of the same name).
#>

param(
    [ValidateSet("install","uninstall")][string]$Action = "install",
    [string]$Time = "7am"
)

$TaskName   = "JobSproutFreshness"
$ProjectDir = "C:\Users\Andy\OneDrive\Desktop\AI Job Searcher\Job Searcher AI"
$Python     = Join-Path $ProjectDir ".venv\Scripts\python.exe"

if ($Action -eq "uninstall") {
    try {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop
        Write-Output "Uninstalled scheduled task: $TaskName"
    } catch {
        Write-Output "No task named $TaskName was registered."
    }
    return
}

if (-not (Test-Path $Python)) {
    throw "venv python not found at $Python. Run 'uv sync' first."
}

$taskAction  = New-ScheduledTaskAction -Execute $Python `
                                       -Argument "scripts\check_expired.py" `
                                       -WorkingDirectory $ProjectDir
$taskTrigger = New-ScheduledTaskTrigger -Daily -At $Time
$taskSettings = New-ScheduledTaskSettingsSet `
                  -StartWhenAvailable `
                  -AllowStartIfOnBatteries `
                  -DontStopIfGoingOnBatteries `
                  -ExecutionTimeLimit (New-TimeSpan -Minutes 15)

Register-ScheduledTask -TaskName $TaskName `
                       -Description "Daily check for expired JobSprout job postings" `
                       -Action $taskAction `
                       -Trigger $taskTrigger `
                       -Settings $taskSettings `
                       -Force | Out-Null

Write-Output ("Installed scheduled task '" + $TaskName + "' - runs daily at " + $Time + ".")
Write-Output "Manage it in Task Scheduler, or uninstall with:"
Write-Output "  powershell -ExecutionPolicy Bypass -File scripts\install_daily_freshness.ps1 -Action uninstall"
