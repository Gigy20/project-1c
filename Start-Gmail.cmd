@echo off
setlocal
cd /d "%~dp0"
where uv >nul 2>nul
if errorlevel 1 goto bootstrap
uv run --locked --no-dev --python 3.12 python gmail_test.py --source excel --send-once --gemini
goto done
:bootstrap
if not exist ".gmail-tools\Scripts\python.exe" python -m venv .gmail-tools
if errorlevel 1 goto done
if not exist ".gmail-tools\Scripts\uv.exe" ".gmail-tools\Scripts\python.exe" -m pip install uv
if errorlevel 1 goto done
".gmail-tools\Scripts\uv.exe" run --locked --no-dev --python 3.12 python gmail_test.py --source excel --send-once --gemini
:done
pause
