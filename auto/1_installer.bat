@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Installation des modules Python necessaires...
python -m pip install --user -r ..\requirements.txt
if errorlevel 1 (echo. & echo ECHEC : Python est-il installe et dans le PATH ? & pause & exit /b 1)
if not exist config.ini copy config.exemple.ini config.ini >nul
echo.
echo Etape suivante : completez auto\config.ini puis lancez 2_configurer.bat
pause
