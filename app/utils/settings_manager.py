import json
from pathlib import Path
from config import BASE_DIR

SETTINGS_FILE = BASE_DIR / "settings.json"

DEFAULT_SETTINGS = {
    # --- Perangkat & output (sudah ada sejak versi sebelumnya) ---
    "device": "CPU (int8 - Default & Stabil)",
    "output_dir": str(Path.home() / "Videos" / "viral_clips"),

    # --- Smart Storage & Auto-Cleanup ---
    "auto_cleanup_raw": True,          # hapus video mentah hasil unduhan setelah semua klip selesai dirender
    "cleanup_transcripts": False,      # hapus juga transkrip video mentah tsb (kecil, default disimpan)
    "download_quality": "1080p",       # 720p | 1080p | best
    "youtube_cookies_browser": "",     # "" | chrome | edge | firefox | brave (membantu bila YouTube menolak unduhan / HTTP 403)
    "ytdlp_auto_update": True,         # perbarui yt-dlp otomatis bila semua metode unduhan YouTube gagal

    # --- Crop 9:16 & pelacakan pembicara (v1.11.0) ---
    "crop_mode": "auto",               # auto (deteksi jenis video per shot) | speaker (ikuti yang sedang bicara) | split (dua orang atas-bawah) | face (satu wajah, tetap) | center
    "auto_prefer_split": False,        # mode auto: dua orang berjauhan -> split-screen atas-bawah
    "speaker_sensitivity": "normal",   # rendah | normal | tinggi (tinggi = lebih mudah berpindah ke pembicara lain)
    "speaker_min_hold": 1.6,           # detik minimal kamera bertahan sebelum boleh pindah ke orang lain (0.5-10)
    "speaker_pan_style": "smooth",     # smooth (geser halus) | cut (lompat langsung)
    "speaker_use_audio": True,         # korelasi suara<->mulut + deteksi suara dari audio (v1.12.0)
    "speaker_group_frame": True,       # bingkai dua pembicara sekaligus bila muat dalam satu bingkai 9:16 (v1.12.0)

    # --- Deteksi klip viral ---
    "viral_min_score": 65,             # hanya klip dengan skor >= ini yang ditampilkan (0-100)
    "viral_max_clips": 10,             # jumlah klip maksimum
    "viral_min_duration": 25,          # detik
    "viral_max_duration": 60,          # detik (maks 155.4 = batas video Short)
    "viral_auto_split": True,          # klip manual > 155.4 detik dibagi otomatis menjadi beberapa bagian

    # --- Subtitle dinamis ---
    "subtitle_style": "hormozi",       # hormozi | single | kotak | progresif | neon | bersih
    "subtitle_color": "kuning",        # kuning | hijau | cyan | oranye | pink | putih (atau kode hex #RRGGBB)
    "subtitle_font": "Arial Black",
    "subtitle_font_size": 100,
    "subtitle_position": "center",     # (lama) center | lower; dipakai hanya bila subtitle_y_percent kosong
    "subtitle_y_percent": None,        # tinggi pusat teks, 5-95 (% dari atas layar). None = ikuti subtitle_position
    "subtitle_x_offset": 0,            # geser horizontal dari tengah, -40..40 (% lebar layar; + = ke kanan)
    "subtitle_uppercase": True,
    "source_subtitle_trim_percent": 16,  # % bagian bawah frame yang dibuang saat "Sembunyikan subtitle bawaan" aktif

    # --- AI metadata (judul, deskripsi, hashtag) ---
    "ai_metadata_mode": "heuristic",   # heuristic (offline) | llm (Ollama / API OpenAI-compatible)
    "llm_base_url": "http://localhost:11434/v1",
    "llm_model": "qwen2.5:3b",
    "llm_api_key": "",                 # key milik penyedia yang sedang dipilih (dipakai langsung oleh generator)
    "llm_provider": "ollama",          # ollama | groq | gemini | openrouter | custom (lihat LLM_PRESETS)
    "llm_api_keys": {},                # key per penyedia, agar berganti penyedia tidak salah key

    # --- Thumbnail ---
    "thumbnail_enabled": True,
    "thumbnail_layout": "auto",             # auto (berbeda tiap klip) | classic | colorblock | stacked | ribbon | badge | neon
    "thumbnail_watermark_text": "",         # mis. "@namakanal"; kosong = tanpa watermark teks
    "thumbnail_watermark_image": "",        # path logo PNG (opsional)
    "thumbnail_watermark_position": "bottom_right",   # top_left|top_center|top_right|bottom_left|bottom_center|bottom_right
    "thumbnail_watermark_opacity": 75,      # 10-100 (%)
    "thumbnail_watermark_size": 46,         # tinggi teks watermark (px pada kanvas 1080x1920)
    "thumbnail_assets_dir": "",             # kosong = assets/thumbnails di folder aplikasi
    "thumbnail_use_assets": True,           # pakai asset folder (latar/stiker/badge/bingkai) saat menyusun thumbnail
    "thumbnail_asset_mode": "ai_plus_local",  # ai_plus_local (AI bikin asset bila bisa) | local_only (offline, tanpa AI)
    "thumbnail_ai_per_project": 4,          # jumlah asset AI baru per project (0 = mati)
    "thumbnail_fixed_sticker": "",          # ikon/stiker tetap (path gambar) untuk SEMUA thumbnail; kosong = otomatis
    "thumbnail_fixed_background": "",       # latar tetap (path gambar) untuk gaya berlatar; kosong = otomatis
    "thumbnail_ai_key": "",                 # API key Pollinations (opsional; menaikkan batas permintaan)

    # --- Publish (YouTube) ---
    "youtube_client_id": "",
    "youtube_client_secret": "",
    "youtube_category_id": "22",        # 22 = People & Blogs
    "youtube_add_shorts_tag": True,     # tambahkan #Shorts di deskripsi
    "publish_source_credit": True,       # cantumkan link video sumber (jika klip dari link) otomatis di deskripsi
    "publish_auto_schedule": True,      # jalankan otomatis item berjadwal selama aplikasi terbuka

    "publish_last_accounts": [],       # id channel YouTube yang terakhir dicentang saat menambah klip ke antrean (v1.13.0)

    # --- Review Film ---
    "review_part_preset": "sedang",    # pendek | sedang | panjang (target durasi tiap part)
    "review_n_parts": 0,               # 0 = otomatis (~1 part per 25 menit film)
    "review_spoiler_free": True,
    "review_aspect": "16:9",           # 16:9 | 9:16 (latar blur)
    "review_quality": "1080p",         # 1080p | 720p (khusus 16:9)
    "review_style": "santai",          # santai | serius | dramatis | humor
    "review_voice": "id-ID-ArdiNeural",
    "review_voice_rate": 0,            # -30..+30 (%)
    "review_use_tts": True,
    "review_title_card": True,
    "source_subtitle_autodetect": True,  # deteksi subtitle bawaan; tanpa hardsub, bagian bawah TIDAK dipotong (lebih tajam)
    "review_delete_download": True,    # hapus film hasil unduhan link setelah semua part dirender (hemat storage)
    "review_scene_threshold": 0.30,    # sensitivitas pergantian adegan (lebih kecil = lebih banyak adegan)

    # --- Encoding ---
    "encoder": "auto",                 # auto (NVENC jika ada) | cpu
}


class SettingsManager:
    @staticmethod
    def load_settings() -> dict:
        settings = dict(DEFAULT_SETTINGS)
        if SETTINGS_FILE.exists():
            try:
                with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    settings.update(data)
            except Exception:
                pass
        return settings

    @staticmethod
    def save_settings(settings: dict):
        """Simpan pengaturan. Kunci yang tidak dikenal tetap dipertahankan."""
        try:
            merged = SettingsManager.load_settings()
            merged.update(settings)
            with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(merged, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"Error saving settings: {e}")

    @staticmethod
    def get(key: str, default=None):
        return SettingsManager.load_settings().get(key, default)

    @staticmethod
    def get_output_dir() -> str:
        s = SettingsManager.load_settings()
        out_path = Path(s.get("output_dir") or DEFAULT_SETTINGS["output_dir"])
        out_path.mkdir(parents=True, exist_ok=True)
        return str(out_path)
