# Cara menghubungkan TIKTOK (sekali saja, gratis)

1. Buat akun developer (gratis)
Buka https://developers.tiktok.com → Log in dengan akun TikTok yang ingin dipakai posting → Manage apps.

2. Buat app
Klik Connect an app / Create app → isi nama app (bebas), kategori, deskripsi singkat, dan URL Terms of Service & Privacy Policy (boleh halaman sederhana milik Anda, mis. Google Sites/Notion publik). Simpan.

3. Tambah produk
Di halaman app: Add products → tambahkan Login Kit dan Content Posting API. Di Content Posting API aktifkan Direct Post bila ingin langsung posting (kalau tidak, cukup mode draf).

4. Tambah platform Desktop & Redirect URI
Di Login Kit → Redirect URI untuk Desktop, daftarkan PERSIS: http://127.0.0.1:3455/callback/  (port bisa diganti di pengaturan TikTok ViralCut; harus sama dengan yang didaftarkan).

5. Scope
Aktifkan scope: user.info.basic, video.upload (mode draf) dan video.publish (mode langsung posting). video.publish baru aktif setelah app Anda disetujui TikTok (review).

6. Tambahkan akun Anda sebagai Target User (Sandbox)
Sebelum app disetujui, buka tab Sandbox → Target Users → tambahkan akun TikTok Anda. Selama belum disetujui hanya akun target yang bisa login.

7. Salin Client Key & Client Secret
Di tab Basic information/Credentials salin Client Key dan Client Secret → tempel di kartu TikTok di halaman Publish → pilih mode → klik Hubungkan TikTok → izinkan di browser.

8. Aturan penting TikTok
• Sebelum app LOLOS AUDIT, semua video yang diposting lewat API otomatis PRIVAT (hanya Anda yang melihat); itu aturan TikTok. Ubah ke publik manual di aplikasi TikTok, atau ajukan audit (Content Posting API → Apply for audit) dengan menjelaskan penggunaan pribadi/kreator.
• Mode draf (video.upload): video masuk ke Kotak Masuk TikTok, Anda ketuk Posting. Maks 5 draf tertunda/24 jam.
• Durasi maks lewat API mengikuti akun (biasanya 10 menit). Format terbaik MP4 9:16.
• Token akses berlaku 24 jam dan diperbarui otomatis; refresh token berlaku 365 hari (setelah itu hubungkan ulang).
• Gunakan akun asli milik Anda dan patuhi Community Guidelines TikTok. Konten film orang lain tetap bisa kena klaim visual walau suaranya dibuang.
