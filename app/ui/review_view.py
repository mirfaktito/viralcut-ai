"""Halaman \"Review Film\": film/video panjang -> beberapa part review berdurasi sedang dengan narasi otomatis.

Alur: pilih film (+subtitle) -> 1. Buat Rencana & Naskah (analisis, pilih adegan, tulis narasi) -> periksa/edit narasi
di tabel -> 2. Render Review (suara narator, video, judul/deskripsi/hashtag, thumbnail). Hasil otomatis muncul di
Video Editor, Export History, dan Publish.
"""
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSpinBox, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from app.core.project_status import transcript_path_for
from app.core.review import review_engine
from app.core.review.film_analyzer import AnalysisCancelled
from app.core.review.film_title import guess_film_title
from app.core.review.narration import STYLES
from app.core.review.review_renderer import RenderCancelled
from app.core.review.tts import DEFAULT_VOICE, VOICES, tts_available
from app.core.transcription import TranscriptionWorkerThread
from app.core.url_downloader import UrlDownloaderThread
from app.utils.logger import logger
from app.utils.output_paths import video_label
from app.utils.settings_manager import SettingsManager

INPUT_STYLE = ("background-color: #121214; border: 1px solid #27272A; padding: 6px; border-radius: 6px; "
               "color: #F3F4F6;")
HINT_STYLE = "color: #9CA3AF; font-size: 12px;"
COL_ON, COL_PART, COL_TIME, COL_ROLE, COL_TEXT = range(5)
ROLE_LABEL = {"hook": "Pembuka", "scene": "Adegan", "outro": "Penutup"}
PRESET_LABELS = [("Pendek (±3 menit per part)", "pendek"), ("Sedang (±6 menit per part)", "sedang"),
                 ("Panjang (±10 menit per part)", "panjang")]
RENDER_KEYS = ("aspect", "quality", "voice", "rate", "use_tts", "title_card")


def _fmt(sec: float) -> str:
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class ReviewPlanThread(QThread):
    progress_signal = Signal(float, str)
    finished_signal = Signal(bool, object)           # (berhasil, plan | pesan error)

    def __init__(self, video, transcript, film, options, settings):
        super().__init__()
        self.args = (video, transcript, film, options, settings)
        self._cancel = False

    def request_cancel(self):
        self._cancel = True

    def run(self):
        video, transcript, film, options, settings = self.args
        try:
            plan = review_engine.build_plan(video, transcript, film, options, settings,
                                            lambda f, m: self.progress_signal.emit(f, m), lambda: self._cancel)
            self.finished_signal.emit(True, plan)
        except AnalysisCancelled:
            self.finished_signal.emit(False, "Dibatalkan.")
        except Exception as e:
            logger.error(f"Rencana review gagal: {e}")
            self.finished_signal.emit(False, str(e))


class ReviewRenderThread(QThread):
    progress_signal = Signal(float, str)
    part_done_signal = Signal(int, object)
    finished_signal = Signal(bool, object)

    def __init__(self, plan, out_dir, settings):
        super().__init__()
        self.plan, self.out_dir, self.settings = plan, out_dir, settings
        self._cancel = False

    def request_cancel(self):
        self._cancel = True

    def run(self):
        try:
            summary = review_engine.render_plan(
                self.plan, self.out_dir, self.settings, lambda f, m: self.progress_signal.emit(f, m),
                lambda: self._cancel, lambda i, info: self.part_done_signal.emit(i, info))
            ok = not summary["failed"] and not summary["cancelled"] and summary["success"] > 0
            self.finished_signal.emit(ok, summary)
        except RenderCancelled:
            self.finished_signal.emit(False, {"cancelled": True, "success": 0, "failed": [], "warnings": [], "files": [],
                                              "out_dir": self.out_dir, "total": 0})
        except Exception as e:
            logger.error(f"Render review gagal: {e}")
            self.finished_signal.emit(False, {"error": str(e), "success": 0, "failed": [], "warnings": [], "files": [],
                                              "out_dir": self.out_dir, "total": 0, "cancelled": False})


