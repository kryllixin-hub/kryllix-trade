@echo off
rem Kryllix Trade - portable launcher for Windows (needs Python 3.10 or newer).
cd /d "%~dp0"
if "%KRYLLIX_DATA_DIR%"=="" set "KRYLLIX_DATA_DIR=%~dp0data"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 app.py
) else (
  python app.py
)
if errorlevel 1 (
  echo.
  echo Kryllix Trade could not start. Install Python 3.10 or newer from https://www.python.org/downloads/
  pause
)
