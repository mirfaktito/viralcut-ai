from pathlib import Path
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFileDialog, QFrame, QMessageBox, QLineEdit, QProgressBar, QTabWidget
)
from PySide6.QtCore import Signal, Qt
from app.core.video_inspector import VideoInspector
from app.core.url_downloader import UrlDownloaderThread
from app.database.repository import ProjectRepository, VideoRepository
from app.core.source_credit import guess_source_from_filename, normalize_source_url
from app.utils.settings_manager import SettingsManager

class ImportView(QWidget):
    video_imported = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.selected_file_path = None
        self.video_info = None
        self.download_thread = None
        self.from_download = False                 # True bila file terpilih berasal dari unduhan link
        self.source_info = {"url": "", "title": "", "channel": ""}
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        lbl_title = QLabel("Impor Video Baru (File Lokal atau Link YouTube)")
        lbl_title.setStyleSheet("font-size: 20px; font-weight: bold; color: #F3F4F6;")
        layout.addWidget(lbl_title)

        name_box = QHBoxLayout()
        lbl_proj = QLabel("Nama Project:")
        lbl_proj.setStyleSheet("color: #F3F4F6; font-size: 13px;")
        self.txt_proj_name = QLineEdit("Project Klip Viral")
        self.txt_proj_name.setStyleSheet("background-color: #121214; border: 1px solid #27272A; padding: 6px; border-radius: 6px; color: #F3F4F6;")
        name_box.addWidget(lbl_proj)
        name_box.addWidget(self.txt_proj_name)
        layout.addLayout(name_box)

        # Tab Widget untuk memilih antara File Lokal atau URL YouTube
        self.tab_widget = QTabWidget()
        self.tab_widget.setStyleSheet("""
            QTabWidget::pane { border: 1px solid #27272A; background: #121214; border-radius: 6px; }
            QTabBar::tab { background: #1F1F23; color: #9CA3AF; padding: 8px 16px; border-top-left-radius: 6px; border-top-right-radius: 6px; }
            QTabBar::tab:selected { background: #27272A; color: #84CC16; font-weight: bold; }
        """)

        # Tab 1: File Lokal
        tab_local = QWidget()
        local_layout = QVBoxLayout(tab_local)
        local_layout.setAlignment(Qt.AlignCenter)
        
        self.lbl_file = QLabel("Pilih file video MP4 / MKV dari komputer Anda")
        self.lbl_file.setStyleSheet("color: #9CA3AF; font-size: 14px;")
        btn_browse = QPushButton("📁 Pilih Video Lokal")
        btn_browse.setProperty("class", "secondary-btn")
        btn_browse.setCursor(Qt.PointingHandCursor)
        btn_browse.clicked.connect(self.browse_file)

        local_layout.addWidget(self.lbl_file, alignment=Qt.AlignCenter)
        local_layout.addSpacing(10)
        local_layout.addWidget(btn_browse, alignment=Qt.AlignCenter)
        local_layout.addSpacing(14)
        lbl_src = QLabel("Link video asli (opsional) — otomatis dicantumkan di deskripsi saat publish:")
        lbl_src.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        self.txt_local_source = QLineEdit()
        self.txt_local_source.setPlaceholderText("https://www.youtube.com/watch?v=... (kosongkan jika video milik sendiri)")
        self.txt_local_source.setStyleSheet("background-color: #09090B; border: 1px solid #27272A; padding: 8px; border-radius: 6px; color: #F3F4F6;")
        local_layout.addWidget(lbl_src, alignment=Qt.AlignCenter)
        local_layout.addWidget(self.txt_local_source)
        self.tab_widget.addTab(tab_local, "📁 File Lokal")

        # Tab 2: YouTube / URL Downloader (Tahap 13)
        tab_url = QWidget()
        url_layout = QVBoxLayout(tab_url)
        url_layout.setContentsMargins(20, 20, 20, 20)

        lbl_url_info = QLabel("🔗 Masukkan Link YouTube atau Link Video Apa Pun:")
        lbl_url_info.setStyleSheet("color: #F3F4F6; font-weight: bold; font-size: 13px;")
        
        self.txt_url = QLineEdit()
        self.txt_url.setPlaceholderText("https://www.youtube.com/watch?v=...")
        self.txt_url.setStyleSheet("background-color: #09090B; border: 1px solid #27272A; padding: 8px; border-radius: 6px; color: #F3F4F6;")

        self.btn_download = QPushButton("⬇️ Unduh && Proses Video dari Link")
        self.btn_download.setProperty("class", "primary-btn")
        self.btn_download.setCursor(Qt.PointingHandCursor)
        self.btn_download.clicked.connect(self.download_from_url)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.hide()
        self.progress_bar.setStyleSheet("""
            QProgressBar { background-color: #09090B; border: 1px solid #27272A; border-radius: 6px; height: 8px; }
            QProgressBar::chunk { background-color: #84CC16; border-radius: 4px; }
        """)

        url_layout.addWidget(lbl_url_info)
        url_layout.addWidget(self.txt_url)
        url_layout.addSpacing(10)
        url_layout.addWidget(self.btn_download)
        url_layout.addWidget(self.progress_bar)
        url_layout.addStretch()

        self.tab_widget.addTab(tab_url, "🔗 Link YouTube / URL")
        layout.addWidget(self.tab_widget)

        self.details_card = QFrame()
        self.details_card.setProperty("class", "card-widget")
        self.details_layout = QVBoxLayout(self.details_card)
        self.lbl_details = QLabel("Metadata video akan muncul di sini setelah file dipilih atau diunduh.")
        self.lbl_details.setStyleSheet("color: #9CA3AF; font-size: 13px;")
        self.details_layout.addWidget(self.lbl_details)
        layout.addWidget(self.details_card)

        submit_layout = QHBoxLayout()
        self.btn_submit = QPushButton("⚡ Simpan && Lanjutkan ke AI Clip Generator")
        self.btn_submit.setProperty("class", "primary-btn")
        self.btn_submit.setCursor(Qt.PointingHandCursor)
        self.btn_submit.setEnabled(False)
        self.btn_submit.clicked.connect(self.save_and_continue)
        submit_layout.addStretch()
        submit_layout.addWidget(self.btn_submit)
        layout.addLayout(submit_layout)
        layout.addStretch()

    def browse_file(self):
        file_path, _ = QFileDialog.getOpenFileName(self, "Pilih Video", "", "Video Files (*.mp4 *.mkv *.mov *.avi)")
        if file_path:
            self.selected_file_path = file_path
            self.from_download = False
            self.lbl_file.setText(f"File Terpilih: {Path(file_path).name}")
            if not self.txt_local_source.text().strip():
                guess = guess_source_from_filename(file_path)      # mis. file unduhan YouTube lama: ...._<ID11>.mp4
                if guess.get("url"):
                    self.txt_local_source.setText(guess["url"])
            try:
                self.video_info = VideoInspector.inspect(file_path)
                dur = self.video_info['duration']
                w = self.video_info['width']
                h = self.video_info['height']
                self.lbl_details.setText(f"Resolusi: {w}x{h} | Durasi: {dur:.1f}s ({dur/60:.1f} menit)")
                self.btn_submit.setEnabled(True)
            except Exception as e:
                QMessageBox.critical(self, "Error Inspection", f"Gagal membaca video: {e}")

    def download_from_url(self):
        url = self.txt_url.text().strip()
        if not url:
            QMessageBox.warning(self, "Peringatan", "Masukkan link video YouTube / URL terlebih dahulu!")
            return

        self.progress_bar.show()
        self.btn_download.setEnabled(False)
        self.download_thread = UrlDownloaderThread(url)
        self.download_thread.progress_signal.connect(lambda msg: self.lbl_details.setText(msg))
        self.download_thread.finished_signal.connect(self.on_download_finished)
        self.download_thread.start()

    def on_download_finished(self, success: bool, result_path_or_error):
        self.progress_bar.hide()
        self.btn_download.setEnabled(True)
        if success:
            file_path = result_path_or_error
            self.selected_file_path = file_path
            self.from_download = True
            self.source_info = dict(getattr(self.download_thread, "source_info", None) or
                                    {"url": normalize_source_url(self.txt_url.text()), "title": "", "channel": ""})
            try:
                self.video_info = VideoInspector.inspect(file_path)
                dur = self.video_info['duration']
                w = self.video_info['width']
                h = self.video_info['height']
                self.lbl_details.setText(f"✅ Berhasil Unduh! File: {Path(file_path).name} | Resolusi: {w}x{h} | Durasi: {dur:.1f}s")
                self.btn_submit.setEnabled(True)
                src_tip = (f"\n\n🔗 Link sumber akan dicantumkan otomatis di deskripsi publish:\n{self.source_info['url']}"
                           if self.source_info.get("url") else "")
                from app.core.source_quality import quality_report
                rep = quality_report(w, h, SettingsManager.get("source_subtitle_trim_percent", 16))
                q_tip = (f"\n\n⚠️ {rep['message']}" if rep["level"] in ("soft", "bad") else "")
                tip = src_tip + q_tip + ("\n\n🧹 Video mentah ini akan dihapus otomatis setelah semua klip selesai dirender."
                       if SettingsManager.get("auto_cleanup_raw", True) else "")
                QMessageBox.information(self, "Unduhan Selesai", f"Video berhasil diunduh dari link:\n{file_path}{tip}")
            except Exception as e:
                QMessageBox.critical(self, "Error", f"Gagal memeriksa video hasil unduhan: {e}")
        else:
            QMessageBox.critical(self, "Download Gagal", f"Gagal mengunduh video dari URL:\n{result_path_or_error}")

    def save_and_continue(self):
        if not self.selected_file_path or not self.video_info:
            return
        proj_name = self.txt_proj_name.text().strip() or "Project Klip Viral"
        if self.from_download:
            src = self.source_info
        else:   # file lokal: pakai link opsional yang diisi pengguna (jika valid)
            raw = self.txt_local_source.text().strip()
            src = {"url": normalize_source_url(raw), "title": "", "channel": ""}
            if raw and not src["url"]:
                QMessageBox.warning(self, "Link Sumber Tidak Valid",
                                    "Link video asli tidak dikenali (harus diawali http:// atau https://).\n"
                                    "Perbaiki, atau kosongkan jika video ini milik sendiri.")
                return
            if not src["url"]:
                answer = QMessageBox.question(
                    self, "Link Sumber Kosong",
                    "Link video asli belum diisi, jadi deskripsi klip yang dipublish TIDAK akan memuat link sumber.\n\n"
                    "Jika video ini milik orang lain, isi dulu kolom link di tab File Lokal.\n"
                    "Lanjutkan tanpa link sumber?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if answer != QMessageBox.Yes:
                    return
        proj_id = ProjectRepository.create_project(proj_name)
        vid_id = VideoRepository.add_video(
            proj_id, self.selected_file_path,
            self.video_info['duration'], self.video_info['width'], self.video_info['height'],
            source_url=src.get("url", ""), source_title=src.get("title", ""), source_channel=src.get("channel", "")
        )
        self.video_imported.emit(vid_id)
