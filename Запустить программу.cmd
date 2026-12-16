@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0" || goto failed
set "PYTHONUTF8=1"
set "PYTHONUNBUFFERED=1"
set "PYTHONPATH="
set "PYTHONHOME="
set "VENV_PY=.venv\Scripts\python.exe"

if exist "%VENV_PY%" (
    "%VENV_PY%" -V >nul 2>&1 && goto start
)
echo Создаю окружение Python...
py -3.12 -V >nul 2>&1 && goto install312
py -3 -V >nul 2>&1 && goto install
if exist "%LocalAppData%\Programs\Python\Python312\python.exe" (
    "%LocalAppData%\Programs\Python\Python312\python.exe" -m venv .venv || goto failed
    goto start
)
python -V >nul 2>&1 || goto missing
python -m venv .venv || goto failed
goto start

:install312
py -3.12 -m venv .venv || goto failed
goto start

:install
py -3 -m venv .venv || goto failed

:start
"%VENV_PY%" -m tools.launch || goto failed
exit /b 0

:missing
echo Установите Python 3.12 x64 с компонентами pip и Python Launcher.
:failed
echo Запуск прерван. После исправления ошибки снова откройте этот файл.
pause
exit /b 1
