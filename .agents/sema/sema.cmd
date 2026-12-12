@echo off
rem SEMA launcher (Windows). Finds a working Python, skipping the Microsoft Store stub.
setlocal
set "CLI=%~dp0core\cli.py"
set "SEMA_PY="
set "SEMA_EXTRA="

rem Явный интерпретатор из окружения важнее перебора: меньше лишних процессов.
if defined SEMA_PYTHON set "SEMA_PY=%SEMA_PYTHON%"

for %%P in (python py python3) do (
  if not defined SEMA_PY (
    %%P -c "" >nul 2>nul
    if not errorlevel 1 set "SEMA_PY=%%P"
  )
)

if not defined SEMA_PY (
  echo Python 3.10+ not found. Install Python and retry.
  exit /b 127
)

if /i "%SEMA_PY%"=="py" set "SEMA_EXTRA=-3"

"%SEMA_PY%" %SEMA_EXTRA% "%CLI%" %*
exit /b %errorlevel%
