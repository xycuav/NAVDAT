@echo off
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel%==0 (
  python tx_web.py
) else (
  py -3 tx_web.py
)
echo.
echo Web transmitter stopped.
pause
