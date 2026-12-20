$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

if (-not (Test-Path '.venv')) {
    py -3.11 -m venv .venv
}
& .\.venv\Scripts\python.exe -m pip install --upgrade pip
& .\.venv\Scripts\python.exe -m pip install -r .\backend\requirements.txt
if (-not (Test-Path '.\backend\.env')) {
    Copy-Item .\backend\.env.example .\backend\.env
    Write-Host 'Created backend\.env. Add MODEL_API_KEY before starting the agent.' -ForegroundColor Yellow
}
Set-Location .\frontend
npm install
Write-Host 'Setup complete. Start the backend and frontend in separate PowerShell windows.' -ForegroundColor Green
