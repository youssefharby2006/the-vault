@echo off
rem ===========================================================================
rem The Vault launcher.
rem
rem Containers:  postgres, pgadmin, frontend  (docker compose)
rem Host:        Ollama, and the FastAPI backend in its own visible terminal
rem              so LangGraph state snapshots and per-query logs are readable
rem              live instead of through `docker compose logs`.
rem
rem Delayed expansion stays OFF on purpose: .env values are read verbatim and
rem a `!` in a secret would be eaten by an EnableDelayedExpansion scope.
rem `if defined` and `if errorlevel` are evaluated at run time, so nothing here
rem needs it.
rem ===========================================================================

setlocal EnableExtensions DisableDelayedExpansion

set "VAULT_ROOT=%~dp0"

rem One source of truth for ports, credentials and model names: .env, with the
rem docker-compose defaults as the fallback. Without this the host backend and
rem the containers can disagree about which database they are talking to.
call :load_env

if /I "%~1"=="backend" goto :run_backend

title The Vault Launcher
cd /d "%VAULT_ROOT%"

set "HEALTH_FILE=%TEMP%\vault-health.json"
set "CHUNKS_FILE=%TEMP%\vault-chunks.txt"
echo.
echo ========================================
echo          Starting The Vault
echo ========================================
echo.

rem ------------------------------------------------------------ 1. preflight

echo [1/6] Checking prerequisites...

where docker.exe >nul 2>&1
if errorlevel 1 (
    echo ERROR: Docker CLI was not found in PATH.
    goto :failed
)

where curl.exe >nul 2>&1
if errorlevel 1 (
    echo ERROR: curl.exe was not found in PATH.
    goto :failed
)

docker info >nul 2>&1
if errorlevel 1 (
    echo ERROR: Docker Desktop is not running or is not accessible.
    goto :failed
)

if not exist "%VAULT_ROOT%backend\.venv\Scripts\python.exe" (
    echo ERROR: Backend virtual environment was not found at:
    echo        %VAULT_ROOT%backend\.venv
    echo        Run: cd backend ^&^& uv sync --extra sanitizer
    goto :failed
)

"%VAULT_ROOT%backend\.venv\Scripts\python.exe" -c "import uvicorn" >nul 2>&1
if errorlevel 1 (
    echo ERROR: uvicorn is not installed in the backend virtual environment.
    echo        Run: cd backend ^&^& uv sync --extra sanitizer
    goto :failed
)

where claude >nul 2>&1
if errorlevel 1 (
    echo ERROR: the claude CLI was not found in PATH.
    echo        Authenticate Claude Code on Windows before starting The Vault.
    goto :failed
)

claude auth status >nul 2>&1
if errorlevel 1 (
    echo ERROR: Claude Code is not authenticated.
    echo        Run: claude auth login
    goto :failed
)

rem --------------------------------------------------------- 2. free the ports

echo [2/6] Releasing ports %BACKEND_PORT% and %FRONTEND_PORT%...

call :stop_backend
docker compose stop backend frontend >nul 2>&1

call :wait_port_free %BACKEND_PORT%
if errorlevel 1 (
    echo ERROR: Port %BACKEND_PORT% is still in use by a process this launcher
    echo        does not own.
    call :report_port %BACKEND_PORT%
    goto :failed
)

call :free_port %FRONTEND_PORT% node.exe
call :wait_port_free %FRONTEND_PORT%
if errorlevel 1 (
    echo ERROR: Port %FRONTEND_PORT% is still in use by a process this launcher
    echo        does not own.
    call :report_port %FRONTEND_PORT%
    goto :failed
)

rem ------------------------------------------------------------ 3. datastores

echo [3/6] Starting PostgreSQL and pgAdmin containers...

rem --wait blocks until the postgres healthcheck passes, so the backend never
rem opens its connection against a database that is still initialising.
docker compose up -d --wait postgres pgadmin
if errorlevel 1 goto :docker_failed

rem The database's initdb scripts run only when the volume is first created, so
rem a database that predates auth.sql and conversations.sql has no account
rem tables and every sign-in would fail with a missing relation. Both files are
rem idempotent, so this is a no-op once the schema is current. The container
rem does the same thing from entrypoint.sh; this launcher runs the backend on
rem the host, so it has to do it itself.
echo       Applying account and conversation schema...
pushd "%VAULT_ROOT%backend"
set "DATABASE_URL=postgresql://%POSTGRES_USER%:%POSTGRES_PASSWORD%@localhost:%POSTGRES_PORT%/%POSTGRES_DB%"
"%VAULT_ROOT%backend\.venv\Scripts\python.exe" -m src.db.migrate
if errorlevel 1 (
    popd
    echo.
    echo ERROR: the account and conversation schema could not be applied.
    echo        Nobody will be able to sign in until it is. The reason is above.
    echo.
    pause
    exit /b 1
)
popd

