@echo off
chcp 65001 >nul
title CodeLearn C++ Academy - Localhost Server (Port 5000)
cd /d "%~dp0"

echo ============================================================
echo   CODELEARN C++ ACADEMY - KHOI DONG MAY CHU LOCALHOST
echo ============================================================
echo   Link truy cap: http://localhost:5000
echo   CSDL SQLite:   backend\database.db (Tu dong dong bo khi tat)
echo ============================================================
echo.

start "" "http://localhost:5000"
python -u backend\server.py
pause
