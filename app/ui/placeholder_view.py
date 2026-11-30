from PySide6.QtWidgets import QWidget, QVBoxLayout, QLabel

class PlaceholderView(QWidget):
    def __init__(self, title: str, description: str, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        
        lbl_title = QLabel(title)
        lbl_title.setStyleSheet("font-size: 20px; font-weight: bold; color: #F3F4F6;")
        
        lbl_desc = QLabel(description)
        lbl_desc.setStyleSheet("color: #9CA3AF; font-size: 14px;")
        
        layout.addWidget(lbl_title)
        layout.addWidget(lbl_desc)
        layout.addStretch()
