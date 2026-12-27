@echo off
cd /d "%~dp0" || exit /b 1
if not exist ".venv\ready.txt" goto setup
start "" ".venv\Scripts\pythonw.exe" -X utf8 "%~dp0voice_input.py"
exit /b
:setup
call "%~dp0start.cmd"
