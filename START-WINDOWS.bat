@echo off
setlocal
cd /d "%~dp0"

where node >nul 2>nul || (
  echo Node.js 22+ belum tersedia di PATH.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  where python >nul 2>nul || (
    echo Python 3.11+ belum tersedia di PATH.
    pause
    exit /b 1
  )
)

if not exist "node_modules" call npm install
if errorlevel 1 (
  pause
  exit /b 1
)

start "ClipForge Engine" powershell -NoExit -ExecutionPolicy Bypass -File "%~dp0scripts\start-engine.ps1"
call npm run dev

endlocal
