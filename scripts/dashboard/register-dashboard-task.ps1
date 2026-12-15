# Registers the Task Scheduler job that starts the dashboard (scripts\serve_dashboard.py) at logon - no admin needed.
#
#     powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dashboard\register-dashboard-task.ps1
#         -NoStart      register only (default: also start it now)
#         -Unregister   remove the task (the running server keeps running: stop it with start-dashboard.ps1 -Stop)
#
# The task runs .venv\Scripts\pythonw.exe (no window) as the logged-in user, only while that user is logged in.
# No time limit; if it fails to start, Task Scheduler retries every minute. serve_dashboard.py itself waits for the
# Tailscale address and re-binds when it appears, so the task does not need restarting for that.
param(
    [switch]$NoStart,
    [switch]$Unregister,
    [string]$ProjectDir = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
)

$TaskName = "SiteBlitz Lead Generator dashboard (logon)"

if ($Unregister) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop
    Write-Output "Removed task '$TaskName'."
    exit 0
}

$pythonw = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
$script = Join-Path $ProjectDir "scripts\serve_dashboard.py"
$index = Join-Path $ProjectDir "frontend\dist\index.html"
if (-not (Test-Path $pythonw)) { Write-Error "pythonw not found at $pythonw (create the .venv first)"; exit 2 }
if (-not (Test-Path $script)) { Write-Error "Script not found at $script"; exit 2 }
if (-not (Test-Path $index)) { Write-Error "No built frontend: run 'npm run build' in $ProjectDir\frontend first"; exit 2 }

$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$script`"" -WorkingDirectory $ProjectDir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
    -Description "SiteBlitz Lead Generator dashboard on 127.0.0.1:8730 and the Tailscale address (scripts\serve_dashboard.py). Log: %LOCALAPPDATA%\SiteBlitzLeadGen\logs\dashboard.log" `
    -Force -ErrorAction Stop | Out-Null
Write-Output "Registered task '$TaskName' (at logon of $user)."

if (-not $NoStart) {
    Start-ScheduledTask -TaskName $TaskName
    Write-Output "Started. Address: http://desktop-ejj0kne-1.tail753754.ts.net:8730/  (this PC: http://127.0.0.1:8730/)"
}
