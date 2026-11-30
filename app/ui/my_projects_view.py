from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.core.project_status import describe_project
from app.core.publish_queue import apply_credit_to_pending
from app.core.source_credit import normalize_source_url
from app.database.repository import ProjectRepository, VideoRepository
from app.utils.logger import logger

COL_ID, COL_NAME, COL_DATE, COL_VIDEO, COL_STATUS, COL_ACTION = range(6)
SMALL_BTN = "padding: 5px 10px; font-size: 12px;"


class MyProjectsView(QWidget):
    """Daftar semua project: lihat status, lanjutkan, kirim klip ke Publish, ganti nama, hapus."""
    open_project = Signal(int)       # id project -> buka di AI Clip Generator
    publish_project = Signal(int)    # id project -> buka halaman Publish

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        lbl_title = QLabel("📁 My Projects")
        lbl_title.setStyleSheet("font-size: 20px; font-weight: bold; color: #F3F4F6;")
        lbl_sub = QLabel("Semua project video Anda. Klik ▶ Lanjutkan untuk membuka project di AI Clip Generator "
                         "(transkrip yang sudah ada dipakai lagi, tidak perlu mengulang).")
        lbl_sub.setStyleSheet("color: #9CA3AF; font-size: 13px;")
        lbl_sub.setWordWrap(True)
        layout.addWidget(lbl_title)
        layout.addWidget(lbl_sub)

        self.table = QTableWidget()
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels(["ID", "Nama Project", "Dibuat", "Video", "Status", "Aksi"])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(COL_NAME, QHeaderView.Stretch)
        header.setSectionResizeMode(COL_VIDEO, QHeaderView.Stretch)
        header.setSectionResizeMode(COL_STATUS, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(COL_ACTION, QHeaderView.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(46)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setStyleSheet("""
            QTableWidget { background-color: #121214; border: 1px solid #27272A; border-radius: 6px; color: #F3F4F6; gridline-color: #27272A; }
            QHeaderView::section { background-color: #1F1F23; color: #F3F4F6; padding: 6px; border: none; font-weight: bold; }
        """)
        layout.addWidget(self.table, 1)

        self.lbl_empty = QLabel("Belum ada project. Buat dulu lewat menu ➕ New Project.")
        self.lbl_empty.setStyleSheet("color: #9CA3AF; font-size: 13px;")
        self.lbl_empty.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.lbl_empty)

        btn_refresh = QPushButton("🔄 Muat Ulang")
        btn_refresh.setProperty("class", "secondary-btn")
        btn_refresh.setCursor(Qt.PointingHandCursor)
        btn_refresh.clicked.connect(self.refresh)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(btn_refresh)
        layout.addLayout(row)

        self.refresh()

    # ------------------------------------------------------------------
    def _button(self, text: str, primary: bool = False, enabled: bool = True, tip: str = "") -> QPushButton:
        b = QPushButton(text)
        b.setProperty("class", "primary-btn" if primary else "secondary-btn")
        b.setStyleSheet(SMALL_BTN)
        b.setCursor(Qt.PointingHandCursor)
        b.setEnabled(enabled)
        if tip:
            b.setToolTip(tip)
        return b

    def refresh(self):
        try:
            projects = ProjectRepository.get_all_projects()
        except Exception as e:
            logger.error(f"My Projects: gagal memuat daftar: {e}")
            projects = []
        self.lbl_empty.setVisible(not projects)
        self.table.setVisible(bool(projects))
        self.table.setRowCount(len(projects))

        for row, proj in enumerate(projects):
            try:
                info = describe_project(proj)
            except Exception as e:
                logger.warning(f"My Projects: gagal membaca status project {proj.get('id')}: {e}")
                info = {"id": proj["id"], "name": proj.get("name", ""), "created_at": proj.get("created_at", ""),
                        "video_name": "-", "video_path": "", "label": "⚠️ Status tidak terbaca",
                        "clip_count": 0, "can_resume": False}
            pid = info["id"]
            self.table.setItem(row, COL_ID, QTableWidgetItem(str(pid)))
            self.table.setItem(row, COL_NAME, QTableWidgetItem(info["name"]))
            self.table.setItem(row, COL_DATE, QTableWidgetItem(str(info["created_at"])[:16]))
            video_item = QTableWidgetItem(info["video_name"])
            try:
                link = VideoRepository.get_source_for_project(pid).get("url", "")
            except Exception:
                link = ""
            video_item.setToolTip(f"{info['video_path']}\n🔗 Sumber: {link or '(belum ada link sumber)'}")
            self.table.setItem(row, COL_VIDEO, video_item)
            self.table.setItem(row, COL_STATUS, QTableWidgetItem(info["label"]))

            box = QWidget()
            h = QHBoxLayout(box)
            h.setContentsMargins(4, 2, 4, 2)
            h.setSpacing(6)
            b_open = self._button("▶ Lanjutkan", primary=True, enabled=info["can_resume"],
                                  tip="" if info["can_resume"] else "File video sumber sudah tidak ada.")
            b_pub = self._button("📤 Publish", enabled=info["clip_count"] > 0,
                                 tip="Kirim klip project ini ke antrean publikasi" if info["clip_count"] else "Belum ada klip yang dirender.")
            b_src = self._button("🔗", tip="Atur link video sumber (dicantumkan otomatis di deskripsi publish)")
            b_ren = self._button("✏️", tip="Ganti nama project")
            b_del = self._button("🗑", tip="Hapus project dari daftar (file di disk tidak dihapus)")
            b_open.clicked.connect(lambda checked=False, p=pid: self.open_project.emit(p))
            b_pub.clicked.connect(lambda checked=False, p=pid: self.publish_project.emit(p))
            b_src.clicked.connect(lambda checked=False, p=pid: self.edit_source(p))
            b_ren.clicked.connect(lambda checked=False, p=pid, n=info["name"]: self.rename(p, n))
            b_del.clicked.connect(lambda checked=False, p=pid, n=info["name"]: self.delete(p, n))
            for b in (b_open, b_pub, b_src, b_ren, b_del):
                h.addWidget(b)
            self.table.setCellWidget(row, COL_ACTION, box)

    def edit_source(self, project_id: int):
        current = VideoRepository.get_source_for_project(project_id).get("url", "")
        text, ok = QInputDialog.getText(
            self, "Link Video Sumber",
            "Link video asli (kosongkan jika video milik sendiri):", text=current)
        if not ok:
            return
        raw = (text or "").strip()
        url = normalize_source_url(raw)
        if raw and not url:
            QMessageBox.warning(self, "Link Tidak Valid", "Link harus diawali http:// atau https://")
            return
        if VideoRepository.set_project_source(project_id, url) == 0:
            QMessageBox.information(self, "Link Sumber", "Project ini belum punya video, link tidak bisa disimpan.")
            return
        changed = apply_credit_to_pending(project_id) if url else 0
        msg = "Link sumber disimpan."
        if changed:
            msg += f"\n{changed} deskripsi di antrean Publish (yang belum terunggah) sudah diperbarui."
        msg += "\nKlip yang dirender setelah ini otomatis memakai link tersebut."
        QMessageBox.information(self, "Link Sumber", msg)
        self.refresh()

    def rename(self, project_id: int, current: str):
        name, ok = QInputDialog.getText(self, "Ganti Nama Project", "Nama baru:", text=current)
        name = (name or "").strip()
        if ok and name and name != current:
            ProjectRepository.rename_project(project_id, name)
            self.refresh()

    def delete(self, project_id: int, name: str):
        answer = QMessageBox.question(
            self, "Hapus Project",
            f"Hapus project \"{name}\" dari daftar?\n\n"
            "Yang dihapus hanya catatan project di aplikasi. Video sumber, transkrip, dan klip hasil render "
            "di komputer Anda TIDAK dihapus. Riwayat antrean publikasi tetap tersimpan.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer == QMessageBox.Yes:
            ProjectRepository.delete_project(project_id)
            self.refresh()
