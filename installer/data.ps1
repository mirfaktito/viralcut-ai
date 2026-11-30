# Cadangkan / pulihkan data ViralCut AI saat pindah laptop.
param([ValidateSet("backup", "restore")][string]$Action = "backup")
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

# Hanya data pribadi & pengaturan (kode aplikasi dibawa lewat folder proyek/zip pembaruan).
$Items = @("settings.json", "youtube_accounts.json", "youtube_token.json", "database.db", "topic_cache.json", "Projects", "models", "assets\fonts")

if ($Action -eq "backup") {
    $zip = Join-Path ([Environment]::GetFolderPath("Desktop")) ("ViralCut-data-" + (Get-Date -Format "yyyyMMdd-HHmm") + ".zip")
    $present = $Items | Where-Object { Test-Path (Join-Path $Root $_) }
    if (-not $present) { Write-Host "Tidak ada data untuk dicadangkan."; exit 1 }
    $ans = Read-Host "Sertakan folder Projects (video hasil render, bisa sangat besar)? (y/N)"
    if ($ans -notmatch "^[yY]") { $present = $present | Where-Object { $_ -ne "Projects" } }
    Write-Host "Mengompres: $($present -join ', ') ..."
    Compress-Archive -Path ($present | ForEach-Object { Join-Path $Root $_ }) -DestinationPath $zip -Force
    Write-Host ""
    Write-Host "Cadangan dibuat: $zip" -ForegroundColor Green
    Write-Host "PERINGATAN: berkas ini berisi token login YouTube Anda. Jangan dibagikan ke orang lain." -ForegroundColor Yellow
    Write-Host "Salin ke laptop baru, lalu di sana jalankan PINDAH-DATA.bat -> pilih 2."
}
else {
    $zip = Read-Host "Tarik file ViralCut-data-....zip ke jendela ini lalu tekan Enter"
    $zip = $zip.Trim('"').Trim()
    if (-not (Test-Path $zip)) { Write-Host "File tidak ditemukan: $zip" -ForegroundColor Red; exit 1 }
    Expand-Archive -Path $zip -DestinationPath $Root -Force
    Write-Host ""
    Write-Host "Data dipulihkan ke $Root" -ForegroundColor Green
    Write-Host "Catatan: video di folder Projects memakai lokasi file lama. Bila lokasi folder berbeda dari laptop lama," -ForegroundColor Yellow
    Write-Host "antrean unggahan lama bisa menunjuk file yang tidak ditemukan; render ulang atau tambahkan klip lagi." -ForegroundColor Yellow
}
