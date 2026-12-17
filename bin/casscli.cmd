@echo off
rem casscli launcher. Override the interpreter with CADCLI_PYTHON.
setlocal
set "PY=%CADCLI_PYTHON%"
if not defined PY set "PY=python"
set "PYTHONPATH=%~dp0..;%PYTHONPATH%"
"%PY%" -m casscli %*
exit /b %ERRORLEVEL%
