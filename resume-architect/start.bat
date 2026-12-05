@echo off
title Beevolve Resume Architect Local Server (FastAPI / uv)
echo ========================================================
echo   Launching Beevolve Resume Architect Local Server...
echo ========================================================
echo.
cd /d "%~dp0"
start http://localhost:3000
uv run uvicorn main:app --host 0.0.0.0 --port 3000
pause