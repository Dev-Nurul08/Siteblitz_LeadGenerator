# Registers a Task Scheduler task that starts the leads service at logon. NOT run by the build: the owner runs it.
#   register-leads-api-task.ps1            register (current user, no admin)
#   register-leads-api-task.ps1 -Unregister
param([switch]$Unregister, [switch]$NoStart)
$name = "SiteBlitz Leads API (logon)"
if ($Unregister) { Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue; "removed $name"; exit 0 }
$script = Join-Path $PSScriptRoot "start-leads-api.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Description "SiteBlitz leads service on 127.0.0.1:8731" -Force | Out-Null
"registered $name"
if (-not $NoStart) { Start-ScheduledTask -TaskName $name }
