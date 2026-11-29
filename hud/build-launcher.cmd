@echo off
rem Rebuild JMComicHUD.exe launcher (uses the .NET Framework compiler).
setlocal
cd /d "%~dp0.."
set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if not exist "%CSC%" (
  echo csc.exe not found.
  pause
  exit /b 1
)
"%CSC%" /nologo /target:winexe /out:JMComicHUD.exe /win32icon:hud\icon.ico /win32manifest:hud\app.manifest /r:System.Windows.Forms.dll hud\launcher.cs
if errorlevel 1 (
  echo Build failed.
  pause
  exit /b 1
)
echo Built JMComicHUD.exe
pause
