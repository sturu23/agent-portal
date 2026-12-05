@echo off
rem portal CLI: quick changes from any folder (backend\app\cli.py). Put this folder on PATH.
setlocal
set "PYTHONPATH=%~dp0..\backend"
"%~dp0..\backend\.venv\Scripts\python.exe" -X utf8 -m app.cli %*
