"""Teks panduan menghubungkan TikTok (dipakai dialog Panduan di halaman Publish dan README/TIKTOK_GUIDE.md)."""
from app.core.tiktok_uploader import DEFAULT_PORT

STEPS = [
    ("Buat akun developer (gratis)",
     "Buka https://developers.tiktok.com → Log in dengan akun TikTok yang ingin dipakai posting → Manage apps."),
    ("Buat app",
     "Klik Connect an app / Create app → isi nama app (bebas), kategori, deskripsi singkat, dan URL Terms of Service & "
     "Privacy Policy (boleh halaman sederhana milik Anda, mis. Google Sites/Notion publik). Simpan."),
    ("Tambah produk",
     "Di halaman app: Add products → tambahkan Login Kit dan Content Posting API. Di Content Posting API aktifkan "
     "Direct Post bila ingin langsung posting (kalau tidak, cukup mode draf)."),
    ("Tambah platform Desktop & Redirect URI",
     "Di Login Kit → Redirect URI untuk Desktop, daftarkan PERSIS: {redirect}  (port bisa diganti di pengaturan "
     "TikTok ViralCut; harus sama dengan yang didaftarkan)."),
    ("Scope",
     "Aktifkan scope: user.info.basic, video.upload (mode draf) dan video.publish (mode langsung posting). "
     "video.publish baru aktif setelah app Anda disetujui TikTok (review)."),
    ("Tambahkan akun Anda sebagai Target User (Sandbox)",
     "Sebelum app disetujui, buka tab Sandbox → Target Users → tambahkan akun TikTok Anda. Selama belum disetujui "
     "hanya akun target yang bisa login."),
    ("Salin Client Key & Client Secret",
     "Di tab Basic information/Credentials salin Client Key dan Client Secret → tempel di kartu TikTok di halaman "
     "Publish → pilih mode → klik Hubungkan TikTok → izinkan di browser."),
    ("Aturan penting TikTok",
     "• Sebelum app LOLOS AUDIT, semua video yang diposting lewat API otomatis PRIVAT (hanya Anda yang melihat); itu "
     "aturan TikTok. Ubah ke publik manual di aplikasi TikTok, atau ajukan audit (Content Posting API → Apply for audit) "
     "dengan menjelaskan penggunaan pribadi/kreator.\n"
     "• Mode draf (video.upload): video masuk ke Kotak Masuk TikTok, Anda ketuk Posting. Maks 5 draf tertunda/24 jam.\n"
     "• Durasi maks lewat API mengikuti akun (biasanya 10 menit). Format terbaik MP4 9:16.\n"
     "• Token akses berlaku 24 jam dan diperbarui otomatis; refresh token berlaku 365 hari (setelah itu hubungkan ulang).\n"
     "• Gunakan akun asli milik Anda dan patuhi Community Guidelines TikTok. Konten film orang lain tetap bisa kena klaim "
     "visual walau suaranya dibuang."),
]


def guide_text(port: int = DEFAULT_PORT) -> str:
    redirect = f"http://127.0.0.1:{port}/callback/"
    out = ["CARA MENGHUBUNGKAN TIKTOK (sekali saja, gratis)\n"]
    for i, (title, body) in enumerate(STEPS, 1):
        out.append(f"{i}. {title}\n{body.format(redirect=redirect)}\n")
    return "\n".join(out)


def guide_html(port: int = DEFAULT_PORT) -> str:
    import html
    return "<br>".join(html.escape(line) for line in guide_text(port).splitlines()).replace("  ", "&nbsp;&nbsp;")
