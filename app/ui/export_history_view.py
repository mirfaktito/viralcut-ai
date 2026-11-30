from pathlib import Path
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QLabel, QTableWidget, QTableWidgetItem,
    QHeaderView, QPushButton, QHBoxLayout, QMessageBox, QFileDialog
)
from PySide6.QtCore import Qt
from app.database.repository import ClipRepository, ProjectRepository
from app.utils.settings_manager import SettingsManager
from app.utils.logger import logger

class ExportHistoryView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        lbl_title = QLabel("📦 Riwayat & Ekspor Klip Tersimpan")
        lbl_title.setStyleSheet("font-size: 20px; font-weight: bold; color: #F3F4F6;")
        lbl_sub = QLabel("Kelola, buka folder, dan ekspor hasil rendering video klip vertikal 9:16 Anda.")
        lbl_sub.setStyleSheet("color: #9CA3AF; font-size: 13px;")

        header_box = QVBoxLayout()
        header_box.addWidget(lbl_title)
        header_box.addWidget(lbl_sub)
        layout.addLayout(header_box)

        self.table_history = QTableWidget()
        self.table_history.setColumnCount(4)
        self.table_history.setHorizontalHeaderLabels(["ID Project", "Nama Project", "Folder Output Klip", "Aksi"])
        self.table_history.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table_history.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table_history.setStyleSheet("""
            QTableWidget {
                background-color: #121214; border: 1px solid #27272A; border-radius: 6px; color: #F3F4F6; gridline-color: #27272A;
            }
            QHeaderView::section {
                background-color: #1F1F23; color: #F3F4F6; padding: 6px; border: none; font-weight: bold;
            }
        """)
        layout.addWidget(self.table_history)

        btn_refresh = QPushButton("🔄 Refresh Daftar Riwayat")
        btn_refresh.setProperty("class", "secondary-btn")
        btn_refresh.setCursor(Qt.PointingHandCursor)
        btn_refresh.clicked.connect(self.load_history)

        btn_box = QHBoxLayout()
        btn_box.addStretch()
        btn_box.addWidget(btn_refresh)
        layout.addLayout(btn_box)

        self.load_history()

    def load_history(self):
        projects = ProjectRepository.get_all_projects()
        self.table_history.setRowCount(len(projects))
        folder_str = SettingsManager.get_output_dir()
        
        for row, proj in enumerate(projects):
            proj_id = proj["id"]
            proj_name = proj["name"]
            
            self.table_history.setItem(row, 0, QTableWidgetItem(str(proj_id)))
            self.table_history.setItem(row, 1, QTableWidgetItem(proj_name))
            proj_folder = folder_str
            for c in ClipRepository.get_clips(proj_id):      # folder tempat klip project ini disimpan
                if Path(c["file_path"]).exists():
                    proj_folder = str(Path(c["file_path"]).parent)
                    break
            self.table_history.setItem(row, 2, QTableWidgetItem(proj_folder))
            
            btn_open = QPushButton("📂 Buka Folder")
            btn_open.setProperty("class", "primary-btn")
            btn_open.setCursor(Qt.PointingHandCursor)
            btn_open.clicked.connect(lambda checked=False, p=proj_folder: self.open_folder(p))
            
            self.table_history.setCellWidget(row, 3, btn_open)

    def open_folder(self, path_str: str):
        target = Path(path_str)
        if not target.exists():
            target.mkdir(parents=True, exist_ok=True)
        import os
        os.startfile(str(target))
