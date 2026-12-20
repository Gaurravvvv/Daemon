@echo off
setlocal enabledelayedexpansion

title DaeMon Grid - Master Controller

echo ===================================================
echo            DAEMON GRID - STARTUP SCRIPT
echo ===================================================

:: Ensure working directory is always repository root
cd /d "%~dp0"

:: 1. Detect, Create (if missing), and Activate Python Virtual Environment
set "VENV_ACTIVATE="
if exist "%~dp0venv\Scripts\activate.bat" (
    set "VENV_ACTIVATE=%~dp0venv\Scripts\activate.bat"
    echo [OK] Found root virtual environment: venv\
) else if exist "%~dp0orchestrator\venv\Scripts\activate.bat" (
    set "VENV_ACTIVATE=%~dp0orchestrator\venv\Scripts\activate.bat"
    echo [OK] Found orchestrator virtual environment: orchestrator\venv\
) else (
    echo [..] No virtual environment found. Creating orchestrator\venv...
    python -m venv "%~dp0orchestrator\venv"
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment at orchestrator\venv.
        pause
        exit /b 1
    )
    set "VENV_ACTIVATE=%~dp0orchestrator\venv\Scripts\activate.bat"
    echo [OK] Created orchestrator virtual environment: orchestrator\venv\
)

echo [..] Activating Python Virtual Environment...
call "%VENV_ACTIVATE%"
if errorlevel 1 (
    echo [ERROR] Failed to activate virtual environment: %VENV_ACTIVATE%
    pause
    exit /b 1
)
echo [OK] Virtual Environment Activated: %VIRTUAL_ENV%

echo [..] Verifying Orchestrator requirements in venv...
call :verify_orchestrator_reqs
if errorlevel 1 (
    echo [..] Installing missing Orchestrator packages into active venv...
    python -m pip install -r "%~dp0orchestrator\requirements.txt"
    if errorlevel 1 (
        echo [ERROR] Failed to install Orchestrator dependencies from orchestrator\requirements.txt.
        pause
        exit /b 1
    )
    echo [..] Re-verifying all Orchestrator requirements in venv...
    call :verify_orchestrator_reqs
    if errorlevel 1 (
        echo [ERROR] Verification failed: some packages from orchestrator\requirements.txt are still missing or broken in venv.
        pause
        exit /b 1
    )
)
echo [OK] All Orchestrator requirements verified in venv. Proceeding...

:: 2. Boot Docker Infrastructure
echo.
echo ===================================================
echo [1/4] Checking Docker Daemon and Starting Infrastructure (RabbitMQ, Redis, MinIO, Mongo)...
echo ===================================================
docker info >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Docker Desktop is not running!
    echo Please launch Docker Desktop first, wait until the Engine is ready, then re-run start_grid.bat.
    pause
    exit /b 1
)
docker-compose up -d
if errorlevel 1 (
    echo [ERROR] docker-compose failed to start required infrastructure services.
    pause
    exit /b 1
)

