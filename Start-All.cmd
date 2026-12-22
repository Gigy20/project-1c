@echo off
setlocal
cd /d "%~dp0" || exit /b 1
title Metrazh - Web / Excel / Gmail / Telegram
set "runner=uv"
where uv >nul 2>nul
if errorlevel 1 (
  if not exist ".gmail-tools\Scripts\uv.exe" (
    echo Install uv first: winget install --id=astral-sh.uv -e
    pause
    exit /b 1
  )
  set "runner=.gmail-tools\Scripts\uv.exe"
)
"%runner%" run --locked --no-dev --python 3.12 python -B auth.py bootstrap
if errorlevel 1 goto failed
"%runner%" run --locked --no-dev --python 3.12 python -B start_all.py
if not errorlevel 1 exit /b 0
:failed
echo See docs/start-all.md for setup and troubleshooting.
pause
exit /b 1
