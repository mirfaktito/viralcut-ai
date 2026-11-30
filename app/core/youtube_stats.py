"""Ambil statistik (views/like/komentar) video yang sudah diunggah lewat YouTube Data API v3 `videos.list`.

Hanya memakai scope youtube.readonly yang SUDAH diminta aplikasi, jadi tidak perlu menghubungkan ulang channel.
Biaya kuota: 1 unit per 50 video. Retensi/swipe-away butuh YouTube Analytics API (scope lain) dan tidak diambil di sini.
"""
import time
import urllib.parse
from collections import defaultdict
from typing import Callable, Dict, List

from app.core import youtube_uploader as yu
from app.database.repository import PublishRepository

VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
BATCH = 50


def parse_statistics(body: dict) -> Dict[str, dict]:
    """{video_id: {views, likes, comments}} dari balasan videos.list. Statistik yang disembunyikan -> 0."""
    out = {}
    for it in (body or {}).get("items", []) or []:
        st = it.get("statistics") or {}
        out[it.get("id", "")] = {"views": int(st.get("viewCount", 0) or 0),
                                 "likes": int(st.get("likeCount", 0) or 0),
                                 "comments": int(st.get("commentCount", 0) or 0)}
    out.pop("", None)
    return out


def fetch_batch(video_ids: List[str], token: str) -> Dict[str, dict]:
    url = VIDEOS_URL + "?" + urllib.parse.urlencode({"part": "statistics", "id": ",".join(video_ids), "maxResults": BATCH})
    status, _, body = yu._http("GET", url, {"Authorization": f"Bearer {token}"}, timeout=30)
    if status != 200:
        raise yu._api_error(status, body)
    return parse_statistics(yu._json(body))


def refresh_stats(settings: dict, progress_cb: Callable[[str], None] = None) -> dict:
    """Perbarui statistik semua job 'done' (dikelompokkan per channel). Return {updated, missing, errors:[str]}."""
    cid, secret = settings.get("youtube_client_id", ""), settings.get("youtube_client_secret", "")
    groups: Dict[str, List[dict]] = defaultdict(list)
    for j in PublishRepository.list_jobs():
        if j["status"] == "done" and j.get("remote_id") and (j.get("platform") or "youtube") == "youtube":
            groups[(j.get("account_id") or "")].append(j)
    updated = missing = 0
    errors: List[str] = []
    now = time.strftime("%Y-%m-%d %H:%M")
    for account_id, jobs in groups.items():
        try:
            token = yu.YouTubeAuth.get_access_token(cid, secret, False, account_id=account_id or None)
            for i in range(0, len(jobs), BATCH):
                chunk = jobs[i:i + BATCH]
                if progress_cb:
                    progress_cb(f"Mengambil statistik {i + len(chunk)}/{len(jobs)}...")
                stats = fetch_batch([j["remote_id"] for j in chunk], token)
                for j in chunk:
                    st = stats.get(j["remote_id"])
                    if st is None:           # video dihapus / privat dari akun lain
                        missing += 1
                        continue
                    PublishRepository.update_job(j["id"], views=st["views"], likes=st["likes"],
                                                 comments=st["comments"], stats_at=now)
                    updated += 1
        except yu.YouTubeError as e:
            errors.append(str(e))
    return {"updated": updated, "missing": missing, "errors": errors}
