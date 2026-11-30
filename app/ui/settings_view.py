import random

from PySide6.QtCore import Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QDoubleSpinBox, QMessageBox, QPushButton, QScrollArea, QSlider, QSpinBox, QVBoxLayout, QWidget,
)

from config import DOWNLOADS_DIR, FONTS_DIR, TEMP_DIR
from app.core.clip_limits import SHORT_MAX_SECONDS, clamp_duration_range
from app.core.face_detect import detector_status
from app.core.ffmpeg_engine import EncoderDetector, FFmpegEngine
from app.core.metadata_generator import LLM_PRESETS, MetadataGenerator, extract_keywords
from app.core.thumbnail_ai_assets import clear_cooldown, describe_state, generate_batch
from app.core.thumbnail_assets import CATEGORIES as ASSET_CATEGORIES, AssetLibrary, default_assets_dir, resolve_assets_dir
from app.core.thumbnail_generator import ThumbnailGenerator
from app.core.thumbnail_layouts import LAYOUTS, WATERMARK_POSITIONS
from app.core.subtitle_renderer import PRESETS as SUB_PRESETS, SubtitleStyle
from app.utils.logger import logger
from app.utils.settings_manager import DEFAULT_SETTINGS, SettingsManager
from app.utils.storage_manager import StorageManager

INPUT_STYLE = ("background-color: #121214; border: 1px solid #27272A; padding: 6px; "
               "border-radius: 6px; color: #F3F4F6;")
CHECK_STYLE = "color: #F3F4F6; font-size: 13px;"
HINT_STYLE = "color: #9CA3AF; font-size: 12px;"
LABEL_STYLE = "color: #F3F4F6; font-weight: bold;"

DEVICES = ["CPU (int8 - Default & Stabil)", "GPU / CUDA (float16 - Cepat jika ada NVIDIA GPU)"]
QUALITY = [("720p - Hemat penyimpanan", "720p"), ("1080p - Seimbang (disarankan)", "1080p"),
           ("Kualitas terbaik - boros penyimpanan", "best")]
SUB_STYLES = [(cfg["label"], key) for key, cfg in SUB_PRESETS.items()]
SUB_COLORS = [("Kuning", "kuning"), ("Hijau neon", "hijau"), ("Cyan", "cyan"), ("Oranye", "oranye"),
              ("Pink", "pink"), ("Merah", "merah"), ("Ungu", "ungu"), ("Putih", "putih")]
COOKIE_BROWSERS = [("Tidak dipakai (default)", ""), ("Chrome", "chrome"), ("Edge", "edge"), ("Firefox", "firefox"),
                   ("Brave", "brave")]
FONTS = ["Arial Black", "Impact", "Segoe UI Black", "Bahnschrift", "Montserrat ExtraBold", "Inter Black"]
AI_MODES = [("Otomatis offline (heuristik) - tanpa model, instan", "heuristic"),
            ("LLM: Ollama lokal atau API AI (ada pilihan gratis)", "llm")]
LLM_PROVIDERS = [(cfg["label"], key) for key, cfg in LLM_PRESETS.items()]
THUMB_LAYOUTS = [("Otomatis - berbeda untuk setiap klip (disarankan)", "auto")] + [(label, key) for key, label in LAYOUTS.items()]
WM_POSITIONS = [(label, key) for key, label in WATERMARK_POSITIONS.items()]
ASSET_MODES = [("Asset AI + koleksi sendiri (AI hanya membuat file asset; bila AI gagal/kuota habis pakai asset yang ada)", "ai_plus_local"),
               ("Hanya koleksi asset sendiri (offline, tanpa AI)", "local_only")]
DURATION_PRESETS = [("Short ringkas (25–60 detik)", (25.0, 60.0)), ("Short sedang (45–90 detik)", (45.0, 90.0)),
                    (f"Short panjang (60–{SHORT_MAX_SECONDS:.1f} detik)", (60.0, SHORT_MAX_SECONDS)), ("Kustom", None)]
CROP_MODES = [("🤖 Otomatis: deteksi jenis video (stream+facecam, podcast, 1 orang, rekaman layar) - disarankan", "auto"),
              ("🎙 Ikuti orang yang sedang berbicara", "speaker"),
              ("🔲 Split-screen: dua orang ditumpuk atas-bawah", "split"),
              ("🙂 Satu wajah terbesar, posisi tetap (cara lama)", "face"),
              ("⬛ Selalu tengah", "center")]
SPEAKER_SENS = [("Normal (disarankan)", "normal"), ("Rendah - jarang berpindah, paling stabil", "rendah"),
                ("Tinggi - cepat berpindah ke pembicara baru", "tinggi")]
PAN_STYLES = [("Geser halus (kamera bergerak ke pembicara berikutnya)", "smooth"),
              ("Potong langsung (lompat seperti editor video)", "cut")]
ENCODERS = [("Otomatis - GPU NVENC jika tersedia, selain itu CPU", "auto"),
            ("CPU (libx264) - paling kompatibel", "cpu")]


class _ThumbPreviewThread(QThread):
    finished_signal = Signal(bool, str)

    def __init__(self, settings: dict, layout: str, seed: int):
        super().__init__()
        self.settings, self.layout, self.seed = settings, layout, seed

    def run(self):
        try:
            out = TEMP_DIR / "thumb_preview.jpg"
            base = ThumbnailGenerator.latest_base_frame(SettingsManager.get_output_dir())     # frame klip asli bila ada
            ThumbnailGenerator.preview(str(out), "Cara Mudah Mulai Investasi untuk Pemula", self.settings,
                                       layout=self.layout, seed=self.seed, base_frame=str(base) if base else None)
            self.finished_signal.emit(True, str(out))
        except Exception as e:
            logger.error(f"Pratinjau thumbnail gagal: {e}")
            self.finished_signal.emit(False, str(e))


class _AssetAIThread(QThread):
    progress_signal = Signal(str)
    finished_signal = Signal(dict)

    def __init__(self, settings: dict, keywords: list, count: int):
        super().__init__()
        self.settings, self.keywords, self.count = settings, keywords, count

    def run(self):
        try:
            res = generate_batch(self.settings, self.keywords, self.count, progress_cb=self.progress_signal.emit)
        except Exception as e:      # generate_batch tidak melempar, tetapi jaga-jaga agar UI tidak macet
            res = {"saved": [], "errors": [str(e)], "stopped": str(e)}
        self.finished_signal.emit(res)


class _LlmTestThread(QThread):
    finished_signal = Signal(bool, str, str)

    def __init__(self, settings: dict):
        super().__init__()
        self.settings = settings

    def run(self):
        ok, msg, model = MetadataGenerator.test_llm_ex(self.settings)
        self.finished_signal.emit(ok, msg, model)


