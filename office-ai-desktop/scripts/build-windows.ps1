# One-command full Windows build. Run from the project root:
#   powershell -ExecutionPolicy Bypass -File scripts\build-windows.ps1
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "==> Preparing license secret (generated once, never committed)" -ForegroundColor Cyan
if (-not (Test-Path backend\license_secret.py)) {
  python -c "import secrets; open(r'backend/license_secret.py','w',encoding='utf-8').write('SECRET = ' + repr(secrets.token_urlsafe(32)) + '\n')"
  Write-Host "Created backend\license_secret.py - keep it private; the key generator uses the same secret." -ForegroundColor Yellow
}

Write-Host "==> Installing Python dependencies + PyInstaller" -ForegroundColor Cyan
python -m pip install -r backend\requirements.txt pyinstaller

Write-Host "==> Building backend (PyInstaller --onefile)" -ForegroundColor Cyan
python -m PyInstaller --noconfirm --onefile --name office-backend `
  --collect-all uvicorn `
  --hidden-import pypdf --hidden-import docx --hidden-import openpyxl `
  --hidden-import jdatetime `
  backend\main.py

Write-Host "==> Normalizing backend output into backend-dist\office-backend" -ForegroundColor Cyan
New-Item -ItemType Directory -Force backend-dist\office-backend | Out-Null
Copy-Item -Force dist\office-backend.exe backend-dist\office-backend\office-backend.exe

Write-Host "==> Installing Node dependencies" -ForegroundColor Cyan
npm install

Write-Host "==> Building NSIS installer" -ForegroundColor Cyan
npm run dist:win

Write-Host "==> Done: release\OfficeAssistant Setup *.exe" -ForegroundColor Green
$setup = Get-ChildItem release\*.exe | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($setup) {
  $hash = (Get-FileHash $setup.FullName -Algorithm SHA256).Hash
  Write-Host "SHA256: $hash" -ForegroundColor Cyan
  Write-Host "Before selling: scan this file at https://www.virustotal.com and test it on a clean Windows (see sales\WINDOWS_TEST_CHECKLIST_FA.md)." -ForegroundColor Yellow
}
