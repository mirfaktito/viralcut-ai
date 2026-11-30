"""Logika antrean publikasi (murni, tanpa Qt): data awal dari klip, penjadwalan, dan eksekusi satu job."""
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional

from app.core.clip_sidecar import ClipSidecar
from app.core import publish_smart
from app.core.source_credit import ensure_film_credit, ensure_source_credit
from app.core.youtube_accounts import AccountStore
from app.core import youtube_uploader as yu
from app.core.youtube_uploader import UploadCancelled, YouTubeError, normalize_privacy, upload_job
from app.database.repository import ClipRepository, ProjectRepository, PublishRepository
from app.utils.logger import logger
from app.utils.settings_manager import SettingsManager

SCHEDULE_FMT = "%Y-%m-%d %H:%M"
STATUS_LABELS = {"pending": "⏳ Menunggu", "uploading": "⬆️ Mengunggah", "done": "✅ Terunggah", "failed": "❌ Gagal"}


STATUS_GROUPS = {"all": None, "pending": {"pending", "uploading"}, "done": {"done"}, "failed": {"failed"}}
STATUS_GROUP_LABELS = [("all", "Semua status"), ("pending", "⏳ Menunggu"), ("done", "✅ Terunggah"), ("failed", "❌ Gagal")]


def filter_jobs(jobs: list, account_id: str = "", status_group: str = "all") -> list:
    """Saring antrean menurut channel ('' = semua) dan kelompok status (all/pending/done/failed)."""
    allowed = STATUS_GROUPS.get(status_group)
    return [j for j in jobs
            if (not account_id or (j.get("account_id") or "") == account_id)
            and (allowed is None or j.get("status") in allowed)]


def channel_counts(jobs: list, accounts: list) -> list:
    """[(account_id, label, jumlah_job)] untuk tab kategori channel. Channel terhubung selalu tampil (walau 0 job);
    channel yang sudah dihapus tapi masih punya job tampil dengan tanda '(dihapus)'."""
    counts: dict = {}
    for j in jobs:
        counts[j.get("account_id") or ""] = counts.get(j.get("account_id") or "", 0) + 1
    live = {a.get("id"): a for a in accounts}
    names: dict = {}
    for j in jobs:
        aid = j.get("account_id") or ""
        if aid not in live:
            base = j.get("account_label") or aid or "Tanpa channel"
            names.setdefault(aid, f"{base} (dihapus)" if aid else base)
    out = [(a.get("id"), a.get("label") or a.get("channel_title") or a.get("id"), counts.get(a.get("id"), 0)) for a in accounts]
    out += [(aid, names[aid], counts[aid]) for aid in counts if aid not in live]
    return sorted(out, key=lambda x: x[1].lower())


def prefill_from_clip(file_path: str) -> dict:
    """Judul/deskripsi/tag awal dari file pendamping *.meta.json hasil AI Metadata (bila ada)."""
    meta = ClipSidecar.load(file_path) or {}
    stem = Path(file_path).stem
    title = (meta.get("title") or re.sub(r"[_\-]+", " ", stem)).strip()
    description = (meta.get("caption") or meta.get("description") or "").strip()
    tags = [h.lstrip("#") for h in (meta.get("hashtags") or []) if h and h.strip("#")]
    if meta.get("kind") == "review":      # review film: tanpa link sumber, diganti judul film
        description = ensure_film_credit(description, meta.get("film_title", ""), meta.get("film_year", ""))
    elif SettingsManager.get("publish_source_credit", True):
        src = find_source(file_path, meta)
        if src.get("url"):
            description = ensure_source_credit(description, src["url"], src.get("title", ""), src.get("channel", ""))
    return {"title": title, "description": description, "tags": tags}


def find_source(file_path: str, meta: Optional[dict] = None) -> dict:
    """Link video asli untuk sebuah klip: dari meta.json, atau (klip lama) dari catatan database. {} bila klip dari file lokal."""
    meta = meta if meta is not None else (ClipSidecar.load(file_path) or {})
    if meta.get("kind") == "review":      # klip review tidak pernah mencantumkan link film
        return {}
    if meta.get("source_url"):
        return {"url": meta["source_url"], "title": meta.get("source_title", ""), "channel": meta.get("source_channel", "")}
    try:
        return ClipRepository.get_source_for_clip(file_path)
    except Exception as e:
        logger.warning(f"Gagal mencari link sumber klip: {e}")
        return {}


