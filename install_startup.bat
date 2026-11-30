@echo off
cd /d "%~dp0"
py -m daily_reporter.cli install-startup -c config.yaml -p profile.yaml
