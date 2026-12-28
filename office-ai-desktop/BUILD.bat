@echo off
chcp 65001 >nul
title SanadYar - Build (do not close)
cd /d %~dp0

REM --- This build needs Administrator (the installer step makes symbolic links).
REM --- If we are not admin, reopen this same file as Administrator.
powershell -NoProfile -ExecutionPolicy Bypass -Command "if (([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]'Administrator')) { exit 0 } else { exit 1 }"
if %errorlevel% neq 0 (
  echo Asking Windows for Administrator permission...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)

where python >nul 2>nul
if %errorlevel% neq 0 (
  echo Python was NOT found on this computer. Install Python 3 first.
  pause
  exit /b 1
)
where npm >nul 2>nul
if %errorlevel% neq 0 (
  echo Node.js / npm was NOT found on this computer. Install Node.js LTS first.
  pause
  exit /b 1
)

echo ============================================================
echo   SanadYar build is running.
echo   Do NOT close this window. It takes about 10-20 minutes.
echo ============================================================
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\build-windows.ps1"
set RC=%errorlevel%
echo.
if %RC% EQU 0 (
  echo ============================================================
  echo   DONE! Opening the folder with the Setup file...
  echo   Double-click the SanadYar Setup file and install it.
  echo ============================================================
  start "" explorer "%~dp0release"
) else (
  echo ============================================================
  echo   BUILD FAILED.
  echo   Take a photo of this whole window and send it.
  echo ============================================================
)
pause
