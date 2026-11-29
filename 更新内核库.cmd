@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist "%~dp0.venv\Scripts\python.exe" (
  echo [x] .venv\Scripts\python.exe not found.
  echo     Run: python -m venv .venv
  echo          .venv\Scripts\pip install -e .
  pause
  exit /b 1
)

set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"

echo === Check jmcomic on PyPI ===
"%~dp0.venv\Scripts\python.exe" "%~dp0tools\update-jmcomic.py" %*
if errorlevel 1 goto :failed

echo.
echo === Apply (backup first) ===
"%~dp0.venv\Scripts\python.exe" "%~dp0tools\update-jmcomic.py" --apply %*
if errorlevel 1 goto :failed

echo.
echo === Smoke test ===
"%~dp0.venv\Scripts\python.exe" -c "import sys; sys.path.insert(0, 'src'); import jmcomic; print('bundled jmcomic:', jmcomic.__version__)"
echo.
echo Done. Rollback: copy the newest .hud\backup\jmcomic-* back to src\jmcomic
pause
exit /b 0

:failed
echo.
echo [x] failed. If it is a network problem, retry with:
echo     --proxy http://127.0.0.1:7890
pause
exit /b 1
