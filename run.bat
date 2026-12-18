@echo off
REM AYT ATM — Windows launcher (double-click)
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 AYT_ATM.py %*
) else (
  python AYT_ATM.py %*
)
pause
