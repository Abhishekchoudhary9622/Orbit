$ErrorActionPreference = 'Stop'
$Root = Resolve-Path "$PSScriptRoot\.."
Write-Host "Building ORBIT production assets..." -ForegroundColor Cyan

# 1. Generate branded ORBIT.ico programmatically using Pillow (no downloaded assets)
$IconDir = Join-Path $Root "assets"
New-Item -ItemType Directory -Force -Path $IconDir | Out-Null
$IconPath = Join-Path $IconDir "ORBIT.ico"
& "$Root\.venv\Scripts\python.exe" -c @"
from PIL import Image, ImageDraw
img = Image.new('RGBA', (256, 256), (8, 13, 23, 255))
d = ImageDraw.Draw(img)
d.ellipse([18, 18, 238, 238], outline=(56, 189, 248, 220), width=10)
d.ellipse([44, 44, 212, 212], outline=(139, 92, 246, 200), width=6)
d.ellipse([78, 78, 178, 178], fill=(37, 99, 235, 255), outline=(125, 211, 252, 255), width=4)
d.ellipse([104, 96, 140, 132], fill=(186, 230, 253, 180))
img.save(r'$IconPath', format='ICO', sizes=[(256,256),(64,64),(32,32),(16,16)])
print('Generated icon:', r'$IconPath')
"@

# 2. Build production frontend (served directly by FastAPI on 127.0.0.1:8765)
Push-Location "$Root\frontend"
npm.cmd run build
if ($LASTEXITCODE -ne 0) { Pop-Location; throw "Frontend build failed ($LASTEXITCODE)" }
Pop-Location

# 3. Verify backend unit tests
Push-Location "$Root\backend"
& "$Root\.venv\Scripts\python.exe" -m pytest -q
if ($LASTEXITCODE -ne 0) { Pop-Location; throw "Backend tests failed ($LASTEXITCODE)" }
Pop-Location

Write-Host "ORBIT release build complete!" -ForegroundColor Green
Write-Host "Run scripts\install-orbit.ps1 to install shortcuts and uninstall entry." -ForegroundColor Yellow
