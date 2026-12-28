@echo off
chcp 65001 >nul
title SanadYar Seller Panel
cd /d %~dp0sales\panel
python seller_panel.py
if errorlevel 1 py seller_panel.py
pause
