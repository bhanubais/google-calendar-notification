@echo off
setlocal
set "GCALLBELL_HOME=%~dp0"
if "%GCALLBELL_HOME:~-1%"=="\" set "GCALLBELL_HOME=%GCALLBELL_HOME:~0,-1%"

if exist "%GCALLBELL_HOME%\.venv\Scripts\python.exe" (
    "%GCALLBELL_HOME%\.venv\Scripts\python.exe" -m gcallbell.cli %*
    exit /b %ERRORLEVEL%
)

uv run --project "%GCALLBELL_HOME%" python -m gcallbell.cli %*
exit /b %ERRORLEVEL%
