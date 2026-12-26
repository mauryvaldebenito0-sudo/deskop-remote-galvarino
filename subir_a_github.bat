@echo off
chcp 65001 >nul
title Subir Remote Radio Galvarino a GitHub
cd /d "%~dp0"

echo ========================================================
echo   Subir Remote Radio Galvarino a tu repositorio GitHub
echo ========================================================
echo.

where git >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Git no esta instalado. Descargalo en https://git-scm.com/downloads
    pause
    exit /b 1
)

set /p REPO_URL=Pega la URL de tu repositorio GitHub (ej. https://github.com/usuario/remote-radio-galvarino.git): 
if "%REPO_URL%"=="" (
    echo [ERROR] No ingresaste una URL valida.
    pause
    exit /b 1
)

if not exist ".git" (
    git init
)

git add .
git commit -m "Version inicial de Remote Radio Galvarino (v1.0.0)"
git branch -M main

git remote remove origin >nul 2>&1
git remote add origin "%REPO_URL%"

echo.
echo [*] Subiendo archivos a GitHub (rama main)...
git push -u origin main

if %errorlevel% equ 0 (
    echo.
    echo [OK] Proyecto subido correctamente a GitHub.
) else (
    echo.
    echo [AVISO] Si GitHub pidio autenticacion, inicia sesion en la ventana emergente o usa un Personal Access Token.
)
pause
