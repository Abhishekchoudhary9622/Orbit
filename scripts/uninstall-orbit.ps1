<#
.SYNOPSIS
  Per-user Windows uninstaller for ORBIT (Operation Theater AI v1.0.0).
  Compatible with Windows PowerShell 5.1 and PowerShell 7+.

.PARAMETER RemoveData
  Also deletes local user data, logs, preferences, and cache in backend\data\.
#>
param(
  [switch]$RemoveData
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$Root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$DataDir = Join-Path $Root 'backend\data'
$UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\ORBIT_AI'

$targets = @(
  (Join-Path ([Environment]::GetFolderPath('Desktop')) 'ORBIT.lnk'),
  (Join-Path ([Environment]::GetFolderPath('Startup')) 'ORBIT.lnk')
)

foreach ($link in $targets) {
  if (Test-Path -LiteralPath $link) {
    Remove-Item -LiteralPath $link -Force
    Write-Host "Removed shortcut: $link" -ForegroundColor Cyan
  }
}

$startMenuDir = Join-Path ([Environment]::GetFolderPath('StartMenu')) 'Programs\ORBIT'
if (Test-Path -LiteralPath $startMenuDir) {
  Remove-Item -LiteralPath $startMenuDir -Recurse -Force
  Write-Host "Removed Start Menu folder: $startMenuDir" -ForegroundColor Cyan
}

if (Test-Path -LiteralPath $UninstallKey) {
  Remove-Item -LiteralPath $UninstallKey -Recurse -Force
  Write-Host "Removed uninstall registry entry: $UninstallKey" -ForegroundColor Cyan
}

if ($RemoveData -and (Test-Path -LiteralPath $DataDir)) {
  Remove-Item -LiteralPath $DataDir -Recurse -Force
  Write-Host "Removed local data folder: $DataDir" -ForegroundColor Cyan
} elseif (Test-Path -LiteralPath $DataDir) {
  Write-Host "Preserved user data in: $DataDir (re-run with -RemoveData to delete)." -ForegroundColor Yellow
}

Write-Host 'ORBIT uninstalled cleanly.' -ForegroundColor Green
