from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame
from PySide6.QtCore import Signal, Qt
from app.database.repository import ProjectRepository

class DashboardView(QWidget):
    request_nav = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(20)

        lbl_welcome = QLabel("Selamat Datang di ViralCut AI")
        lbl_welcome.setStyleSheet("font-size: 22px; font-weight: bold; color: #F3F4F6;")
        lbl_sub = QLabel("Otomatiskan pemotongan video panjang menjadi klip viral 9:16 untuk media sosial.")
        lbl_sub.setStyleSheet("color: #9CA3AF; font-size: 13px;")

        header_box = QVBoxLayout()
        header_box.addWidget(lbl_welcome)
        header_box.addWidget(lbl_sub)
        layout.addLayout(header_box)

        card = QFrame()
        card.setProperty("class", "card-widget")
        card_layout = QHBoxLayout(card)

        lbl_card = QLabel("Mulai project baru dengan mengimpor video lokal atau dari link YouTube:")
        lbl_card.setStyleSheet("font-size: 14px; color: #F3F4F6;")

        btn_new = QPushButton("➕ Impor Video Baru")
        btn_new.setProperty("class", "primary-btn")
        btn_new.setCursor(Qt.PointingHandCursor)
        btn_new.clicked.connect(lambda: self.request_nav.emit(1))

        card_layout.addWidget(lbl_card)
        card_layout.addStretch()
        card_layout.addWidget(btn_new)
        layout.addWidget(card)

        stats_card = QFrame()
        stats_card.setProperty("class", "card-widget")
        stats_layout = QVBoxLayout(stats_card)

        self.lbl_stats = QLabel("Memuat data project...")
        self.lbl_stats.setStyleSheet("color: #9CA3AF; font-size: 13px;")
        stats_layout.addWidget(self.lbl_stats)

        layout.addWidget(stats_card)
        layout.addStretch()

        self.refresh_data()

    def refresh_data(self):
        projects = ProjectRepository.get_all_projects()
        self.lbl_stats.setText(f"Total Project Tersimpan: {len(projects)}")
