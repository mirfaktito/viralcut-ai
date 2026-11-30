@echo off
chcp 65001 >nul
title Pasang ViralCut AI
cd /d "%~dp0"
echo.
echo  ViralCut AI - Pemasang Otomatis
echo  Klik "Yes" bila Windows meminta izin Administrator.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0installer\install.ps1"
if errorlevel 1 (
  echo.
  echo  Pemasangan berhenti karena ada masalah. Lihat pesan di atas dan file installer\install_log.txt
)
echo.
pause
