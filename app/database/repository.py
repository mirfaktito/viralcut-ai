import json
import os
from pathlib import Path

from app.database.connection import DatabaseConnection

class ProjectRepository:
    @staticmethod
    def create_project(name: str) -> int:
        conn = DatabaseConnection.get_connection()
        cursor = conn.cursor()
        cursor.execute("INSERT INTO projects (name) VALUES (?)", (name,))
        conn.commit()
        proj_id = cursor.lastrowid
        conn.close()
        return proj_id

    @staticmethod
    def get_all_projects():
        conn = DatabaseConnection.get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM projects ORDER BY id DESC")
        rows = [dict(r) for r in cursor.fetchall()]
        conn.close()
        return rows

    @staticmethod
    def rename_project(project_id: int, name: str) -> None:
        conn = DatabaseConnection.get_connection()
        conn.execute("UPDATE projects SET name = ? WHERE id = ?", (name, project_id))
        conn.commit()
        conn.close()

    @staticmethod
    def delete_project(project_id: int) -> None:
        """Hapus CATATAN project (project, video, klip) dari database. File di disk dan antrean publikasi tidak disentuh."""
        conn = DatabaseConnection.get_connection()
        conn.execute("DELETE FROM clips WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM videos WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        conn.commit()
        conn.close()


class VideoRepository:
    @staticmethod
    def add_video(project_id: int, file_path: str, duration: float, width: int, height: int,
                  source_url: str = "", source_title: str = "", source_channel: str = "") -> int:
        conn = DatabaseConnection.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO videos (project_id, file_path, duration, width, height, source_url, source_title, source_channel) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (project_id, file_path, duration, width, height, source_url or "", source_title or "", source_channel or "")
        )
        conn.commit()
        vid_id = cursor.lastrowid
        conn.close()
        return vid_id

    @staticmethod
    def get_videos_by_project(project_id: int):
        conn = DatabaseConnection.get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM videos WHERE project_id = ? ORDER BY id DESC", (project_id,))
        rows = [dict(r) for r in cursor.fetchall()]
        conn.close()
        return rows

    @staticmethod
    def get_project_id_by_path(file_path: str):
        """Project terbaru yang memakai video sumber ini (None jika tidak ada)."""
        conn = DatabaseConnection.get_connection()
        row = conn.execute("SELECT project_id FROM videos WHERE file_path = ? ORDER BY id DESC LIMIT 1",
                           (str(file_path),)).fetchone()
        conn.close()
        return row["project_id"] if row else None

    @staticmethod
    def _norm(path) -> str:
        """Bentuk baku path untuk perbandingan: slash/backslash disamakan, huruf kecil (drive Windows tidak peka huruf)."""
        return str(path).replace("\\", "/").rstrip("/").lower()

    @staticmethod
    def _source_row(row) -> dict:
        return {"url": row["source_url"], "title": row["source_title"] or "", "channel": row["source_channel"] or ""} if row else {}

    @staticmethod
    def get_source_by_path(file_path: str) -> dict:
        """Link sumber video (url/judul/channel) untuk video dengan path ini; dict kosong bila tidak ada.
        Path dibandingkan dalam bentuk baku, jadi `D:/a/b.mp4` dan `D:\\a\\b.mp4` dianggap sama."""
        conn = DatabaseConnection.get_connection()
        cols = "source_url, source_title, source_channel"
        row = conn.execute(
            f"SELECT {cols} FROM videos WHERE file_path = ? AND COALESCE(source_url, '') != '' ORDER BY id DESC LIMIT 1",
            (str(file_path),)).fetchone()
        if not row:
            target = VideoRepository._norm(file_path)
            for r in conn.execute(f"SELECT file_path, {cols} FROM videos WHERE COALESCE(source_url, '') != '' ORDER BY id DESC"):
                if VideoRepository._norm(r["file_path"]) == target:
                    row = r
                    break
        conn.close()
        return VideoRepository._source_row(row)

    @staticmethod
    def get_source_for_project(project_id) -> dict:
        """Link sumber milik project (dari video mana pun di project itu)."""
        if not project_id:
            return {}
        conn = DatabaseConnection.get_connection()
        row = conn.execute(
            "SELECT source_url, source_title, source_channel FROM videos "
            "WHERE project_id = ? AND COALESCE(source_url, '') != '' ORDER BY id DESC LIMIT 1", (project_id,)).fetchone()
        conn.close()
        return VideoRepository._source_row(row)

    @staticmethod
    def set_project_source(project_id: int, url: str, title: str = "", channel: str = "") -> int:
        """Simpan/ubah link sumber untuk semua video di project. Mengembalikan jumlah baris yang diubah."""
        conn = DatabaseConnection.get_connection()
        cur = conn.execute(
            "UPDATE videos SET source_url = ?, source_title = ?, source_channel = ? WHERE project_id = ?",
            (url or "", title or "", channel or "", project_id))
        conn.commit()
        n = cur.rowcount
        conn.close()
        return n

    @staticmethod
    def resolve_source(video_path: str) -> dict:
        """Rantai pencarian link sumber untuk sebuah video: catatan video (path baku) -> project yang sama ->
        tebakan dari nama file unduhan. {} bila benar-benar tidak ketemu (mis. video buatan sendiri)."""
        from app.core.source_credit import guess_source_from_filename, normalize_source_url
        src = VideoRepository.get_source_by_path(video_path)
        if not src.get("url"):
            src = VideoRepository.get_source_for_project(VideoRepository.get_project_id_by_path(video_path))
        if not src.get("url"):
            g = guess_source_from_filename(video_path)
            if g.get("url"):
                src = {"url": normalize_source_url(g["url"]), "title": "", "channel": ""}
        return src

    @staticmethod
    def backfill_sources() -> int:
        """Isi link sumber untuk video lama yang kosong, ditebak dari nama file (ID YouTube di akhir nama).
        Aman dijalankan berulang. Mengembalikan jumlah video yang terisi."""
        from app.core.source_credit import guess_source_from_filename
        conn = DatabaseConnection.get_connection()
        rows = conn.execute("SELECT id, file_path FROM videos WHERE COALESCE(source_url, '') = ''").fetchall()
        n = 0
        for r in rows:
            g = guess_source_from_filename(r["file_path"])
            if g.get("url"):
                conn.execute("UPDATE videos SET source_url = ? WHERE id = ?", (g["url"], r["id"]))
                n += 1
        conn.commit()
        conn.close()
        return n