def _with_source_credit(job: dict) -> dict:
    """Pastikan deskripsi job memuat link video sumber (idempoten). Perubahan disimpan ke antrean agar terlihat di tabel."""
    if not SettingsManager.get("publish_source_credit", True):
        return job
    try:
        src = find_source(job["file_path"])
        if not src.get("url"):
            return job
        new_desc = ensure_source_credit(job.get("description", ""), src["url"], src.get("title", ""), src.get("channel", ""))
        if new_desc != (job.get("description") or "").strip():
            PublishRepository.update_job(job["id"], description=new_desc)
            job = {**job, "description": new_desc}
    except Exception as e:
        logger.warning(f"Gagal menambahkan kredit sumber saat unggah: {e}")
    return job


def apply_credit_to_pending(project_id: Optional[int] = None) -> int:
    """Tambahkan link sumber ke deskripsi semua job yang belum terunggah (pending/failed). Return jumlah job yang berubah."""
    if not SettingsManager.get("publish_source_credit", True):
        return 0
    changed = 0
    for job in PublishRepository.list_jobs():
        if job["status"] not in ("pending", "failed"):
            continue
        if project_id is not None and job.get("project_id") != project_id:
            continue
        if _with_source_credit(job).get("description") != job.get("description"):
            changed += 1
    return changed


def ensure_accounts(settings: Optional[dict] = None) -> list:
    """Siapkan akun YouTube: migrasikan token tunggal lama menjadi 'Channel utama' dan arahkan job lama ke sana.
    Aman dipanggil berulang. Return daftar akun (dengan rahasia; jangan tampilkan ke pengguna)."""
    try:
        acc = AccountStore.migrate_legacy(settings if settings is not None else SettingsManager.load_settings())
        if acc:
            PublishRepository.assign_orphan_jobs(acc["id"], acc["label"])
    except Exception as e:
        logger.warning(f"Migrasi akun YouTube gagal: {e}")
    return AccountStore.list()


def connected_accounts(platform: Optional[str] = None) -> list:
    """Akun yang sudah terhubung (semua platform, atau hanya 'youtube'/'tiktok')."""
    return [a for a in AccountStore.list(platform) if a.get("refresh_token")]


