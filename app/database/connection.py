import sqlite3
from config import DB_PATH
from app.utils.logger import logger

class DatabaseConnection:
    @staticmethod
    def get_connection():
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        return conn

def _add_column_if_missing(conn, table: str, column: str, decl: str) -> None:
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def init_db():
    conn = DatabaseConnection.get_connection()
    cursor = conn.cursor()
    
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS projects (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    """)
    
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS videos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER,
        file_path TEXT NOT NULL,
        duration REAL,
        width INTEGER,
        height INTEGER,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(project_id) REFERENCES projects(id)
    )
    """)
    
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS clips (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER,
        source_video TEXT,
        file_path TEXT NOT NULL,
        start_time REAL,
        end_time REAL,
        viral_score INTEGER,
        title TEXT DEFAULT '',
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS publish_jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER,
        platform TEXT NOT NULL DEFAULT 'youtube',
        file_path TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        description TEXT NOT NULL DEFAULT '',
        tags TEXT NOT NULL DEFAULT '[]',
        privacy TEXT NOT NULL DEFAULT 'private',
        scheduled_at TEXT,
        status TEXT NOT NULL DEFAULT 'pending',
        message TEXT DEFAULT '',
        remote_id TEXT DEFAULT '',
        remote_url TEXT DEFAULT '',
        attempts INTEGER NOT NULL DEFAULT 0,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # Migrasi ringan: link sumber video (untuk kredit otomatis di deskripsi publish)
    _add_column_if_missing(conn, "videos", "source_url", "TEXT DEFAULT ''")
    _add_column_if_missing(conn, "videos", "source_title", "TEXT DEFAULT ''")
    _add_column_if_missing(conn, "videos", "source_channel", "TEXT DEFAULT ''")
    # Migrasi ringan: channel YouTube tujuan tiap unggahan (v1.13.0, banyak channel)
    _add_column_if_missing(conn, "publish_jobs", "account_id", "TEXT DEFAULT ''")
    _add_column_if_missing(conn, "publish_jobs", "account_label", "TEXT DEFAULT ''")
    # Migrasi ringan: statistik video yang sudah terunggah (views/like/komentar)
    _add_column_if_missing(conn, "publish_jobs", "views", "INTEGER")
    _add_column_if_missing(conn, "publish_jobs", "likes", "INTEGER")
    _add_column_if_missing(conn, "publish_jobs", "comments", "INTEGER")
    _add_column_if_missing(conn, "publish_jobs", "stats_at", "TEXT")
    _add_column_if_missing(conn, "publish_jobs", "thumb_status", "TEXT")   # ok | failed | none (thumbnail kustom ke YouTube)
    _add_column_if_missing(conn, "publish_jobs", "topic", "TEXT")      # topik hasil pencocokan (nama channel yang paling cocok)

    conn.commit()
    conn.close()
    logger.info("Database SQLite berhasil diinisialisasi.")
