@echo off
rem Lance par le Planificateur de taches (sans fenetre interactive). Journal : maj_auto.log
chcp 65001 >nul
cd /d "%~dp0"
python maj_auto.py %*
