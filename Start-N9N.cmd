@echo off
setlocal
cd /d "%~dp0"
where uv >nul 2>nul || (echo Install uv first: winget install --id=astral-sh.uv -e & pause & exit /b 1)
echo Open http://127.0.0.1:8787 in your browser.
uv run --locked --python 3.12 python -B -m n9n.hub
pause
