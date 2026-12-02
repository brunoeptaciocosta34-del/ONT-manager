@echo off
cd /d "%~dp0"
set "ONT_DATA=%~dp0dados"
if exist "%~dp0..\outputs\atualizado\ONT-Manager.exe" (
    powershell -NoProfile -Command "$old=(Resolve-Path '..\outputs\ONT-Manager.exe' -ErrorAction SilentlyContinue).Path; if($old){Get-Process -Name ONT-Manager -ErrorAction SilentlyContinue | Where-Object {$_.Path -eq $old} | Stop-Process -Force}"
    start "" "%~dp0..\outputs\atualizado\ONT-Manager.exe"
    exit /b
)
if exist "%~dp0..\outputs\ONT-Manager.exe" (
    start "" "%~dp0..\outputs\ONT-Manager.exe"
    exit /b
)
powershell -NoProfile -Command "try { $r=Invoke-WebRequest -UseBasicParsing 'http://127.0.0.1:8765/' -TimeoutSec 2; if($r.Content -like '*ONT Manager*'){Start-Process 'http://127.0.0.1:8765/'; exit 0} } catch {}; exit 1"
if not errorlevel 1 exit /b 0
python app.py --abrir
if errorlevel 1 pause
