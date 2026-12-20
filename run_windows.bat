@echo off
setlocal
cd /d "%~dp0"
py -3.13 windows_recorder.py
if errorlevel 1 (
  echo.
  echo Recorder exited with an error. Review the message above and logs\recorder.log.
  pause
)
endlocal