set "CHUNK_COUNT="
docker exec vault-postgres psql -U "%POSTGRES_USER%" -d "%POSTGRES_DB%" -tAc "select count(*) from document_chunks" > "%CHUNKS_FILE%" 2>nul
for /f "usebackq tokens=* delims= " %%C in ("%CHUNKS_FILE%") do set "CHUNK_COUNT=%%C"

if not defined CHUNK_COUNT goto :corpus_missing
if "%CHUNK_COUNT%"=="0" goto :corpus_missing
echo       Corpus: %CHUNK_COUNT% chunks in document_chunks.
goto :corpus_checked

:corpus_missing
echo.
echo       WARNING: document_chunks is empty or missing. Retrieval will return
echo                nothing and every answer will abstain. Load the corpus with:
echo                  cd backend
echo                  .venv\Scripts\python.exe -m src.db.load_embeddings
echo                Starting anyway.
echo.

:corpus_checked

rem --------------------------------------------------------------- 4. Ollama

echo [4/6] Checking host Ollama and required models...

call :ensure_ollama
if errorlevel 3 (
    echo ERROR: Ollama did not become ready on port %OLLAMA_PORT%.
    goto :failed
)
if errorlevel 2 (
    echo ERROR: Ollama is not running and ollama.exe was not found in PATH.
    goto :failed
)

rem The generation model is only needed when something still writes with Ollama.
rem Claude writes every answer by default since 2026-09-11, so a machine with
rem only the embedding model pulled must still be allowed to start.
if /I "%GENERATION_BACKEND%"=="ollama" goto :check_generation_model
if /I "%LOCAL_GENERATION_BACKEND%"=="ollama" goto :check_generation_model
goto :generation_model_checked
:check_generation_model
call :require_model "%GENERATION_MODEL%"
if errorlevel 1 (
    echo ERROR: Required generation model %GENERATION_MODEL% is not installed.
    echo        Run: ollama pull %GENERATION_MODEL%
    echo        No model is downloaded automatically.
    goto :failed
)
:generation_model_checked

call :require_model "%EMBEDDING_MODEL%"
if errorlevel 1 (
    echo ERROR: Required embedding model %EMBEDDING_MODEL% is not installed.
    echo        Run: ollama pull %EMBEDDING_MODEL%
    echo        No model is downloaded automatically.
    goto :failed
)

rem ------------------------------------------------------------- 5. frontend

echo [5/6] Starting the frontend container against the host backend...

rem The frontend container proxies /api out to the host, not to the backend
rem container, because the backend runs on the host in this launch mode.
set "VITE_API_TARGET=http://host.docker.internal:%BACKEND_PORT%"
docker compose up -d --build --no-deps frontend
if errorlevel 1 goto :docker_failed

rem -------------------------------------------------------------- 6. backend

echo [6/6] Opening the backend and LangGraph log terminal...
start "The Vault Backend - LangGraph Logs" cmd.exe /k call "%~f0" backend

echo       Waiting for FastAPI to become ready...
for /L %%I in (1,1,120) do (
    curl.exe -fsS -m 5 "http://localhost:%BACKEND_PORT%/api/health" > "%HEALTH_FILE%" 2>nul && goto :backend_responded
    <nul set /p "=."
    rem ping, not timeout: `timeout` aborts outright when stdin is redirected,
    rem which turns every wait loop in this file into a busy spin.
    ping -n 2 127.0.0.1 >nul
)

echo.
echo ERROR: Backend did not become ready within 120 seconds.
echo        Inspect the window named "The Vault Backend - LangGraph Logs".
goto :failed

:backend_responded
echo.

rem /api/health answers 200 even when startup failed, so the body decides.
findstr /I /C:"degraded" "%HEALTH_FILE%" >nul
if not errorlevel 1 (
    echo ERROR: The backend is running but reports a degraded state:
    type "%HEALTH_FILE%"
    echo.
    echo        Inspect the window named "The Vault Backend - LangGraph Logs".
    goto :failed
)

rem A second backend on the same port answers roughly half the requests from
rem stale code, and the symptom is an intermittently wrong answer rather than
rem an error. Refuse to call that ready.
call :count_listeners %BACKEND_PORT%
if %LISTENER_COUNT% GTR 1 (
    echo ERROR: %LISTENER_COUNT% processes are listening on port %BACKEND_PORT%.
    echo        Requests would be split between them non-deterministically.
    call :report_port %BACKEND_PORT%
    echo        Close every backend window, then run this launcher again.
    goto :failed
)

