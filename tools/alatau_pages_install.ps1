# One-time set-up on the computer in Kazakhstan: saves the GitHub token for tools/alatau_pages.ps1 (readable by
# this Windows account only), copies the script next to it and creates the daily task "KZ Funds - Alatau pages"
# at 06:50 (before the monitor's update at 07:23 Almaty). If the computer is off at 06:50, the task runs as soon
# as it is on. Run in Windows PowerShell from the folder with both scripts: powershell -ExecutionPolicy Bypass -File .\alatau_pages_install.ps1

$ErrorActionPreference = "Stop"
$Dir = Join-Path $env:LOCALAPPDATA "kzfunds"
New-Item -ItemType Directory -Force $Dir | Out-Null

$sec = Read-Host "GitHub token (github_pat_...)" -AsSecureString
$plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))
$tokenFile = Join-Path $Dir "github_token.txt"
Set-Content -Path $tokenFile -Value $plain.Trim() -NoNewline
# only this account may read the token
icacls $tokenFile /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null

$script = Join-Path $Dir "alatau_pages.ps1"
Copy-Item (Join-Path $PSScriptRoot "alatau_pages.ps1") $script -Force

$action  = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""
$trigger = New-ScheduledTaskTrigger -Daily -At "06:50"
$set     = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 15)
Register-ScheduledTask -TaskName "KZ Funds - Alatau pages" -Action $action -Trigger $trigger -Settings $set -Force | Out-Null
"Task created. First run now:"
& $script
"Log: $(Join-Path $Dir 'alatau_pages.log')"
