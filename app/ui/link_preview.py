"""Label pratinjau link: menampilkan semua link http(s) di sebuah kotak deskripsi sebagai hyperlink yang bisa diklik
(membuka browser), supaya pengguna bisa langsung memeriksa bahwa link sumber benar-benar tersambung ke video aslinya."""
import html

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from app.core.source_credit import extract_urls


class LinkPreviewLabel(QLabel):
    def __init__(self, text_edit, parent=None):
        super().__init__(parent)
        self._edit = text_edit
        self.setTextFormat(Qt.RichText)
        self.setOpenExternalLinks(True)
        self.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.setWordWrap(True)
        self.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        text_edit.textChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        urls = []
        for u in extract_urls(self._edit.toPlainText()):
            if u not in urls:
                urls.append(u)
        if not urls:
            self.hide()
            return
        links = " &nbsp;·&nbsp; ".join(
            f'<a href="{html.escape(u, quote=True)}" style="color:#84CC16;">{html.escape(u)}</a>' for u in urls)
        self.setText(f"🔗 Link di deskripsi (klik untuk membuka & memeriksa): {links}")
        self.show()
