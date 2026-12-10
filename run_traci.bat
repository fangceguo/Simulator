@echo off
setlocal

pushd "%~dp0"

REM Resolve SUMO_HOME if unset or missing tools\traci
if not exist "%SUMO_HOME%\tools\traci\__init__.py" (
    if exist "C:\Program Files (x86)\SUMO\tools\traci\__init__.py" (
        set "SUMO_HOME=C:\Program Files (x86)\SUMO"
    ) else if exist "F:\Program Files (x86)\Eclipse\Sumo\tools\traci\__init__.py" (
        set "SUMO_HOME=F:\Program Files (x86)\Eclipse\Sumo"
    )
)

REM Prefer Anaconda Python if available, else fallback to python on PATH
if exist "F:\anaconda3\python.exe" (
    set "PYTHON_EXE=F:\anaconda3\python.exe"
) else (
    set "PYTHON_EXE=python"
)

"%PYTHON_EXE%" "%~dp0traci_signal_control.py" -c "%~dp0signal_config.json" %*
set "EXIT_CODE=%ERRORLEVEL%"

popd
exit /b %EXIT_CODE%
