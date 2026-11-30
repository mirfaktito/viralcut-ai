@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo.
echo  Pindah laptop/komputer
echo   1. CADANGKAN data (di laptop lama)  -^> membuat file ViralCut-data-....zip
echo   2. PULIHKAN data  (di laptop baru)  -^> membaca file zip tersebut
echo.
set /p pilih="Pilih 1 atau 2: "
if "%pilih%"=="1" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0installer\data.ps1" -Action backup
if "%pilih%"=="2" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0installer\data.ps1" -Action restore
echo.
pause
