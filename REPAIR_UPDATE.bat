@echo off
setlocal EnableDelayedExpansion
REM Repairs copies that can no longer update (Ver 20.04 and older, "refusing to merge unrelated histories").
REM Put this file in the program folder (next to START.bat) and double-click it. Works without the new app code.
REM It runs from a TEMP copy because the repair may replace this file.
if not "%~1"=="run" (
    copy /y "%~f0" "%TEMP%\quote_repair_run.bat" >nul
    call "%TEMP%\quote_repair_run.bat" run "%~dp0."
    exit /b
)
for %%I in ("%~2") do set "ROOT=%%~fI"
set "SAFE=!ROOT:\=/!"
set "URL=https://github.com/Kimjinsoo62/Computer_Quote_X.16.git"
set "GIT_TERMINAL_PROMPT=0"
set "GCM_INTERACTIVE=never"
set G=git -c "safe.directory=!SAFE!" -c credential.helper= -c core.quotepath=off -c user.name=update -c user.email=update@localhost
cd /d "!ROOT!"

echo ==========================================
echo   AI PC Quote - Update Repair
echo   Folder: !ROOT!
echo ==========================================
echo.
if not exist "app\main.py" (
    echo [ERROR] Put this file in the program folder, next to START.bat, and run it again.
    pause
    exit /b 1
)
if not exist ".git" (
    echo [ERROR] This copy was installed from a ZIP file. Download a new ZIP from GitHub instead.
    pause
    exit /b 1
)
where git >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Git is not installed. Install it from https://git-scm.com and run this again.
    pause
    exit /b 1
)

echo [1/5] Downloading the latest version...
!G! fetch "!URL!" main
if errorlevel 1 (
    echo [ERROR] Download failed. Nothing was changed. Check the internet connection.
    pause
    exit /b 1
)
set "TARGET="
for /f %%h in ('git -c "safe.directory=!SAFE!" rev-parse FETCH_HEAD') do set "TARGET=%%h"
if not defined TARGET (
    echo [ERROR] Could not read the downloaded version. Nothing was changed.
    pause
    exit /b 1
)
!G! merge-base --is-ancestor !TARGET! HEAD
if not errorlevel 1 (
    echo.
    echo This copy is already up to date. Nothing to repair.
    pause
    exit /b 0
)

echo.
echo Latest version:
!G! log -1 --date=short --format="  %%h %%ad %%s" !TARGET!
echo.
echo Program files changed on this PC (they will be replaced, a backup is kept):
!G! diff --name-only HEAD
echo   (end of list)
echo.
echo Business data (customers, quotes, statements, data folder) is kept.
set "ANSWER="
set /p "ANSWER=Stop the app and repair now? (Y/N): "
if /i not "!ANSWER!"=="Y" (
    echo Canceled. Nothing was changed.
    pause
    exit /b 0
)

echo.
echo [2/5] Stopping the app...
if exist "stop.bat" cmd /c ""!ROOT!\stop.bat" /silent" <nul

echo.
echo [3/5] Saving a backup...
set "STAMP="
for /f %%t in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmmss"') do set "STAMP=%%t"
set "BACKUP=update-backup/!STAMP!"
set "SAVED="
!G! add -u
if not errorlevel 1 (
    REM Also save files Git does not know, in case the new version has a file with the same name
    !G! add -A --ignore-errors -- . ":(exclude)data" >nul 2>&1
    for /f %%c in ('git -c "safe.directory=!SAFE!" -c user.name^=update -c user.email^=update@localhost stash create') do set "SAVED=%%c"
    if not defined SAVED (
        !G! diff --cached --quiet HEAD
        if not errorlevel 1 set "SAVED=HEAD"
    )
)
if defined SAVED !G! branch "!BACKUP!" !SAVED!
!G! rev-parse --verify --quiet "refs/heads/!BACKUP!" >nul
if errorlevel 1 (
    !G! reset -q
    echo [ERROR] Backup failed. Program files were not changed.
    pause
    exit /b 1
)
!G! reset -q

echo.
echo [4/5] Updating program files...
REM Copies older than 2026-10-05 track these data files. Untrack them so they are not deleted.
!G! rm -q --cached --ignore-unmatch -- quote_info.json task_reports.json coupang_config.json
!G! reset --hard !TARGET!
if errorlevel 1 (
    echo [ERROR] Some files could not be replaced. Close open files and run this again.
    echo Backup branch: !BACKUP!
    pause
    exit /b 1
)
!G! update-ref refs/remotes/origin/main !TARGET!
!G! remote set-url origin "!URL!" 2>nul || !G! remote add origin "!URL!"

echo.
echo [5/5] Checking packages...
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt || echo [WARNING] Some packages could not be installed. Run install.bat if the app does not start.
)

echo.
echo ==========================================
echo   Repair complete. The Update button works again.
echo   Backup branch: !BACKUP!
echo ==========================================
pause
start "" "START.bat"
exit /b 0
