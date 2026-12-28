# One-command full Windows build. Run from the project root:
#   powershell -ExecutionPolicy Bypass -File scripts\build-windows.ps1
$ErrorActionPreference = "Stop"
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole] "Administrator")
if (-not $isAdmin) {
  Write-Host "WARNING: not running as Administrator. The installer step may fail with 'Cannot create symbolic link'. If it does, reopen PowerShell with 'Run as administrator' and run this script again." -ForegroundColor Yellow
}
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
# Optional: if backend\server_url.txt exists (one line: the seller server
# address), bake it into the app so customers need zero configuration for
# online activation / update news. No file = fully offline manual keys.
$addData = @()
if (Test-Path backend\server_url.txt) {
  $addData = @("--add-data", "backend\server_url.txt;.")
  Write-Host "Including seller server address from backend\server_url.txt" -ForegroundColor Cyan
}
python -m PyInstaller --noconfirm --onefile --name office-backend `
  --collect-all uvicorn `
  --hidden-import pypdf --hidden-import docx --hidden-import openpyxl `
  --hidden-import jdatetime `
  @addData `
  backend\main.py

Write-Host "==> Normalizing backend output into backend-dist\office-backend" -ForegroundColor Cyan
New-Item -ItemType Directory -Force backend-dist\office-backend | Out-Null
Copy-Item -Force dist\office-backend.exe backend-dist\office-backend\office-backend.exe

Write-Host "==> Installing Node dependencies" -ForegroundColor Cyan
npm install

Write-Host "==> Copying the model installer next to the Setup file (carry both to the customer)" -ForegroundColor Cyan
New-Item -ItemType Directory -Force release | Out-Null
Copy-Item -Force scripts\install-model.ps1 release\install-model.ps1

Write-Host "==> Building NSIS installer" -ForegroundColor Cyan
npm run dist:win

$setup = Get-ChildItem release\*.exe -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $setup) {
  Write-Host "BUILD FAILED: no installer was produced in release\. If you saw 'Cannot create symbolic link' above, reopen PowerShell with 'Run as administrator' and run this script again." -ForegroundColor Red
  exit 1
}
Write-Host "==> Done: $($setup.FullName)" -ForegroundColor Green
if ($setup) {
  $hash = (Get-FileHash $setup.FullName -Algorithm SHA256).Hash
  Write-Host "SHA256: $hash" -ForegroundColor Cyan
  Write-Host "Before selling: scan this file at https://www.virustotal.com and test it on a clean Windows (see sales\WINDOWS_TEST_CHECKLIST_FA.md)." -ForegroundColor Yellow
}
