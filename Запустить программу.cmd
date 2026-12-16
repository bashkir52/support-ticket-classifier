@echo off
setlocal
cd /d "%~dp0" || goto failed

if not exist ".venv\Scripts\python.exe" (
    echo Python environment is missing. See README.md.
    goto failed
)

powershell.exe -NoProfile -File "%~dp0tools\local_db.ps1" start || goto failed
".venv\Scripts\python.exe" -m tools.check_db >nul || goto failed
".venv\Scripts\python.exe" -m tools.run_demo || goto failed
exit /b 0

:failed
echo Could not start the application.
pause
exit /b 1
