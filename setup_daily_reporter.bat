@echo off
setlocal
cd /d "%~dp0"
py -m pip install -r requirements.txt
if errorlevel 1 exit /b 1
py -m pip install -e .
if errorlevel 1 exit /b 1
py -m daily_reporter.cli init
if errorlevel 1 exit /b 1
py -m daily_reporter.cli install-startup
if errorlevel 1 exit /b 1
py -m daily_reporter.cli doctor
