@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" goto deps
echo Setting up a local Python environment. First launch needs internet access.
py -3.12 -m venv .venv 2>nul || py -3 -m venv .venv 2>nul || python -m venv .venv
if errorlevel 1 goto failed
:deps
if not exist .venv\ready.txt goto install
fc /b requirements.txt .venv\ready.txt >nul 2>nul && goto run
:install
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
copy /y "requirements.txt" ".venv\ready.txt" >nul
:run
if /i "%~1"=="--check" goto tests
".venv\Scripts\python.exe" -X utf8 voice_input.py %*
if errorlevel 1 goto failed
exit /b 0
:tests
".venv\Scripts\python.exe" -X utf8 -m unittest -v
exit /b %errorlevel%
:failed
echo Please check Python 3.12 x64, network access, and README.md.
pause
exit /b 1
