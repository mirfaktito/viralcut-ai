@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Aplikasi belum dipasang. Jalankan PASANG.bat dulu.
  pause
  exit /b 1
)
rem Versi dengan jendela hitam: berguna bila aplikasi tertutup sendiri dan Anda ingin melihat pesan errornya.
".venv\Scripts\python.exe" run.py
if errorlevel 1 pause
