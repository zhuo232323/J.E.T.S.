@echo off
rem Fallback launcher: start the HUD via PowerShell (will ask for administrator).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0launch.ps1" -Root "%~dp0.."
if errorlevel 1 pause
