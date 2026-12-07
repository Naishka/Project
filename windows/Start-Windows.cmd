@echo off
setlocal
chcp 65001 >nul
if exist "%~dp0.work\python-windows\python.exe" goto portable
where py >nul 2>nul
if errorlevel 1 goto python
py -3 -X utf8 "%~dp0windows_control.py" %*
goto finished

:portable
"%~dp0.work\python-windows\python.exe" -X utf8 "%~dp0windows_control.py" %*
goto finished

:python
python -X utf8 "%~dp0windows_control.py" %*

:finished
set "launch_exit=%errorlevel%"
if not "%launch_exit%"=="0" pause
exit /b %launch_exit%
