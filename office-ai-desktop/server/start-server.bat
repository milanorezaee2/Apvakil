@echo off
chcp 65001 >nul
title SanadYar Seller Server (local test)
cd /d %~dp0
set ADMIN_PASSWORD=sanadyar-admin
python server.py
pause
