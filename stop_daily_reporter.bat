@echo off
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'daily_reporter\.cli daemon' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
