# Start / stop / check the leads service (127.0.0.1:8731). Own pid file = a second copy can never stack up.
#   start-leads-api.ps1            start (does nothing if it already answers)
#   start-leads-api.ps1 -Stop      stop only the process this script started
#   start-leads-api.ps1 -Status    show pid and /health
param([switch]$Stop, [switch]$Status)
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$state = Join-Path $env:LOCALAPPDATA "SiteBlitzLeadGen"
$logs = Join-Path $state "logs"
$pidFile = Join-Path $state "leads-api.pid"
$log = Join-Path $logs "leads-api.log"
if (-not (Test-Path $logs)) { New-Item -ItemType Directory -Path $logs -Force | Out-Null }

function Get-ServicePid {
    if (-not (Test-Path $pidFile)) { return $null }
    $id = [int](Get-Content $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    $p = Get-CimInstance Win32_Process -Filter "ProcessId=$id" -ErrorAction SilentlyContinue
    if ($p -and $p.CommandLine -match "serve_leads_api") { return $id }
    return $null
}
function Test-Health {
    try { (Invoke-RestMethod -Uri "http://127.0.0.1:8731/health" -TimeoutSec 5).ok } catch { $false }
}

if ($Status) {
    $id = Get-ServicePid
    "pid: $(if ($id) { $id } else { 'not running' }); /health: $(Test-Health)"
    exit 0
}
if ($Stop) {
    $id = Get-ServicePid
    if ($id) { Stop-Process -Id $id -Force; Remove-Item $pidFile -ErrorAction SilentlyContinue; "stopped $id" } else { "not running" }
    exit 0
}
if (Get-ServicePid) { "already running (pid $(Get-ServicePid))"; exit 0 }
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "E:\House\E\tmp\Siteblitz_LeadGenerator\.venv\Scripts\python.exe" }
$proc = Start-Process -FilePath $py -ArgumentList @("-X", "utf8", (Join-Path $root "scripts\serve_leads_api.py")) `
    -WorkingDirectory $root -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $log -RedirectStandardError ($log + ".err")
Set-Content -Path $pidFile -Value $proc.Id
for ($i = 0; $i -lt 40; $i++) { Start-Sleep -Milliseconds 500; if (Test-Health) { break } }
"started pid $($proc.Id); /health: $(Test-Health)"
