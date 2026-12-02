@echo off
chcp 65001 > nul
cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" main.py
    goto :eof
)

where pythonw >nul 2>nul
if errorlevel 1 (
    echo Python не найден. Установите Python 3.10+ и зависимости:
    echo    pip install -r requirements.txt
    pause
    goto :eof
)

start "" pythonw main.py
