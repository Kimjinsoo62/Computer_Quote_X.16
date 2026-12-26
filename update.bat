@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

echo ==========================================
echo   AI PC Quote Server - Updating...
echo ==========================================
echo.
echo Waiting for existing server process to shut down (3s)...
timeout /t 3 /nobreak >nul

REM Kill any remaining process on port 8090
for /f "tokens=5" %%a in ('netstat -aon ^| findstr :8090 ^| findstr LISTENING') do (
    echo Killing existing process PID: %%a
    taskkill /F /PID %%a >nul 2>&1
)

REM "restart" arg: files are already updated - reinstall deps only
if /i "%~1"=="restart" goto deps
goto pull

REM Keep the blank lines below. The update.bat of Ver 20.04 and older is replaced while it runs,
REM and cmd continues this new file at byte 1154. That spot must be blank so it falls into :deps.
































































































































































































































:deps
echo.
echo [2] Checking dependencies...
set "PIP_FAILED="
if exist requirements.txt (
    if exist ".venv\Scripts\python.exe" (
        ".venv\Scripts\python.exe" -m pip install -r requirements.txt || set "PIP_FAILED=1"
    ) else (
        python -m pip install -r requirements.txt || set "PIP_FAILED=1"
    )
)

echo.
echo ==========================================
if defined QUOTE_UPDATE_FAILED (
    echo   Update was NOT applied. Starting the current version...
) else if defined PIP_FAILED (
    echo   [WARNING] Some packages could not be installed.
    echo   Run install.bat if the app does not start. Restarting server...
) else (
    echo   Update complete. Restarting server...
)
echo ==========================================
timeout /t 3 /nobreak >nul

REM Existing app window reloads itself, so don't open another one
set "QUOTE_NO_BROWSER=1"
start "" "START.bat"
exit

:pull
echo.
echo [1] Downloading latest version...
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
REM This file may be replaced by the update. cmd reads a whole ( ) block before running it,
REM so everything after the update stays inside the block and the new file is started fresh.
(
    "!PY!" -m app.update_service
    if errorlevel 1 (
        set "QUOTE_UPDATE_FAILED=1"
        echo.
        echo [WARNING] Update was NOT applied. See the message above.
        pause
    )
    call "%~f0" restart
    exit
)
