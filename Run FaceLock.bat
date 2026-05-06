@echo off
echo Starting FaceLock Dashboard...
cd /d "%~dp0"

:: Check if python is installed and available
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo Python is not found in your system PATH!
    echo Please install Python or activate your virtual environment.
    pause
    exit /b
)

:: Run the dashboard
python -m ui.dashboard
if %errorlevel% neq 0 (
    echo.
    echo An error occurred while running the FaceLock Dashboard.
    pause
)
