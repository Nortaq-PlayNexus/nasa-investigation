@echo off
setlocal
cd /d "%~dp0"
title NASA HiRISE Anomaly Investigation - Local Facility
where python >nul 2>nul
if errorlevel 1 (
  echo Python 3.10+ was not found on PATH. Install it from https://www.python.org/downloads/ and try again.
  pause
  exit /b 1
)
if "%~1"=="" (
  rem If the facility is already running on the default port, just open it in the browser.
  powershell -NoProfile -Command "try { $c = New-Object Net.Sockets.TcpClient; $c.Connect('127.0.0.1', 8000); $c.Close(); exit 0 } catch { exit 1 }" >nul 2>nul
  if not errorlevel 1 (
    echo Local facility is already running - opening http://127.0.0.1:8000/
    start "" "http://127.0.0.1:8000/"
    exit /b 0
  )
)
echo Starting the local facility at http://127.0.0.1:8000/ - your browser will open automatically.
echo Upload your own images in the "Upload Lab" section. Press Ctrl+C here to stop the server.
python app\launcher.py %*
if errorlevel 1 pause