class ClipRepository:
    """Klip hasil render, supaya My Projects & Publish tahu klip milik project mana."""

    @staticmethod
    def add_clip(source_video: str, file_path: str, start: float, end: float,
                 viral_score=None, title: str = "") -> int:
        project_id = VideoRepository.get_project_id_by_path(source_video)
        conn = DatabaseConnection.get_connection()
        conn.execute("DELETE FROM clips WHERE file_path = ?", (str(file_path),))   # render ulang = timpa catatan lama
        cur = conn.execute(
            "INSERT INTO clips (project_id, source_video, file_path, start_time, end_time, viral_score, title) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (project_id, str(source_video), str(file_path), start, end, viral_score, title or ""))
        conn.commit()
        clip_id = cur.lastrowid
        conn.close()
        return clip_id

    @staticmethod
    def get_source_for_clip(file_path: str) -> dict:
        """Link sumber untuk klip ini: dari video mentah asalnya, lalu dari project klip, lalu {} (file lokal)."""
        conn = DatabaseConnection.get_connection()
        row = conn.execute("SELECT source_video, project_id FROM clips WHERE file_path = ? ORDER BY id DESC LIMIT 1",
                           (str(file_path),)).fetchone()
        if not row:
            target = VideoRepository._norm(file_path)
            for r in conn.execute("SELECT file_path, source_video, project_id FROM clips ORDER BY id DESC"):
                if VideoRepository._norm(r["file_path"]) == target:
                    row = r
                    break
        conn.close()
        if not row:
            return {}
        src = VideoRepository.resolve_source(row["source_video"]) if row["source_video"] else {}
        if not src.get("url"):
            src = VideoRepository.get_source_for_project(row["project_id"])
        return src

    @staticmethod
    def get_clips(project_id=None):
        conn = DatabaseConnection.get_connection()
        if project_id is None:
            rows = conn.execute("SELECT * FROM clips ORDER BY id DESC").fetchall()
        else:
            rows = conn.execute("SELECT * FROM clips WHERE project_id = ? ORDER BY id DESC", (project_id,)).fetchall()
        conn.close()
        return [dict(r) for r in rows]


class PublishRepository:
    """Antrean publikasi. Kolom `privacy` hanya boleh private | unlisted | public (default private)."""
    PRIVACY = ("private", "unlisted", "public")
    COLUMNS = {"title", "description", "tags", "privacy", "scheduled_at", "status", "message",
               "remote_id", "remote_url", "attempts", "platform", "account_id", "account_label",
               "views", "likes", "comments", "stats_at", "topic", "thumb_status"}

    @staticmethod
    def _privacy(value) -> str:
        v = str(value or "").strip().lower()
        return v if v in PublishRepository.PRIVACY else "private"

    @staticmethod
    def _row(r) -> dict:
        d = dict(r)
        try:
            d["tags"] = json.loads(d.get("tags") or "[]")
        except Exception:
            d["tags"] = []
        return d

    @staticmethod
    def add_job(file_path: str, title: str, description: str, tags, privacy: str = "private",
                scheduled_at=None, project_id=None, platform: str = "youtube",
                account_id: str = "", account_label: str = "") -> int:
        conn = DatabaseConnection.get_connection()
        cur = conn.execute(
            "INSERT INTO publish_jobs (project_id, platform, file_path, title, description, tags, privacy, scheduled_at, "
            "account_id, account_label) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (project_id, platform, str(file_path), title or "", description or "",
             json.dumps(list(tags or []), ensure_ascii=False), PublishRepository._privacy(privacy), scheduled_at,
             account_id or "", account_label or ""))
        conn.commit()
        job_id = cur.lastrowid
        conn.close()
        return job_id

    @staticmethod
    def get_job(job_id: int):
        conn = DatabaseConnection.get_connection()
        row = conn.execute("SELECT * FROM publish_jobs WHERE id = ?", (job_id,)).fetchone()
        conn.close()
        return PublishRepository._row(row) if row else None

    @staticmethod
    def list_jobs():
        conn = DatabaseConnection.get_connection()
        rows = conn.execute("SELECT * FROM publish_jobs ORDER BY id DESC").fetchall()
        conn.close()
        return [PublishRepository._row(r) for r in rows]

    @staticmethod
    def update_job(job_id: int, **fields) -> None:
        fields = {k: v for k, v in fields.items() if k in PublishRepository.COLUMNS}
        if not fields:
            return
        if "tags" in fields:
            fields["tags"] = json.dumps(list(fields["tags"] or []), ensure_ascii=False)
        if "privacy" in fields:
            fields["privacy"] = PublishRepository._privacy(fields["privacy"])
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn = DatabaseConnection.get_connection()
        conn.execute(f"UPDATE publish_jobs SET {sets} WHERE id = ?", (*fields.values(), job_id))
        conn.commit()
        conn.close()

    @staticmethod
    def delete_job(job_id: int) -> None:
        conn = DatabaseConnection.get_connection()
        conn.execute("DELETE FROM publish_jobs WHERE id = ?", (job_id,))
        conn.commit()
        conn.close()

    @staticmethod
    def queued_paths() -> set:
        """Path klip yang sudah ada di antrean (semua status), agar tidak ditambahkan dua kali."""
        from pathlib import Path
        conn = DatabaseConnection.get_connection()
        rows = conn.execute("SELECT file_path FROM publish_jobs").fetchall()
        conn.close()
        return {str(Path(r["file_path"])) for r in rows}

    @staticmethod
    def queued_pairs() -> set:
        """Pasangan (path klip, id channel) yang sudah ada di antrean: satu klip boleh masuk ke tiap channel sekali."""
        from pathlib import Path
        conn = DatabaseConnection.get_connection()
        rows = conn.execute("SELECT file_path, COALESCE(account_id, '') AS account_id FROM publish_jobs").fetchall()
        conn.close()
        return {(str(Path(r["file_path"])), r["account_id"] or "") for r in rows}

    @staticmethod
    def assign_orphan_jobs(account_id: str, account_label: str) -> int:
        """Job lama (sebelum fitur banyak channel) yang belum punya channel -> diarahkan ke akun ini."""
        conn = DatabaseConnection.get_connection()
        cur = conn.execute("UPDATE publish_jobs SET account_id = ?, account_label = ? "
                           "WHERE COALESCE(account_id, '') = ''", (account_id, account_label))
        conn.commit()
        n = cur.rowcount
        conn.close()
        return n

    @staticmethod
    def reset_stuck_jobs() -> int:
        """Job berstatus 'uploading' saat aplikasi ditutup paksa -> kembali 'pending'."""
        conn = DatabaseConnection.get_connection()
        cur = conn.execute(
            "UPDATE publish_jobs SET status = 'pending', message = ? WHERE status = 'uploading'",
            ("Terhenti saat aplikasi ditutup. Periksa YouTube Studio sebelum mengunggah ulang agar tidak dobel.",))
        conn.commit()
        n = cur.rowcount
        conn.close()
        return n
