"""Thread kecil untuk tombol 'Tes key' Pexels (agar UI tidak membeku saat menunggu jaringan)."""
from PySide6.QtCore import QThread, Signal

from app.core import broll


class BrollKeyTestThread(QThread):
    done = Signal(str)

    def __init__(self, key: str, provider: str = "pexels"):
        super().__init__()
        self.key, self.provider = key, provider

    def run(self):
        try:
            self.done.emit(broll.test_key(self.key, provider=self.provider))
        except Exception as e:
            self.done.emit(f"❌ {e}")
