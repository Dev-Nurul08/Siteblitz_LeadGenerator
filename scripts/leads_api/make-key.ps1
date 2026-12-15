# Writes LEADS_SYNC_KEY (64 hex characters) into %LOCALAPPDATA%\SiteBlitzLeadGen\leads-sync.env, outside the repo.
# The key is never printed. -Force makes a new one (the website must get the new value too). Run once.
param([switch]$Force)
$dir = Join-Path $env:LOCALAPPDATA "SiteBlitzLeadGen"
$file = Join-Path $dir "leads-sync.env"
if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
if ((Test-Path $file) -and -not $Force) {
    Write-Host "Key file already exists: $file (use -Force to replace it; the website must then get the new key)"
    exit 0
}
$bytes = New-Object byte[] 32
[System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
$key = ($bytes | ForEach-Object { $_.ToString("x2") }) -join ""
Set-Content -Path $file -Value @("LEADS_SYNC_KEY=$key") -Encoding ascii
# only this user may read it
icacls $file /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null
Write-Host "Wrote $file ($($key.Length) character key, not shown). Give the same value to the website as LEADS_SYNC_KEY."
