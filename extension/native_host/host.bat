@echo off
setlocal
set "HOST_DIR=%~dp0"
set "TIDM_ROOT=%HOST_DIR%..\.."
pushd "%TIDM_ROOT%" >nul 2>&1
".venv\Scripts\python.exe" -u "extension\native_host\host.py"
set "RC=%ERRORLEVEL%"
popd >nul 2>&1
exit /b %RC%
