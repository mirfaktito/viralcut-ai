# ViralCut AI - pemasang otomatis (Windows 10/11). Aman dijalankan berulang kali: yang sudah terpasang dilewati.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Log  = Join-Path $PSScriptRoot "install_log.txt"
Set-Location $Root
Start-Transcript -Path $Log -Force | Out-Null

function Step($t)  { Write-Host ""; Write-Host "==> $t" -ForegroundColor Cyan }
function Ok($t)    { Write-Host "    OK  $t" -ForegroundColor Green }
function Warn($t)  { Write-Host "    !!  $t" -ForegroundColor Yellow }
function Refresh-Path {
    $m = [Environment]::GetEnvironmentVariable("Path", "Machine"); $u = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$m;$u"
}
function Has($cmd) { return [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }

# --- 0. Hak Administrator (dibutuhkan untuk Long Paths & winget) -------------------------------------------
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    Write-Host "Meminta izin Administrator..." -ForegroundColor Yellow
    Stop-Transcript | Out-Null
    Start-Process powershell -Verb RunAs -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`"" -Wait
    exit 0
}

try {
    # --- 1. Windows Long Paths (mencegah error 'No such file or directory' saat pip install) -----------------
    Step "Mengaktifkan Windows Long Paths"
    New-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem" -Name "LongPathsEnabled" -Value 1 -PropertyType DWORD -Force | Out-Null
    Ok "Long Paths aktif (berlaku penuh setelah restart bila baru pertama kali)"

    # --- 2. winget ---------------------------------------------------------------------------------------
    Step "Memeriksa winget"
    if (-not (Has "winget")) {
        throw "winget tidak ditemukan. Buka Microsoft Store, perbarui 'App Installer', lalu jalankan PASANG.bat lagi."
    }
    Ok "winget tersedia"
    function WingetInstall($id, $name) {
        Write-Host "    Memasang $name ..."
        & winget install --id=$id -e --silent --accept-package-agreements --accept-source-agreements | Out-Host
        Refresh-Path
    }

    # --- 3. Python 3.11 ----------------------------------------------------------------------------------
    Step "Memeriksa Python (butuh 3.10 - 3.12)"
    $py = $null
    foreach ($v in @("3.11", "3.12", "3.10")) {
        if (Has "py") { & py "-$v" -c "import sys" 2>$null; if ($LASTEXITCODE -eq 0) { $py = @("py", "-$v"); break } }
    }
    if (-not $py) {
        WingetInstall "Python.Python.3.11" "Python 3.11"
        if (Has "py") { $py = @("py", "-3.11") } elseif (Has "python") { $py = @("python") }
    }
    if (-not $py) { throw "Python gagal dipasang. Pasang manual dari python.org (centang 'Add to PATH') lalu ulangi." }
    $pyExe = $py[0]; $pyArgs = @(); if ($py.Count -gt 1) { $pyArgs = $py[1..($py.Count-1)] }
    $ver = & $pyExe @pyArgs -c "import sys;print('%d.%d'%sys.version_info[:2])"
    Ok "Python $ver"

    # --- 4. FFmpeg & Deno --------------------------------------------------------------------------------
    Step "Memeriksa FFmpeg"
    if (-not (Has "ffmpeg")) { WingetInstall "Gyan.FFmpeg" "FFmpeg" }
    if (Has "ffmpeg") { Ok "FFmpeg tersedia" } else { Warn "FFmpeg belum terdeteksi di PATH; buka ulang aplikasi/komputer setelah pemasangan selesai." }

    Step "Memeriksa Deno (mesin JavaScript untuk unduhan YouTube)"
    if (-not (Has "deno")) { WingetInstall "DenoLand.Deno" "Deno" }
    if (Has "deno") { Ok "Deno tersedia" } else { Warn "Deno belum terdeteksi di PATH; buka ulang aplikasi/komputer setelah pemasangan selesai." }

    # --- 5. Lingkungan Python (.venv) + paket ------------------------------------------------------------
    Step "Membuat lingkungan Python (.venv)"
    $venvPy = Join-Path $Root ".venv\Scripts\python.exe"
    if (-not (Test-Path $venvPy)) { & $pyExe @pyArgs -m venv (Join-Path $Root ".venv") }
    if (-not (Test-Path $venvPy)) { throw "Gagal membuat .venv." }
    Ok ".venv siap"

    Step "Memasang paket Python (bagian terlama: PyTorch + PySide6 ~ 2-3 GB, butuh internet)"
    & $venvPy -m pip install --upgrade pip | Out-Host
    & $venvPy -m pip install -r (Join-Path $Root "requirements.txt") | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "pip install gagal. Pastikan internet stabil lalu jalankan PASANG.bat lagi (yang sudah terunduh tidak diulang)." }
    & $venvPy -m pip install -U "yt-dlp[default]" | Out-Host
    Ok "Paket Python terpasang"

    # --- 5b. GPU NVIDIA: pustaka CUDA untuk Whisper (jauh lebih cepat; model large jadi layak dipakai) ---------
    if (Has "nvidia-smi") {
        Step "GPU NVIDIA terdeteksi: memasang pustaka CUDA untuk Whisper (sekitar 1 GB)"
        & $venvPy -m pip install nvidia-cublas-cu12 nvidia-cudnn-cu12 | Out-Host
        if ($LASTEXITCODE -eq 0) { Ok "Pustaka CUDA terpasang (Whisper akan otomatis memakai GPU)" } else { Warn "Pustaka CUDA gagal dipasang; Whisper tetap jalan di CPU." }
    } else {
        Warn "GPU NVIDIA tidak terdeteksi: Whisper memakai CPU. Pilih model small/base agar cepat."
    }

    # --- 6. Pemeriksaan akhir ----------------------------------------------------------------------------
    Step "Pemeriksaan akhir"
    $check = & $venvPy -c "import PySide6, faster_whisper, cv2, numpy, yt_dlp, edge_tts; print('semua modul utama dapat dimuat')" 2>&1
    if ($LASTEXITCODE -ne 0) { throw "Ada modul yang gagal dimuat:`n$check" }
    Ok $check

    # --- 7. Pintasan Desktop -----------------------------------------------------------------------------
    Step "Membuat pintasan di Desktop"
    $pyw = Join-Path $Root ".venv\Scripts\pythonw.exe"
    $lnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "ViralCut AI.lnk"
    $sh = New-Object -ComObject WScript.Shell
    $s = $sh.CreateShortcut($lnk)
    $s.TargetPath = $pyw; $s.Arguments = "`"$(Join-Path $Root 'run.py')`""; $s.WorkingDirectory = $Root
    $s.Description = "ViralCut AI"; $s.Save()
    Ok "Pintasan 'ViralCut AI' ada di Desktop"

    Write-Host ""
    Write-Host "SELESAI. Buka aplikasi lewat pintasan 'ViralCut AI' di Desktop." -ForegroundColor Green
    Write-Host "Bila pindah laptop dan ingin membawa channel/antrean lama: jalankan PINDAH-DATA.bat." -ForegroundColor Green
    Write-Host "Opsional (AI gratis offline): pasang Ollama dari ollama.com, lalu atur di Settings." -ForegroundColor Gray
    Stop-Transcript | Out-Null
    exit 0
}
catch {
    Write-Host ""
    Write-Host "GAGAL: $($_.Exception.Message)" -ForegroundColor Red
    Stop-Transcript | Out-Null
    exit 1
}