class SettingsView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._llm_thread = None
        self._preview_shown = False
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(450)
        self._preview_timer.timeout.connect(self._auto_preview)
        self._preview_seed = 0
        self._thumb_threads = []
        self.setup_ui()
        self.load_current_settings()

    # ------------------------------------------------------------------ helpers UI
    @staticmethod
    def _card(title: str, subtitle: str = ""):
        card = QFrame()
        card.setProperty("class", "card-widget")
        lay = QVBoxLayout(card)
        lay.setSpacing(8)
        lbl = QLabel(title)
        lbl.setStyleSheet("font-size: 15px; font-weight: bold; color: #84CC16;")
        lay.addWidget(lbl)
        if subtitle:
            sub = QLabel(subtitle)
            sub.setWordWrap(True)
            sub.setStyleSheet(HINT_STYLE)
            lay.addWidget(sub)
        return card, lay

    @staticmethod
    def _label(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(LABEL_STYLE)
        return lbl

    @staticmethod
    def _hint(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setStyleSheet(HINT_STYLE)
        return lbl

    @staticmethod
    def _combo(items) -> QComboBox:
        combo = QComboBox()
        for label, data in items:
            combo.addItem(label, data)
        combo.setStyleSheet(INPUT_STYLE)
        return combo

    @staticmethod
    def _set_combo(combo: QComboBox, value):
        idx = combo.findData(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    @staticmethod
    def _button(text: str, handler, primary: bool = False) -> QPushButton:
        btn = QPushButton(text)
        btn.setProperty("class", "primary-btn" if primary else "secondary-btn")
        btn.setCursor(Qt.PointingHandCursor)
        btn.clicked.connect(handler)
        return btn

    # ------------------------------------------------------------------ build UI
    def setup_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        outer.setSpacing(12)

        lbl_title = QLabel("⚙️ Pengaturan Aplikasi (Settings)")
        lbl_title.setStyleSheet("font-size: 20px; font-weight: bold; color: #F3F4F6;")
        lbl_sub = QLabel("Perangkat, penyimpanan, klip & crop pembicara, subtitle dinamis, AI metadata, thumbnail, dan encoding.")
        lbl_sub.setStyleSheet("color: #9CA3AF; font-size: 13px;")
        outer.addWidget(lbl_title)
        outer.addWidget(lbl_sub)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        container = QWidget()
        container.setObjectName("SettingsContainer")
        container.setStyleSheet("#SettingsContainer { background: transparent; }")
        body = QVBoxLayout(container)
        body.setContentsMargins(0, 0, 8, 0)
        body.setSpacing(14)

        body.addWidget(self._build_device_card())
        body.addWidget(self._build_storage_card())
        body.addWidget(self._build_clip_card())
        body.addWidget(self._build_speaker_card())
        body.addWidget(self._build_subtitle_card())
        body.addWidget(self._build_ai_card())
        body.addWidget(self._build_thumbnail_card())
        body.addWidget(self._build_encoding_card())
        body.addStretch()
        scroll.setWidget(container)
        outer.addWidget(scroll, stretch=1)

        btn_save = self._button("💾 Simpan Semua Pengaturan", self.save_settings, primary=True)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(btn_save)
        outer.addLayout(row)

    def _build_device_card(self):
        card, lay = self._card("Perangkat & Folder Output")
        lay.addWidget(self._label("Perangkat Komputasi (Device / Compute Type):"))
        self.combo_device = QComboBox()
        self.combo_device.addItems(DEVICES)
        self.combo_device.setStyleSheet(INPUT_STYLE)
        lay.addWidget(self.combo_device)

        lay.addSpacing(6)
        lay.addWidget(self._label("Direktori Default Output Klip:"))
        row = QHBoxLayout()
        self.txt_folder = QLineEdit()
        self.txt_folder.setStyleSheet(INPUT_STYLE)
        row.addWidget(self.txt_folder)
        row.addWidget(self._button("📁 Pilih Folder", self.browse_folder))
        lay.addLayout(row)
        return card

    def _build_storage_card(self):
        card, lay = self._card(
            "🧹 Smart Storage & Auto-Cleanup",
            "Video yang diunduh dari link hanya dipakai sementara. Setelah semua klip 9:16 selesai dirender, "
            "video mentahnya dapat dihapus otomatis agar penyimpanan tidak penuh. Video lokal milik Anda TIDAK pernah dihapus.")

        self.chk_auto_cleanup = QCheckBox("Hapus otomatis video mentah hasil unduhan setelah semua klip selesai dirender")
        self.chk_auto_cleanup.setStyleSheet(CHECK_STYLE)
        self.chk_cleanup_transcript = QCheckBox("Hapus juga file transkrip video mentah tersebut (ukurannya kecil)")
        self.chk_cleanup_transcript.setStyleSheet(CHECK_STYLE)
        lay.addWidget(self.chk_auto_cleanup)
        lay.addWidget(self.chk_cleanup_transcript)

        lay.addSpacing(4)
        lay.addWidget(self._label("Kualitas Unduhan Video:"))
        self.combo_quality = self._combo(QUALITY)
        lay.addWidget(self.combo_quality)
        lay.addWidget(self._hint("720p sudah cukup untuk klip HP dan menghemat banyak ruang; berlaku untuk unduhan berikutnya."))

        lay.addSpacing(4)
        lay.addWidget(self._label("Pakai cookies dari browser (bila YouTube menolak unduhan / HTTP 403):"))
        self.combo_cookies = self._combo(COOKIE_BROWSERS)
        lay.addWidget(self.combo_cookies)
        lay.addWidget(self._hint("Pilih browser yang sedang login YouTube. Cookies hanya dibaca lokal oleh yt-dlp, tidak dikirim ke mana pun selain YouTube."))
        self.chk_ytdlp_update = QCheckBox("Perbarui yt-dlp otomatis bila semua metode unduhan YouTube gagal")
        self.chk_ytdlp_update.setStyleSheet(CHECK_STYLE)
        lay.addWidget(self.chk_ytdlp_update)
        from app.core.url_downloader import _detect_js_runtimes
        js = _detect_js_runtimes()
        if js:
            js_text = f"✅ Mesin JavaScript untuk YouTube terdeteksi: {', '.join(js.keys())}."
            js_style = "color: #84CC16; font-size: 12px;"
        else:
            js_text = ("⚠️ Mesin JavaScript (Deno/Node) TIDAK ditemukan. Tanpa itu YouTube sering hanya memberi kualitas rendah "
                       "(≤360p) walau 1080p dipilih, sehingga klip 9:16 jadi buram. Pasang Deno (Windows: "
                       "winget install DenoLand.Deno), lalu buka ulang aplikasi.")
            js_style = "color: #FBBF24; font-size: 12px;"
        self.lbl_js_runtime = QLabel(js_text)
        self.lbl_js_runtime.setWordWrap(True)
        self.lbl_js_runtime.setStyleSheet(js_style)
        lay.addWidget(self.lbl_js_runtime)

        lay.addSpacing(6)
        self.lbl_usage = QLabel("")
        self.lbl_usage.setStyleSheet("color: #F3F4F6; font-size: 13px;")
        lay.addWidget(self.lbl_usage)

        row = QHBoxLayout()
        row.addWidget(self._button("🔄 Hitung Ulang", self.refresh_usage))
        row.addWidget(self._button("🧹 Bersihkan Sisa && File Sementara", self.clean_leftovers))
        row.addWidget(self._button("🗑️ Hapus Semua Video Unduhan", self.delete_all_downloads))
        row.addStretch()
        lay.addLayout(row)
        return card

    def _build_clip_card(self):
        card, lay = self._card(
            "✂️ Deteksi Klip & Durasi",
            f"Atur panjang klip hasil deteksi. Batas satu video Short: {SHORT_MAX_SECONDS:.1f} detik; video sumber yang panjang "
            "tetap dipotong menjadi klip-klip di bawah batas ini. Untuk memotong dengan waktu sendiri, pakai tombol "
            "'✂️ Potong Manual' di AI Clip Generator.")
        lay.addWidget(self._label("Preset durasi:"))
        self.combo_dur_preset = self._combo([(label, i) for i, (label, _) in enumerate(DURATION_PRESETS)])
        self.combo_dur_preset.currentIndexChanged.connect(self._on_duration_preset)
        lay.addWidget(self.combo_dur_preset)
        row = QHBoxLayout()
        self.spin_min_dur = QDoubleSpinBox()
        self.spin_max_dur = QDoubleSpinBox()
        for sp, lo, hi in ((self.spin_min_dur, 5.0, SHORT_MAX_SECONDS - 5.0), (self.spin_max_dur, 10.0, SHORT_MAX_SECONDS)):
            sp.setDecimals(1)
            sp.setSingleStep(0.1)
            sp.setRange(lo, hi)
            sp.setSuffix(" detik")
            sp.setStyleSheet(INPUT_STYLE)
            sp.valueChanged.connect(self._on_duration_edited)
        row.addWidget(QLabel("Durasi minimum:"))
        row.addWidget(self.spin_min_dur)
        row.addSpacing(16)
        row.addWidget(QLabel("Durasi maksimum:"))
        row.addWidget(self.spin_max_dur)
        row.addStretch()
        lay.addLayout(row)
        row2 = QHBoxLayout()
        self.spin_min_score = QSpinBox()
        self.spin_min_score.setRange(0, 100)
        self.spin_max_clips = QSpinBox()
        self.spin_max_clips.setRange(1, 30)
        for sp in (self.spin_min_score, self.spin_max_clips):
            sp.setStyleSheet(INPUT_STYLE)
        row2.addWidget(QLabel("Skor viral minimum:"))
        row2.addWidget(self.spin_min_score)
        row2.addSpacing(16)
        row2.addWidget(QLabel("Jumlah klip maksimum:"))
        row2.addWidget(self.spin_max_clips)
        row2.addStretch()
        lay.addLayout(row2)
        self.chk_auto_split = QCheckBox(f"Bagi otomatis klip manual yang lebih dari {SHORT_MAX_SECONDS:.1f} detik menjadi beberapa bagian")
        self.chk_auto_split.setStyleSheet(CHECK_STYLE)
        lay.addWidget(self.chk_auto_split)
        return card

    def _build_speaker_card(self):
        card, lay = self._card(
            "🎙 Crop 9:16 & Pelacak Pembicara",
            "Bingkai vertikal otomatis berpindah ke orang yang sedang berbicara (bukan hanya titik tengah). Cara kerjanya: "
            "wajah dilacak, gerak mulut diukur (gerak kepala diabaikan), dan hanya dihitung saat transkrip menandakan ada suara. "
            "Semua diproses lokal. Aktifkan/nonaktifkan lewat kotak Face Tracking di AI Clip Generator.")
        lay.addWidget(self._label("Mode crop:"))
        self.combo_crop_mode = self._combo(CROP_MODES)
        lay.addWidget(self.combo_crop_mode)
        lay.addWidget(self._hint("Mode Otomatis memilih layout 9:16 untuk SETIAP shot: satu orang/podcast = ikuti pembicara; "
                                 "stream/kuliah dengan kamera kecil di pojok = konten di atas + facecam diperbesar di bawah; "
                                 "tanpa wajah (rekaman layar, slide, gameplay) = seluruh frame tampil utuh dengan latar blur."))
        self.chk_auto_split = QCheckBox("Auto: pakai split-screen bila dua orang berjauhan (atas-bawah)")
        self.chk_auto_split.setStyleSheet(CHECK_STYLE)
        lay.addWidget(self.chk_auto_split)
        lay.addWidget(self._label("Kepekaan berpindah pembicara:"))
        self.combo_speaker_sens = self._combo(SPEAKER_SENS)
        lay.addWidget(self.combo_speaker_sens)
        row = QHBoxLayout()
        row.addWidget(QLabel("Tahan minimal sebelum pindah:"))
        self.spin_speaker_hold = QDoubleSpinBox()
        self.spin_speaker_hold.setDecimals(1)
        self.spin_speaker_hold.setSingleStep(0.1)
        self.spin_speaker_hold.setRange(0.5, 10.0)
        self.spin_speaker_hold.setSuffix(" detik")
        self.spin_speaker_hold.setStyleSheet(INPUT_STYLE)
        row.addWidget(self.spin_speaker_hold)
        row.addStretch()
        lay.addLayout(row)
        lay.addWidget(self._hint("Makin besar = makin tenang (tidak bolak-balik saat dua orang saling menyela)."))
        lay.addWidget(self._label("Gaya perpindahan:"))
        self.combo_pan_style = self._combo(PAN_STYLES)
        lay.addWidget(self.combo_pan_style)
        self.chk_speaker_audio = QCheckBox("Cocokkan gerak mulut dengan suara (lebih akurat untuk 3 orang atau lebih)")
        self.chk_speaker_audio.setStyleSheet(CHECK_STYLE)
        lay.addWidget(self.chk_speaker_audio)
        lay.addWidget(self._hint("Pembicara asli = wajah yang gerak mulutnya naik-turun bersama suara. Orang yang tertawa atau "
                                 "mengangguk tidak ikut terpilih. Tanpa transkrip pun, suara dideteksi dari audio."))
        self.chk_speaker_group = QCheckBox("Bingkai dua orang sekaligus bila muat (percakapan cepat bolak-balik)")
        self.chk_speaker_group.setStyleSheet(CHECK_STYLE)
        lay.addWidget(self.chk_speaker_group)
        lay.addWidget(self._hint("Hanya aktif bila dua orang yang baru bicara cukup berdekatan untuk muat dalam satu bingkai 9:16, "
                                 "sehingga kamera tidak bolak-balik. Jika berjauhan, kamera tetap berpindah ke pembicara."))
        row2 = QHBoxLayout()
        row2.addWidget(self._button("🔍 Cek detektor wajah", self.check_face_detector))
        self.lbl_face_detector = QLabel("")
        self.lbl_face_detector.setWordWrap(True)
        self.lbl_face_detector.setStyleSheet(HINT_STYLE)
        row2.addWidget(self.lbl_face_detector, stretch=1)
        lay.addLayout(row2)
        lay.addWidget(self._hint("Catatan: analisis pembicara menambah waktu render (kira-kira 20-40% dari durasi klip). "
                                 "Untuk video satu orang bicara, pilih 'Satu wajah terbesar' agar lebih cepat."))
        return card

    def check_face_detector(self):
        ok, message = detector_status()
        self.lbl_face_detector.setText(("✅ " if ok else "⚠️ ") + message)

    def _on_duration_preset(self, *_):
        preset = DURATION_PRESETS[self.combo_dur_preset.currentData() or 0][1]
        if preset:
            self._set_duration_values(*preset)

    def _set_duration_values(self, mn: float, mx: float):
        mn, mx = clamp_duration_range(mn, mx)
        for sp, v in ((self.spin_min_dur, mn), (self.spin_max_dur, mx)):
            sp.blockSignals(True)
            sp.setValue(v)
            sp.blockSignals(False)

    def _on_duration_edited(self, *_):
        mn, mx = clamp_duration_range(self.spin_min_dur.value(), self.spin_max_dur.value())
        self._set_duration_values(mn, mx)
        match = next((i for i, (_, v) in enumerate(DURATION_PRESETS) if v and abs(v[0] - mn) < 0.05 and abs(v[1] - mx) < 0.05),
                     len(DURATION_PRESETS) - 1)
        self.combo_dur_preset.blockSignals(True)
        self._set_combo(self.combo_dur_preset, match)
        self.combo_dur_preset.blockSignals(False)

    def _build_subtitle_card(self):
        card, lay = self._card("🔤 Subtitle Dinamis (per kata)",
                               "Pilih gaya, warna, font, dan atur posisi teks secara manual (tinggi & geser kiri/kanan). "
                               "Pratinjau di kanan ikut berubah saat slider digeser.")
        main = QHBoxLayout()
        form = QVBoxLayout()
        form.setSpacing(6)

        form.addWidget(self._label("Gaya:"))
        self.combo_sub_style = self._combo(SUB_STYLES)
        form.addWidget(self.combo_sub_style)

        form.addWidget(self._label("Warna kata aktif:"))
        self.combo_sub_color = self._combo(SUB_COLORS)
        form.addWidget(self.combo_sub_color)

        form.addWidget(self._label("Font:"))
        self.combo_sub_font = QComboBox()
        self.combo_sub_font.setEditable(True)
        self.combo_sub_font.addItems(FONTS)
        self.combo_sub_font.setStyleSheet(INPUT_STYLE)
        form.addWidget(self.combo_sub_font)
        form.addWidget(self._hint(f"Ingin font lain (mis. Montserrat ExtraBold)? Salin file .ttf/.otf ke folder:\n{FONTS_DIR}"))

        size_row = QHBoxLayout()
        size_row.addWidget(self._label("Ukuran font:"))
        self.spin_sub_size = QSpinBox()
        self.spin_sub_size.setRange(50, 160)
        self.spin_sub_size.setSuffix(" px")
        self.spin_sub_size.setStyleSheet(INPUT_STYLE)
        size_row.addWidget(self.spin_sub_size)
        size_row.addStretch()
        form.addLayout(size_row)

        form.addWidget(self._label("Posisi vertikal (tinggi teks):"))
        y_row = QHBoxLayout()
        self.slider_sub_y = QSlider(Qt.Horizontal)
        self.slider_sub_y.setRange(5, 95)
        self.slider_sub_y.setSingleStep(1)
        self.slider_sub_y.setPageStep(5)
        self.lbl_sub_y = QLabel("")
        self.lbl_sub_y.setMinimumWidth(110)
        self.lbl_sub_y.setStyleSheet(HINT_STYLE)
        y_row.addWidget(self.slider_sub_y, 1)
        y_row.addWidget(self.lbl_sub_y)
        form.addLayout(y_row)
        quick = QHBoxLayout()
        for text, val in (("⬆ Atas", 18), ("⏺ Tengah", 50), ("⬇ Bawah", 78)):
            b = self._button(text, lambda _=False, v=val: self.slider_sub_y.setValue(v))
            quick.addWidget(b)
        quick.addStretch()
        form.addLayout(quick)

        form.addWidget(self._label("Geser horizontal (kiri / kanan dari tengah):"))
        x_row = QHBoxLayout()
        self.slider_sub_x = QSlider(Qt.Horizontal)
        self.slider_sub_x.setRange(-40, 40)
        self.slider_sub_x.setSingleStep(1)
        self.slider_sub_x.setPageStep(5)
        self.lbl_sub_x = QLabel("")
        self.lbl_sub_x.setMinimumWidth(110)
        self.lbl_sub_x.setStyleSheet(HINT_STYLE)
        x_row.addWidget(self.slider_sub_x, 1)
        x_row.addWidget(self.lbl_sub_x)
        form.addLayout(x_row)
        form.addWidget(self._button("⟲ Tengah", lambda: self.slider_sub_x.setValue(0)))
        form.addWidget(self._hint("Tip: hindari area paling bawah (tertutup tombol & caption TikTok/Reels/Shorts) dan paling atas."))
        self.slider_sub_y.valueChanged.connect(self._on_sub_pos_changed)
        self.slider_sub_x.valueChanged.connect(self._on_sub_pos_changed)
        self.combo_sub_style.currentIndexChanged.connect(self._schedule_preview)
        self.combo_sub_color.currentIndexChanged.connect(self._schedule_preview)
        self.spin_sub_size.valueChanged.connect(self._schedule_preview)

        self.chk_sub_upper = QCheckBox("HURUF KAPITAL SEMUA")
        self.chk_sub_upper.setStyleSheet(CHECK_STYLE)
        self.chk_sub_upper.toggled.connect(self._schedule_preview)
        form.addWidget(self.chk_sub_upper)
        form.addStretch()
        main.addLayout(form, stretch=3)

        prev = QVBoxLayout()
        self.lbl_preview = QLabel("Klik “Pratinjau” untuk melihat\ngaya subtitle Anda")
        self.lbl_preview.setAlignment(Qt.AlignCenter)
        self.lbl_preview.setFixedSize(216, 384)
        self.lbl_preview.setStyleSheet("background-color: #09090B; border: 1px dashed #3F3F46; "
                                       "border-radius: 8px; color: #6B7280; font-size: 12px;")
        prev.addWidget(self.lbl_preview, alignment=Qt.AlignHCenter)
        prev.addWidget(self._button("👁️ Pratinjau Subtitle", lambda: self.preview_subtitle()), alignment=Qt.AlignHCenter)
        prev.addStretch()
        main.addLayout(prev, stretch=2)
        lay.addLayout(main)
        return card

    def _build_ai_card(self):
        card, lay = self._card("🤖 AI Metadata (Judul, Deskripsi, Hashtag)",
                               "Dibuat otomatis dari transkrip setiap klip. Hasilnya disimpan di samping file klip (.txt, .meta.json).")
        lay.addWidget(self._label("Mesin pembuat judul & deskripsi:"))
        self.combo_ai_mode = self._combo(AI_MODES)
        self.combo_ai_mode.currentIndexChanged.connect(self._on_ai_mode_changed)
        lay.addWidget(self.combo_ai_mode)

        self.llm_box = QWidget()
        llm = QVBoxLayout(self.llm_box)
        llm.setContentsMargins(0, 0, 0, 0)
        llm.addWidget(self._label("Penyedia LLM:"))
        self.combo_llm_provider = self._combo(LLM_PROVIDERS)
        self.combo_llm_provider.currentIndexChanged.connect(self._on_provider_changed)
        llm.addWidget(self.combo_llm_provider)
        self.lbl_provider_note = self._hint("")
        llm.addWidget(self.lbl_provider_note)
        key_row = QHBoxLayout()
        self.btn_get_key = self._button("🔑 Ambil API key gratis", self.open_key_page)
        key_row.addWidget(self.btn_get_key)
        key_row.addStretch()
        llm.addLayout(key_row)

        llm.addWidget(self._label("API key:"))
        self.txt_llm_key = QLineEdit()
        self.txt_llm_key.setEchoMode(QLineEdit.Password)
        self.txt_llm_key.setStyleSheet(INPUT_STYLE)
        llm.addWidget(self.txt_llm_key)
        llm.addWidget(self._label("Nama model:"))
        self.txt_llm_model = QLineEdit()
        self.txt_llm_model.setStyleSheet(INPUT_STYLE)
        llm.addWidget(self.txt_llm_model)
        llm.addWidget(self._label("Alamat API (base URL):"))
        self.txt_llm_url = QLineEdit()
        self.txt_llm_url.setStyleSheet(INPUT_STYLE)
        llm.addWidget(self.txt_llm_url)
        llm.addWidget(self._hint(
            "Yang dikirim ke penyedia hanya teks transkrip klip (bukan video). API key disimpan apa adanya di settings.json "
            "di komputer Anda. Kuota & nama model gratis bisa berubah sewaktu-waktu; jika model ditolak, ganti nama modelnya. "
            "Jika LLM gagal, aplikasi otomatis memakai mode offline."))
        test_row = QHBoxLayout()
        self.btn_test_llm = self._button("🔌 Tes Koneksi LLM", self.test_llm)
        self.lbl_llm_status = QLabel("")
        self.lbl_llm_status.setWordWrap(True)
        self.lbl_llm_status.setStyleSheet(HINT_STYLE)
        test_row.addWidget(self.btn_test_llm)
        test_row.addWidget(self.lbl_llm_status, stretch=1)
        llm.addLayout(test_row)
        lay.addWidget(self.llm_box)

        return card

    def _file_row(self, lay, placeholder: str) -> QLineEdit:
        row = QHBoxLayout()
        edit = QLineEdit()
        edit.setPlaceholderText(placeholder)
        edit.setStyleSheet(INPUT_STYLE)
        row.addWidget(edit, stretch=1)

        def pick():
            start = str(resolve_assets_dir(self.collect_settings()))
            f, _ = QFileDialog.getOpenFileName(self, "Pilih gambar", start, "Gambar (*.png *.jpg *.jpeg *.webp)")
            if f:
                edit.setText(f)
        row.addWidget(self._button("📁 Pilih...", pick))
        row.addWidget(self._button("✖", edit.clear))
        lay.addLayout(row)
        return edit

    def _build_thumbnail_card(self):
        card, lay = self._card(
            "🖼️ Thumbnail (watermark, gaya unik per klip, asset)",
            "Susunan thumbnail dibuat LOKAL (tanpa token AI). AI hanya opsional untuk membuat file asset; bila AI gagal atau "
            "kuota habis, thumbnail memakai asset yang sudah ada di folder asset + bentuk bawaan aplikasi.")
        self.chk_thumbnail = QCheckBox("🖼️ Buat thumbnail otomatis untuk setiap klip (frame terbaik + judul + dekorasi)")
        self.chk_thumbnail.setStyleSheet(CHECK_STYLE)
        lay.addWidget(self.chk_thumbnail)

        lay.addWidget(self._label("Gaya tata letak:"))
        self.combo_thumb_layout = self._combo(THUMB_LAYOUTS)
        lay.addWidget(self.combo_thumb_layout)

        lay.addSpacing(4)
        lay.addWidget(self._label("Watermark thumbnail:"))
        self.txt_wm_text = QLineEdit()
        self.txt_wm_text.setPlaceholderText("Teks watermark, mis. @namakanal (kosongkan bila tidak perlu)")
        self.txt_wm_text.setStyleSheet(INPUT_STYLE)
        lay.addWidget(self.txt_wm_text)
        logo_row = QHBoxLayout()
        self.txt_wm_image = QLineEdit()
        self.txt_wm_image.setPlaceholderText("Logo PNG (opsional)")
        self.txt_wm_image.setStyleSheet(INPUT_STYLE)
        logo_row.addWidget(self.txt_wm_image, stretch=1)
        logo_row.addWidget(self._button("📁 Pilih Logo...", self.browse_watermark_logo))
        logo_row.addWidget(self._button("✖", lambda: self.txt_wm_image.clear()))
        lay.addLayout(logo_row)
        wm_row = QHBoxLayout()
        self.combo_wm_pos = self._combo(WM_POSITIONS)
        self.slider_wm_opacity = QSlider(Qt.Horizontal)
        self.slider_wm_opacity.setRange(10, 100)
        self.lbl_wm_opacity = QLabel("")
        self.lbl_wm_opacity.setStyleSheet(HINT_STYLE)
        self.slider_wm_opacity.valueChanged.connect(lambda v: self.lbl_wm_opacity.setText(f"Transparansi: {v}%"))
        self.spin_wm_size = QSpinBox()
        self.spin_wm_size.setRange(24, 120)
        self.spin_wm_size.setSuffix(" px")
        self.spin_wm_size.setStyleSheet(INPUT_STYLE)
        wm_row.addWidget(self.combo_wm_pos, stretch=1)
        wm_row.addWidget(self.slider_wm_opacity, stretch=1)
        wm_row.addWidget(self.lbl_wm_opacity)
        wm_row.addWidget(QLabel("Ukuran:"))
        wm_row.addWidget(self.spin_wm_size)
        lay.addLayout(wm_row)

        lay.addSpacing(4)
        lay.addWidget(self._label("Sumber asset thumbnail:"))
        self.combo_asset_mode = self._combo(ASSET_MODES)
        self.combo_asset_mode.currentIndexChanged.connect(self._on_asset_mode_changed)
        lay.addWidget(self.combo_asset_mode)

        lay.addWidget(self._label("Folder penyimpanan asset:"))
        dir_row = QHBoxLayout()
        self.txt_assets_dir = QLineEdit()
        self.txt_assets_dir.setPlaceholderText(f"Kosong = {default_assets_dir()}")
        self.txt_assets_dir.setStyleSheet(INPUT_STYLE)
        dir_row.addWidget(self.txt_assets_dir, stretch=1)
        dir_row.addWidget(self._button("📁 Pilih Folder...", self.browse_assets_dir))
        dir_row.addWidget(self._button("📂 Buka", self.open_assets_dir))
        dir_row.addWidget(self._button("↩ Default", lambda: (self.txt_assets_dir.clear(), self.refresh_asset_stats())))
        lay.addLayout(dir_row)
        self.lbl_asset_stats = self._hint("")
        lay.addWidget(self.lbl_asset_stats)

        add_row = QHBoxLayout()
        self.combo_asset_cat = self._combo([(label, key) for key, label in ASSET_CATEGORIES.items()])
        add_row.addWidget(self.combo_asset_cat, stretch=1)
        add_row.addWidget(self._button("➕ Tambah asset sendiri...", self.add_assets))
        lay.addLayout(add_row)
        self.chk_use_assets = QCheckBox("Pakai asset di folder ini saat menyusun thumbnail")
        self.chk_use_assets.setStyleSheet(CHECK_STYLE)
        lay.addWidget(self.chk_use_assets)

        lay.addWidget(self._label("Ikon / logo tetap untuk semua thumbnail (opsional):"))
        self.txt_fixed_sticker = self._file_row(lay, "Kosong = otomatis (acak dari koleksi / bentuk bawaan)")
        lay.addWidget(self._label("Latar tetap untuk gaya Bingkai warna & Neon (opsional):"))
        self.txt_fixed_bg = self._file_row(lay, "Kosong = otomatis")
        lay.addWidget(self._hint("Pengaturan tetap ini berlaku untuk semua klip baru. Untuk satu klip saja, "
                                 "pakai tombol 🎨 Edit Manual di Video Editor."))

        self.ai_asset_box = QWidget()
        ai = QVBoxLayout(self.ai_asset_box)
        ai.setContentsMargins(0, 0, 0, 0)
        ai.addWidget(self._hint(
            "AI gambar gratis (Pollinations) hanya membuat file asset (latar & stiker); prompt disusun lokal tanpa LLM. "
            "Tanpa API key layanan ini dibatasi sekitar 1 permintaan per 15 detik dan bisa menambah tanda air pada gambar, jadi "
            "jumlah asset per project sebaiknya kecil. Asset dibuat di latar belakang saat render."))
        cnt_row = QHBoxLayout()
        cnt_row.addWidget(QLabel("Asset AI baru per project (0 = mati):"))
        self.spin_ai_count = QSpinBox()
        self.spin_ai_count.setRange(0, 12)
        self.spin_ai_count.setStyleSheet(INPUT_STYLE)
        cnt_row.addWidget(self.spin_ai_count)
        cnt_row.addStretch()
        ai.addLayout(cnt_row)
        ai.addWidget(self._label("API key AI gambar (opsional):"))
        self.txt_thumb_ai_key = QLineEdit()
        self.txt_thumb_ai_key.setEchoMode(QLineEdit.Password)
        self.txt_thumb_ai_key.setStyleSheet(INPUT_STYLE)
        ai.addWidget(self.txt_thumb_ai_key)
        gen_row = QHBoxLayout()
        self.txt_ai_keywords = QLineEdit()
        self.txt_ai_keywords.setPlaceholderText("Tema asset, mis. bitcoin, investasi, uang")
        self.txt_ai_keywords.setStyleSheet(INPUT_STYLE)
        self.btn_ai_assets = self._button("🎨 Buat asset AI sekarang", self.generate_ai_assets)
        gen_row.addWidget(self.txt_ai_keywords, stretch=1)
        gen_row.addWidget(self.btn_ai_assets)
        ai.addLayout(gen_row)
        key_row = QHBoxLayout()
        key_row.addWidget(self._button("🔑 Ambil API key gratis", lambda: QDesktopServices.openUrl(QUrl("https://auth.pollinations.ai"))))
        key_row.addWidget(self._button("▶ Coba lagi sekarang", self.retry_ai_now))
        key_row.addStretch()
        ai.addLayout(key_row)
        self.lbl_ai_status = self._hint("")
        ai.addWidget(self.lbl_ai_status)
        lay.addWidget(self.ai_asset_box)

        prev_row = QHBoxLayout()
        prev_col = QVBoxLayout()
        prev_col.addWidget(self._button("👁️ Pratinjau gaya thumbnail", self.preview_thumbnail))
        prev_col.addWidget(self._button("🎲 Pratinjau gaya lain", lambda: self.preview_thumbnail(shuffle=True)))
        prev_col.addStretch()
        prev_row.addLayout(prev_col)
        self.lbl_thumb_preview = QLabel("Klik Pratinjau untuk melihat contoh\n(memakai pengaturan di atas,\nbelum perlu disimpan).")
        self.lbl_thumb_preview.setAlignment(Qt.AlignCenter)
        self.lbl_thumb_preview.setFixedSize(180, 320)
        self.lbl_thumb_preview.setWordWrap(True)
        self.lbl_thumb_preview.setStyleSheet("background-color: #09090B; border: 1px dashed #3F3F46; border-radius: 6px; "
                                             "color: #6B7280; font-size: 11px;")
        prev_row.addWidget(self.lbl_thumb_preview)
        prev_row.addStretch()
        lay.addLayout(prev_row)
        return card

    def _build_encoding_card(self):
        card, lay = self._card("🎞️ Encoding Video")
        lay.addWidget(self._label("Encoder:"))
        self.combo_encoder = self._combo(ENCODERS)
        lay.addWidget(self.combo_encoder)
        row = QHBoxLayout()
        row.addWidget(self._button("🔍 Cek GPU NVENC", self.check_nvenc))
        self.lbl_nvenc = QLabel("")
        self.lbl_nvenc.setStyleSheet(HINT_STYLE)
        row.addWidget(self.lbl_nvenc, stretch=1)
        lay.addLayout(row)
        return card

    # ------------------------------------------------------------------ muat / simpan
    def load_current_settings(self):
        s = SettingsManager.load_settings()
        self.combo_device.setCurrentText(s.get("device", DEFAULT_SETTINGS["device"]))
        self.txt_folder.setText(s.get("output_dir", DEFAULT_SETTINGS["output_dir"]))

        self.chk_auto_cleanup.setChecked(bool(s.get("auto_cleanup_raw", True)))
        self.chk_cleanup_transcript.setChecked(bool(s.get("cleanup_transcripts", False)))
        self._set_combo(self.combo_quality, s.get("download_quality", "1080p"))
        self._set_combo(self.combo_cookies, s.get("youtube_cookies_browser", ""))
        self.chk_ytdlp_update.setChecked(bool(s.get("ytdlp_auto_update", True)))

        self._set_duration_values(float(s.get("viral_min_duration", 25)), float(s.get("viral_max_duration", 60)))
        self._on_duration_edited()
        self.spin_min_score.setValue(int(s.get("viral_min_score", 65)))
        self.spin_max_clips.setValue(int(s.get("viral_max_clips", 10)))
        self.chk_auto_split.setChecked(bool(s.get("viral_auto_split", True)))
        self._set_combo(self.combo_sub_style, s.get("subtitle_style", "hormozi"))
        self._set_combo(self.combo_sub_color, s.get("subtitle_color", "kuning"))
        self.combo_sub_font.setCurrentText(s.get("subtitle_font", "Arial Black"))
        self.spin_sub_size.setValue(int(s.get("subtitle_font_size", 100)))
        style = SubtitleStyle.from_settings(s)       # mengurus data lama (subtitle_position) -> persen
        for sl, val in ((self.slider_sub_y, int(round(style.y_percent_eff))), (self.slider_sub_x, int(round(style.x_offset)))):
            sl.blockSignals(True)
            sl.setValue(val)
            sl.blockSignals(False)
        self._update_pos_labels()
        self.chk_sub_upper.setChecked(bool(s.get("subtitle_uppercase", True)))

        self._set_combo(self.combo_ai_mode, s.get("ai_metadata_mode", "heuristic"))
        self._llm_keys = dict(s.get("llm_api_keys") or {})
        provider = s.get("llm_provider", "ollama")
        if provider not in LLM_PRESETS:
            provider = "custom"
        self._current_provider = provider
        self.combo_llm_provider.blockSignals(True)
        self._set_combo(self.combo_llm_provider, provider)
        self.combo_llm_provider.blockSignals(False)
        self.txt_llm_url.setText(s.get("llm_base_url", DEFAULT_SETTINGS["llm_base_url"]))
        self.txt_llm_model.setText(s.get("llm_model", DEFAULT_SETTINGS["llm_model"]))
        self.txt_llm_key.setText(self._llm_keys.get(provider) or s.get("llm_api_key", ""))
        self._update_provider_ui()
        self.chk_thumbnail.setChecked(bool(s.get("thumbnail_enabled", True)))
        self._set_combo(self.combo_thumb_layout, s.get("thumbnail_layout", "auto"))
        self.txt_wm_text.setText(s.get("thumbnail_watermark_text", ""))
        self.txt_wm_image.setText(s.get("thumbnail_watermark_image", ""))
        self._set_combo(self.combo_wm_pos, s.get("thumbnail_watermark_position", "bottom_right"))
        self.slider_wm_opacity.setValue(int(s.get("thumbnail_watermark_opacity", 75)))
        self.lbl_wm_opacity.setText(f"Transparansi: {self.slider_wm_opacity.value()}%")
        self.spin_wm_size.setValue(int(s.get("thumbnail_watermark_size", 46)))
        self._set_combo(self.combo_asset_mode, s.get("thumbnail_asset_mode", "ai_plus_local"))
        self.txt_assets_dir.setText(s.get("thumbnail_assets_dir", ""))
        self.chk_use_assets.setChecked(bool(s.get("thumbnail_use_assets", True)))
        self.txt_fixed_sticker.setText(s.get("thumbnail_fixed_sticker", ""))
        self.txt_fixed_bg.setText(s.get("thumbnail_fixed_background", ""))
        self.spin_ai_count.setValue(int(s.get("thumbnail_ai_per_project", 4)))
        self.txt_thumb_ai_key.setText(s.get("thumbnail_ai_key", ""))
        self._on_asset_mode_changed()
        self._set_combo(self.combo_encoder, s.get("encoder", "auto"))
        self._set_combo(self.combo_crop_mode, s.get("crop_mode", "auto"))
        self.chk_auto_split.setChecked(bool(s.get("auto_prefer_split", False)))
        self._set_combo(self.combo_speaker_sens, s.get("speaker_sensitivity", "normal"))
        try:
            self.spin_speaker_hold.setValue(float(s.get("speaker_min_hold", 1.6)))
        except (TypeError, ValueError):
            self.spin_speaker_hold.setValue(1.6)
        self._set_combo(self.combo_pan_style, s.get("speaker_pan_style", "smooth"))
        self.chk_speaker_audio.setChecked(bool(s.get("speaker_use_audio", True)))
        self.chk_speaker_group.setChecked(bool(s.get("speaker_group_frame", True)))
        self.check_face_detector()

        self._on_ai_mode_changed()
        self.refresh_usage()

    def collect_settings(self) -> dict:
        return {
            "device": self.combo_device.currentText(),
            "output_dir": self.txt_folder.text().strip() or DEFAULT_SETTINGS["output_dir"],
            "auto_cleanup_raw": self.chk_auto_cleanup.isChecked(),
            "cleanup_transcripts": self.chk_cleanup_transcript.isChecked(),
            "download_quality": self.combo_quality.currentData(),
            "youtube_cookies_browser": self.combo_cookies.currentData() or "",
            "ytdlp_auto_update": self.chk_ytdlp_update.isChecked(),
            "viral_min_duration": clamp_duration_range(self.spin_min_dur.value(), self.spin_max_dur.value())[0],
            "viral_max_duration": clamp_duration_range(self.spin_min_dur.value(), self.spin_max_dur.value())[1],
            "viral_min_score": self.spin_min_score.value(),
            "viral_max_clips": self.spin_max_clips.value(),
            "viral_auto_split": self.chk_auto_split.isChecked(),
            "subtitle_style": self.combo_sub_style.currentData(),
            "subtitle_color": self.combo_sub_color.currentData(),
            "subtitle_font": self.combo_sub_font.currentText().strip() or "Arial Black",
            "subtitle_font_size": self.spin_sub_size.value(),
            "subtitle_y_percent": self.slider_sub_y.value(),
            "subtitle_x_offset": self.slider_sub_x.value(),
            "subtitle_uppercase": self.chk_sub_upper.isChecked(),
            "ai_metadata_mode": self.combo_ai_mode.currentData(),
            "llm_base_url": self.txt_llm_url.text().strip() or DEFAULT_SETTINGS["llm_base_url"],
            "llm_model": self.txt_llm_model.text().strip() or DEFAULT_SETTINGS["llm_model"],
            "llm_api_key": self.txt_llm_key.text().strip(),
            "llm_provider": self.combo_llm_provider.currentData(),
            "llm_api_keys": self._keys_with_current(),
            "thumbnail_enabled": self.chk_thumbnail.isChecked(),
            "thumbnail_layout": self.combo_thumb_layout.currentData() or "auto",
            "thumbnail_watermark_text": self.txt_wm_text.text().strip(),
            "thumbnail_watermark_image": self.txt_wm_image.text().strip(),
            "thumbnail_watermark_position": self.combo_wm_pos.currentData() or "bottom_right",
            "thumbnail_watermark_opacity": self.slider_wm_opacity.value(),
            "thumbnail_watermark_size": self.spin_wm_size.value(),
            "thumbnail_asset_mode": self.combo_asset_mode.currentData() or "ai_plus_local",
            "thumbnail_assets_dir": self.txt_assets_dir.text().strip(),
            "thumbnail_use_assets": self.chk_use_assets.isChecked(),
            "thumbnail_fixed_sticker": self.txt_fixed_sticker.text().strip(),
            "thumbnail_fixed_background": self.txt_fixed_bg.text().strip(),
            "thumbnail_ai_per_project": self.spin_ai_count.value(),
            "thumbnail_ai_key": self.txt_thumb_ai_key.text().strip(),
            "encoder": self.combo_encoder.currentData(),
            "crop_mode": self.combo_crop_mode.currentData() or "auto",
            "auto_prefer_split": self.chk_auto_split.isChecked(),
            "speaker_sensitivity": self.combo_speaker_sens.currentData() or "normal",
            "speaker_min_hold": round(self.spin_speaker_hold.value(), 1),
            "speaker_pan_style": self.combo_pan_style.currentData() or "smooth",
            "speaker_use_audio": self.chk_speaker_audio.isChecked(),
            "speaker_group_frame": self.chk_speaker_group.isChecked(),
        }

    def save_settings(self):
        settings = self.collect_settings()
        SettingsManager.save_settings(settings)
        QMessageBox.information(
            self, "Pengaturan Disimpan",
            f"Konfigurasi berhasil disimpan!\n\nFolder output aktif: {settings['output_dir']}\n"
            f"Auto-hapus video mentah unduhan: {'AKTIF' if settings['auto_cleanup_raw'] else 'nonaktif'}")

    # ------------------------------------------------------------------ thumbnail: asset & watermark
    def _on_asset_mode_changed(self, *_):
        self.ai_asset_box.setVisible(self.combo_asset_mode.currentData() == "ai_plus_local")
        self.refresh_asset_stats()

    def refresh_asset_stats(self):
        try:
            lib = AssetLibrary(self.collect_settings())
            c = lib.counts()
            parts = " · ".join(f"{label.split(' (')[0]}: {c[key]}" for key, label in ASSET_CATEGORIES.items())
            self.lbl_asset_stats.setText(f"📦 {lib.root}\n{parts}  (asset AI: {lib.ai_count()})")
            self.lbl_ai_status.setText(describe_state(self.collect_settings()))
        except Exception as e:
            self.lbl_asset_stats.setText(f"Folder asset tidak bisa dibaca: {e}")

    def browse_assets_dir(self):
        start = self.txt_assets_dir.text().strip() or str(default_assets_dir())
        path = QFileDialog.getExistingDirectory(self, "Pilih Folder Asset Thumbnail", start)
        if path:
            self.txt_assets_dir.setText(path)
            self.refresh_asset_stats()

    def open_assets_dir(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(resolve_assets_dir(self.collect_settings()))))

    def add_assets(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Pilih gambar asset", "", "Gambar (*.png *.jpg *.jpeg *.webp)")
        if not files:
            return
        category = self.combo_asset_cat.currentData()
        copied, skipped = AssetLibrary(self.collect_settings()).add_files(files, category)
        self.refresh_asset_stats()
        QMessageBox.information(self, "Tambah Asset", f"{copied} file disalin ke '{category}'." +
                                (f"\n{skipped} file dilewati (format tidak didukung / gagal disalin)." if skipped else ""))

    def browse_watermark_logo(self):
        f, _ = QFileDialog.getOpenFileName(self, "Pilih logo watermark", "", "Gambar (*.png *.jpg *.jpeg *.webp)")
        if f:
            self.txt_wm_image.setText(f)

    def retry_ai_now(self):
        """Hapus masa istirahat AI (mis. setelah mengisi API key) agar render berikutnya mencoba lagi."""
        clear_cooldown(resolve_assets_dir(self.collect_settings()))
        self.refresh_asset_stats()

    def generate_ai_assets(self):
        settings = self.collect_settings()
        raw = self.txt_ai_keywords.text().strip()
        keywords = [k.strip() for k in raw.replace(";", ",").split(",") if k.strip()] or extract_keywords(raw, "id")
        if not keywords:
            QMessageBox.information(self, "Asset AI", "Isi dulu tema asset, mis. bitcoin, investasi, uang.")
            return
        count = max(2, int(settings.get("thumbnail_ai_per_project", 4)) or 4)
        self.btn_ai_assets.setEnabled(False)
        self.lbl_ai_status.setText("Memulai... (tiap asset butuh ±15-40 detik)")
        t = _AssetAIThread(settings, keywords, count)
        t.progress_signal.connect(self.lbl_ai_status.setText)
        t.finished_signal.connect(self._on_ai_assets_done)
        self._thumb_threads.append(t)
        t.start()

    def _on_ai_assets_done(self, res: dict):
        self.btn_ai_assets.setEnabled(True)
        self.refresh_asset_stats()
        saved = len(res.get("saved", []))
        msg = f"✅ {saved} asset AI baru disimpan." if saved else "Tidak ada asset baru."
        if res.get("stopped"):
            msg += f" ⚠️ {res['stopped']}"
        self.lbl_ai_status.setText(msg)

    def preview_thumbnail(self, shuffle: bool = False):
        if shuffle:
            self._preview_seed = random.randint(1, 10**6)
        settings = self.collect_settings()
        self.lbl_thumb_preview.setText("Membuat pratinjau...")
        t = _ThumbPreviewThread(settings, settings.get("thumbnail_layout", "auto"), self._preview_seed)
        t.finished_signal.connect(self._on_preview_done)
        self._thumb_threads.append(t)
        t.start()

    def _on_preview_done(self, ok: bool, info: str):
        if ok:
            pix = QPixmap(info)
            if not pix.isNull():
                self.lbl_thumb_preview.setPixmap(pix.scaled(self.lbl_thumb_preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
                return
        self.lbl_thumb_preview.setPixmap(QPixmap())
        self.lbl_thumb_preview.setText(f"Pratinjau gagal:\n{info[:120]}")

    def browse_folder(self):
        dir_path = QFileDialog.getExistingDirectory(self, "Pilih Folder Output Klip", self.txt_folder.text())
        if dir_path:
            self.txt_folder.setText(dir_path)

    # ------------------------------------------------------------------ penyimpanan
    def refresh_usage(self):
        size, count = StorageManager.dir_stats(DOWNLOADS_DIR)
        self.lbl_usage.setText(f"📦 Folder unduhan mentah: {StorageManager.format_size(size)} ({count} file)  —  {DOWNLOADS_DIR}")

    def clean_leftovers(self):
        freed = StorageManager.clean_leftovers()
        self.refresh_usage()
        QMessageBox.information(self, "Pembersihan Selesai",
                                f"Sisa unduhan & file sementara dibersihkan.\nRuang dibebaskan: {StorageManager.format_size(freed)}")

    def delete_all_downloads(self):
        size, count = StorageManager.dir_stats(DOWNLOADS_DIR)
        if count == 0:
            QMessageBox.information(self, "Info", "Folder unduhan sudah kosong.")
            return
        answer = QMessageBox.question(
            self, "Hapus Semua Video Unduhan?",
            f"Ini akan menghapus {count} file ({StorageManager.format_size(size)}) di folder unduhan mentah.\n"
            "Klip yang sudah dirender dan video lokal Anda TIDAK terpengaruh.\n\nLanjutkan?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        freed, deleted = StorageManager.delete_all_downloads()
        self.refresh_usage()
        QMessageBox.information(self, "Selesai", f"{deleted} file dihapus. Ruang dibebaskan: {StorageManager.format_size(freed)}")

    # ------------------------------------------------------------------ subtitle preview
    def preview_subtitle(self, silent: bool = False):
        s = self.collect_settings()
        style = SubtitleStyle.from_settings(s)
        out_png = TEMP_DIR / "subtitle_preview.png"
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            FFmpegEngine.render_subtitle_preview(str(out_png), style)
            pix = QPixmap(str(out_png))
            if pix.isNull():
                raise RuntimeError("Gambar pratinjau tidak bisa dimuat.")
            self.lbl_preview.setPixmap(pix.scaled(self.lbl_preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
            self._preview_shown = True
        except Exception as e:
            logger.error(f"Pratinjau subtitle gagal: {e}")
            if not silent:
                QMessageBox.critical(self, "Pratinjau Gagal", f"Tidak bisa membuat pratinjau subtitle:\n{e}")
        finally:
            QApplication.restoreOverrideCursor()

    def _update_pos_labels(self):
        y, x = self.slider_sub_y.value(), self.slider_sub_x.value()
        self.lbl_sub_y.setText(f"{y}% dari atas")
        side = "tengah" if x == 0 else (f"{abs(x)}% ke kanan" if x > 0 else f"{abs(x)}% ke kiri")
        self.lbl_sub_x.setText(side)

    def _on_sub_pos_changed(self, *_):
        self._update_pos_labels()
        self._schedule_preview()

    def _schedule_preview(self, *_):
        """Perbarui pratinjau otomatis (setelah Anda berhenti menggeser) bila pratinjau sudah pernah ditampilkan."""
        if self._preview_shown:
            self._preview_timer.start()

    def _auto_preview(self):
        self.preview_subtitle(silent=True)

    # ------------------------------------------------------------------ AI / LLM
    def _keys_with_current(self) -> dict:
        keys = dict(getattr(self, "_llm_keys", {}))
        provider = getattr(self, "_current_provider", self.combo_llm_provider.currentData())
        key = self.txt_llm_key.text().strip()
        if key:
            keys[provider] = key
        else:
            keys.pop(provider, None)
        return keys

    def _update_provider_ui(self):
        cfg = LLM_PRESETS.get(self.combo_llm_provider.currentData(), LLM_PRESETS["custom"])
        self.lbl_provider_note.setText(cfg["note"])
        self.btn_get_key.setVisible(bool(cfg["key_url"]))
        self.txt_llm_key.setPlaceholderText("tempel API key di sini" if cfg["needs_key"] else "kosongkan untuk Ollama lokal")

    def _on_provider_changed(self):
        """Ganti penyedia: simpan key penyedia lama, isi base URL + model bawaan penyedia baru, muat key-nya."""
        self._llm_keys = self._keys_with_current()
        provider = self.combo_llm_provider.currentData()
        self._current_provider = provider
        cfg = LLM_PRESETS[provider]
        if cfg["base_url"]:
            self.txt_llm_url.setText(cfg["base_url"])
            self.txt_llm_model.setText(cfg["model"])
        self.txt_llm_key.setText(self._llm_keys.get(provider, ""))
        self.lbl_llm_status.setText("")
        self._update_provider_ui()

    def open_key_page(self):
        url = LLM_PRESETS.get(self.combo_llm_provider.currentData(), {}).get("key_url")
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _on_ai_mode_changed(self):
        self.llm_box.setVisible(self.combo_ai_mode.currentData() == "llm")

    def test_llm(self):
        self.lbl_llm_status.setText("⏳ Menghubungi model... (pemuatan pertama bisa memakan waktu)")
        self.btn_test_llm.setEnabled(False)
        self._llm_thread = _LlmTestThread(self.collect_settings())
        self._llm_thread.finished_signal.connect(self._on_llm_tested)
        self._llm_thread.start()

    def _on_llm_tested(self, ok: bool, message: str, model: str = ""):
        self.btn_test_llm.setEnabled(True)
        self.lbl_llm_status.setText(("✅ " if ok else "❌ ") + message)
        if ok and model and model != self.txt_llm_model.text().strip():
            self.txt_llm_model.setText(model)        # model lama sudah dihentikan -> isi dengan penggantinya

    # ------------------------------------------------------------------ encoder
    def check_nvenc(self):
        self.lbl_nvenc.setText("⏳ Menguji NVENC...")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            EncoderDetector._nvenc_cache = None
            ok = EncoderDetector.has_nvenc()
        finally:
            QApplication.restoreOverrideCursor()
        self.lbl_nvenc.setText("✅ GPU NVENC tersedia - render akan jauh lebih cepat." if ok
                               else "ℹ️ NVENC tidak tersedia/gagal diuji - render memakai CPU (libx264).")