echo The Vault is ready.
echo.
echo   Frontend:       http://localhost:%FRONTEND_PORT%/ask
echo   Backend health: http://localhost:%BACKEND_PORT%/api/health
echo   Backend docs:   http://localhost:%BACKEND_PORT%/docs
echo   pgAdmin:        http://localhost:%PGADMIN_PORT%
echo   Log file:       %VAULT_ROOT%backend\logs\vault.log
echo.
echo LangGraph state snapshots and per-query summaries stream into the window
echo named "The Vault Backend - LangGraph Logs".
echo Closing this launcher window will not stop the application.
echo.
start "" "http://localhost:%FRONTEND_PORT%/ask"
exit /b 0

:docker_failed
echo ERROR: A Docker Compose service failed to start.
echo        Run: docker compose ps
echo        Run: docker compose logs --tail=100

:failed
echo.
pause
exit /b 1


rem ===========================================================================
rem Backend terminal
rem ===========================================================================

:run_backend
title The Vault Backend - LangGraph Logs
cd /d "%VAULT_ROOT%backend"

rem UTF-8 both ways. State snapshots are logged with ensure_ascii=False, so a
rem non-ASCII character in a document title would raise UnicodeEncodeError on a
rem cp1252 console and take the log line down with it.
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONUNBUFFERED=1"

set "DATABASE_URL=postgresql://%POSTGRES_USER%:%POSTGRES_PASSWORD%@localhost:%POSTGRES_PORT%/%POSTGRES_DB%"
set "OLLAMA_HOST=http://localhost:%OLLAMA_PORT%"
set "CLAUDE_COMMAND=claude"
set "LOG_DIR=%VAULT_ROOT%backend\logs"

rem The key lives in backend\.env, which python loads through load_dotenv
rem at the backend working directory. Checking the shell variable read from
rem the root .env reported "NOT CONFIGURED" while external search worked
rem perfectly, which is worse than saying nothing.
findstr /B /C:"TAVILY_API_KEY=" "%VAULT_ROOT%backend\.env" >nul 2>&1
if not errorlevel 1 (
    set "EXTERNAL_SEARCH=configured"
) else (
    set "EXTERNAL_SEARCH=NOT CONFIGURED, the external path will fail"
)

echo.
echo ========================================
echo    The Vault Backend / LangGraph Logs
echo ========================================
echo Database:   localhost:%POSTGRES_PORT%/%POSTGRES_DB%
echo Ollama:     http://localhost:%OLLAMA_PORT%
echo Generator:  %GENERATION_BACKEND% (ClickUp: %LOCAL_GENERATION_BACKEND%)
echo Embedder:   %EMBEDDING_MODEL%
echo Log level:  %LOG_LEVEL%
if defined AUTH_ALLOWED_EMAIL_DOMAINS (
    echo Signups:    %AUTH_ALLOWED_EMAIL_DOMAINS%
) else (
    echo Signups:    CLOSED, set AUTH_ALLOWED_EMAIL_DOMAINS in .env
)
echo Log file:   %LOG_DIR%\vault.log
echo Tavily:     %EXTERNAL_SEARCH%
echo.
echo Watch for "VaultState" lines (one per graph node) and "VaultQuery" lines
echo (one per request: routing, confidence, origin, citations, latency).
echo.

rem --reload-dir src keeps the watcher off .venv, logs\ and json_embeddings\.
"%VAULT_ROOT%backend\.venv\Scripts\python.exe" -m uvicorn api:app --host 0.0.0.0 --port %BACKEND_PORT% --app-dir src --reload --reload-dir src

echo.
echo Backend process exited.
pause
exit /b 0


rem ===========================================================================
rem Subroutines
rem ===========================================================================

:load_env
rem docker-compose defaults, then .env wins.
set "POSTGRES_USER=vault"
set "POSTGRES_PASSWORD=vault_secret"
set "POSTGRES_DB=vault_db"
set "POSTGRES_PORT=5432"
set "PGADMIN_PORT=5050"
set "BACKEND_PORT=8000"
set "FRONTEND_PORT=5173"
set "OLLAMA_PORT=11434"
set "OLLAMA_REQUEST_TIMEOUT_SECONDS=1000"
set "GENERATION_BACKEND=claude"
set "LOCAL_GENERATION_BACKEND=claude"
set "GENERATION_MODEL=qwen3:8b"
set "EMBEDDING_MODEL=qwen3-embedding:4b"
set "LOG_LEVEL=INFO"
rem Authentication defaults for a local run. Without these the backend refuses
rem to start: AUTH_COOKIE_SECURE defaults to on, and a secure cookie together
rem with the console email backend is the combination config.validate() rejects,
rem because it means a real deployment about to write sign-in links to a log.
rem This launcher serves plain HTTP on localhost, so the cookie is not secure
rem here and saying so is honest rather than a workaround.
set "AUTH_COOKIE_SECURE=0"
set "AUTH_EMAIL_BACKEND=console"
set "AUTH_APP_BASE_URL=http://localhost:%FRONTEND_PORT%"
if not exist "%VAULT_ROOT%.env" exit /b 0
for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%VAULT_ROOT%.env") do (
    if not "%%~B"=="" set "%%~A=%%~B"
)
exit /b 0


