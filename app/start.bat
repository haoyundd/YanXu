@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem 发布目录直接运行同目录EXE，源码目录运行当前源码，避免误启历史构建。
if exist "ResearchConsole.exe" (
  if not "%~1"=="" (
    "ResearchConsole.exe" %*
    exit /b
  )
  start "" "ResearchConsole.exe"
  exit /b
)
if exist ".runtime\v5-venv\Scripts\python.exe" (
  ".runtime\v5-venv\Scripts\python.exe" -X utf8 launcher.py %*
  exit /b
)
cd ..
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -X utf8 app\launcher.py %*
  exit /b
)
python -X utf8 app\launcher.py %*
if errorlevel 1 pause
