@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if "%MINDMESH_NODE_ID%"=="" (
    if not "%RELAYATLAS_NODE_ID%"=="" (
        set "MINDMESH_NODE_ID=%RELAYATLAS_NODE_ID%"
    ) else (
        set "MINDMESH_NODE_ID=%COMPUTERNAME%"
    )
)
if "%MINDMESH_PORT%"=="" (
    if not "%RELAYATLAS_PORT%"=="" (
        set "MINDMESH_PORT=%RELAYATLAS_PORT%"
    ) else (
        set "MINDMESH_PORT=18790"
    )
)
if "%~1"=="" (
    python -X utf8 mindmesh.py hub --host 127.0.0.1 --port %MINDMESH_PORT% --open
) else (
    python -X utf8 mindmesh.py %*
)
endlocal