:stop_backend
rem Retire any backend left over from a previous launch.
rem
rem Killing the PID netstat reports is not enough. `uvicorn --reload` runs a
rem supervisor plus a worker, netstat names the *worker* as the socket owner,
rem and `taskkill /T` walks down from the worker, never up to its supervisor.
rem The surviving supervisor then respawns a worker, and because uvicorn sets
rem SO_REUSEADDR (which on Windows means "steal the port"), the new launch
rem happily binds port %BACKEND_PORT% alongside the old one. Two backends then
rem answer the same port non-deterministically, one of them running stale code.
rem So: match on the command line and kill every process in the old backend,
rem console window included, before touching the socket.
taskkill /FI "WINDOWTITLE eq The Vault Backend - LangGraph Logs*" /T /F >nul 2>&1
where powershell.exe >nul 2>&1
if errorlevel 1 goto :stop_backend_fallback
powershell -NoProfile -NonInteractive -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like ('*' + $env:VAULT_ROOT + 'backend\.venv*uvicorn*') -or $_.CommandLine -like ('*' + $env:VAULT_ROOT + 'start-vault.bat* backend*') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1

:stop_backend_fallback
rem Second net, and the only one if PowerShell is unavailable.
call :free_port %BACKEND_PORT% python.exe
exit /b 0

:count_listeners
rem Sets LISTENER_COUNT to the number of DISTINCT processes LISTENING on port
rem %1. Distinct, not lines: a dual-stack bind shows up twice under one PID.
set "LISTENER_COUNT=0"
set "LISTENER_PIDS=,"
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:":%~1 .*LISTENING"') do call :add_listener_pid %%P
exit /b 0

:add_listener_pid
echo %LISTENER_PIDS% | findstr /C:",%~1," >nul
if not errorlevel 1 exit /b 0
set "LISTENER_PIDS=%LISTENER_PIDS%%~1,"
set /a LISTENER_COUNT+=1
exit /b 0

:free_port
rem %1 = port, %2 = image name this launcher is allowed to kill.
rem Anything else (a Docker port proxy, an unrelated app) is reported, never
rem killed.
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:":%~1 .*LISTENING"') do call :kill_owned_pid %%P "%~2"
exit /b 0

:kill_owned_pid
if "%~1"=="0" exit /b 0
tasklist /FI "PID eq %~1" /NH 2>nul | findstr /I /C:"%~2" >nul
if errorlevel 1 exit /b 0
echo       Stopping stale %~2 PID %~1 holding the port.
taskkill /PID %~1 /T /F >nul 2>&1
exit /b 0

:wait_port_free
for /L %%I in (1,1,15) do (
    netstat -ano | findstr /R /C:":%~1 .*LISTENING" >nul || exit /b 0
    ping -n 2 127.0.0.1 >nul
)
exit /b 1

:report_port
echo        Still listening on port %~1:
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:":%~1 .*LISTENING"') do tasklist /FI "PID eq %%P" /NH
exit /b 0


:ensure_ollama
rem 0 ready, 2 not installed, 3 installed but never came up.
curl.exe -fsS -m 5 "http://localhost:%OLLAMA_PORT%/api/tags" >nul 2>&1 && exit /b 0
where ollama.exe >nul 2>&1 || exit /b 2
echo       Starting the installed host Ollama service...
start "The Vault Ollama" /min cmd.exe /c ollama serve
for /L %%I in (1,1,30) do (
    curl.exe -fsS -m 5 "http://localhost:%OLLAMA_PORT%/api/tags" >nul 2>&1 && exit /b 0
    ping -n 2 127.0.0.1 >nul
)
exit /b 3

:require_model
curl.exe -fsS -m 15 "http://localhost:%OLLAMA_PORT%/api/tags" 2>nul | findstr /I /C:"%~1" >nul
if errorlevel 1 exit /b 1
exit /b 0
