@echo off
chcp 65001 >nul
title Remote Radio Galvarino
cd /d "%~dp0"

echo ========================================================
echo   Remote Radio Galvarino - Acceso Remoto LAN (MIT)
echo ========================================================
echo.

where python >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Python no esta instalado o no esta en el PATH.
    echo Descargalo gratis desde https://www.python.org/downloads/
    echo Recuerda marcar "Add Python to PATH" durante la instalacion.
    pause
    exit /b 1
)

if not exist ".venv" (
    echo [*] Creando entorno virtual Python...
    python -m venv .venv
    if %errorlevel% neq 0 (
        echo [ERROR] No se pudo crear el entorno virtual.
        pause
        exit /b 1
    )
    echo [*] Instalando dependencias (solo la primera vez)...
    .venv\Scripts\python.exe -m pip install --upgrade pip >nul 2>&1
    .venv\Scripts\pip.exe install -r requirements.txt
    if %errorlevel% neq 0 (
        echo [AVISO] Algunas dependencias opcionales de audio pueden haber fallado.
        echo Intentando continuar...
    )
)

echo [*] Iniciando Remote Radio Galvarino...
.venv\Scripts\python.exe remote_radio_galvarino.py
if %errorlevel% neq 0 (
    echo.
    echo [ERROR] El programa se cerro con un error.
    pause
)
