@echo off
REM ── Time Tracker V1.3 build script ───────────────────────────────────────────
REM Run this from the time-tracker folder.
REM Requires Python + pip in PATH.

setlocal

set VERSION=V1.3
set OUT_NAME=TimeTrackerV1.3
set DIST_DIR=build
set WORK_DIR=build\_work

echo [1/5] Installing / upgrading PyInstaller...
py -3.12 -m pip install --upgrade pyinstaller --quiet
if errorlevel 1 ( echo ERROR: pip install failed & pause & exit /b 1 )

echo [2/5] Building with PyInstaller...
py -3.12 -m PyInstaller time_tracker.spec --noconfirm ^
    --distpath "%DIST_DIR%" ^
    --workpath "%WORK_DIR%"
if errorlevel 1 ( echo ERROR: PyInstaller failed & pause & exit /b 1 )

echo [3/5] Renaming output to %OUT_NAME%...

REM Remove old versioned folder if it exists
if exist "%DIST_DIR%\%OUT_NAME%" (
    rmdir /S /Q "%DIST_DIR%\%OUT_NAME%"
)

REM Rename TimeTracker → TimeTrackerV1.1
move "%DIST_DIR%\TimeTracker" "%DIST_DIR%\%OUT_NAME%" >nul
if errorlevel 1 ( echo ERROR: Could not rename output folder & pause & exit /b 1 )

REM Rename the exe inside
ren "%DIST_DIR%\%OUT_NAME%\TimeTracker.exe" "%OUT_NAME%.exe"
if errorlevel 1 ( echo ERROR: Could not rename exe & pause & exit /b 1 )

echo [4/5] Copying user-editable config files to %DIST_DIR%\%OUT_NAME%\ ...

REM config.json — required. Warn if missing.
if exist config.json (
    copy /Y config.json "%DIST_DIR%\%OUT_NAME%\config.json" >nul
    echo   Copied config.json
) else (
    echo   WARNING: config.json not found. You must create one before running.
)

REM categories.json — required for categorisation rules.
if exist categories.json (
    copy /Y categories.json "%DIST_DIR%\%OUT_NAME%\categories.json" >nul
    echo   Copied categories.json
)

REM prefs.json — optional; created automatically on first run.
if exist prefs.json (
    copy /Y prefs.json "%DIST_DIR%\%OUT_NAME%\prefs.json" >nul
    echo   Copied prefs.json
)

REM credentials.json — required for Google Sheets sync.
if exist credentials.json (
    copy /Y credentials.json "%DIST_DIR%\%OUT_NAME%\credentials.json" >nul
    echo   Copied credentials.json
)

echo [5/5] Done!
echo.
echo Output: %DIST_DIR%\%OUT_NAME%\%OUT_NAME%.exe
echo.
echo To install on another machine:
echo   1. Copy the entire %DIST_DIR%\%OUT_NAME%\ folder.
echo   2. Edit config.json to set the correct dropbox_path and port.
echo   3. Double-click %OUT_NAME%.exe -- it will appear in the system tray.
echo   4. Right-click the tray icon and check "Launch at Startup".
echo.
echo NOTE: Windows SmartScreen may flag the exe as untrustworthy (unsigned binary).
echo   To fix: right-click %OUT_NAME%.exe ^> Properties ^> check Unblock ^> OK.
echo   Only needs to be done once per machine.
echo.
pause
