@echo off
setlocal
cd /d "%~dp0"
set "test_args=--source excel --dialog --continuous --gemini --telegram"
if "%~1"=="check" set "test_args=--check-services"
if "%~1"=="telegram" set "test_args=--telegram-only"
if "%~1"=="reserves" set "test_args=--source excel --reserves"
where uv >nul 2>nul
if errorlevel 1 goto bootstrap
uv run --locked --no-dev --python 3.12 python gmail_test.py %test_args%
goto done
:bootstrap
if not exist ".gmail-tools\Scripts\python.exe" python -m venv .gmail-tools
if errorlevel 1 goto done
if not exist ".gmail-tools\Scripts\uv.exe" ".gmail-tools\Scripts\python.exe" -m pip install uv
if errorlevel 1 goto done
".gmail-tools\Scripts\uv.exe" run --locked --no-dev --python 3.12 python gmail_test.py %test_args%
:done
pause
