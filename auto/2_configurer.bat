@echo off
chcp 65001 >nul
cd /d "%~dp0"
python maj_auto.py --configurer
pause
