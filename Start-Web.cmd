@echo off
setlocal
cd /d "%~dp0" || exit /b 1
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
"%runner%" run --locked --no-dev --python 3.12 python auth.py bootstrap
if errorlevel 1 goto failed
echo Open http://127.0.0.1:8765/ in your browser when the server is ready.
"%runner%" run --locked --no-dev --python 3.12 python demo.py
if not errorlevel 1 exit /b 0
:failed
echo See README.md and docs\auth.md for setup instructions.
pause
exit /b 1
