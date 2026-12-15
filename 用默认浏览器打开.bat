@echo off
chcp 65001 >nul
set "DIR=%~dp0"
if exist "%DIR%runtime\python.exe" (
    "%DIR%runtime\python.exe" "%DIR%launch_studio.py" --browser
) else if exist "%DIR%..\qq-trpg-mcp\.venv\Scripts\python.exe" (
    "%DIR%..\qq-trpg-mcp\.venv\Scripts\python.exe" "%DIR%launch_studio.py" --browser
) else if exist "%DIR%.venv\Scripts\python.exe" (
    "%DIR%.venv\Scripts\python.exe" "%DIR%launch_studio.py" --browser
) else (
    python "%DIR%launch_studio.py" --browser
)
if errorlevel 1 pause