def create_jobs(clips: list, accounts: list, privacy: str, schedule_start: Optional[datetime] = None,
                interval_hours: float = 24.0, channel_offset_min: float = 0.0, smart: Optional[dict] = None,
                assignments: Optional[dict] = None) -> dict:
    """Buat job antrean untuk setiap (klip x channel). Pasangan yang sudah ada dilewati.

    Jadwal biasa: klip ke-i dijadwalkan start + i*interval; channel ke-j digeser j*offset menit (mis. 0 = serentak).
    Jadwal pintar (`smart` = {"max_per_day": int, "slots": ["12:00", ...], "distribute": bool}):
      maksimal N unggahan per channel per hari di jam-jam slot, hari yang sudah penuh dilewati, dan bila
      distribute=True tiap klip hanya masuk ke SATU channel (bergantian) agar tidak ada konten kembar antar channel.
    assignments ({path klip: account_id}) = pengarah topik: tiap klip hanya masuk ke channel yang ditunjuk; klip yang tidak
    ada di assignments (atau bernilai None) tidak dibuat job-nya.
    Return {created, skipped, ids}."""
    existing = PublishRepository.queued_pairs()
    acc_by_id = {a["id"]: a for a in accounts}
    if assignments is not None:
        routed = [(c, acc_by_id[assignments[str(c["path"])]]) for c in clips
                  if assignments.get(str(c["path"])) in acc_by_id]
        clips = [c for c, _ in routed]
    created, skipped, ids = 0, 0, []

    if smart:
        if assignments is not None:
            pairs = routed
        else:
            pairs = (publish_smart.distribute(clips, accounts) if smart.get("distribute")
                     else [(c, a) for c in clips for a in accounts])
        taken = publish_smart.taken_per_day(PublishRepository.list_jobs())
        by_acc = {}
        for c, acc in pairs:
            by_acc.setdefault(acc["id"], []).append((c, acc))
        planned = {}                                   # (path, account_id) -> waktu
        for acc_id, items in by_acc.items():
            todo = [(c, a) for c, a in items if (str(Path(c["path"])), a["id"]) not in existing]
            already = {d: n for (aid, d), n in taken.items() if aid == acc_id}
            times = (publish_smart.plan_schedule(len(todo), schedule_start, int(smart.get("max_per_day", 3)),
                                                 smart.get("slots") or publish_smart.DEFAULT_SLOTS, already)
                     if schedule_start is not None else [None] * len(todo))
            for (c, a), t in zip(todo, times):
                planned[(str(Path(c["path"])), a["id"])] = t
        for c, acc in pairs:                           # urutan = urutan centang
            key = (str(Path(c["path"])), acc["id"])
            if key in existing or key not in planned:
                skipped += 1
                continue
            ids.append(PublishRepository.add_job(
                c["path"], c["title"], c["description"], c["tags"], privacy, scheduled_at=planned[key],
                project_id=c.get("project_id"), platform=acc.get("platform") or "youtube",
                account_id=acc["id"], account_label=acc.get("label", "")))
            existing.add(key)
            created += 1
        return {"created": created, "skipped": skipped, "ids": ids}

    for i, c in enumerate(clips):
        for j, acc in enumerate(accounts):
            if assignments is not None and assignments.get(str(c["path"])) != acc["id"]:
                continue
            key = (str(Path(c["path"])), acc["id"])
            if key in existing:
                skipped += 1
                continue
            when = None
            if schedule_start is not None:
                when = (schedule_start + timedelta(hours=interval_hours * i, minutes=channel_offset_min * j)
                        ).strftime(SCHEDULE_FMT)
            ids.append(PublishRepository.add_job(
                c["path"], c["title"], c["description"], c["tags"], privacy, scheduled_at=when,
                project_id=c.get("project_id"), platform=acc.get("platform") or "youtube",
                account_id=acc["id"], account_label=acc.get("label", "")))
            existing.add(key)
            created += 1
    return {"created": created, "skipped": skipped, "ids": ids}


def schedule_times(start: datetime, count: int, interval_hours: float) -> List[str]:
    return [(start + timedelta(hours=interval_hours * i)).strftime(SCHEDULE_FMT) for i in range(count)]


