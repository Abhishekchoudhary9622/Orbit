<#
.SYNOPSIS
  Per-user Windows installer for ORBIT (Operation Theater AI v1.0.0).
  Compatible with Windows PowerShell 5.1 and PowerShell 7+.

.PARAMETER RunOnStartup
  Optionally creates a Startup shortcut so ORBIT launches at Windows sign-in.

.PARAMETER LaunchAfterInstall
  Starts ORBIT immediately after installation completes.

.PARAMETER SkipBuildIfMissing
  Fails instead of automatically building frontend/icon assets when missing.
#>
param(
  [switch]$RunOnStartup,
  [switch]$LaunchAfterInstall,
  [switch]$SkipBuildIfMissing
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$Root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$BackendDir = Join-Path $Root 'backend'
$DataDir = Join-Path $BackendDir 'data'
$LogPath = Join-Path $DataDir 'install.log'
$BuildScript = Join-Path $Root 'scripts\build-release.ps1'
$UninstallScript = Join-Path $Root 'scripts\uninstall-orbit.ps1'
$Launcher = Join-Path $BackendDir 'orbit_launcher.py'
$MainPy = Join-Path $BackendDir 'app\main.py'
$FrontendIndex = Join-Path $Root 'frontend\dist\index.html'
$Icon = Join-Path $Root 'assets\ORBIT.ico'
$PythonW = Join-Path $Root '.venv\Scripts\pythonw.exe'
$PythonExe = Join-Path $Root '.venv\Scripts\python.exe'
$UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\ORBIT_AI'

New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

function Write-InstallLog {
  param(
    [Parameter(Mandatory = $true)][string]$Message,
    [ValidateSet('INFO', 'WARN', 'ERROR')][string]$Level = 'INFO'
  )
  $ts = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
  $line = "[$ts] [$Level] $Message"
  Add-Content -LiteralPath $LogPath -Value $line -Encoding ASCII
  $color = switch ($Level) {
    'ERROR' { 'Red' }
    'WARN'  { 'Yellow' }
    default { 'Cyan' }
  }
  Write-Host $line -ForegroundColor $color
}

function New-OrbitShortcut {
  param(
    [Parameter(Mandatory = $true)][string]$Path,
    [Parameter(Mandatory = $true)][string]$TargetExecutable,
    [Parameter(Mandatory = $true)][string]$Arguments,
    [Parameter(Mandatory = $true)][string]$WorkingDirectory,
    [string]$IconPath = '',
    [string]$Description = 'ORBIT - Windows Desktop Intelligence'
  )

  $parent = Split-Path -Path $Path -Parent
  if (-not (Test-Path -LiteralPath $parent)) {
    New-Item -ItemType Directory -Force -Path $parent | Out-Null
  }

  $wsh = New-Object -ComObject WScript.Shell
  try {
    $sc = $wsh.CreateShortcut($Path)
    $sc.TargetPath = $TargetExecutable
    $sc.Arguments = $Arguments
    $sc.WorkingDirectory = $WorkingDirectory
    if ($IconPath -and (Test-Path -LiteralPath $IconPath)) {
      $sc.IconLocation = "$IconPath,0"
    }
    $sc.Description = $Description
    $sc.Save()
  } finally {
    if ($null -ne $wsh) {
      [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($wsh)
    }
  }

  if (-not (Test-Path -LiteralPath $Path)) {
    throw "Shortcut creation failed: $Path"
  }
  Write-InstallLog "Created shortcut: $Path"
}

try {
  Write-InstallLog 'Starting ORBIT v1.0.0 installation...'
  Write-InstallLog "Install root: $Root"

  # 1. Verify Python virtual environment and core backend files
  if (-not (Test-Path -LiteralPath $PythonExe)) {
    throw "Python virtual environment not found at '$PythonExe'. Run scripts\setup.ps1 first."
  }
  $ShortcutTarget = if (Test-Path -LiteralPath $PythonW) { $PythonW } else { $PythonExe }
  Write-InstallLog "Selected Python host: $ShortcutTarget"

  foreach ($requiredFile in @($Launcher, $MainPy, $UninstallScript)) {
    if (-not (Test-Path -LiteralPath $requiredFile)) {
      throw "Required application file is missing: $requiredFile"
    }
  }

  # 2. Verify backend Python dependencies are importable
  Write-InstallLog 'Verifying backend Python dependencies (fastapi, uvicorn, mss, PIL)...'
  & $PythonExe -c "import fastapi, uvicorn, mss, PIL"
  if ($LASTEXITCODE -ne 0) {
    throw "Required Python dependencies are missing in .venv. Run: .\.venv\Scripts\pip install -r backend\requirements.txt"
  }

  # 3. Verify frontend production build and branded icon (build if missing)
  if ((-not (Test-Path -LiteralPath $FrontendIndex)) -or (-not (Test-Path -LiteralPath $Icon))) {
    if ($SkipBuildIfMissing) {
      throw "Production build assets missing (frontend\dist\index.html or assets\ORBIT.ico)."
    }
    if (-not (Test-Path -LiteralPath $BuildScript)) {
      throw "Build script missing: $BuildScript"
    }
    Write-InstallLog 'Production assets missing; running scripts\build-release.ps1...' 'WARN'
    & $BuildScript
    if ($LASTEXITCODE -ne 0) {
      throw "build-release.ps1 failed with exit code $LASTEXITCODE"
    }
  }

  if (-not (Test-Path -LiteralPath $FrontendIndex)) {
    throw "Frontend build output not found after build: $FrontendIndex"
  }

  # 4. Create properly quoted Desktop, Start Menu, and optional Startup shortcuts
  $QuotedLauncher = [string]::Format('"{0}"', $Launcher)
  $DesktopDir = [Environment]::GetFolderPath('Desktop')
  $StartMenuDir = Join-Path ([Environment]::GetFolderPath('StartMenu')) 'Programs\ORBIT'
  $StartupDir = [Environment]::GetFolderPath('Startup')

  $DesktopLink = Join-Path $DesktopDir 'ORBIT.lnk'
  New-OrbitShortcut `
    -Path $DesktopLink `
    -TargetExecutable $ShortcutTarget `
    -Arguments $QuotedLauncher `
    -WorkingDirectory $BackendDir `
    -IconPath $Icon `
    -Description 'ORBIT - Windows Desktop Intelligence'

  $StartMenuLink = Join-Path $StartMenuDir 'ORBIT.lnk'
  New-OrbitShortcut `
    -Path $StartMenuLink `
    -TargetExecutable $ShortcutTarget `
    -Arguments $QuotedLauncher `
    -WorkingDirectory $BackendDir `
    -IconPath $Icon `
    -Description 'ORBIT - Windows Desktop Intelligence'

  if ($RunOnStartup) {
    $StartupLink = Join-Path $StartupDir 'ORBIT.lnk'
    New-OrbitShortcut `
      -Path $StartupLink `
      -TargetExecutable $ShortcutTarget `
      -Arguments $QuotedLauncher `
      -WorkingDirectory $BackendDir `
      -IconPath $Icon `
      -Description 'ORBIT - Windows Desktop Intelligence'
  }

  # 5. Register clean per-user uninstall entry in Windows Apps & Features
  $UninstallCmd = [string]::Format('powershell.exe -NoProfile -ExecutionPolicy Bypass -File "{0}"', $UninstallScript)
  if (-not (Test-Path -LiteralPath $UninstallKey)) {
    New-Item -Path $UninstallKey -Force | Out-Null
  }
  Set-ItemProperty -LiteralPath $UninstallKey -Name 'DisplayName' -Value 'ORBIT - Desktop AI Assistant'
  Set-ItemProperty -LiteralPath $UninstallKey -Name 'DisplayVersion' -Value '1.0.0'
  Set-ItemProperty -LiteralPath $UninstallKey -Name 'Publisher' -Value 'Operation Theater AI'
  Set-ItemProperty -LiteralPath $UninstallKey -Name 'InstallLocation' -Value $Root
  Set-ItemProperty -LiteralPath $UninstallKey -Name 'UninstallString' -Value $UninstallCmd
  if (Test-Path -LiteralPath $Icon) {
    Set-ItemProperty -LiteralPath $UninstallKey -Name 'DisplayIcon' -Value "$Icon,0"
  }
  Set-ItemProperty -LiteralPath $UninstallKey -Name 'NoModify' -Value 1 -Type DWord
  Set-ItemProperty -LiteralPath $UninstallKey -Name 'NoRepair' -Value 1 -Type DWord
  Write-InstallLog "Registered Windows uninstall entry: $UninstallKey"

  Write-InstallLog 'ORBIT installation completed successfully!'
  Write-Host ''
  Write-Host 'ORBIT v1.0.0 installed successfully.' -ForegroundColor Green
  Write-Host "  Desktop shortcut : $DesktopLink" -ForegroundColor Gray
  Write-Host "  Start Menu       : $StartMenuLink" -ForegroundColor Gray
  Write-Host "  Install log      : $LogPath" -ForegroundColor Gray
  Write-Host '  Launch           : Double-click ORBIT on your Desktop or Start Menu (no terminals needed).' -ForegroundColor Cyan

  if ($LaunchAfterInstall) {
    Write-InstallLog 'Launching ORBIT...'
    Start-Process -FilePath $ShortcutTarget -ArgumentList $QuotedLauncher -WorkingDirectory $BackendDir
  }
} catch {
  $errMsg = $_.Exception.Message
  Write-InstallLog "Installation failed: $errMsg" 'ERROR'
  Write-Host "See log for details: $LogPath" -ForegroundColor Yellow
  exit 1
}
