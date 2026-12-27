@echo off
setlocal EnableExtensions
title ComfyUI 3D Generation Server
echo [*] Starting ComfyUI Server for Bambu Lab 3D Pipeline...

REM Load ONLY COMFYUI_* settings from .env (never leak BAMBU_* or TELEGRAM_* secrets into ComfyUI custom nodes)
if exist "%~dp0..\.env" (
    for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%~dp0..\.env") do (
        if /i "%%A"=="COMFYUI_DIR" set "COMFYUI_DIR=%%~B"
        if /i "%%A"=="COMFYUI_PYTHON" set "COMFYUI_PYTHON=%%~B"
        if /i "%%A"=="COMFYUI_URL" set "COMFYUI_URL=%%~B"
        if /i "%%A"=="COMFYUI_PORT" set "COMFYUI_PORT=%%~B"
    )
)

if "%COMFYUI_DIR%"=="" (
    echo [!] Set COMFYUI_DIR and COMFYUI_PYTHON in .env before running start_comfyui.bat
    exit /b 1
)
if not exist "%COMFYUI_DIR%\main.py" (
    echo [!] ComfyUI main.py not found in "%COMFYUI_DIR%"
    exit /b 1
)
if "%COMFYUI_PYTHON%"=="" set "COMFYUI_PYTHON=python"
if "%COMFYUI_PORT%"=="" set "COMFYUI_PORT=8188"

set "PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True"
cd /d "%COMFYUI_DIR%" || exit /b 1
"%COMFYUI_PYTHON%" main.py --listen 127.0.0.1 --port %COMFYUI_PORT% --enable-manager --disable-pinned-memory
exit /b %ERRORLEVEL%
