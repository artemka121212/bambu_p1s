@echo off
setlocal
title ComfyUI 3D Generation Server
echo [*] Starting ComfyUI Server for Bambu Lab 3D Pipeline...
if exist "%~dp0..\.env" (
    for /f "usebackq tokens=1,* delims==" %%A in ("%~dp0..\.env") do (
        if not "%%A"=="" if not "%%A:~0,1%"=="#" set "%%A=%%B"
    )
)
if "%COMFYUI_DIR%"=="" (
    echo [!] Set COMFYUI_DIR and COMFYUI_PYTHON in .env before running start_comfyui.bat
    exit /b 1
)
if "%COMFYUI_PYTHON%"=="" set "COMFYUI_PYTHON=python"
set PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
cd /d "%COMFYUI_DIR%"
"%COMFYUI_PYTHON%" main.py --listen 127.0.0.1 --port 8188 --enable-manager --disable-pinned-memory
pause
