import sys
from PySide6.QtWidgets import QApplication
from app.ui.main_window import MainWindow
from app.database.connection import init_db
from app.database.repository import VideoRepository
from app.utils.logger import logger
from app.utils.storage_manager import StorageManager

def main():
    logger.info("Memulai aplikasi ViralCut AI...")
    init_db()
    try:
        filled = VideoRepository.backfill_sources()      # project lama: isi link sumber dari ID YouTube di nama file
        if filled:
            logger.info(f"Link sumber diisi otomatis untuk {filled} video lama.")
    except Exception as e:
        logger.warning(f"Backfill link sumber gagal: {e}")
    StorageManager.clear_temp()   # buang sisa file sementara render yang tertinggal (mis. akibat crash)
    
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
