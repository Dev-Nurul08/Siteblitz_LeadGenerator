# Start, stop or check the dashboard server (scripts\serve_dashboard.py).
#
#     powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dashboard\start-dashboard.ps1            start
#     ... start-dashboard.ps1 -Stop        stop (e.g. before a long import or a git pull)
#     ... start-dashboard.ps1 -Status      process + /health answer
#
# Start goes through the logon task when it is registered (register-dashboard-task.ps1), so there is one way it runs.
param([switch]$Stop, [switch]$Status)

$TaskName = "SiteBlitz Lead Generator dashboard (logon)"
$ProjectDir = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)

function Get-DashboardProcess {
    # The .venv pythonw.exe is a launcher that starts the real interpreter (pythonw3.13.exe for Store Python) as a
    # child: both carry the script path.
    Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" |
        Where-Object { $_.CommandLine -like "*serve_dashboard.py*" }
}

if ($Stop) {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($task -and $task.State -eq "Running") { Stop-ScheduledTask -TaskName $TaskName }
    # Stopping the task ends only the launcher; the interpreter it started is stopped by its command line.
    Get-DashboardProcess | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Write-Output "Dashboard stopped."
    exit 0
}

if ($Status) {
    $procs = @(Get-DashboardProcess)
    Write-Output "processes: $($procs.Count) $(($procs | ForEach-Object { $_.ProcessId }) -join ',')"
    try {
        $h = Invoke-RestMethod -Uri "http://127.0.0.1:8730/health" -TimeoutSec 5
        Write-Output "health: $($h.status)"
    } catch { Write-Output "health: not answering ($($_.Exception.Message))" }
    exit 0
}

if (@(Get-DashboardProcess).Count -gt 0) { Write-Output "Already running."; exit 0 }
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Start-ScheduledTask -TaskName $TaskName
    Write-Output "Started through the task '$TaskName'."
} else {
    Start-Process -FilePath (Join-Path $ProjectDir ".venv\Scripts\pythonw.exe") `
        -ArgumentList "`"$(Join-Path $ProjectDir 'scripts\serve_dashboard.py')`"" -WorkingDirectory $ProjectDir
    Write-Output "Started (no task registered: it will not come back after a reboot)."
}
Write-Output "Log: $env:LOCALAPPDATA\SiteBlitzLeadGen\logs\dashboard.log"
