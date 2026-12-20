param(
  [Parameter(Mandatory = $true)][string]$Instruction,
  [int]$Repeats = 5
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location (Join-Path $Root 'backend')
& ..\.venv\Scripts\python.exe -m app.benchmarks.run_latency_benchmark --instruction $Instruction --repeats $Repeats
