<#
.SYNOPSIS
  Register (or remove) the Windows Task Scheduler job that runs the daily pipeline.

.DESCRIPTION
  Runs  <project>\.venv\Scripts\python.exe scripts\run_pipeline.py --scheduled --log-file auto
  every day at pipeline.schedule_time (default 08:00) in pipeline.timezone (default Asia/Kolkata),
  converted to this computer's time zone. The task:
    - runs as the current user, only while that user is logged on (the Claude Code CLI login
      and the project files belong to that user; no password is stored),
    - starts as soon as possible if the computer was off/asleep at 08:00 (StartWhenAvailable),
    - needs a network connection, never runs twice at once, and is stopped after 3 hours.
  The computer must be powered on (or wake up) and the user logged on for the task to run.

.EXAMPLE
  .\scripts\install_daily_task.ps1 -WhatIf      # show what would be registered
  .\scripts\install_daily_task.ps1              # register / update
  .\scripts\install_daily_task.ps1 -Uninstall   # remove
  Start-ScheduledTask -TaskName "GlobalJobEngine-Daily"   # run it now (test)
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$TaskName = "GlobalJobEngine-Daily",
    [string]$Time = "08:00",
    [string]$TimeZoneId = "India Standard Time",   # Windows id for Asia/Kolkata
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$Script = Join-Path $Root "scripts\run_pipeline.py"

if ($Uninstall) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        if ($PSCmdlet.ShouldProcess($TaskName, "Unregister scheduled task")) {
            Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
            Write-Host "Removed task $TaskName"
        }
    } else {
        Write-Host "Task $TaskName does not exist"
    }
    return
}

if (-not (Test-Path $Python)) { throw "Virtual environment not found: $Python (see README: python -m venv .venv)" }
if (-not (Test-Path $Script)) { throw "Pipeline script not found: $Script" }

# 08:00 in the pipeline time zone -> local clock time on this machine
$sourceTz = [System.TimeZoneInfo]::FindSystemTimeZoneById($TimeZoneId)
$localTz = [System.TimeZoneInfo]::Local
$parts = $Time.Split(":")
$today = [DateTime]::SpecifyKind([DateTime]::Today.AddHours([int]$parts[0]).AddMinutes([int]$parts[1]), "Unspecified")
$localTime = [System.TimeZoneInfo]::ConvertTime($today, $sourceTz, $localTz)
if ($localTz.Id -ne $sourceTz.Id) {
    Write-Warning ("This computer uses '{0}'. {1} {2} = {3:HH:mm} local time; the task is registered for {3:HH:mm}. " +
                   "Re-run this script if the computer's time zone or daylight saving changes." -f `
                   $localTz.Id, $Time, $TimeZoneId, $localTime)
}

$action = New-ScheduledTaskAction -Execute $Python `
    -Argument ('"{0}" --scheduled --log-file auto' -f $Script) -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -Daily -At $localTime
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 3) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) `
    -LogonType Interactive -RunLevel Limited

Write-Host "Task:      $TaskName"
Write-Host ("Schedule:  daily at {0:HH:mm} local ({1} {2})" -f $localTime, $Time, $TimeZoneId)
Write-Host "Command:   `"$Python`" `"$Script`" --scheduled --log-file auto"
Write-Host "Directory: $Root"
Write-Host "Logs:      $Root\logs\pipeline\pipeline_<timestamp>.log"

if ($PSCmdlet.ShouldProcess($TaskName, "Register scheduled task")) {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
        -Principal $principal -Description "Global Job Discovery Engine daily pipeline (M12)" -Force | Out-Null
    Write-Host "Registered. Test it now with: Start-ScheduledTask -TaskName $TaskName"
}