:: 3. Start Split Orchestrator Microservices (API :8000 + Coordinator :8001)
echo.
echo ===================================================
echo [2/4] Starting Orchestrator API (:8000) and Coordinator (:8001)...
echo ===================================================
call :free_port 8000
if errorlevel 1 (
    echo [ERROR] Port 8000 is still occupied and could not be freed.
    pause
    exit /b 1
)
call :free_port 8001
if errorlevel 1 (
    echo [ERROR] Port 8001 is still occupied and could not be freed.
    pause
    exit /b 1
)
if /i not "%DAEMON_ENV%"=="production" if not defined MINIO_PUBLIC_URL (
    for /f "delims=" %%I in ('python -c "import sys; sys.path.insert(0, r'%~dp0orchestrator'); from api.routes import _detect_master_network; ip = _detect_master_network().get('master_ip'); print(f'http://{ip}:9090' if ip and ip != 'host.docker.internal' else '')" 2^>nul') do set "MINIO_PUBLIC_URL=%%I"
)
if defined MINIO_PUBLIC_URL (
    echo [OK] Presigned MinIO public endpoint: %MINIO_PUBLIC_URL%
)
if defined VENV_ACTIVATE (
    start "DaeMon Orchestrator API" cmd /k "cd /d "%~dp0orchestrator" && call "%VENV_ACTIVATE%" && set "ORCHESTRATOR_ROLE=api" && set "COORDINATOR_ASYNC_DISPATCH=true" && python -m uvicorn api_main:app --host 0.0.0.0 --port 8000"
    start "DaeMon Orchestrator Coordinator" cmd /k "cd /d "%~dp0orchestrator" && call "%VENV_ACTIVATE%" && set "ORCHESTRATOR_ROLE=coordinator" && set "COORDINATOR_PORT=8001" && python -m uvicorn coordinator_main:app --host 0.0.0.0 --port 8001"
) else (
    start "DaeMon Orchestrator API" cmd /k "cd /d "%~dp0orchestrator" && set "ORCHESTRATOR_ROLE=api" && set "COORDINATOR_ASYNC_DISPATCH=true" && python -m uvicorn api_main:app --host 0.0.0.0 --port 8000"
    start "DaeMon Orchestrator Coordinator" cmd /k "cd /d "%~dp0orchestrator" && set "ORCHESTRATOR_ROLE=coordinator" && set "COORDINATOR_PORT=8001" && python -m uvicorn coordinator_main:app --host 0.0.0.0 --port 8001"
)

:: 4. Start Next.js Dashboard Frontend
echo.
echo ===================================================
echo [3/4] Starting Next.js Dashboard (Frontend on port 5555)...
echo ===================================================
call :free_port 5555
if errorlevel 1 (
    echo [ERROR] Port 5555 is still occupied and could not be freed.
    pause
    exit /b 1
)
if exist "%~dp0dashboard\.next\dev\lock" del /f /q "%~dp0dashboard\.next\dev\lock" >nul 2>&1
if not exist "%~dp0dashboard\node_modules\.bin\next.cmd" (
    echo [..] Dashboard dependencies not installed. Running npm install...
    pushd "%~dp0dashboard"
    call npm install
    if errorlevel 1 (
        popd
        echo [ERROR] npm install failed in dashboard\. Make sure Node.js/npm is installed.
        pause
        exit /b 1
    )
    popd
)
start "DaeMon Dashboard" cmd /k "cd /d "%~dp0dashboard" && npm run dev -- -p 5555"

:: 5. Health wait and browser launch
echo.
echo Waiting 10 seconds for services to initialize...
timeout /t 10 /nobreak >nul 2>nul || ping -n 11 127.0.0.1 >nul

echo.
echo Launching Web Dashboard in browser...
start chrome "http://localhost:5555" 2>nul || start "" "http://localhost:5555"

echo.
echo ===================================================
echo  DaeMon Grid is now LIVE!
echo  - Dashboard:        http://localhost:5555
echo  - Orchestrator API: http://localhost:8000/healthz
echo  - Coordinator:      http://localhost:8001/healthz
echo  - RabbitMQ:         http://localhost:15672 (guest/guest)
echo  - MinIO:            http://localhost:9091 (Gaurav/password123)
echo.
echo  To start a worker node and process tasks, run:
echo    start_worker.bat
echo ===================================================
echo You may minimize this console.
exit /b 0

:free_port
set "TARGET_PORT=%~1"
powershell -NoProfile -Command "$p = [int]%TARGET_PORT%; $portPids = @(Get-NetTCPConnection -LocalPort $p -State Listen,Bound -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | Where-Object { $_ -gt 0 }); if ($portPids.Count -gt 0) { Write-Host ('[..] Port ' + $p + ' is in use (PID ' + ($portPids -join ', ') + '). Freeing...'); foreach ($id in $portPids) { & taskkill /F /T /PID $id *> $null }; for ($i = 0; $i -lt 20; $i++) { Start-Sleep -Milliseconds 200; if (-not (Get-NetTCPConnection -LocalPort $p -State Listen,Bound -ErrorAction SilentlyContinue)) { Write-Host ('[OK] Port ' + $p + ' is now free.'); break } }; if (Get-NetTCPConnection -LocalPort $p -State Listen,Bound -ErrorAction SilentlyContinue) { Write-Host ('[ERROR] Could not free port ' + $p + '.'); exit 1 } }"
exit /b %errorlevel%

:verify_orchestrator_reqs
python -c "import importlib.metadata as m, re, sys; req_file = sys.argv[1]; installed = {re.sub(r'[-_.]+', '-', (d.metadata['Name'] or '')).lower() for d in m.distributions()}; missing = []; [missing.append(pkg) for line in open(req_file, encoding='utf-8') for s in [line.split('#', 1)[0].strip()] if s for pkg in [re.split(r'[=<>~;\[]|' + chr(33), s.split(';', 1)[0], maxsplit=1)[0].strip()] if pkg and re.sub(r'[-_.]+', '-', pkg).lower() not in installed]; (print('[MISSING] Packages not installed in venv: ' + ', '.join(missing)), sys.exit(1)) if missing else None; import fastapi, uvicorn, motor, pydantic, pydantic_settings, redis, pika, boto3, dotenv, numpy, torch, PIL, jwt, httpx, email_validator; print('[OK] Verified ' + str(len(installed)) + ' venv packages (including torch ' + torch.__version__ + ').')" "%~dp0orchestrator\requirements.txt"
exit /b %errorlevel%
