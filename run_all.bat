@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ====================================================
echo    B2B HORECA ORDER CO-PILOT ENTERPRISE
echo ====================================================
echo.

if not exist venv\Scripts\python.exe (
    echo [ERROR] Virtual environment venv not found!
    echo Run: python -m venv venv and pip install -r requirements.txt
    pause
    exit /b 1
)

echo Stopping previous bot/demo instances...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(python|tuna)' -and $_.CommandLine -match 'uvicorn|serve\.py|tuna' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1
timeout /t 1 /nobreak >nul

echo ====================================================
echo  * Demo Site (Klyuch): http://127.0.0.1:8765
echo  * Swagger API Docs:   http://127.0.0.1:8001/docs
echo  * Healthcheck:        http://127.0.0.1:8001/health
echo ====================================================
echo.

if exist "Demo-Version\Demo-Version\klyuch\serve.py" (
    echo Starting Klyuch Demo Site on port 8765...
    start "Klyuch Demo Site (8765)" "%~dp0venv\Scripts\python.exe" "%~dp0Demo-Version\Demo-Version\klyuch\serve.py" --host 127.0.0.1 --port 8765
) else (
    echo [WARN] Demo site not found: Demo-Version\Demo-Version\klyuch\serve.py
)

echo Starting FastAPI Order Co-Pilot on port 8001...
echo.

venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
pause
