@echo off
setlocal

pushd "%~dp0"

REM Resolve SUMO_HOME if unset or missing tools\randomTrips.py
if not exist "%SUMO_HOME%\tools\randomTrips.py" (
    if exist "C:\Program Files (x86)\SUMO\tools\randomTrips.py" (
        set "SUMO_HOME=C:\Program Files (x86)\SUMO"
    ) else if exist "F:\Program Files (x86)\Eclipse\Sumo\tools\randomTrips.py" (
        set "SUMO_HOME=F:\Program Files (x86)\Eclipse\Sumo"
    )
)

REM Prefer Anaconda Python if available (avoids Windows Store python.exe alias issues), else fallback to python on PATH
if exist "F:\anaconda3\python.exe" (
    set "PYTHON_EXE=F:\anaconda3\python.exe"
) else (
    set "PYTHON_EXE=python"
)

"%PYTHON_EXE%" "%~dp0generate_demand.py" -c "%~dp0demand_config.json" %*
set "EXIT_CODE=%ERRORLEVEL%"

popd
exit /b %EXIT_CODE%
