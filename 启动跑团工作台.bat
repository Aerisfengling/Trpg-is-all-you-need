@echo off
chcp 65001 >nul
set "DIR=%~dp0"
if exist "%DIR%runtime\pythonw.exe" (
    start "" "%DIR%runtime\pythonw.exe" "%DIR%launch_studio.py"
    exit /b 0
) else if exist "%DIR%runtime\python.exe" (
    "%DIR%runtime\python.exe" "%DIR%launch_studio.py"
) else if exist "%DIR%..\qq-trpg-mcp\.venv\Scripts\pythonw.exe" (
    start "" "%DIR%..\qq-trpg-mcp\.venv\Scripts\pythonw.exe" "%DIR%launch_studio.py"
    exit /b 0
) else if exist "%DIR%..\qq-trpg-mcp\.venv\Scripts\python.exe" (
    "%DIR%..\qq-trpg-mcp\.venv\Scripts\python.exe" "%DIR%launch_studio.py"
) else if exist "%DIR%.venv\Scripts\pythonw.exe" (
    start "" "%DIR%.venv\Scripts\pythonw.exe" "%DIR%launch_studio.py"
    exit /b 0
) else if exist "%DIR%.venv\Scripts\python.exe" (
    "%DIR%.venv\Scripts\python.exe" "%DIR%launch_studio.py"
) else (
    python "%DIR%launch_studio.py"
)
if errorlevel 1 pause
