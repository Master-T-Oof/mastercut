@echo off
rem Sets MasterCut up in this folder only (.venv). Run it once.
cd /d "%~dp0"
set "PY=py -3"
where py >nul 2>nul || set "PY=python"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 12))" || (echo MasterCut needs Python 3.12 or newer: https://www.python.org/downloads/ & pause & exit /b 1)
where ffmpeg >nul 2>nul || (echo MasterCut needs FFmpeg. Run:  winget install Gyan.FFmpeg  then open this again. & pause & exit /b 1)
if not exist .venv %PY% -m venv .venv || (pause & exit /b 1)
.venv\Scripts\python -m pip install -r requirements.txt || (pause & exit /b 1)
echo.
echo Ready. Open MasterCut.bat to start.
pause
