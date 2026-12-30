@echo off
rem Put this file next to DataMatrixVerifier.exe and run it to set up the
rem optional neural-network locator in a local .nn-venv folder.
setlocal
set "EXE=%~dp0DataMatrixVerifier.exe"
if not exist "%EXE%" (
  echo Put this file next to DataMatrixVerifier.exe
  pause
  exit /b 1
)
"%EXE%" --nn-setup %*
echo.
pause
