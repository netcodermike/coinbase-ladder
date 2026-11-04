@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Coinbase Ladder could not find its Python environment.
  echo Expected: %~dp0.venv\Scripts\python.exe
  pause
  exit /b 1
)

rem Give the local server a moment to bind before opening the browser.
start "Coinbase Ladder Browser" /min cmd /c "timeout /t 2 /nobreak ^>nul ^& start "" "http://127.0.0.1:8765""

".venv\Scripts\python.exe" app.py
if errorlevel 1 (
  echo.
  echo Coinbase Ladder stopped with an error. Review the message above.
  pause
)
