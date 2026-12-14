@echo off
cd /d "%~dp0"
set "ONT_DATA=%~dp0dados"
if exist "%~dp0..\outputs\v1.1\ONT-Manager.exe" (
    powershell -NoProfile -Command "$old=@([IO.Path]::GetFullPath('..\outputs\ONT-Manager.exe'),[IO.Path]::GetFullPath('..\outputs\atualizado\ONT-Manager.exe')); Get-Process -Name ONT-Manager -ErrorAction SilentlyContinue | Where-Object {$old -contains $_.Path} | Stop-Process -Force"
    start "" "%~dp0..\outputs\v1.1\ONT-Manager.exe"
    exit /b
)
python app.py --abrir
if errorlevel 1 pause