def parse_schedule(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.strptime(value, SCHEDULE_FMT)
    except ValueError:
        return None


def is_due(job: dict, now: Optional[datetime] = None) -> bool:
    """Job 'pending' yang punya jadwal dan waktunya sudah tiba (tanpa jadwal = hanya jalan manual)."""
    if job.get("status") != "pending":
        return False
    when = parse_schedule(job.get("scheduled_at"))
    return bool(when and when <= (now or datetime.now()))


def natural_key(name: str) -> list:
    """Kunci urut alami: 'part2' < 'part10', 'clip_9' < 'clip_10'."""
    return [int(t) if t.isdigit() else t.casefold() for t in re.split(r"(\d+)", name or "")]


class CheckOrder:
    """Urutan klip sesuai URUTAN DICENTANG pengguna. Klip yang dicentang pertama masuk antrean pertama (mendapat jadwal
    paling awal / id terkecil). 'Pilih semua' menambahkan klip dalam urutan nama alami (part1, part2, part3...)."""

    def __init__(self):
        self._order: List[str] = []

    def set(self, path: str, checked: bool) -> None:
        if checked and path not in self._order:
            self._order.append(path)
        elif not checked and path in self._order:
            self._order.remove(path)

    def add_many(self, paths) -> None:
        for p in sorted(paths, key=lambda x: natural_key(Path(x).name)):
            self.set(p, True)

    def remove_many(self, paths) -> None:
        for p in paths:
            self.set(p, False)

    def contains(self, path: str) -> bool:
        return path in self._order

    def number(self, path: str) -> int:
        """Nomor urut 1-based di antara SEMUA yang dicentang, 0 bila belum dicentang."""
        return self._order.index(path) + 1 if path in self._order else 0

    def pick(self, items: list) -> list:
        """Item (dict ber-key 'path') yang dicentang, diurutkan sesuai urutan centang."""
        rank = {p: i for i, p in enumerate(self._order)}
        return sorted((c for c in items if c["path"] in rank), key=lambda c: rank[c["path"]])


def queue_sort_key(job: dict) -> tuple:
    """Urutan tampilan tabel = urutan unggah: yang menunggu/gagal dulu (berjadwal paling awal di atas, lalu tanpa jadwal
    menurut urutan masuk), yang sudah terunggah di bagian bawah (terbaru di atas)."""
    if job.get("status") == "done":
        return (1, "", -int(job["id"]))
    return (0, job.get("scheduled_at") or "9999-12-31 23:59", int(job["id"]))


def candidate_visible(queued_ids, checked_ids, show_partial: bool) -> bool:
    """Apakah sebuah klip ditampilkan di dialog 'Tambah Klip ke Antrean'?

    - Belum ada di antrean mana pun -> tampil.
    - Sudah ada di antrean (channel mana pun) -> DISEMBUNYIKAN, kecuali pengguna menyalakan 'tampilkan klip yang sudah di
      antrean channel lain' DAN klip itu belum ada di antrean untuk semua channel yang sedang dicentang."""
    queued, checked = set(queued_ids or []), set(checked_ids or [])
    if not queued:
        return True
    if not show_partial:
        return False
    return bool(checked) and not checked <= queued


def queued_ids_for(path: str) -> List[str]:
    """Id channel tempat klip ini sudah ada di antrean (semua status; '' = job lama tanpa channel)."""
    key = str(Path(path))
    return sorted(acc for (p, acc) in PublishRepository.queued_pairs() if p == key)


def collect_candidates(project_id: Optional[int] = None) -> List[dict]:
    """Klip yang bisa ditambahkan ke antrean: klip tercatat di database + file klip di folder output.
    Klip yang sudah ada di antrean untuk SEMUA channel terhubung tidak dikembalikan; klip yang baru ada di sebagian channel
    dikembalikan dengan `queued_ids` (dialog menyembunyikannya secara default, lihat candidate_visible)."""
    queued = PublishRepository.queued_paths()
    pairs = PublishRepository.queued_pairs()
    acc_ids = [a["id"] for a in connected_accounts()]
    names = {p["id"]: p["name"] for p in ProjectRepository.get_all_projects()}
    seen, result = set(), []

    def add(path: str, pid, score=None):
        key = str(Path(path))
        # klip masih jadi kandidat selama belum ada di antrean untuk SEMUA channel terhubung
        in_queue = all((key, a) in pairs for a in acc_ids) if acc_ids else key in queued
        if key in seen or in_queue or not Path(path).exists():
            return
        seen.add(key)
        info = prefill_from_clip(path)
        qids = sorted(a for (p, a) in pairs if p == key)
        result.append({"path": key, "name": Path(path).name, "project_id": pid, "queued_ids": qids,
                       "project_name": names.get(pid, "-") if pid else "-", "score": score, **info})

    for c in ClipRepository.get_clips(project_id):
        add(c["file_path"], c["project_id"], c.get("viral_score"))
    if project_id is None:
        out_dir = Path(SettingsManager.get_output_dir())
        for f in sorted(out_dir.rglob("viral_clip_916_*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True):
            add(str(f), None)
    return result


def run_job(job_id: int, settings: dict, progress_cb: Optional[Callable[[int, int], None]] = None,
            cancel_cb: Optional[Callable[[], bool]] = None) -> tuple:
    """Jalankan satu job. Mengembalikan (status, pesan) dan memperbarui database."""
    job = PublishRepository.get_job(job_id)
    if not job:
        return "failed", "Job tidak ditemukan."
    if job["status"] == "done":
        return "done", job.get("message") or "Sudah terunggah."
    if job["platform"] == "tiktok":
        return _run_tiktok_job(job, settings, progress_cb, cancel_cb)
    if job["platform"] != "youtube":
        PublishRepository.update_job(job_id, status="failed", message=f"Platform '{job['platform']}' belum didukung.")
        return "failed", "Platform belum didukung."

    job = _with_source_credit(job)          # jaring pengaman: link sumber selalu ikut, walau antrean dibuat sebelum link diketahui
    PublishRepository.update_job(job_id, status="uploading", message="Mengunggah...", attempts=int(job["attempts"]) + 1)
    try:
        res = upload_job(job, settings, progress_cb=progress_cb, cancel_cb=cancel_cb)
    except UploadCancelled:
        PublishRepository.update_job(job_id, status="pending", message="Dibatalkan oleh pengguna.")
        return "pending", "Dibatalkan."
    except YouTubeError as e:
        PublishRepository.update_job(job_id, status="failed", message=str(e))
        return "failed", str(e)
    except Exception as e:   # jaringan, disk, dll.
        logger.exception("Unggahan YouTube gagal")
        msg = f"Kesalahan tak terduga: {e}"
        PublishRepository.update_job(job_id, status="failed", message=msg)
        return "failed", msg

    msg = (f"Terunggah ({res['privacy']})" + (f" ke {res['channel']}" if res.get("channel") else "") + "."
           + (f" ⚠️ {res['note']}" if res["note"] else ""))
    msg = with_thumb_note(msg, res.get("thumb", "none"), res.get("thumb_note", ""))
    PublishRepository.update_job(job_id, status="done", remote_id=res["video_id"], remote_url=res["url"],
                                 privacy=normalize_privacy(res["privacy"]), message=msg, thumb_status=res.get("thumb", "none"))
    return "done", msg


def _run_tiktok_job(job: dict, settings: dict, progress_cb=None, cancel_cb=None) -> tuple:
    from app.core import tiktok_uploader as tu
    job_id = job["id"]
    PublishRepository.update_job(job_id, status="uploading", message="Mengunggah ke TikTok...",
                                 attempts=int(job["attempts"]) + 1)
    try:
        res = tu.upload_job(job, settings, progress_cb=progress_cb, cancel_cb=cancel_cb)
    except UploadCancelled:
        PublishRepository.update_job(job_id, status="pending", message="Dibatalkan oleh pengguna.")
        return "pending", "Dibatalkan."
    except tu.TikTokError as e:
        PublishRepository.update_job(job_id, status="failed", message=str(e))
        return "failed", str(e)
    except Exception as e:
        logger.exception("Unggahan TikTok gagal")
        msg = f"Kesalahan tak terduga: {e}"
        PublishRepository.update_job(job_id, status="failed", message=msg)
        return "failed", msg
    label = "draf di kotak masuk TikTok" if res["mode"] == "inbox" else f"TikTok, {res['privacy']}"
    msg = f"Terkirim ({label})" + (f" ke {res['channel']}" if res.get("channel") else "") + "." \
          + (f" ⚠️ {res['note']}" if res["note"] else "")
    PublishRepository.update_job(job_id, status="done", remote_id=res["publish_id"], remote_url=res["url"],
                                 privacy=normalize_privacy(res["privacy"]), message=msg)
    return "done", msg


_THUMB_TAG = re.compile(r"\s*(🖼 Thumbnail terkirim\.|⚠️ Thumbnail:.*)$", re.S)


def with_thumb_note(message: str, status: str, note: str = "") -> str:
    """Tambahkan/ganti catatan thumbnail di akhir pesan (tanpa menumpuk catatan lama)."""
    base = _THUMB_TAG.sub("", message or "").rstrip()
    if status == "ok":
        return f"{base} 🖼 Thumbnail terkirim."
    if status == "failed":
        return f"{base} ⚠️ Thumbnail: {note}"
    return base


def thumb_candidates(jobs: list, ids: Optional[list] = None) -> list:
    """Job selesai yang punya thumbnail di komputer tetapi belum terkirim ke YouTube (status bukan 'ok')."""
    want = set(ids) if ids else None
    out = []
    for j in jobs:
        if want is not None and j["id"] not in want:
            continue
        if (j.get("platform") or "youtube") != "youtube":      # thumbnail kustom hanya untuk YouTube
            continue
        if j.get("status") != "done" or not j.get("remote_id") or j.get("thumb_status") == "ok":
            continue
        if ClipSidecar.thumb_path(j["file_path"]).exists():
            out.append(j)
    return out


BACKFILL_DAILY = 80          # maks thumbnail otomatis per hari (80 x 50 = 4.000 unit; sisanya untuk unggahan & statistik)
BACKFILL_EVERY_SECONDS = 600


def backfill_state(settings: dict, today: str) -> dict:
    st = dict(settings.get("thumb_backfill") or {})
    if st.get("day") != today:
        st = {"day": today, "count": 0, "blocked": ""}
    return st


def backfill_budget(settings: dict, today: str) -> int:
    """Sisa jatah thumbnail otomatis hari ini (0 bila dimatikan, sudah diblokir YouTube hari ini, atau jatah habis)."""
    if not settings.get("thumb_backfill_enabled", True) or not settings.get("youtube_set_thumbnail", True):
        return 0
    st = backfill_state(settings, today)
    return 0 if st["blocked"] else max(0, BACKFILL_DAILY - int(st["count"]))


def record_backfill(res: dict, today: str) -> dict:
    """Catat pemakaian jatah hari ini (dan alasan berhenti, mis. kuota habis / channel belum terverifikasi)."""
    st = backfill_state(SettingsManager.load_settings(), today)
    st["count"] = int(st["count"]) + int(res.get("sent", 0)) + int(res.get("failed", 0))
    if res.get("stopped") and res["stopped"] != "Dibatalkan.":
        st["blocked"] = res["stopped"]
    SettingsManager.save_settings({"thumb_backfill": st})
    return st


def send_thumbnails(job_ids: Optional[list], settings: dict, limit: int = 100,
                    progress_cb: Optional[Callable[[str], None]] = None,
                    cancel_cb: Optional[Callable[[], bool]] = None) -> dict:
    """Kirim thumbnail ke video yang sudah terunggah. Return {sent, failed, skipped_limit, stopped, errors:[str]}.

    Biaya kuota 50 unit/thumbnail (kuota harian bawaan 10.000, unggah video 1.600), jadi dibatasi `limit` per proses."""
    cid, secret = settings.get("youtube_client_id", ""), settings.get("youtube_client_secret", "")
    todo = thumb_candidates(PublishRepository.list_jobs(), job_ids)
    res = {"sent": 0, "failed": 0, "skipped_limit": max(0, len(todo) - limit), "stopped": "", "errors": []}
    for i, job in enumerate(todo[:limit], 1):
        if cancel_cb and cancel_cb():
            res["stopped"] = "Dibatalkan."
            break
        if progress_cb:
            progress_cb(f"Mengirim thumbnail {i}/{min(limit, len(todo))}...")
        account_id = (job.get("account_id") or "").strip() or None
        try:
            yu.set_thumbnail(job["remote_id"], str(ClipSidecar.thumb_path(job["file_path"])),
                             lambda force=False, a=account_id: yu.YouTubeAuth.get_access_token(cid, secret, force, account_id=a))
            PublishRepository.update_job(job["id"], thumb_status="ok", message=with_thumb_note(job.get("message") or "", "ok"))
            res["sent"] += 1
        except YouTubeError as e:
            res["failed"] += 1
            msg = str(e)
            PublishRepository.update_job(job["id"], thumb_status="failed",
                                         message=with_thumb_note(job.get("message") or "", "failed", msg))
            if msg not in res["errors"]:
                res["errors"].append(msg)
            if e.reason in ("quotaExceeded", "dailyLimitExceeded") or "kuota" in msg.lower():
                res["stopped"] = "Kuota harian YouTube API habis; sisanya dilanjutkan besok."
                break
            if e.reason in ("forbidden", "insufficientPermissions") or "thumbnail kustom" in msg:
                res["stopped"] = msg                 # sama untuk semua video di channel itu: berhenti agar tidak sia-sia
                break
        except Exception as e:
            res["failed"] += 1
            res["errors"].append(str(e))
    return res


def jobs_signature(jobs: list, accounts: list) -> tuple:
    """Sidik jari data yang tampil di tabel antrean. Bila sama dengan render sebelumnya, tabel tidak perlu dibangun ulang
    (membangun ratusan baris Qt setiap membuka halaman membuat aplikasi 'Not Responding')."""
    acc = tuple(sorted((a.get("id", ""), a.get("label", ""), a.get("channel_title", "")) for a in accounts))
    rows = tuple((j["id"], j.get("platform"), j.get("account_id"), j.get("account_label"), j.get("title"), j.get("privacy"), j.get("scheduled_at"),
                  j.get("status"), j.get("views"), j.get("likes"), j.get("comments"), j.get("stats_at"), j.get("topic"),
                  j.get("message"), j.get("file_path")) for j in jobs)
    return acc, rows
