from pathlib import Path
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QHBoxLayout, QVBoxLayout, QPushButton,
    QStackedWidget, QLabel, QButtonGroup, QFrame
)
from PySide6.QtCore import Qt
from app.ui.styles import QSS_STYLE
from app.ui.dashboard_view import DashboardView
from app.ui.import_view import ImportView
from app.ui.transcription_view import TranscriptionView
from app.ui.clip_generator_view import ClipGeneratorView
from app.ui.video_editor_view import VideoEditorView
from app.ui.export_history_view import ExportHistoryView
from app.ui.settings_view import SettingsView
from app.ui.my_projects_view import MyProjectsView
from app.ui.publish_view import PublishView
from app.ui.review_view import ReviewView
from app.database.repository import VideoRepository, ProjectRepository
from app.utils.logger import logger
from app.utils.storage_manager import StorageManager
from app.core.project_status import transcript_path_for
from config import APP_NAME, APP_VERSION

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.resize(1200, 750)
        self.setMinimumSize(1000, 650)
        
        self.setStyleSheet(QSS_STYLE)
        self.setup_ui()
        self.load_latest_project_session()

    def setup_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)

        main_layout = QHBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("SidebarWidget")
        sidebar.setFixedWidth(240)

        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(16, 20, 16, 20)
        sidebar_layout.setSpacing(8)

        brand_label = QLabel(APP_NAME)
        brand_label.setObjectName("SidebarTitle")
        sidebar_layout.addWidget(brand_label)
        sidebar_layout.addSpacing(16)

        self.nav_button_group = QButtonGroup(self)
        self.nav_button_group.setExclusive(True)

        self.nav_items = [
            ("Dashboard", "🏠"),
            ("New Project", "➕"),
            ("My Projects", "📁"),
            ("AI Clip Generator", "⚡"),
            ("Review Film", "🎥"),
            ("Video Editor", "🎬"),
            ("Export History", "📦"),
            ("Publish", "📤"),
            ("Settings", "⚙️")
        ]

        for index, (name, icon) in enumerate(self.nav_items):
            btn = QPushButton(f"  {icon}   {name}")
            btn.setProperty("class", "nav-btn")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            if index == 0:
                btn.setChecked(True)
            
            self.nav_button_group.addButton(btn, index)
            sidebar_layout.addWidget(btn)

        sidebar_layout.addStretch()

        ver_label = QLabel(f"Version {APP_VERSION}")
        ver_label.setStyleSheet("color: #6B7280; font-size: 11px;")
        sidebar_layout.addWidget(ver_label, alignment=Qt.AlignCenter)

        main_layout.addWidget(sidebar)

        content_area = QWidget()
        content_layout = QVBoxLayout(content_area)
        content_layout.setContentsMargins(0, 0, 0, 0)

        header = QFrame()
        header.setStyleSheet("background-color: #121214; border-bottom: 1px solid #27272A;")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(24, 16, 24, 16)
        
        self.lbl_header_title = QLabel("Dashboard")
        self.lbl_header_title.setObjectName("HeaderTitle")
        header_layout.addWidget(self.lbl_header_title)
        header_layout.addStretch()

        content_layout.addWidget(header)

        self.stacked_widget = QStackedWidget()

        self.dashboard_view = DashboardView()
        self.dashboard_view.request_nav.connect(self.navigate_to_page)
        self.stacked_widget.addWidget(self.dashboard_view)

        self.import_view = ImportView()
        self.import_view.video_imported.connect(self.on_video_imported)
        self.stacked_widget.addWidget(self.import_view)

        self.my_projects_view = MyProjectsView()
        self.my_projects_view.open_project.connect(self.open_project)
        self.my_projects_view.publish_project.connect(self.publish_project)
        self.stacked_widget.addWidget(self.my_projects_view)
        
        self.clip_generator_view = ClipGeneratorView()
        self.stacked_widget.addWidget(self.clip_generator_view)

        self.review_view = ReviewView()
        self.stacked_widget.addWidget(self.review_view)
        
        self.video_editor_view = VideoEditorView()
        self.stacked_widget.addWidget(self.video_editor_view)
        
        self.export_history_view = ExportHistoryView()
        self.stacked_widget.addWidget(self.export_history_view)

        self.publish_view = PublishView()
        self.stacked_widget.addWidget(self.publish_view)

        self.settings_view = SettingsView()
        self.stacked_widget.addWidget(self.settings_view)

        content_layout.addWidget(self.stacked_widget)
        main_layout.addWidget(content_area)

        self.nav_button_group.idClicked.connect(self.navigate_to_page)

    def load_latest_project_session(self):
        try:
            projects = ProjectRepository.get_all_projects()
            if projects:
                latest_proj = projects[0]
                videos = VideoRepository.get_videos_by_project(latest_proj["id"])
                if videos:
                    video_path = videos[0]["file_path"]
                    if Path(video_path).exists():
                        transcript_path = str(Path(video_path).parent / "transcripts" / f"{Path(video_path).stem}_transcript.json")
                        self.clip_generator_view.set_active_sources(video_path, transcript_path)
                    elif StorageManager.is_app_downloaded(video_path):
                        # Video mentah hasil unduhan sudah dibersihkan otomatis oleh Smart Storage
                        self.clip_generator_view.show_cleaned_notice(Path(video_path).name)
        except Exception as e:
            logger.warning(f"Gagal memuat sesi project terakhir: {e}")

    def on_video_imported(self, video_id: int):
        if self.import_view.selected_file_path:
            video_path = self.import_view.selected_file_path
            transcript_path = str(Path(video_path).parent / "transcripts" / f"{Path(video_path).stem}_transcript.json")
            self.clip_generator_view.set_active_sources(video_path, transcript_path)
        self.navigate_to_page(3)

    def open_project(self, project_id: int):
        """Dari My Projects: muat video + transkrip project ke AI Clip Generator lalu pindah ke sana."""
        try:
            videos = VideoRepository.get_videos_by_project(project_id)
            video_path = videos[0]["file_path"] if videos else ""
            if video_path and Path(video_path).exists():
                self.clip_generator_view.set_active_sources(video_path, transcript_path_for(video_path))
            elif video_path:
                self.clip_generator_view.show_cleaned_notice(Path(video_path).name)
        except Exception as e:
            logger.warning(f"Gagal membuka project {project_id}: {e}")
        self.navigate_to_page(3)

    def publish_project(self, project_id: int):
        """Dari My Projects: buka halaman Publish dan langsung tampilkan klip project tsb untuk ditambahkan."""
        self.navigate_to_page(self.PAGE_PUBLISH)
        self.publish_view.open_add_dialog(project_id)

    PAGE_MY_PROJECTS = 2
    PAGE_REVIEW = 4
    PAGE_PUBLISH = 7

    def navigate_to_page(self, page_index: int):
        self.stacked_widget.setCurrentIndex(page_index)
        btn = self.nav_button_group.button(page_index)
        if btn:
            btn.setChecked(True)
            page_name = self.nav_items[page_index][0]
            self.lbl_header_title.setText(page_name)
        if page_index == 0:
            self.dashboard_view.refresh_data()
        elif page_index == self.PAGE_MY_PROJECTS:
            self.my_projects_view.refresh()
        elif page_index == self.PAGE_PUBLISH:
            self.publish_view.refresh()
        elif page_index == 5:
            self.video_editor_view.load_rendered_clips()
        elif page_index == 6:
            self.export_history_view.load_history()
