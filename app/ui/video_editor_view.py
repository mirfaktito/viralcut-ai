import random
import re
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
    QPlainTextEdit, QPushButton, QScrollArea, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.ui.link_preview import LinkPreviewLabel
from app.core.clip_sidecar import ClipSidecar
from app.core.thumbnail_generator import ThumbnailGenerator
from app.core.thumbnail_layouts import LAYOUTS
from app.ui.thumbnail_editor_dialog import ThumbnailEditorDialog
from app.utils.logger import logger
from app.utils.output_paths import all_clip_files
from app.utils.settings_manager import SettingsManager

INPUT_STYLE = "background-color: #121214; border: 1px solid #27272A; padding: 5px; border-radius: 6px; color: #F3F4F6;"
TABLE_STYLE = """
    QTableWidget {
        background-color: #121214; border: 1px solid #27272A; border-radius: 6px; color: #F3F4F6; gridline-color: #27272A;
    }
    QHeaderView::section {
        background-color: #1F1F23; color: #F3F4F6; padding: 6px; border: none; font-weight: bold;
    }
"""


def _natural_key(path: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", path.name)]


class _ThumbWorker(QThread):
    finished_signal = Signal(bool, str, float, dict)

    def __init__(self, video_path, thumb_path, text, keywords, settings, frame_time, layout="auto", seed=0,
                 palette="auto", overrides=None):
        super().__init__()
        self.args = (video_path, thumb_path, text, keywords, settings, frame_time, layout, seed, palette, overrides)

    def run(self):
        video_path, thumb_path, text, keywords, settings, frame_time, layout, seed, palette, overrides = self.args
        try:
            result = ThumbnailGenerator.generate(video_path, thumb_path, text, keywords=keywords,
                                                 settings=settings, frame_time=frame_time,
                                                 base_path=str(ClipSidecar.base_path(video_path)),
                                                 layout=layout, seed=seed, palette=palette, overrides=overrides)
            self.finished_signal.emit(True, thumb_path, result["frame_time"], result)
        except Exception as e:
            logger.error(f"Update thumbnail gagal: {e}")
            self.finished_signal.emit(False, str(e), 0.0, {})


class VideoEditorView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.current_video_path = None
        self.clips = []
        self.current_clip = None
        self.current_meta = None
        self._thumb_thread = None
        self.setup_ui()

    # ------------------------------------------------------------------ UI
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

        lbl_title = QLabel("🎬 Video Editor & Preview Player")
        lbl_title.setStyleSheet("font-size: 20px; font-weight: bold; color: #F3F4F6;")
        lbl_sub = QLabel("Pratinjau klip (subtitle dinamis sudah menyatu), thumbnail, serta judul/deskripsi/hashtag AI yang siap disalin.")
        lbl_sub.setStyleSheet("color: #9CA3AF; font-size: 13px;")
        lbl_sub.setWordWrap(True)

        header_box = QVBoxLayout()
        header_box.addWidget(lbl_title)
        header_box.addWidget(lbl_sub)
        layout.addLayout(header_box)

        content_layout = QHBoxLayout()

        # --- Player ---
        player_card = QFrame()
        player_card.setProperty("class", "card-widget")
        player_layout = QVBoxLayout(player_card)

        self.video_widget = QVideoWidget()
        self.video_widget.setMinimumSize(270, 480)
        self.video_widget.setStyleSheet("background-color: black; border-radius: 6px;")

        self.media_player = QMediaPlayer()
        self.audio_output = QAudioOutput()
        self.media_player.setAudioOutput(self.audio_output)
        self.media_player.setVideoOutput(self.video_widget)

        controls_layout = QHBoxLayout()
        self.btn_play = QPushButton("▶ Play / Pause")
        self.btn_play.setProperty("class", "primary-btn")
        self.btn_play.setCursor(Qt.PointingHandCursor)
        self.btn_play.clicked.connect(self.toggle_play)
        controls_layout.addWidget(self.btn_play)
        controls_layout.addStretch()

        player_layout.addWidget(self.video_widget, stretch=1)
        player_layout.addLayout(controls_layout)
        content_layout.addWidget(player_card, stretch=2)

        # --- Kolom kanan: daftar klip + metadata ---
        right = QVBoxLayout()

        playlist_card = QFrame()
        playlist_card.setProperty("class", "card-widget")
        playlist_layout = QVBoxLayout(playlist_card)
        lbl_playlist = QLabel("Daftar Klip Render")
        lbl_playlist.setStyleSheet("font-weight: bold; color: #F3F4F6;")

        self.table_clips = QTableWidget()
        self.table_clips.setColumnCount(3)
        self.table_clips.setHorizontalHeaderLabels(["Klip", "Judul AI", "Aksi"])
        self.table_clips.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table_clips.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table_clips.setSelectionBehavior(QTableWidget.SelectRows)
        self.table_clips.setSelectionMode(QTableWidget.SingleSelection)
        self.table_clips.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table_clips.setStyleSheet(TABLE_STYLE)
        self.table_clips.cellDoubleClicked.connect(self.on_clip_double_clicked)
        self.table_clips.itemSelectionChanged.connect(self.on_selection_changed)

        btn_load_clips = QPushButton("🔄 Muat Klip dari Folder Output")
        btn_load_clips.setProperty("class", "secondary-btn")
        btn_load_clips.setCursor(Qt.PointingHandCursor)
        btn_load_clips.clicked.connect(self.load_rendered_clips)

        self.table_clips.setMinimumHeight(170)
        playlist_layout.addWidget(lbl_playlist)
        playlist_layout.addWidget(self.table_clips)
        playlist_layout.addWidget(btn_load_clips)
        right.addWidget(playlist_card, stretch=2)

        meta_card = QFrame()
        meta_card.setProperty("class", "card-widget")
        meta_card.setMinimumHeight(440)
        meta_layout = QHBoxLayout(meta_card)

        thumb_col = QVBoxLayout()
        self.lbl_thumb = QLabel("Thumbnail\nbelum ada")
        self.lbl_thumb.setAlignment(Qt.AlignCenter)
        self.lbl_thumb.setFixedSize(150, 267)
        self.lbl_thumb.setStyleSheet("background-color: #09090B; border: 1px dashed #3F3F46; border-radius: 6px; "
                                     "color: #6B7280; font-size: 12px;")
        thumb_col.addWidget(self.lbl_thumb)
        thumb_col.addStretch()
        meta_layout.addLayout(thumb_col)

        form = QVBoxLayout()
        form.setSpacing(4)
        self.lbl_engine = QLabel("Pilih klip untuk melihat judul, deskripsi & hashtag AI.")
        self.lbl_engine.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        self.lbl_engine.setWordWrap(True)
        form.addWidget(self.lbl_engine)

        form.addWidget(self._small_label("Judul:"))
        self.txt_title = QLineEdit()
        self.txt_title.setStyleSheet(INPUT_STYLE)
        form.addWidget(self.txt_title)

        form.addWidget(self._small_label("Alternatif judul:"))
        self.combo_candidates = QComboBox()
        self.combo_candidates.setStyleSheet(INPUT_STYLE)
        self.combo_candidates.activated.connect(self.on_candidate_picked)
        form.addWidget(self.combo_candidates)

        form.addWidget(self._small_label("Teks di thumbnail:"))
        self.txt_thumb_text = QLineEdit()
        self.txt_thumb_text.setStyleSheet(INPUT_STYLE)
        form.addWidget(self.txt_thumb_text)

        form.addWidget(self._small_label("Gaya thumbnail klip ini:"))
        style_row = QHBoxLayout()
        self.combo_thumb_layout = QComboBox()
        self.combo_thumb_layout.setStyleSheet(INPUT_STYLE)
        self.combo_thumb_layout.addItem("Otomatis (variasi per klip)", "auto")
        for key, label in LAYOUTS.items():
            self.combo_thumb_layout.addItem(label, key)
        self.btn_shuffle_thumb = self._btn("🎲 Acak", self.shuffle_thumbnail_style)
        self.btn_edit_thumb = self._btn("🎨 Edit Manual...", self.open_thumbnail_editor)
        style_row.addWidget(self.combo_thumb_layout, stretch=1)
        style_row.addWidget(self.btn_shuffle_thumb)
        style_row.addWidget(self.btn_edit_thumb)
        form.addLayout(style_row)

        form.addWidget(self._small_label("Deskripsi:"))
        self.txt_description = QPlainTextEdit()
        self.txt_description.setFixedHeight(76)
        self.txt_description.setStyleSheet(INPUT_STYLE)
        form.addWidget(self.txt_description)
        form.addWidget(LinkPreviewLabel(self.txt_description))

        form.addWidget(self._small_label("Hashtag:"))
        self.txt_hashtags = QLineEdit()
        self.txt_hashtags.setStyleSheet(INPUT_STYLE)
        form.addWidget(self.txt_hashtags)

        btn_row1 = QHBoxLayout()
        self.btn_copy_title = self._btn("📋 Salin Judul", self.copy_title)
        self.btn_copy_caption = self._btn("📋 Salin Deskripsi + Hashtag", self.copy_caption)
        btn_row1.addWidget(self.btn_copy_title)
        btn_row1.addWidget(self.btn_copy_caption)
        form.addLayout(btn_row1)

        btn_row2 = QHBoxLayout()
        self.btn_save_meta = self._btn("💾 Simpan && Perbarui Thumbnail", self.save_and_update_thumbnail, primary=True)
        self.btn_open_folder = self._btn("📂 Folder", self.open_clip_folder)
        btn_row2.addWidget(self.btn_save_meta, stretch=1)
        btn_row2.addWidget(self.btn_open_folder)
        form.addLayout(btn_row2)

        meta_layout.addLayout(form, stretch=1)
        right.addWidget(meta_card, stretch=3)
        content_layout.addLayout(right, stretch=3)
        layout.addLayout(content_layout)

        self._set_meta_enabled(False)
        self.load_rendered_clips()

    @staticmethod
    def _small_label(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet("color: #9CA3AF; font-size: 11px; margin-top: 2px;")
        return lbl

    @staticmethod
    def _btn(text, handler, primary=False) -> QPushButton:
        btn = QPushButton(text)
        btn.setProperty("class", "primary-btn" if primary else "secondary-btn")
        btn.setCursor(Qt.PointingHandCursor)
        btn.clicked.connect(handler)
        return btn

    def _set_meta_enabled(self, enabled: bool):
        for w in (self.txt_title, self.combo_candidates, self.txt_thumb_text, self.txt_description,
                  self.txt_hashtags, self.btn_copy_title, self.btn_copy_caption, self.btn_save_meta,
                  self.combo_thumb_layout, self.btn_shuffle_thumb, self.btn_edit_thumb):
            w.setEnabled(enabled)

    # ------------------------------------------------------------------ pemutar
    def toggle_play(self):
        if self.media_player.playbackState() == QMediaPlayer.PlayingState:
            self.media_player.pause()
        else:
            self.media_player.play()

    def load_rendered_clips(self):
        # Klip tersebar di subfolder per video (atau folder pilihan sendiri): ambil dari database + folder output
        self.clips = sorted(all_clip_files(), key=lambda p: (str(p.parent).lower(), _natural_key(p)))
        self.table_clips.blockSignals(True)
        self.table_clips.setRowCount(len(self.clips))
        for row, clip_path in enumerate(self.clips):
            meta = ClipSidecar.load(clip_path)
            self.table_clips.setItem(row, 0, QTableWidgetItem(clip_path.name))
            self.table_clips.setItem(row, 1, QTableWidgetItem(meta.get("title", "") if meta else "—"))

            btn_play_clip = QPushButton("▶ Putar")
            btn_play_clip.setProperty("class", "primary-btn")
            btn_play_clip.setCursor(Qt.PointingHandCursor)
            btn_play_clip.clicked.connect(lambda checked=False, p=str(clip_path): self.play_video(p))
            self.table_clips.setCellWidget(row, 2, btn_play_clip)
        self.table_clips.blockSignals(False)

        self.current_clip, self.current_meta = None, None
        self._clear_meta_panel()

    def play_video(self, file_path: str):
        if Path(file_path).exists():
            self.media_player.setSource(QUrl.fromLocalFile(file_path))
            self.media_player.play()

    def on_clip_double_clicked(self, row, col):
        if 0 <= row < len(self.clips):
            self.play_video(str(self.clips[row]))

    # ------------------------------------------------------------------ panel metadata
    def _clear_meta_panel(self):
        self.txt_title.clear()
        self.txt_thumb_text.clear()
        self.txt_description.clear()
        self.txt_hashtags.clear()
        self.combo_candidates.clear()
        self.lbl_thumb.setPixmap(QPixmap())
        self.lbl_thumb.setText("Thumbnail\nbelum ada")
        self.lbl_engine.setText("Pilih klip untuk melihat judul, deskripsi & hashtag AI.")
        self._set_meta_enabled(False)

    def on_selection_changed(self):
        rows = self.table_clips.selectionModel().selectedRows()
        if not rows:
            return
        row = rows[0].row()
        if not (0 <= row < len(self.clips)):
            return
        self.current_clip = self.clips[row]
        self.current_meta = ClipSidecar.load(self.current_clip)
        if not self.current_meta:
            self._clear_meta_panel()
            self.lbl_engine.setText("Klip ini belum punya metadata AI (dirender dengan versi lama). "
                                    "Render ulang dari AI Clip Generator untuk membuatnya.")
            return

        m = self.current_meta
        self.txt_title.setText(m.get("title", ""))
        self.txt_thumb_text.setText(m.get("thumbnail_text", ""))
        idx = self.combo_thumb_layout.findData(m.get("thumbnail_layout_pref", "auto"))
        self.combo_thumb_layout.setCurrentIndex(idx if idx >= 0 else 0)
        self.txt_description.setPlainText(m.get("description", ""))
        self.txt_hashtags.setText(" ".join(m.get("hashtags", [])))
        self.combo_candidates.clear()
        self.combo_candidates.addItems(m.get("title_candidates", []))
        engine = m.get("engine", "heuristic")
        self.lbl_engine.setText(f"Dibuat oleh: {engine}. Anda bisa mengedit lalu menyimpan.")
        self._set_meta_enabled(True)
        self._show_thumbnail()

    def _show_thumbnail(self):
        thumb = ClipSidecar.thumb_path(self.current_clip) if self.current_clip else None
        if thumb and thumb.exists():
            pix = QPixmap(str(thumb))
            if not pix.isNull():
                self.lbl_thumb.setPixmap(pix.scaled(self.lbl_thumb.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
                return
        self.lbl_thumb.setPixmap(QPixmap())
        self.lbl_thumb.setText("Thumbnail\nbelum ada")

    def on_candidate_picked(self, index: int):
        text = self.combo_candidates.itemText(index)
        if text:
            self.txt_title.setText(text)

    def _hashtags_from_text(self) -> list:
        tags = []
        for token in re.split(r"[\s,]+", self.txt_hashtags.text().strip()):
            if token:
                tags.append(token if token.startswith("#") else "#" + token)
        return tags

    def copy_title(self):
        QApplication.clipboard().setText(self.txt_title.text().strip())

    def copy_caption(self):
        caption = f"{self.txt_description.toPlainText().strip()}\n\n{' '.join(self._hashtags_from_text())}".strip()
        QApplication.clipboard().setText(caption)

    def open_clip_folder(self):
        if self.current_clip:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.current_clip.parent)))

    def open_thumbnail_editor(self):
        """Editor manual: ganti latar, ikon/logo, badge, warna, posisi; hasilnya disimpan per klip."""
        if not self.current_clip or self.current_meta is None:
            return
        m = self.current_meta
        m["thumbnail_text"] = self.txt_thumb_text.text().strip() or m.get("thumbnail_text") or self.txt_title.text().strip()
        dlg = ThumbnailEditorDialog(self, self.current_clip, m, SettingsManager.load_settings())
        if dlg.exec() and dlg.result_data:
            m.update(dlg.result_data)
            m["thumbnail"] = ClipSidecar.thumb_path(self.current_clip).name
            try:
                ClipSidecar.save(self.current_clip, m)
            except Exception as e:
                QMessageBox.warning(self, "Thumbnail", f"Thumbnail tersimpan, tetapi metadata gagal disimpan:\n{e}")
            self.txt_thumb_text.setText(m.get("thumbnail_text", ""))
            idx = self.combo_thumb_layout.findData(m.get("thumbnail_layout_pref", "auto"))
            self.combo_thumb_layout.setCurrentIndex(idx if idx >= 0 else 0)
            self._show_thumbnail()

    def shuffle_thumbnail_style(self):
        """Acak gaya (tata letak + palet + penempatan stiker) lalu buat ulang thumbnail klip ini."""
        if not self.current_clip or self.current_meta is None:
            return
        self.current_meta["thumbnail_seed"] = random.randint(1, 10**6)
        ov = self.current_meta.get("thumbnail_overrides") or {}
        ov.pop("sticker_pos", None)                      # posisi ikon manual ikut diacak ulang
        self.current_meta["thumbnail_overrides"] = ov
        self.save_and_update_thumbnail()

    def save_and_update_thumbnail(self):
        if not self.current_clip or self.current_meta is None:
            return
        m = self.current_meta
        layout_pref = self.combo_thumb_layout.currentData() or "auto"
        m["thumbnail_layout_pref"] = layout_pref
        m["title"] = self.txt_title.text().strip() or m.get("title", "")
        m["thumbnail_text"] = self.txt_thumb_text.text().strip() or m["title"]
        m["description"] = self.txt_description.toPlainText().strip()
        m["hashtags"] = self._hashtags_from_text()
        try:
            ClipSidecar.save(self.current_clip, m)
        except Exception as e:
            QMessageBox.critical(self, "Gagal Menyimpan", f"Tidak bisa menyimpan metadata:\n{e}")
            return

        row = self.clips.index(self.current_clip)
        self.table_clips.item(row, 1).setText(m["title"])

        if m.get("kind") == "review":          # thumbnail review (16:9) dibuat ulang lewat generator review
            try:
                from app.core.review.review_thumbnail import make_thumbnail
                make_thumbnail("", {"index": m.get("part", 1), "total_parts": m.get("total_parts", 1), "beats": []},
                               str(ClipSidecar.thumb_path(self.current_clip)), m["thumbnail_text"],
                               SettingsManager.load_settings(), m.get("aspect", "16:9"),
                               base_path=str(ClipSidecar.base_path(self.current_clip)))
                m["thumbnail"] = ClipSidecar.thumb_path(self.current_clip).name
                ClipSidecar.save(self.current_clip, m)
                self._show_thumbnail()
            except Exception as e:
                QMessageBox.warning(self, "Thumbnail", f"Metadata tersimpan, tetapi thumbnail gagal diperbarui:\n{e}")
            return
        self.btn_save_meta.setEnabled(False)
        self.btn_save_meta.setText("⏳ Memperbarui thumbnail...")
        self._thumb_thread = _ThumbWorker(
            str(self.current_clip), str(ClipSidecar.thumb_path(self.current_clip)), m["thumbnail_text"],
            m.get("keywords", []), SettingsManager.load_settings(), m.get("thumbnail_frame_time"),
            layout=layout_pref, seed=int(m.get("thumbnail_seed", 0)), palette=m.get("thumbnail_palette_pref", "auto"),
            overrides=m.get("thumbnail_overrides"))
        self._thumb_thread.finished_signal.connect(self._on_thumb_done)
        self._thumb_thread.start()

    def _on_thumb_done(self, ok: bool, info: str, frame_time: float, result: dict = None):
        self.btn_save_meta.setEnabled(True)
        self.btn_save_meta.setText("💾 Simpan && Perbarui Thumbnail")
        if ok and self.current_meta is not None and self.current_clip:
            self.current_meta["thumbnail"] = ClipSidecar.thumb_path(self.current_clip).name
            self.current_meta["thumbnail_frame_time"] = frame_time
            if result:
                self.current_meta["thumbnail_layout"] = result.get("layout", "")
                self.current_meta["thumbnail_palette"] = result.get("palette", "")
            ClipSidecar.save(self.current_clip, self.current_meta)
            self._show_thumbnail()
        elif not ok:
            QMessageBox.warning(self, "Thumbnail", f"Metadata tersimpan, tetapi thumbnail gagal diperbarui:\n{info}")