class ReviewView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.video_path = ""
        self.subtitle_path = ""
        self.out_dir = ""
        self.plan: Optional[Dict] = None
        self._row_refs: List[tuple] = []
        self._text_widgets: List[QPlainTextEdit] = []
        self.plan_thread: Optional[ReviewPlanThread] = None
        self.render_thread: Optional[ReviewRenderThread] = None
        self.whisper_thread: Optional[TranscriptionWorkerThread] = None
        self.download_thread: Optional[UrlDownloaderThread] = None
        self.downloaded_path = ""         # film yang diunduh lewat link pada sesi ini (satu-satunya yang boleh dihapus)
        self._last_out_dir = ''
        self.setup_ui()
        self.load_prefs()

    # ------------------------------------------------------------------ UI
    def _lbl(self, text: str, style: str = HINT_STYLE, wrap: bool = True) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(style)
        lbl.setWordWrap(wrap)
        return lbl

    def _btn(self, text: str, slot, primary: bool = False) -> QPushButton:
        b = QPushButton(text)
        b.setProperty("class", "primary-btn" if primary else "secondary-btn")
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(slot)
        return b

    def _card(self) -> tuple:
        card = QFrame()
        card.setProperty("class", "card-widget")
        lay = QVBoxLayout(card)
        return card, lay

    def setup_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        container = QWidget()
        container.setObjectName("ReviewContainer")
        container.setStyleSheet("#ReviewContainer { background: transparent; }")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        scroll.setWidget(container)
        outer.addWidget(scroll)

        title = QLabel("Review Film Otomatis")
        title.setStyleSheet("font-size: 20px; font-weight: bold; color: #F3F4F6;")
        layout.addWidget(title)
        layout.addWidget(self._lbl(
            "Ubah film/video panjang menjadi beberapa part ulasan berdurasi sedang: adegan penting dipilih otomatis "
            "(energi audio, pergantian gambar, dialog), narasi ditulis AI dan dibacakan suara narator, lengkap dengan "
            "teks di layar, judul, deskripsi, hashtag, dan thumbnail. Naskah bisa Anda edit sebelum render."))

        # --- 1. film
        card, c = self._card()
        c.addWidget(self._lbl("🎞️ 1. Film", "font-size: 14px; font-weight: bold; color: #84CC16;"))
        row = QHBoxLayout()
        row.addWidget(self._btn("Pilih Film...", self.pick_video))
        self.lbl_video = self._lbl("Belum ada film dipilih.", wrap=True)
        row.addWidget(self.lbl_video, stretch=1)
        c.addLayout(row)
        url_row = QHBoxLayout()
        self.txt_url = QLineEdit()
        self.txt_url.setPlaceholderText("...atau tempel link film/video (YouTube dan situs lain yang didukung yt-dlp)")
        self.txt_url.setStyleSheet(INPUT_STYLE)
        self.btn_url = self._btn("⬇️ Unduh dari Link", self.download_from_url)
        url_row.addWidget(self.txt_url, stretch=1)
        url_row.addWidget(self.btn_url)
        c.addLayout(url_row)
        c.addWidget(self._lbl("Link hanya dipakai untuk mengunduh. Saat dipublish, deskripsi review TIDAK memuat link; "
                              "yang dicantumkan hanya judul film."))
        row2 = QHBoxLayout()
        row2.addWidget(self._btn("Pilih Subtitle (.srt/.vtt)...", self.pick_subtitle))
        self.lbl_sub = self._lbl("Opsional, tapi disarankan: subtitle jauh lebih akurat & cepat daripada Whisper.")
        row2.addWidget(self.lbl_sub, stretch=1)
        c.addLayout(row2)
        grid = QGridLayout()
        self.txt_title = QLineEdit()
        self.txt_title.setPlaceholderText("Judul film (dipakai di narasi, judul & deskripsi)")
        self.txt_title.setStyleSheet(INPUT_STYLE)
        self.txt_year = QLineEdit()
        self.txt_year.setPlaceholderText("Tahun")
        self.txt_year.setMaximumWidth(100)
        self.txt_year.setStyleSheet(INPUT_STYLE)
        self.txt_notes = QPlainTextEdit()
        self.txt_notes.setPlaceholderText(
            "Catatan untuk AI (opsional tapi sangat membantu): sinopsis singkat, nama tokoh, genre. AI tidak melihat "
            "gambar, jadi hanya tahu dialog dan catatan ini.")
        self.txt_notes.setFixedHeight(80)
        self.txt_notes.setStyleSheet(INPUT_STYLE)
        grid.addWidget(self.txt_title, 0, 0)
        grid.addWidget(self.txt_year, 0, 1)
        grid.addWidget(self.txt_notes, 1, 0, 1, 2)
        c.addLayout(grid)
        combo_row = QHBoxLayout()
        combo_row.addWidget(self._lbl("Bahasa dialog (untuk Whisper bila tanpa subtitle):", wrap=False))
        self.combo_lang = QComboBox()
        self.combo_lang.addItems(["auto", "id", "en"])
        self.combo_lang.setStyleSheet(INPUT_STYLE)
        combo_row.addWidget(self.combo_lang)
        combo_row.addStretch()
        c.addLayout(combo_row)
        layout.addWidget(card)

        # --- 2. pengaturan
        card, c = self._card()
        c.addWidget(self._lbl("⚙️ 2. Pengaturan Review", "font-size: 14px; font-weight: bold; color: #84CC16;"))
        g = QGridLayout()
        g.setHorizontalSpacing(16)
        g.setVerticalSpacing(8)
        self.combo_preset = QComboBox()
        for label, key in PRESET_LABELS:
            self.combo_preset.addItem(label, key)
        self.spin_parts = QSpinBox()
        self.spin_parts.setRange(0, 20)
        self.spin_parts.setSpecialValueText("Otomatis")
        self.combo_aspect = QComboBox()
        self.combo_aspect.addItem("16:9 (YouTube biasa)", "16:9")
        self.combo_aspect.addItem("9:16 (Shorts/Reels, latar blur)", "9:16")
        self.combo_quality = QComboBox()
        self.combo_quality.addItems(["1080p", "720p"])
        self.combo_style = QComboBox()
        for key in STYLES:
            self.combo_style.addItem(key.capitalize(), key)
        self.combo_voice = QComboBox()
        for label, code in VOICES.items():
            self.combo_voice.addItem(label, code)
        self.spin_rate = QSpinBox()
        self.spin_rate.setRange(-30, 30)
        self.spin_rate.setSuffix(" %")
        for w in (self.combo_preset, self.spin_parts, self.combo_aspect, self.combo_quality, self.combo_style,
                  self.combo_voice, self.spin_rate):
            w.setStyleSheet(INPUT_STYLE)
        rows = [("Panjang tiap part:", self.combo_preset), ("Jumlah part:", self.spin_parts),
                ("Format video:", self.combo_aspect), ("Kualitas (16:9):", self.combo_quality),
                ("Gaya narasi:", self.combo_style), ("Suara narator:", self.combo_voice),
                ("Kecepatan suara:", self.spin_rate)]
        for i, (text, widget) in enumerate(rows):
            g.addWidget(self._lbl(text, wrap=False), i // 2, (i % 2) * 2)
            g.addWidget(widget, i // 2, (i % 2) * 2 + 1)
        c.addLayout(g)
        self.chk_spoiler = QCheckBox("🙈 Tanpa spoiler (hanya memakai ±72% awal film; ending tidak muncul)")
        self.chk_tts = QCheckBox("🎙️ Bacakan narasi dengan suara narator (edge-tts, butuh internet)")
        self.chk_llm = QCheckBox("🤖 Tulis narasi dengan AI (memakai penyedia di Settings → AI Metadata)")
        self.chk_card = QCheckBox("🎬 Kartu judul di awal tiap part")
        self.chk_delete_dl = QCheckBox("🗑️ Hapus film hasil unduhan setelah semua part selesai dirender (hemat storage)")
        self.chk_delete_dl.setToolTip("Hanya berlaku untuk film yang diunduh lewat link. File yang Anda pilih dari "
                                      "komputer sendiri tidak pernah dihapus. Film dihapus hanya bila semua part berhasil.")
        for chk in (self.chk_spoiler, self.chk_tts, self.chk_llm, self.chk_card, self.chk_delete_dl):
            chk.setStyleSheet("color: #F3F4F6; font-size: 13px; margin-top: 2px;")
            c.addWidget(chk)
        self.lbl_tts = self._lbl("")
        c.addWidget(self.lbl_tts)
        c.addWidget(self._lbl("🔇 Suara asli film SELALU dibuang. Yang terdengar hanya narasi narator kita yang "
                              "menceritakan adegan (berdasarkan subtitle & catatan Anda), supaya aman dari klaim "
                              "hak cipta audio. Gambar film tetap tampil; isi subtitle/catatan sinopsis agar cerita akurat."))
        out_row = QHBoxLayout()
        out_row.addWidget(self._btn("Pilih Folder Hasil...", self.pick_out_dir))
        self.lbl_out = self._lbl("Folder hasil: otomatis (Settings → output / nama film - review)")
        out_row.addWidget(self.lbl_out, stretch=1)
        c.addLayout(out_row)
        layout.addWidget(card)

        # --- 3. aksi
        card, c = self._card()
        c.addWidget(self._lbl("🚀 3. Jalankan", "font-size: 14px; font-weight: bold; color: #84CC16;"))
        btns = QHBoxLayout()
        self.btn_plan = self._btn("🔍 1. Buat Rencana && Naskah", self.start_plan, primary=True)
        self.btn_render = self._btn("🎬 2. Render Review", self.start_render, primary=True)
        self.btn_render.setEnabled(False)
        self.btn_cancel = self._btn("⏹ Batal", self.cancel_all)
        self.btn_cancel.setEnabled(False)
        self.btn_open = self._btn("📂 Buka Folder Hasil", self.open_out_dir)
        self.btn_open.setEnabled(False)
        for b in (self.btn_plan, self.btn_render, self.btn_cancel, self.btn_open):
            btns.addWidget(b)
        c.addLayout(btns)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.hide()
        c.addWidget(self.progress)
        self.lbl_status = self._lbl("Pilih film lalu klik \"Buat Rencana & Naskah\".")
        c.addWidget(self.lbl_status)
        self.lbl_warn = self._lbl("", "color: #FBBF24; font-size: 12px;")
        c.addWidget(self.lbl_warn)
        layout.addWidget(card)

        # --- 4. tabel rencana
        card, c = self._card()
        c.addWidget(self._lbl("📝 4. Rencana & Naskah (edit narasi bila perlu, hapus centang untuk membuang cuplikan)",
                              "font-size: 14px; font-weight: bold; color: #84CC16;"))
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Pakai", "Part", "Waktu film", "Peran", "Narasi"])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(COL_ON, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(COL_PART, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(COL_TIME, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(COL_ROLE, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(COL_TEXT, QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        self.table.setMinimumHeight(360)
        c.addWidget(self.table)
        layout.addWidget(card)
        layout.addStretch()

        if not tts_available():
            self.lbl_tts.setText("⚠️ edge-tts belum terpasang, jadi narasi hanya tampil sebagai teks. "
                                 "Pasang: python -m pip install edge-tts")
            self.lbl_tts.setStyleSheet("color: #FBBF24; font-size: 12px;")

    # ------------------------------------------------------------------ preferensi
    def load_prefs(self):
        s = SettingsManager.load_settings()
        o = review_engine.default_options(s)
        self.combo_preset.setCurrentIndex(max(0, self.combo_preset.findData(o["part_preset"])))
        self.spin_parts.setValue(o["n_parts"])
        self.combo_aspect.setCurrentIndex(max(0, self.combo_aspect.findData(o["aspect"])))
        self.combo_quality.setCurrentText(o["quality"])
        self.combo_style.setCurrentIndex(max(0, self.combo_style.findData(o["style"])))
        self.combo_voice.setCurrentIndex(max(0, self.combo_voice.findData(o["voice"])))
        self.spin_rate.setValue(o["rate"])
        self.chk_spoiler.setChecked(o["spoiler_free"])
        self.chk_tts.setChecked(o["use_tts"])
        self.chk_llm.setChecked(o["use_llm"])
        self.chk_card.setChecked(o["title_card"])
        self.chk_delete_dl.setChecked(bool(s.get("review_delete_download", True)))

    def current_options(self) -> Dict:
        base = review_engine.default_options()
        base.update({
            "part_preset": self.combo_preset.currentData(), "n_parts": self.spin_parts.value(),
            "aspect": self.combo_aspect.currentData(), "quality": self.combo_quality.currentText(),
            "style": self.combo_style.currentData(), "voice": self.combo_voice.currentData() or DEFAULT_VOICE,
            "rate": self.spin_rate.value(), "spoiler_free": self.chk_spoiler.isChecked(),
            "use_tts": self.chk_tts.isChecked(), "use_llm": self.chk_llm.isChecked(),
            "title_card": self.chk_card.isChecked()})
        return base

    def save_prefs(self, o: Dict):
        SettingsManager.save_settings({
            "review_part_preset": o["part_preset"], "review_n_parts": o["n_parts"], "review_aspect": o["aspect"],
            "review_quality": o["quality"], "review_style": o["style"], "review_voice": o["voice"],
            "review_voice_rate": o["rate"], "review_spoiler_free": o["spoiler_free"], "review_use_tts": o["use_tts"],
            "review_title_card": o["title_card"],
            "review_delete_download": self.chk_delete_dl.isChecked()})

    def film_info(self) -> Dict:
        return {"title": self.txt_title.text().strip(), "year": self.txt_year.text().strip(),
                "notes": self.txt_notes.toPlainText().strip()}

    # ------------------------------------------------------------------ pilih file
    def set_video(self, path: str):
        self.video_path = path
        self.lbl_video.setText(path)
        if not self.txt_title.text().strip():
            title, year = guess_film_title(Path(path).name)
            self.txt_title.setText(title or video_label(path))
            if year and not self.txt_year.text().strip():
                self.txt_year.setText(year)
        self.plan = None
        self.table.setRowCount(0)
        self.btn_render.setEnabled(False)
        near = next((p for ext in (".srt", ".vtt") for p in [Path(path).with_suffix(ext)] if p.exists()), None)
        if near and not self.subtitle_path:
            self.set_subtitle(str(near))
        elif Path(transcript_path_for(path)).exists() and not self.subtitle_path:
            self.lbl_sub.setText("Transkrip sudah ada untuk film ini; akan dipakai.")

    def set_subtitle(self, path: str):
        self.subtitle_path = path
        self.lbl_sub.setText(f"Subtitle: {path}")

    def pick_video(self):
        path, _ = QFileDialog.getOpenFileName(self, "Pilih film / video", "",
                                              "Video (*.mp4 *.mkv *.mov *.avi *.webm *.m4v);;Semua file (*.*)")
        if path:
            self.subtitle_path = ""
            self.downloaded_path = ""
            self.set_video(path)

    def download_from_url(self):
        url = self.txt_url.text().strip()
        if not url:
            QMessageBox.warning(self, "Review Film", "Tempel link film/video terlebih dahulu.")
            return
        self.btn_url.setEnabled(False)
        self.btn_plan.setEnabled(False)
        self.lbl_status.setText("Menghubungkan ke link...")
        self.download_thread = UrlDownloaderThread(url)
        self.download_thread.progress_signal.connect(self.lbl_status.setText)
        self.download_thread.finished_signal.connect(self._on_download_done)
        self.download_thread.start()

    def _on_download_done(self, ok: bool, result: str):
        self.btn_url.setEnabled(True)
        self.btn_plan.setEnabled(True)
        if not ok:
            self.lbl_status.setText("Unduhan gagal.")
            QMessageBox.warning(self, "Unduhan gagal", str(result))
            return
        info = getattr(self.download_thread, "source_info", None) or {}
        self.subtitle_path = ""
        self.txt_title.clear()
        self.txt_year.clear()
        # judul video unduhan sering penuh label situs; tebak judul film bersihnya (bisa diedit)
        title, year = guess_film_title(info.get("title") or Path(result).name)
        self.set_video(result)
        self.downloaded_path = result
        if title:
            self.txt_title.setText(title)
        if year:
            self.txt_year.setText(year)
        self.lbl_status.setText(f"✅ Film terunduh: {Path(result).name}. Periksa judul film, lalu buat rencana.")

    def pick_subtitle(self):
        path, _ = QFileDialog.getOpenFileName(self, "Pilih subtitle", "", "Subtitle (*.srt *.vtt);;Semua file (*.*)")
        if path:
            self.set_subtitle(path)

    def pick_out_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Pilih folder hasil review")
        if d:
            self.out_dir = d
            self.lbl_out.setText(f"Folder hasil: {d}")

    def resolved_out_dir(self) -> str:
        return self.out_dir or str(review_engine.output_dir_for(self.video_path))

    def open_out_dir(self):
        d = self._last_out_dir or self.resolved_out_dir()
        if Path(d).exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(d))

    # ------------------------------------------------------------------ status
    def _busy(self, busy: bool):
        for w in (self.btn_plan,):
            w.setEnabled(not busy)
        self.btn_render.setEnabled(not busy and self.plan is not None)
        self.btn_cancel.setEnabled(busy)
        self.progress.setVisible(busy)
        if busy:
            self.progress.setValue(0)

    def _on_progress(self, frac: float, msg: str):
        self.progress.setValue(int(max(0.0, min(1.0, frac)) * 1000))
        self.lbl_status.setText(msg)

    def cancel_all(self):
        for t in (self.plan_thread, self.render_thread):
            if t is not None and t.isRunning():
                t.request_cancel()
        self.lbl_status.setText("Membatalkan...")

    # ------------------------------------------------------------------ tahap 1: rencana
    def start_plan(self):
        if not self.video_path or not Path(self.video_path).exists():
            QMessageBox.warning(self, "Review Film", "Pilih file film terlebih dahulu.")
            return
        options = self.current_options()
        self.save_prefs(options)
        try:
            transcript = review_engine.ensure_transcript(self.video_path, self.subtitle_path)
        except Exception as e:
            QMessageBox.warning(self, "Subtitle tidak terbaca", str(e))
            return
        if not transcript:
            box = QMessageBox(self)
            box.setWindowTitle("Belum ada dialog")
            box.setText("Belum ada subtitle atau transkrip untuk film ini.\n\n"
                        "• Transkripsi Whisper: akurat untuk dialog, tetapi film panjang bisa memakan waktu lama.\n"
                        "• Lanjut tanpa dialog: adegan dipilih dari audio & gambar saja, dan AI tidak punya acuan "
                        "dialog untuk narasi.")
            b_whisper = box.addButton("Transkripsi Whisper", QMessageBox.AcceptRole)
            b_skip = box.addButton("Lanjut tanpa dialog", QMessageBox.DestructiveRole)
            box.addButton("Batal", QMessageBox.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked is b_whisper:
                self.run_whisper(options)
                return
            if clicked is not b_skip:
                return
        self.run_plan(transcript, options)

    def run_whisper(self, options: Dict):
        out_json = transcript_path_for(self.video_path)
        self._busy(True)
        self.lbl_status.setText("⏳ Memuat Whisper dan mentranskripsi film... (bisa lama untuk film panjang)")
        self.whisper_thread = TranscriptionWorkerThread(self.video_path, "base", self.combo_lang.currentText(), out_json)
        self.whisper_thread.progress_signal.connect(self.lbl_status.setText)
        self.whisper_thread.finished_signal.connect(lambda ok, res, o=options: self._on_whisper_done(ok, res, o))
        self.whisper_thread.start()

    def _on_whisper_done(self, ok: bool, result: str, options: Dict):
        self._busy(False)
        if not ok:
            QMessageBox.warning(self, "Transkripsi gagal", str(result))
            self.lbl_status.setText("Transkripsi gagal.")
            return
        self.run_plan(result, options)

    def run_plan(self, transcript: str, options: Dict):
        self._busy(True)
        self.lbl_warn.setText("")
        self.plan_thread = ReviewPlanThread(self.video_path, transcript, self.film_info(), options,
                                            SettingsManager.load_settings())
        self.plan_thread.progress_signal.connect(self._on_progress)
        self.plan_thread.finished_signal.connect(self._on_plan_done)
        self.plan_thread.start()

    def _on_plan_done(self, ok: bool, result):
        if not ok:
            self._busy(False)
            self.lbl_status.setText(f"Gagal: {result}")
            if result != "Dibatalkan.":
                QMessageBox.warning(self, "Rencana gagal", str(result))
            return
        self.plan = result
        self.fill_table()
        self._busy(False)
        parts = self.plan["parts"]
        footage = sum(p["footage"] for p in parts)
        self.lbl_status.setText(f"✅ {len(parts)} part siap (±{footage / 60:.0f} menit cuplikan dari "
                                f"{self.plan['scene_count']} adegan). Periksa naskah di tabel, lalu klik Render.")
        self.lbl_warn.setText("\n".join(self.plan.get("warnings", [])))

    def fill_table(self):
        self.table.setRowCount(0)
        self._row_refs, self._text_widgets = [], []
        rows = sum(len(p["beats"]) for p in self.plan["parts"])
        self.table.setRowCount(rows)
        r = 0
        for pi, part in enumerate(self.plan["parts"]):
            for bi, beat in enumerate(part["beats"]):
                on = QTableWidgetItem()
                on.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                on.setCheckState(Qt.Checked if beat.get("enabled", True) else Qt.Unchecked)
                self.table.setItem(r, COL_ON, on)
                for col, text in ((COL_PART, f"{part['index']}/{part['total_parts']}"),
                                  (COL_TIME, f"{_fmt(beat['start'])} – {_fmt(beat['end'])}"),
                                  (COL_ROLE, ROLE_LABEL.get(beat["role"], beat["role"]))):
                    item = QTableWidgetItem(text)
                    item.setFlags(Qt.ItemIsEnabled)
                    self.table.setItem(r, col, item)
                edit = QPlainTextEdit(beat.get("narration", ""))
                edit.setStyleSheet(INPUT_STYLE)
                self.table.setCellWidget(r, COL_TEXT, edit)
                self.table.setRowHeight(r, 86)
                self._row_refs.append((pi, bi))
                self._text_widgets.append(edit)
                r += 1

    def sync_plan_from_table(self):
        for r, (pi, bi) in enumerate(self._row_refs):
            beat = self.plan["parts"][pi]["beats"][bi]
            beat["narration"] = self._text_widgets[r].toPlainText().strip()
            item = self.table.item(r, COL_ON)
            beat["enabled"] = item is not None and item.checkState() == Qt.Checked

    # ------------------------------------------------------------------ tahap 2: render
    def start_render(self):
        if not self.plan:
            return
        self.sync_plan_from_table()
        opts = self.current_options()
        self.save_prefs(opts)
        self.plan["options"].update({k: opts[k] for k in RENDER_KEYS})
        if not any(b.get("enabled", True) for p in self.plan["parts"] for b in p["beats"]):
            QMessageBox.warning(self, "Review Film", "Semua cuplikan dinonaktifkan. Centang minimal satu.")
            return
        out_dir = self.resolved_out_dir()
        existing = list(Path(out_dir).glob("review_*_part*.mp4")) if Path(out_dir).exists() else []
        if existing and QMessageBox.question(
                self, "Folder sudah berisi review",
                f"Folder hasil sudah berisi {len(existing)} file review. Hasil dengan nama sama akan ditimpa. Lanjutkan?"
        ) != QMessageBox.Yes:
            return
        self._busy(True)
        self.btn_render.setEnabled(False)
        self.render_thread = ReviewRenderThread(self.plan, out_dir, SettingsManager.load_settings())
        self.render_thread.progress_signal.connect(self._on_progress)
        self.render_thread.part_done_signal.connect(
            lambda i, info: self.lbl_status.setText(f"✅ Part {i} selesai: {info.get('title', '')}"))
        self.render_thread.finished_signal.connect(self._on_render_done)
        self.render_thread.start()

    def _on_render_done(self, ok: bool, summary: Dict):
        self._busy(False)
        self.btn_render.setEnabled(self.plan is not None)
        self.btn_open.setEnabled(summary.get("success", 0) > 0)
        warns = "\n".join(summary.get("warnings", []))
        self.lbl_warn.setText(warns)
        if summary.get("error"):
            self.lbl_status.setText(f"Gagal: {summary['error']}")
            QMessageBox.warning(self, "Render gagal", summary["error"])
            return
        if summary.get("cancelled"):
            self.lbl_status.setText(f"Render dibatalkan ({summary.get('success', 0)} part sudah selesai).")
            return
        self.lbl_status.setText(
            f"{'✅' if ok else '⚠️'} {summary['success']}/{summary['total']} part selesai di: {summary['out_dir']}. "
            "Buka Video Editor untuk mengubah judul/deskripsi, atau Publish untuk mengunggah.")
        self._last_out_dir = summary.get("out_dir", "") or self._last_out_dir
        if ok and self.chk_delete_dl.isChecked():
            self._cleanup_download()
        if summary["failed"]:
            QMessageBox.warning(self, "Sebagian part gagal",
                                f"Part gagal: {', '.join(map(str, summary['failed']))}\n\n{warns[:800]}")

    def _cleanup_download(self):
        """Hapus film hasil unduhan link (hanya bila diunduh aplikasi & semua part sukses) untuk menghemat storage."""
        path = self.video_path
        if not path or path != self.downloaded_path or not review_engine.is_in_downloads(path):
            return                                    # file milik pengguna sendiri: tidak pernah dihapus
        res = review_engine.cleanup_downloaded_source(path)
        if res["deleted"]:
            mb = res["freed_bytes"] / (1024 * 1024)
            self.downloaded_path = ""
            self.plan = None                          # sumber sudah tidak ada: render ulang butuh unduhan baru
            self.btn_render.setEnabled(False)
            self.lbl_video.setText("Film hasil unduhan sudah dihapus untuk menghemat storage.")
            self.lbl_status.setText(self.lbl_status.text() + f"  🗑️ Film unduhan dihapus ({mb:,.0f} MB dibebaskan). "
                                    "Untuk render ulang, unduh lagi dari link.")
        elif res["error"]:
            self.lbl_warn.setText((self.lbl_warn.text() + "\n" if self.lbl_warn.text() else "") + res["error"])
