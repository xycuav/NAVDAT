@echo off
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel%==0 (
  python rx_web.py
) else (
  py -3 rx_web.py
)
echo.
echo Web receiver stopped.
pause
