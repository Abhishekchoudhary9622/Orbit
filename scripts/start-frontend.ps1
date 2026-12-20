$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location (Join-Path $Root 'frontend')
if (-not (Test-Path 'node_modules')) { throw 'Frontend dependencies not found. Run scripts\setup.ps1 first.' }
npm run dev
