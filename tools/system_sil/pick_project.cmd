@echo off
setlocal
where py >nul 2>nul
if errorlevel 1 (
    python "%~dp0project.py" pick
) else (
    py -3 "%~dp0project.py" pick
)
if errorlevel 1 pause
