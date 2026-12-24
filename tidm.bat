@echo off
setlocal EnableExtensions

rem TIDM portable single-entry launcher (Windows)
rem Zero-footprint: uses local .venv and process-scoped ./bin PATH only.

set "TIDM_ROOT=%~dp0"
if "%TIDM_ROOT:~-1%"=="\" set "TIDM_ROOT=%TIDM_ROOT:~0,-1%"
set "TIDM_PY=%TIDM_ROOT%\.venv\Scripts\python.exe"

if not exist "%TIDM_PY%" (
    echo [TIDM] Portable environment not found at "%TIDM_PY%".
    echo [TIDM] Run: powershell -ExecutionPolicy Bypass -File "%TIDM_ROOT%\setup.ps1"
    exit /b 1
)

rem Ensure CLI management flags execute inline in the current terminal (no new window)
set "TIDM_INLINE=0"
if /I "%~1"=="--uninstall" set "TIDM_INLINE=1"
if /I "%~1"=="--uninstall-explorer" set "TIDM_INLINE=1"
if /I "%~1"=="--uninstall-browsers" set "TIDM_INLINE=1"
if /I "%~1"=="--install-explorer" set "TIDM_INLINE=1"
if /I "%~1"=="--install-browser" set "TIDM_INLINE=1"
if /I "%~1"=="--verify" set "TIDM_INLINE=1"
if /I "%~1"=="--help" set "TIDM_INLINE=1"
if /I "%~1"=="-h" set "TIDM_INLINE=1"
if /I "%~1"=="--inline" set "TIDM_INLINE=1"
if /I "%~1"=="--version" set "TIDM_INLINE=1"

if "%TIDM_INLINE%"=="1" (
    pushd "%TIDM_ROOT%"
    "%TIDM_PY%" -m app.main %*
    set "RC=%ERRORLEVEL%"
    popd
    exit /b %RC%
)

rem Forward payload to an already-running TIDM instance if active (single-instance IPC)
pushd "%TIDM_ROOT%"
"%TIDM_PY%" -m app.main --try-ipc %* >nul 2>&1
if "%ERRORLEVEL%"=="0" (
    popd
    exit /b 0
)

rem If user already runs inside Windows Terminal or explicitly set WT_SESSION, launch directly
if defined WT_SESSION (
    "%TIDM_PY%" -m app.main %*
    set "RC=%ERRORLEVEL%"
    popd
    exit /b %RC%
)
popd

rem Launch in Windows Terminal (preferred for crisp rendering, mouse support & thumbnails)
where wt.exe >nul 2>&1
if "%ERRORLEVEL%"=="0" (
    start "" wt.exe -d "%TIDM_ROOT%" --title "TIDM // Terminal Download Manager" "%TIDM_PY%" -m app.main %*
    exit /b 0
)

rem Fallback: launch in current console / cmd window
pushd "%TIDM_ROOT%"
"%TIDM_PY%" -m app.main %*
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%
