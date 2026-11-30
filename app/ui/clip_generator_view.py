from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMessageBox, QProgressBar, QPushButton, QScrollArea, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.core.hook_detector import HookDetector
from app.core.video_inspector import VideoInspector
from app.core.clip_limits import SHORT_MAX_SECONDS, excerpt_for_range, load_units
from app.core.render_pipeline import RenderWorkerThread
from app.ui.manual_cut_dialog import ManualCutDialog
from app.core.subtitle_renderer import SubtitleRenderer
from app.core.transcription import TranscriptionWorkerThread
from app.utils.cv_support import face_detection_status
from app.utils.logger import logger
from app.utils.output_paths import clips_in, recommended_dir
from app.utils.settings_manager import SettingsManager
from app.utils.storage_manager import StorageManager

COMBO_STYLE = "background-color: #121214; border: 1px solid #27272A; padding: 6px; border-radius: 6px; color: #F3F4F6;"
COL_SCORE = 4
COL_SUMMARY = 5
COL_STATUS = 6


class ClipGeneratorView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.current_video_path = None
        self.transcript_json_path = None
        self.detected_clips = []
        self.worker_thread = None
        self.render_thread = None
        self.last_out_dir = None
        self.setup_ui()

    # ------------------------------------------------------------------ UI
    # ------------------------------------------------------------------ B-roll: sumber & key
    def _broll_provider(self) -> str:
        return self.combo_broll.currentData() or "pexels"

    def _on_broll_provider(self, _=0):
        prov = self._broll_provider()
        SettingsManager.save_settings({"broll_provider": prov})
        folder = prov == "folder"
        self.edit_pexels.setVisible(not folder)
        self.btn_pexels_get.setVisible(not folder)
        self.btn_broll_folder.setVisible(folder)
        if folder:
            self.lbl_pexels.setText(("Folder: " + SettingsManager.get("broll_folder", "")) if SettingsManager.get("broll_folder", "")
                                    else "Pilih folder berisi video stok. Beri nama file/subfolder sesuai isi, mis. money_1.mp4, "
                                         "city_traffic.mp4, kantor/rapat.mp4.")
        else:
            self.edit_pexels.setPlaceholderText(f"API key {prov.capitalize()} (gratis)")
            self.edit_pexels.setText(str(SettingsManager.get(f"{prov}_api_key", "") or ""))
            self.lbl_pexels.setText("")

    def _save_broll_key(self):
        prov = self._broll_provider()
        if prov != "folder":
            SettingsManager.save_settings({f"{prov}_api_key": self.edit_pexels.text().strip()})

    def _open_key_page(self):
        from app.core.broll import PROVIDER_KEY_URL
        QDesktopServices.openUrl(QUrl(PROVIDER_KEY_URL.get(self._broll_provider(), "https://www.pexels.com/api/")))

    def _pick_broll_folder(self):
        start = SettingsManager.get("broll_folder", "") or ""
        folder = QFileDialog.getExistingDirectory(self, "Pilih folder video B-roll", start)
        if folder:
            SettingsManager.save_settings({"broll_folder": folder})
            self._on_broll_provider()

    def _test_pexels(self):
        prov = self._broll_provider()
        if prov == "folder":
            target = SettingsManager.get("broll_folder", "") or ""
        else:
            self._save_broll_key()
            target = self.edit_pexels.text().strip()
        if not target:
            self.lbl_pexels.setText("Isi dulu folder/API key-nya." if prov == "folder" else "Isi API key dulu (tombol 🔑 Ambil key gratis).")
            return
        from app.core.broll_worker import BrollKeyTestThread
        self.btn_pexels_test.setEnabled(False)
        self.lbl_pexels.setText("Menguji...")
        self._pexels_thread = BrollKeyTestThread(target, prov)
        self._pexels_thread.done.connect(self._on_pexels_tested)
        self._pexels_thread.start()

    def _on_pexels_tested(self, msg: str):
        self.btn_pexels_test.setEnabled(True)
        self.lbl_pexels.setText(msg)

    def setup_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        container = QWidget()
        container.setObjectName("PageContainer")
        container.setStyleSheet("#PageContainer { background: transparent; }")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        scroll.setWidget(container)
        outer.addWidget(scroll)

        lbl_title = QLabel("AI Clip Generator & Smart Crop Pembicara")
        lbl_title.setStyleSheet("font-size: 20px; font-weight: bold; color: #F3F4F6;")
        lbl_sub = QLabel("Transkripsi AI, deteksi hook viral, rendering 9:16 dengan subtitle dinamis per kata, "
                         "judul/deskripsi/hashtag AI, dan thumbnail otomatis.")
        lbl_sub.setStyleSheet("color: #9CA3AF; font-size: 13px;")
        lbl_sub.setWordWrap(True)

        header_box = QVBoxLayout()
        header_box.addWidget(lbl_title)
        header_box.addWidget(lbl_sub)
        layout.addLayout(header_box)

        status_card = QFrame()
        status_card.setProperty("class", "card-widget")
        status_layout = QVBoxLayout(status_card)

        self.lbl_info = QLabel("Status: Belum ada file video aktif yang dimuat.")
        self.lbl_info.setStyleSheet("color: #9CA3AF; font-size: 13px;")
        self.lbl_info.setWordWrap(True)
        status_layout.addWidget(self.lbl_info)

        self.lbl_storage = QLabel("")
        self.lbl_storage.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        self.lbl_storage.setWordWrap(True)
        status_layout.addWidget(self.lbl_storage)
        self.lbl_quality = QLabel("")
        self.lbl_quality.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        self.lbl_quality.setWordWrap(True)
        status_layout.addWidget(self.lbl_quality)

        options_layout = QHBoxLayout()

        model_box = QVBoxLayout()
        lbl_model = QLabel("Model Whisper:")
        lbl_model.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        self.combo_model = QComboBox()
        self.combo_model.addItems(["tiny", "base", "small", "medium", "large"])
        self.combo_model.setCurrentText("base")
        self.combo_model.setStyleSheet(COMBO_STYLE)
        model_box.addWidget(lbl_model)
        model_box.addWidget(self.combo_model)

        lang_box = QVBoxLayout()
        lbl_lang = QLabel("Bahasa Percakapan:")
        lbl_lang.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        self.combo_lang = QComboBox()
        self.combo_lang.addItems(["id (Indonesia)", "en (English)", "auto (Otomatis)"])
        self.combo_lang.setStyleSheet(COMBO_STYLE)
        lang_box.addWidget(lbl_lang)
        lang_box.addWidget(self.combo_lang)

        options_layout.addLayout(model_box)
        options_layout.addLayout(lang_box)
        status_layout.addLayout(options_layout)

        self.chk_face_track = QCheckBox("Aktifkan Smart Crop 9:16 (layout & bingkai otomatis sesuai jenis video)")
        self.chk_face_track.setChecked(True)
        self.chk_face_track.setStyleSheet("color: #F3F4F6; font-size: 13px; margin-top: 4px;")

        self.chk_burn_subtitle = QCheckBox("🔥 Subtitle Dinamis per Kata (gaya Hormozi)")
        self.chk_burn_subtitle.setChecked(True)
        self.chk_burn_subtitle.setStyleSheet("color: #84CC16; font-size: 13px; font-weight: bold; margin-top: 4px;")

        self.chk_hide_src_sub = QCheckBox("🙈 Sembunyikan subtitle bawaan video bila ada (terdeteksi otomatis, potong bagian bawah)")
        self.chk_hide_src_sub.setChecked(True)
        self.chk_hide_src_sub.setStyleSheet("color: #F3F4F6; font-size: 13px; margin-top: 4px;")

        self.chk_metadata = QCheckBox("🤖 Buat Judul, Deskripsi && Hashtag AI untuk setiap klip")
        self.chk_metadata.setChecked(True)
        self.chk_metadata.setStyleSheet("color: #F3F4F6; font-size: 13px; margin-top: 4px;")

        self.chk_thumbnail = QCheckBox("🖼️ Buat Thumbnail AI (frame terbaik + teks judul)")
        self.chk_thumbnail.setChecked(True)
        self.chk_thumbnail.setStyleSheet("color: #F3F4F6; font-size: 13px; margin-top: 4px;")

        self.chk_hook = QCheckBox("🎯 Teks hook di 3 detik pertama + buang jeda/kata pengisi di awal")
        self.chk_hook.setChecked(bool(SettingsManager.get("hook_overlay_enabled", True)))
        self.chk_hook.setToolTip("Kalimat pembuka klip ditampilkan besar di bagian atas layar selama ±3 detik, dan awal klip "
                                 "dipangkas dari hening/“eh”/“jadi” agar langsung masuk ke isi. Membantu penonton bertahan.")
        self.chk_hook.setStyleSheet("color: #F3F4F6; font-size: 13px; margin-top: 4px;")
        self.chk_hook.toggled.connect(lambda v: SettingsManager.save_settings(
            {"hook_overlay_enabled": bool(v), "trim_leading_filler": bool(v)}))

        self.chk_motion = QCheckBox("🎬 Gerak otomatis (zoom punch-in + ganti sudut)")
        self.chk_motion.setChecked(bool(SettingsManager.get("motion_enabled", True)))
        self.chk_motion.setToolTip("Klip tidak terasa statis: zoom halus di momen penting (angka, kata emosional, pertanyaan) dan "
                                   "bergantian shot lebar/dekat yang dipotong di jeda ucapan. Tidak dipakai pada layout split-screen.")
        self.chk_motion.setStyleSheet("color: #F3F4F6; font-size: 13px; margin-top: 4px;")
        self.chk_motion.toggled.connect(lambda v: SettingsManager.save_settings({"motion_enabled": bool(v)}))
        self.combo_motion = QComboBox()
        for label, key in (("Halus", "subtle"), ("Normal", "normal"), ("Dinamis", "dynamic")):
            self.combo_motion.addItem(label, key)
        self.combo_motion.setCurrentIndex(max(0, self.combo_motion.findData(SettingsManager.get("motion_style", "normal"))))
        self.combo_motion.setToolTip("Seberapa kuat zoom dan seberapa sering sudut berganti.")
        self.combo_motion.currentIndexChanged.connect(
            lambda _=0: SettingsManager.save_settings({"motion_style": self.combo_motion.currentData()}))
        self.combo_motion.setEnabled(self.chk_motion.isChecked())
        self.chk_motion.toggled.connect(self.combo_motion.setEnabled)
        motion_row = QHBoxLayout()
        motion_row.addWidget(self.chk_motion)
        motion_row.addWidget(self.combo_motion)
        motion_row.addStretch()

        self.chk_broll = QCheckBox("🎞 B-roll otomatis (cuplikan video sesuai topik)")
        self.chk_broll.setChecked(bool(SettingsManager.get("broll_enabled", False)))
        self.chk_broll.setToolTip("Menyelipkan 1-3 cuplikan video stok (±2,4 detik, penuh layar) saat pembicara menyebut hal yang "
                                  "bisa divisualkan (uang, kota, kantor, ...). Suara pembicara tetap jalan.")
        self.chk_broll.setStyleSheet("color: #F3F4F6; font-size: 13px; margin-top: 4px;")
        self.chk_broll.toggled.connect(lambda v: SettingsManager.save_settings({"broll_enabled": bool(v)}))
        self.combo_broll = QComboBox()
        for label, key in (("Pexels (key gratis)", "pexels"), ("Pixabay (key gratis)", "pixabay"),
                           ("Folder sendiri (tanpa key)", "folder")):
            self.combo_broll.addItem(label, key)
        self.combo_broll.setCurrentIndex(max(0, self.combo_broll.findData(SettingsManager.get("broll_provider", "pexels"))))
        self.combo_broll.setToolTip("Sumber video. Bila Pexels sedang tidak bisa daftar key, pakai Pixabay atau folder video Anda sendiri.")
        self.edit_pexels = QLineEdit()
        self.edit_pexels.setEchoMode(QLineEdit.Password)
        self.btn_pexels_get = QPushButton("🔑 Ambil key gratis")
        self.btn_pexels_get.setProperty("class", "secondary-btn")
        self.btn_pexels_get.clicked.connect(self._open_key_page)
        self.btn_broll_folder = QPushButton("📁 Pilih folder")
        self.btn_broll_folder.setProperty("class", "secondary-btn")
        self.btn_broll_folder.clicked.connect(self._pick_broll_folder)
        self.btn_pexels_test = QPushButton("Tes")
        self.btn_pexels_test.setProperty("class", "secondary-btn")
        self.lbl_pexels = QLabel("")
        self.lbl_pexels.setWordWrap(True)
        self.lbl_pexels.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        self.btn_pexels_test.clicked.connect(self._test_pexels)
        self.combo_broll.currentIndexChanged.connect(self._on_broll_provider)
        self.edit_pexels.editingFinished.connect(self._save_broll_key)
        broll_row = QHBoxLayout()
        broll_row.addWidget(self.chk_broll)
        broll_row.addWidget(self.combo_broll)
        broll_row.addWidget(self.edit_pexels, 1)
        broll_row.addWidget(self.btn_pexels_get)
        broll_row.addWidget(self.btn_broll_folder)
        broll_row.addWidget(self.btn_pexels_test)
        self._on_broll_provider()

        chk_grid = QGridLayout()
        chk_grid.setHorizontalSpacing(24)
        chk_grid.addWidget(self.chk_face_track, 0, 0)
        chk_grid.addWidget(self.chk_burn_subtitle, 0, 1)
        chk_grid.addWidget(self.chk_metadata, 1, 0)
        chk_grid.addWidget(self.chk_thumbnail, 1, 1)
        self.chk_hide_src_sub.toggled.connect(lambda _=False: self._update_quality_hint())
        chk_grid.addWidget(self.chk_hide_src_sub, 2, 0)
        chk_grid.addWidget(self.chk_hook, 3, 0, 1, 2)
        chk_grid.addLayout(motion_row, 4, 0, 1, 2)
        chk_grid.addLayout(broll_row, 5, 0, 1, 2)
        chk_grid.addWidget(self.lbl_pexels, 6, 0, 1, 2)
        layout_box = QHBoxLayout()
        lbl_layout = QLabel("Layout 9:16:")
        lbl_layout.setStyleSheet("color: #9CA3AF; font-size: 12px; margin-top: 4px;")
        self.combo_layout = QComboBox()
        self.combo_layout.setToolTip("Otomatis: mendeteksi jenis video per shot (1 orang/podcast, stream dengan facecam, "
                                     "rekaman layar tanpa wajah) lalu memilih tata letak 9:16 terbaik.")
        for label, key in (("🤖 Otomatis (deteksi jenis video)", "auto"), ("🎙 Ikuti pembicara", "speaker"),
                           ("🔲 Split-screen 2 orang", "split"), ("🙂 Satu wajah tetap", "face"), ("⬛ Tengah", "center")):
            self.combo_layout.addItem(label, key)
        idx = self.combo_layout.findData(SettingsManager.get("crop_mode", "auto"))
        self.combo_layout.setCurrentIndex(max(0, idx))
        self.combo_layout.currentIndexChanged.connect(
            lambda _=0: SettingsManager.save_settings({"crop_mode": self.combo_layout.currentData() or "auto"}))
        layout_box.addWidget(lbl_layout)
        layout_box.addWidget(self.combo_layout, stretch=1)
        chk_grid.addLayout(layout_box, 2, 1)
        status_layout.addLayout(chk_grid)

        # --- folder penyimpanan klip (per video, supaya hasil video berbeda tidak bercampur) ---
        out_lbl = QLabel("📁 Simpan klip di folder:")
        out_lbl.setStyleSheet("color: #9CA3AF; font-size: 12px; margin-top: 6px;")
        status_layout.addWidget(out_lbl)
        out_row = QHBoxLayout()
        self.txt_out_dir = QLineEdit()
        self.txt_out_dir.setPlaceholderText("Folder rekomendasi akan muncul setelah video dipilih")
        self.txt_out_dir.setStyleSheet("background-color: #121214; border: 1px solid #27272A; padding: 6px; "
                                       "border-radius: 6px; color: #F3F4F6;")
        btn_pick = QPushButton("📂 Pilih Folder...")
        btn_pick.setProperty("class", "secondary-btn")
        btn_pick.setCursor(Qt.PointingHandCursor)
        btn_pick.clicked.connect(self.pick_output_folder)
        btn_reco = QPushButton("↺ Rekomendasi")
        btn_reco.setProperty("class", "secondary-btn")
        btn_reco.setCursor(Qt.PointingHandCursor)
        btn_reco.setToolTip("Kembali ke folder rekomendasi: <folder output di Settings>/<nama video>")
        btn_reco.clicked.connect(self.reset_output_folder)
        out_row.addWidget(self.txt_out_dir, 1)
        out_row.addWidget(btn_pick)
        out_row.addWidget(btn_reco)
        status_layout.addLayout(out_row)

        face_ok, face_msg = face_detection_status()
        self.lbl_face_warning = QLabel("⚠️ " + face_msg)
        self.lbl_face_warning.setWordWrap(True)
        self.lbl_face_warning.setStyleSheet("color: #FBBF24; font-size: 12px;")
        self.lbl_face_warning.setVisible(not face_ok)
        status_layout.addWidget(self.lbl_face_warning)

        action_btns_layout = QHBoxLayout()

        self.btn_transcribe = QPushButton("🎤 1. Jalankan Transkripsi Whisper")
        self.btn_transcribe.setProperty("class", "secondary-btn")
        self.btn_transcribe.setCursor(Qt.PointingHandCursor)
        self.btn_transcribe.clicked.connect(self.start_transcription)

        self.btn_detect = QPushButton("⚡ 2. Analisis && Deteksi Klip Viral (AI)")
        self.btn_detect.setProperty("class", "primary-btn")
        self.btn_detect.setCursor(Qt.PointingHandCursor)
        self.btn_detect.clicked.connect(self.run_hook_detection)

        action_btns_layout.addWidget(self.btn_transcribe)
        action_btns_layout.addWidget(self.btn_detect)
        status_layout.addLayout(action_btns_layout)

        manual_row = QHBoxLayout()
        self.btn_manual_cut = QPushButton("✂️ Potong Manual...")
        self.btn_manual_cut.setProperty("class", "secondary-btn")
        self.btn_manual_cut.setToolTip(f"Tambah klip dengan waktu sendiri. Maksimal {SHORT_MAX_SECONDS:.1f} detik per klip; "
                                       "rentang lebih panjang bisa dibagi otomatis.")
        self.btn_manual_cut.setCursor(Qt.PointingHandCursor)
        self.btn_manual_cut.clicked.connect(self.add_manual_clip)
        self.btn_edit_clip = QPushButton("✏️ Ubah Waktu Klip Terpilih")
        self.btn_edit_clip.setProperty("class", "secondary-btn")
        self.btn_edit_clip.setCursor(Qt.PointingHandCursor)
        self.btn_edit_clip.clicked.connect(self.edit_selected_clip)
        self.btn_delete_clip = QPushButton("🗑 Hapus Klip Terpilih")
        self.btn_delete_clip.setProperty("class", "secondary-btn")
        self.btn_delete_clip.setCursor(Qt.PointingHandCursor)
        self.btn_delete_clip.clicked.connect(self.delete_selected_clip)
        for b in (self.btn_manual_cut, self.btn_edit_clip, self.btn_delete_clip):
            manual_row.addWidget(b)
        manual_row.addStretch()
        status_layout.addLayout(manual_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.hide()
        self.progress_bar.setStyleSheet("""
            QProgressBar { background-color: #121214; border: 1px solid #27272A; border-radius: 6px; height: 10px; }
            QProgressBar::chunk { background-color: #84CC16; border-radius: 5px; }
        """)
        status_layout.addWidget(self.progress_bar)
        self.lbl_whisper_detail = QLabel("")
        self.lbl_whisper_detail.setWordWrap(True)
        self.lbl_whisper_detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lbl_whisper_detail.setStyleSheet("color: #9CA3AF; font-size: 12px; padding: 6px 8px; background: #111418; "
                                              "border: 1px solid #1F2937; border-radius: 6px;")
        self.lbl_whisper_detail.hide()
        status_layout.addWidget(self.lbl_whisper_detail)
        self.btn_cancel_transcribe = QPushButton("⏹ Batalkan Transkripsi")
        self.btn_cancel_transcribe.setProperty("class", "secondary-btn")
        self.btn_cancel_transcribe.setCursor(Qt.PointingHandCursor)
        self.btn_cancel_transcribe.clicked.connect(self.cancel_transcription)
        self.btn_cancel_transcribe.hide()
        status_layout.addWidget(self.btn_cancel_transcribe)

        layout.addWidget(status_card)

        table_card = QFrame()
        table_card.setProperty("class", "card-widget")
        table_layout = QVBoxLayout(table_card)

        lbl_table_title = QLabel("Klip Berpotensi Viral (diurutkan dari skor tertinggi). Skor = estimasi dari analisis transkrip, bukan jaminan viral:")
        lbl_table_title.setWordWrap(True)
        lbl_table_title.setStyleSheet("font-weight: bold; color: #F3F4F6;")

        self.table_clips = QTableWidget()
        self.table_clips.setColumnCount(7)
        self.table_clips.setHorizontalHeaderLabels(["Rank", "Mulai", "Selesai", "Durasi", "Skor Viral", "Ringkasan Teks / Hook", "Judul AI / Status"])
        self.table_clips.horizontalHeader().setSectionResizeMode(COL_SUMMARY, QHeaderView.Stretch)
        self.table_clips.horizontalHeader().setSectionResizeMode(COL_STATUS, QHeaderView.Stretch)
        self.table_clips.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table_clips.setSelectionBehavior(QTableWidget.SelectRows)
        self.table_clips.setStyleSheet("""
            QTableWidget {
                background-color: #121214; border: 1px solid #27272A; border-radius: 6px; color: #F3F4F6; gridline-color: #27272A;
            }
            QHeaderView::section {
                background-color: #1F1F23; color: #F3F4F6; padding: 6px; border: none; font-weight: bold;
            }
        """)

        self.table_clips.setMinimumHeight(220)
        table_layout.addWidget(lbl_table_title)
        table_layout.addWidget(self.table_clips)
        layout.addWidget(table_card, stretch=1)

        render_card = QFrame()
        render_card.setProperty("class", "card-widget")
        render_layout = QVBoxLayout(render_card)

        self.render_progress = QProgressBar()
        self.render_progress.setRange(0, 1)
        self.render_progress.setValue(0)
        self.render_progress.setFormat("%v / %m klip")
        self.render_progress.setAlignment(Qt.AlignCenter)
        self.render_progress.hide()
        self.render_progress.setStyleSheet("""
            QProgressBar { background-color: #09090B; border: 1px solid #27272A; border-radius: 6px; height: 18px; color: #F3F4F6; }
            QProgressBar::chunk { background-color: #84CC16; border-radius: 5px; }
        """)
        self.lbl_render_status = QLabel("")
        self.lbl_render_status.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        self.lbl_render_status.setWordWrap(True)
        render_layout.addWidget(self.render_progress)
        render_layout.addWidget(self.lbl_render_status)

        btn_row = QHBoxLayout()
        self.btn_open_output = QPushButton("📂 Buka Folder Output")
        self.btn_open_output.setProperty("class", "secondary-btn")
        self.btn_open_output.setCursor(Qt.PointingHandCursor)
        self.btn_open_output.clicked.connect(self.open_output_folder)
        self.btn_open_output.hide()

        self.btn_cancel = QPushButton("⏹ Batalkan Render")
        self.btn_cancel.setProperty("class", "secondary-btn")
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.cancel_render)
        self.btn_cancel.hide()

        self.btn_render_all = QPushButton("📦 Render Semua Klip (9:16 + Subtitle + AI Metadata + Thumbnail)")
        self.btn_render_all.setProperty("class", "primary-btn")
        self.btn_render_all.setCursor(Qt.PointingHandCursor)
        self.btn_render_all.setEnabled(False)
        self.btn_render_all.clicked.connect(self.render_all_clips)

        btn_row.addWidget(self.btn_open_output)
        btn_row.addStretch()
        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_render_all)
        render_layout.addLayout(btn_row)
        layout.addWidget(render_card)

    # ------------------------------------------------------------------ sumber aktif
    def set_active_sources(self, video_path: str, transcript_path: str = None):
        self.current_video_path = video_path
        if not transcript_path:
            transcript_path = str(Path(video_path).parent / "transcripts" / f"{Path(video_path).stem}_transcript.json")
        self.transcript_json_path = transcript_path

        has_json = Path(self.transcript_json_path).exists()
        if not has_json:
            json_status = "⚠️ Transkrip Belum Dibuat (Lakukan Transkripsi Dulu)"
        elif SubtitleRenderer.transcript_has_word_timestamps(self.transcript_json_path):
            json_status = "✅ Transkrip Tersedia (timestamp per kata siap untuk subtitle dinamis)"
        else:
            json_status = ("⚠️ Transkrip lama tanpa timestamp per kata (subtitle memakai estimasi waktu). "
                           "Jalankan transkripsi ulang agar subtitle dinamis tepat per kata")

        self.lbl_info.setText(f"Video: {Path(video_path).name} | Status: {json_status}")
        self.lbl_info.setStyleSheet("color: #F3F4F6; font-weight: bold;")
        self._update_storage_hint()
        self.btn_render_all.setEnabled(False)
        self.reset_output_folder()

        if has_json:
            self.run_hook_detection(silent=True)

    # ------------------------------------------------------------------ folder output
    def reset_output_folder(self):
        """Isi kolom folder dengan rekomendasi: <folder Settings>/<nama video>."""
        if self.current_video_path:
            self.txt_out_dir.setText(str(recommended_dir(self.current_video_path)))
        else:
            self.txt_out_dir.clear()

    def pick_output_folder(self):
        start = self.txt_out_dir.text().strip() or SettingsManager.get_output_dir()
        while start and not Path(start).exists() and Path(start).parent != Path(start):
            start = str(Path(start).parent)
        chosen = QFileDialog.getExistingDirectory(self, "Pilih Folder Penyimpanan Klip", start)
        if chosen:
            self.txt_out_dir.setText(chosen)

    def show_cleaned_notice(self, video_name: str = ""):
        """Dipanggil saat aplikasi dibuka kembali dan video mentah hasil unduhan sudah dibersihkan otomatis."""
        label = f" ({video_name})" if video_name else ""
        self.lbl_info.setText(f"🧹 Video mentah hasil unduhan{label} sudah dihapus otomatis untuk menghemat penyimpanan. "
                              "Klip hasil render aman di folder output. Impor video baru untuk memulai project berikutnya.")
        self.lbl_info.setStyleSheet("color: #9CA3AF; font-size: 13px;")

    def _update_quality_hint(self):
        """Tampilkan resolusi sumber & perkiraan kualitas crop 9:16 (sumber beresolusi rendah = hasil buram)."""
        if not self.current_video_path or not Path(self.current_video_path).exists():
            self.lbl_quality.setText("")
            return
        try:
            from app.core.source_quality import quality_report
            from app.core.video_inspector import VideoInspector
            vi = VideoInspector.inspect(self.current_video_path)
            trim = SettingsManager.get("source_subtitle_trim_percent", 16) if self.chk_hide_src_sub.isChecked() else 0
            rep = quality_report(vi.get("width", 0), vi.get("height", 0), trim)
        except Exception:
            self.lbl_quality.setText("")
            return
        icon = {"ok": "📐", "soft": "⚠️", "bad": "❌"}.get(rep["level"], "📐")
        color = {"ok": "#9CA3AF", "soft": "#FBBF24", "bad": "#F87171"}.get(rep["level"], "#9CA3AF")
        self.lbl_quality.setText(f"{icon} {rep['message']}")
        self.lbl_quality.setStyleSheet(f"color: {color}; font-size: 12px;")

    def _update_storage_hint(self):
        self._update_quality_hint()
        if not self.current_video_path:
            self.lbl_storage.setText("")
            return
        auto = SettingsManager.get("auto_cleanup_raw", True)
        if StorageManager.is_app_downloaded(self.current_video_path):
            if auto:
                self.lbl_storage.setText("🧹 Video hasil unduhan ini akan dihapus otomatis setelah semua klip selesai dirender "
                                         "(ubah di menu Settings → Smart Storage).")
            else:
                self.lbl_storage.setText("ℹ️ Auto-hapus video mentah sedang nonaktif (Settings → Smart Storage).")
        else:
            self.lbl_storage.setText("ℹ️ Ini video lokal milik Anda — tidak akan pernah dihapus otomatis.")

    # ------------------------------------------------------------------ transkripsi & deteksi
    def start_transcription(self):
        if not self.current_video_path or not Path(self.current_video_path).exists():
            QMessageBox.warning(self, "Peringatan", "Belum ada file video aktif yang dipilih!")
            return

        model_size = self.combo_model.currentText()
        lang_code = self.combo_lang.currentText().split(" ")[0]

        out_json_dir = Path(self.current_video_path).parent / "transcripts"
        out_json_dir.mkdir(exist_ok=True)
        out_json_file = out_json_dir / f"{Path(self.current_video_path).stem}_transcript.json"

        self.btn_transcribe.setEnabled(False)
        self.progress_bar.show()
        self.lbl_whisper_detail.setText("Menyiapkan transkripsi...")
        self.lbl_whisper_detail.show()
        self.btn_cancel_transcribe.setEnabled(True)
        self.btn_cancel_transcribe.show()
        self.lbl_info.setText(f"⏳ Transkripsi Whisper ({model_size}) dimulai. Lihat rincian di bawah bilah loading.")

        self.worker_thread = TranscriptionWorkerThread(
            video_path=self.current_video_path,
            model_size=model_size,
            language=lang_code,
            output_json_path=str(out_json_file)
        )
        self.worker_thread.progress_signal.connect(self.lbl_info.setText)
        self.worker_thread.detail_signal.connect(self.lbl_whisper_detail.setText)
        self.worker_thread.finished_signal.connect(self.on_transcription_finished)
        self.worker_thread.start()

    def cancel_transcription(self):
        t = getattr(self, "worker_thread", None)
        if t is not None and t.isRunning():
            t.request_cancel()
            self.btn_cancel_transcribe.setEnabled(False)
            self.lbl_info.setText("⏹ Membatalkan transkripsi...")

    def on_transcription_finished(self, success: bool, result_or_error):
        self.btn_transcribe.setEnabled(True)
        self.progress_bar.hide()
        self.lbl_whisper_detail.hide()
        self.btn_cancel_transcribe.hide()
        if not success and "Dibatalkan" in str(result_or_error):
            self.lbl_info.setText("⏹ Transkripsi dibatalkan.")
            return
        if success:
            out_json_file = Path(self.current_video_path).parent / "transcripts" / f"{Path(self.current_video_path).stem}_transcript.json"
            self.transcript_json_path = str(out_json_file)
            self.lbl_info.setText("✅ Transkripsi Selesai! Timestamp per kata siap untuk subtitle dinamis.")
            QMessageBox.information(self, "Transkripsi Sukses", "Berhasil mentranskripsi video! Klip viral akan dianalisis sekarang.")
            self.run_hook_detection(silent=False)
        else:
            self.lbl_info.setText(f"❌ Transkripsi Gagal: {result_or_error}")
            QMessageBox.critical(self, "Whisper Error", f"Gagal melakukan transkripsi:\n{result_or_error}")

    def run_hook_detection(self, silent: bool = False):
        if not self.transcript_json_path or not Path(self.transcript_json_path).exists():
            if not silent:
                QMessageBox.warning(self, "Peringatan", "File transkrip JSON belum ada! Jalankan transkripsi terlebih dahulu.")
            return

        try:
            s = SettingsManager.load_settings()
            min_score = float(s.get("viral_min_score", 65))
            self.detected_clips = HookDetector.detect_hooks(
                self.transcript_json_path,
                min_duration=float(s.get("viral_min_duration", 25)),
                max_duration=float(s.get("viral_max_duration", 60)),
                min_score=min_score,
                max_clips=int(s.get("viral_max_clips", 10)),
            )
            self.populate_table()
            video_ok = bool(self.current_video_path and Path(self.current_video_path).exists())
            if self.detected_clips:
                self.btn_render_all.setEnabled(video_ok)
                low = self.detected_clips[0].get("low_confidence")
                if not silent:
                    if low:
                        QMessageBox.warning(
                            self, "Tidak ada klip yang meyakinkan",
                            f"Tidak ada klip dengan skor viral ≥ {min_score:.0f}. Ditampilkan {len(self.detected_clips)} "
                            "klip terbaik yang ada, tetapi potensinya tergolong rendah-sedang.")
                    else:
                        best = self.detected_clips[0]["score"]
                        QMessageBox.information(
                            self, "Berhasil",
                            f"Ditemukan {len(self.detected_clips)} klip berpotensi viral (skor ≥ {min_score:.0f}). "
                            f"Skor tertinggi: {best}/100.\n\nSkor adalah estimasi dari isi transkrip, bukan jaminan viral.")
            else:
                self.btn_render_all.setEnabled(False)
                if not silent:
                    QMessageBox.warning(self, "Info", "Tidak ada klip yang memenuhi kriteria (transkrip terlalu pendek?).")
        except Exception as e:
            logger.error(f"Error hook detection: {e}")
            if not silent:
                QMessageBox.critical(self, "Error", f"Gagal mendeteksi hook:\n{e}")

    def populate_table(self):
        self.table_clips.setRowCount(len(self.detected_clips))
        for row, clip in enumerate(self.detected_clips):
            self.table_clips.setItem(row, 0, QTableWidgetItem(str(clip["id"])))
            self.table_clips.setItem(row, 1, QTableWidgetItem(f"{clip['start']:.2f}s"))
            self.table_clips.setItem(row, 2, QTableWidgetItem(f"{clip['end']:.2f}s"))
            self.table_clips.setItem(row, 3, QTableWidgetItem(f"{clip['duration']:.1f}s"))
            if clip.get("score") is None:
                score_item = QTableWidgetItem("✂️ Manual")
                score_item.setToolTip("Klip dibuat manual (tanpa skor viral).")
            else:
                score = int(clip.get("score", 0))
                score_item = QTableWidgetItem(f"{score}/100  {HookDetector.score_label(score)}")
                comp = clip.get("components", {})
                score_item.setToolTip(
                    "Alasan: " + (", ".join(clip.get("reasons", [])) or "-") + "\n"
                    + "Rincian: " + ", ".join(f"{k} {v}" for k, v in comp.items()))
            self.table_clips.setItem(row, COL_SCORE, score_item)
            self.table_clips.setItem(row, COL_SUMMARY, QTableWidgetItem(clip["summary"]))
            self.table_clips.setItem(row, COL_STATUS, QTableWidgetItem("—"))

    # ------------------------------------------------------------------ potong manual
    def _video_duration(self):
        try:
            if self.current_video_path and Path(self.current_video_path).exists():
                return float(VideoInspector.inspect(self.current_video_path).get("duration") or 0) or None
        except Exception as e:
            logger.warning(f"Durasi video tidak terbaca: {e}")
        return None

    def _selected_row(self):
        rows = self.table_clips.selectionModel().selectedRows() if self.table_clips.selectionModel() else []
        return rows[0].row() if rows else -1

    def _new_clip(self, clip_id: int, start: float, end: float, units, part: str = "") -> dict:
        text = excerpt_for_range(units, start, end) or "(klip manual)"
        return {"id": clip_id, "start": round(start, 2), "end": round(end, 2), "duration": round(end - start, 2),
                "summary": (part + text).strip(), "score": None, "reasons": ["klip manual"], "components": {},
                "manual": True, "low_confidence": False}

    def _after_clips_changed(self):
        self.populate_table()
        video_ok = bool(self.current_video_path and Path(self.current_video_path).exists())
        self.btn_render_all.setEnabled(video_ok and bool(self.detected_clips))

    def _apply_ranges(self, ranges, replace_row: int = -1):
        units = load_units(self.transcript_json_path)
        next_id = max([c["id"] for c in self.detected_clips] + [0]) + 1
        made = []
        for i, (a, b) in enumerate(ranges, 1):
            part = f"[Part {i}/{len(ranges)}] " if len(ranges) > 1 else ""
            made.append(self._new_clip(next_id + i - 1, a, b, units, part))
        if replace_row >= 0:
            made[0]["id"] = self.detected_clips[replace_row]["id"]          # klip yang diubah tetap bernomor sama
            for k, c in enumerate(made[1:], 1):
                c["id"] = next_id + k - 1
            self.detected_clips[replace_row:replace_row + 1] = made
        else:
            self.detected_clips.extend(made)
        self._after_clips_changed()

    def add_manual_clip(self):
        if not self.current_video_path:
            QMessageBox.warning(self, "Peringatan", "Pilih/impor video dulu.")
            return
        dlg = ManualCutDialog(self, load_units(self.transcript_json_path), self._video_duration(),
                              auto_split=bool(SettingsManager.get("viral_auto_split", True)))
        if dlg.exec() and dlg.ranges():
            self._apply_ranges(dlg.ranges())

    def edit_selected_clip(self):
        row = self._selected_row()
        if not (0 <= row < len(self.detected_clips)):
            QMessageBox.information(self, "Ubah Waktu Klip", "Pilih dulu satu baris klip di tabel.")
            return
        c = self.detected_clips[row]
        dlg = ManualCutDialog(self, load_units(self.transcript_json_path), self._video_duration(), c["start"], c["end"],
                              title=f"✏️ Ubah Waktu Klip #{c['id']}", auto_split=bool(SettingsManager.get("viral_auto_split", True)))
        if dlg.exec() and dlg.ranges():
            self._apply_ranges(dlg.ranges(), replace_row=row)

    def delete_selected_clip(self):
        row = self._selected_row()
        if 0 <= row < len(self.detected_clips):
            del self.detected_clips[row]
            self._after_clips_changed()

    # ------------------------------------------------------------------ render
    def _set_busy(self, busy: bool):
        self.btn_render_all.setEnabled(not busy and bool(self.detected_clips))
        self.btn_transcribe.setEnabled(not busy)
        self.btn_detect.setEnabled(not busy)
        for b in (self.btn_manual_cut, self.btn_edit_clip, self.btn_delete_clip):
            b.setEnabled(not busy)
        self.btn_cancel.setVisible(busy)
        self.btn_cancel.setEnabled(busy)
        self.render_progress.setVisible(busy or self.render_progress.value() > 0)

    def render_all_clips(self):
        if not self.current_video_path or not Path(self.current_video_path).exists():
            QMessageBox.warning(self, "Peringatan", "File video sumber tidak ditemukan. Jika sebelumnya dihapus otomatis, impor ulang videonya.")
            return
        if not self.detected_clips:
            QMessageBox.warning(self, "Peringatan", "Tidak ada klip untuk dirender!")
            return

        chosen = self.txt_out_dir.text().strip()
        out_dir = Path(chosen) if chosen else recommended_dir(self.current_video_path)
        existing = clips_in(out_dir)
        if existing:
            answer = QMessageBox.question(
                self, "Folder sudah berisi klip",
                f"Folder ini sudah berisi {len(existing)} klip:\n{out_dir}\n\n"
                "Klip dengan nomor & waktu yang sama akan ditimpa, dan hasil dari video lain bisa bercampur.\n"
                "Lanjut render ke folder ini?\n\n(Pilih 'No' lalu ganti folder di kolom \"Simpan klip di folder\".)",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            QMessageBox.critical(self, "Folder tidak bisa dibuat", f"Tidak bisa membuat folder:\n{out_dir}\n\n{e}")
            return
        self.txt_out_dir.setText(str(out_dir))
        self.last_out_dir = str(out_dir)

        for row in range(self.table_clips.rowCount()):
            self.table_clips.item(row, COL_STATUS).setText("⏳ Menunggu...")
        self.render_progress.setRange(0, len(self.detected_clips))
        self.render_progress.setValue(0)
        self.btn_open_output.hide()
        self._set_busy(True)

        self.render_thread = RenderWorkerThread(
            video_path=self.current_video_path,
            transcript_json_path=self.transcript_json_path,
            clips=list(self.detected_clips),
            out_dir=str(out_dir),
            use_face_track=self.chk_face_track.isChecked(),
            burn_subtitle=self.chk_burn_subtitle.isChecked(),
            make_metadata=self.chk_metadata.isChecked(),
            make_thumbnail=self.chk_thumbnail.isChecked(),
            hide_source_subtitle=self.chk_hide_src_sub.isChecked(),
        )
        self.render_thread.progress_signal.connect(self.on_render_progress)
        self.render_thread.clip_done_signal.connect(self.on_clip_done)
        self.render_thread.finished_signal.connect(self.on_render_finished)
        self.render_thread.start()

    def cancel_render(self):
        if self.render_thread and self.render_thread.isRunning():
            self.render_thread.request_cancel()
            self.btn_cancel.setEnabled(False)
            self.lbl_render_status.setText("⏹ Membatalkan setelah klip yang sedang diproses selesai...")

    def on_render_progress(self, done: int, total: int, message: str):
        self.render_progress.setRange(0, max(1, total))
        self.render_progress.setValue(min(done, total))
        self.lbl_render_status.setText(message)
        if done < total and message.startswith("Klip") and not message.endswith("selesai."):
            row = done
            if 0 <= row < self.table_clips.rowCount():
                self.table_clips.item(row, COL_STATUS).setText("⚙️ " + message.split(": ", 1)[-1])

    def on_clip_done(self, clip_id: int, info: dict):
        for row, clip in enumerate(self.detected_clips):
            if clip["id"] == clip_id:
                title = info.get("title") or "Klip dirender"
                self.table_clips.item(row, COL_STATUS).setText(f"✅ {title}")
                break

    def on_render_finished(self, success: bool, summary: dict):
        self._set_busy(False)
        self.render_progress.setValue(self.render_progress.maximum() if success else self.render_progress.value())
        self.btn_open_output.show()

        for row, clip in enumerate(self.detected_clips):
            item = self.table_clips.item(row, COL_STATUS)
            if item and (item.text().startswith("⏳") or item.text().startswith("⚙️")):
                item.setText("❌ Gagal" if clip["id"] in summary["failed"] else "— (tidak diproses)")

        cleanup = summary.get("cleanup", {})
        lines = []
        if summary["cancelled"]:
            lines.append(f"Render dibatalkan. {summary['success']} klip sempat selesai.")
        else:
            lines.append(f"Berhasil merender {summary['success']} dari {summary['total']} klip vertikal (9:16) dengan subtitle dinamis.")
        if summary["failed"]:
            lines.append(f"Klip gagal: {', '.join(str(i) for i in summary['failed'])} (lihat logs/app.log).")
        lines.append(f"\nDisimpan di folder: {summary['out_dir']}")
        if cleanup.get("deleted"):
            lines.append(f"\n🧹 Video mentah dihapus otomatis — ruang dibebaskan: {StorageManager.format_size(cleanup['freed'])}")
            self.btn_render_all.setEnabled(False)
            self.lbl_info.setText("🧹 Video mentah sudah dihapus otomatis (hemat penyimpanan). Klip tersimpan di folder output.")
            self.lbl_info.setStyleSheet("color: #9CA3AF; font-size: 13px;")
            self.lbl_storage.setText("")
        elif cleanup.get("reason"):
            lines.append(f"\nℹ️ {cleanup['reason']}")
        if summary["warnings"]:
            lines.append("\n⚠️ Catatan:\n- " + "\n- ".join(summary["warnings"][:5]))

        self.lbl_render_status.setText("Selesai." if success else "Selesai dengan catatan.")
        box = QMessageBox.information if success else QMessageBox.warning
        box(self, "Rendering Selesai", "\n".join(lines))

    def open_output_folder(self):
        if self.last_out_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.last_out_dir))
