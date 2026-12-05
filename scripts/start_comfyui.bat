@echo off
title ComfyUI 3D Generation Server
echo [*] Starting ComfyUI Server for Bambu Lab 3D Pipeline...
cd /d "D:\Comfy-Desktop\ComfyUI-Installs\CUI\ComfyUI"
"D:\Comfy-Desktop\ComfyUI-Installs\CUI\standalone-env\python.exe" main.py --listen 127.0.0.1 --port 8188 --enable-manager
pause
