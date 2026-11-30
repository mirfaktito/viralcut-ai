"""Jadwal pintar & ringkasan performa unggahan (logika murni, tanpa Qt / jaringan).

Jadwal pintar:
  * Maksimal N unggahan per channel per hari (bukan menumpuk 7+ klip dalam sehari).
  * Unggahan diletakkan di jam-jam tertentu (slot), disebar rata di dalam hari.
  * Hari yang sudah penuh (berdasarkan antrean yang ada) dilewati.
  * Opsional: satu klip hanya ke SATU channel (bergantian), bukan klip yang sama ke semua channel.

Slot jam default hanyalah titik awal untuk diuji; sesuaikan dengan grafik "Kapan penonton Anda online" di YouTube Studio.
"""
import re
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

SCHEDULE_FMT = "%Y-%m-%d %H:%M"
DEFAULT_SLOTS = ["12:00", "18:00", "20:00"]
DEFAULT_MAX_PER_DAY = 3
MAX_DAYS_AHEAD = 365


def parse_slots(text) -> List[str]:
    """'12:00, 18.30 20' -> ['12:00', '18:30', '20:00'] (unik, terurut). Format salah diabaikan."""
    if isinstance(text, (list, tuple)):
        text = ",".join(str(t) for t in text)
    out = set()
    for m in re.finditer(r"(\d{1,2})\s*[:.]\s*(\d{2})|(?<![\d:.])(\d{1,2})(?![\d:.])", str(text or "")):
        if m.group(1) is not None:
            h, mi = int(m.group(1)), int(m.group(2))
        else:
            h, mi = int(m.group(3)), 0
        if 0 <= h <= 23 and 0 <= mi <= 59:
            out.add(f"{h:02d}:{mi:02d}")
    return sorted(out)


def pick_slots(slots: List[str], n: int) -> List[str]:
    """Pilih n slot yang tersebar rata dari daftar slot terurut (n >= len -> semua)."""
    slots = sorted(slots)
    if n >= len(slots):
        return slots
    if n <= 0:
        return []
    if n == 1:
        return [slots[len(slots) // 2]] if len(slots) > 2 else [slots[0]]
    idx = sorted({round(k * (len(slots) - 1) / (n - 1)) for k in range(n)})
    return [slots[i] for i in idx]


def taken_per_day(jobs: List[dict]) -> Dict[Tuple[str, str], int]:
    """Hitung unggahan berjadwal per (account_id, 'YYYY-MM-DD') dari antrean yang ada (yang gagal tidak dihitung)."""
    taken: Dict[Tuple[str, str], int] = defaultdict(int)
    for j in jobs:
        when = j.get("scheduled_at") or ""
        if not when or j.get("status") == "failed":
            continue
        taken[(j.get("account_id") or "", when[:10])] += 1
    return taken


def plan_schedule(count: int, start: datetime, max_per_day: int, slots: List[str],
                  already: Optional[Dict[str, int]] = None) -> List[str]:
    """Waktu untuk `count` unggahan satu channel, mulai dari `start`.

    already: {'YYYY-MM-DD': jumlah unggahan yang sudah terjadwal hari itu} untuk channel yang sama (diperbarui di tempat)."""
    slots = parse_slots(slots) or list(DEFAULT_SLOTS)
    max_per_day = max(1, int(max_per_day))
    already = already if already is not None else {}
    out: List[str] = []
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    for _ in range(MAX_DAYS_AHEAD):
        if len(out) >= count:
            break
        key = day.strftime("%Y-%m-%d")
        room = max_per_day - already.get(key, 0)
        if room > 0:
            for s in pick_slots(slots, min(room, len(slots))):
                h, mi = map(int, s.split(":"))
                t = day.replace(hour=h, minute=mi)
                if t < start:
                    continue
                out.append(t.strftime(SCHEDULE_FMT))
                already[key] = already.get(key, 0) + 1
                if len(out) >= count or already[key] >= max_per_day:
                    break
        day += timedelta(days=1)
    return out


def distribute(clips: list, accounts: list) -> List[Tuple[dict, dict]]:
    """Satu klip -> satu channel, bergantian (klip 1 -> channel A, klip 2 -> channel B, ...)."""
    if not accounts:
        return []
    return [(c, accounts[i % len(accounts)]) for i, c in enumerate(clips)]


# ---------------------------------------------------------------------------------------- ringkasan performa
def hour_of(job: dict) -> Optional[int]:
    try:
        return datetime.strptime(job.get("scheduled_at") or "", SCHEDULE_FMT).hour
    except ValueError:
        return None


def performance_summary(jobs: List[dict], top: int = 3) -> dict:
    """Ringkas performa dari job berstatus done yang punya statistik.

    Return {n, total_views, avg_views, best:[job], worst:[job], by_hour:[(jam, rata2_views, jumlah)]}"""
    rows = [j for j in jobs if j.get("status") == "done" and j.get("remote_id") and j.get("views") is not None]
    if not rows:
        return {"n": 0, "total_views": 0, "avg_views": 0.0, "best": [], "worst": [], "by_hour": []}
    ranked = sorted(rows, key=lambda j: int(j["views"]), reverse=True)
    total = sum(int(j["views"]) for j in rows)
    hours: Dict[int, List[int]] = defaultdict(list)
    for j in rows:
        h = hour_of(j)
        if h is not None:
            hours[h].append(int(j["views"]))
    by_hour = sorted(((h, sum(v) / len(v), len(v)) for h, v in hours.items()), key=lambda x: x[1], reverse=True)
    k = min(top, len(ranked))
    return {"n": len(rows), "total_views": total, "avg_views": total / len(rows),
            "best": ranked[:k], "worst": ranked[::-1][:k] if len(ranked) > k else [], "by_hour": by_hour}


def format_summary(s: dict) -> str:
    if not s["n"]:
        return "Belum ada video terunggah yang punya statistik."
    lines = [f"{s['n']} video • total {s['total_views']:,} views • rata-rata {s['avg_views']:.0f} views/video", "",
             "🏆 Terbaik:"]
    for j in s["best"]:
        lines.append(f"  {int(j['views']):>6,} views  {j.get('title', '')[:70]}")
    if s["worst"]:
        lines += ["", "🐌 Terendah:"]
        for j in s["worst"]:
            lines.append(f"  {int(j['views']):>6,} views  {j.get('title', '')[:70]}")
    if s["by_hour"]:
        lines += ["", "🕒 Rata-rata views menurut jam jadwal unggah:"]
        for h, avg, n in s["by_hour"][:5]:
            lines.append(f"  {h:02d}:00  → {avg:.0f} views ({n} video)")
        if all(n < 3 for _, _, n in s["by_hour"]):
            lines.append("  (contoh masih sedikit; jangan simpulkan dari angka ini dulu)")
    lines += ["", "Pola yang menang → ulangi topik, hook, dan durasi yang sama. Views belum menunjukkan retensi; "
                  "cek 'Tayangan vs ditonton' di YouTube Studio."]
    return "\n".join(lines)
