from pathlib import Path

APP_NAME = "ViralCut AI"
APP_VERSION = "1.14.1"

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "database.db"
DATABASE_PATH = DB_PATH
PROJECTS_DIR = BASE_DIR / "Projects"
DOWNLOADS_DIR = PROJECTS_DIR / "downloads"   # video mentah hasil unduhan URL/YouTube
TEMP_DIR = PROJECTS_DIR / "temp"             # file sementara render (.ass, frame kandidat thumbnail)
LOGS_DIR = BASE_DIR / "logs"
ASSETS_DIR = BASE_DIR / "assets"
FONTS_DIR = ASSETS_DIR / "fonts"             # taruh file .ttf/.otf kustom di sini (opsional)

for _d in (PROJECTS_DIR, DOWNLOADS_DIR, TEMP_DIR, LOGS_DIR, FONTS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# Model deteksi wajah (DNN OpenCV, sudah disertakan di folder ini; bila hilang aplikasi mencoba mengunduhnya sekali)
MODELS_DIR = BASE_DIR / "models"
MODELS_DIR.mkdir(parents=True, exist_ok=True)
