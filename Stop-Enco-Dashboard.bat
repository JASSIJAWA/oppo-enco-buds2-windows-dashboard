@echo off
powershell -NoProfile -Command "try { Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:18765/api/shutdown' -TimeoutSec 2 | Out-Null; Write-Output 'Dashboard server stopped.' } catch { Write-Output 'Dashboard server is not running.' }"
