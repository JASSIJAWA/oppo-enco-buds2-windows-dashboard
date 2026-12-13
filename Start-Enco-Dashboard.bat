@echo off
setlocal
cd /d "%~dp0"

set "URL=http://127.0.0.1:18765"

powershell -NoProfile -Command "try { $null = Invoke-RestMethod -Uri '%URL%/api/status' -TimeoutSec 1; exit 0 } catch { exit 1 }"
if errorlevel 1 (
    where pythonw >nul 2>nul
    if %errorlevel%==0 (
        start "" pythonw "%~dp0server.py" --port 18765
    ) else (
        start /min "" python "%~dp0server.py" --port 18765
    )
    timeout /t 2 /nobreak >nul
)

set "EDGE_X86=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
set "EDGE_X64=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"

if exist "%EDGE_X86%" (
    start "" "%EDGE_X86%" --app=%URL% --window-size=760,540
) else if exist "%EDGE_X64%" (
    start "" "%EDGE_X64%" --app=%URL% --window-size=760,540
) else (
    start "" "%URL%"
)
