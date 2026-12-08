@echo off
title Maestro Assistent
cd /d "%~dp0"
where python >nul 2>nul || (echo Python wurde nicht gefunden. Bitte Python 3.10 oder neuer installieren. & pause & exit /b 1)
python app.py
if errorlevel 1 pause
