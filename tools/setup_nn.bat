@echo off
rem One-command local setup of the optional neural-network locator (source checkout).
setlocal
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
set "PY=%ROOT%\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Python venv not found: "%PY%"
  echo Install it with: .venv\Scripts\python.exe -m pip install -r requirements.txt
  pause
  exit /b 1
)
cd /d "%ROOT%"
"%PY%" -X utf8 "%ROOT%\main.py" --nn-setup %*
echo.
pause
