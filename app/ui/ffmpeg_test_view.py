from PySide6.QtWidgets import QWidget, QVBoxLayout, QLabel

class FFmpegTestView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        lbl = QLabel("FFmpeg Test View")
        lbl.setStyleSheet("color: #F3F4F6; font-size: 16px;")
        layout.addWidget(lbl)
