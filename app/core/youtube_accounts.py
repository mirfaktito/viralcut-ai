"""Penyimpanan banyak channel/akun YouTube (v1.13.0).

Tiap channel = satu "akun" berisi refresh token + kredensial OAuth yang dipakai saat otorisasi (refresh token terikat ke
Client ID yang menerbitkannya, jadi Client ID/Secret ikut disimpan per akun; ini juga memungkinkan tiap channel memakai
project Google Cloud berbeda sehingga kuota API harian tidak dibagi bersama).

File: youtube_accounts.json di folder aplikasi (isinya rahasia seperti youtube_token.json; jangan dibagikan).
Token tunggal lama (youtube_token.json) dimigrasikan otomatis menjadi akun pertama; file lama tidak dihapus.
"""
import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from config import BASE_DIR
from app.utils.logger import logger

ACCOUNTS_FILE = BASE_DIR / "youtube_accounts.json"
LEGACY_TOKEN_FILE = BASE_DIR / "youtube_token.json"
_LOCK = threading.RLock()


def public_view(acc: Optional[dict]) -> dict:
    """Salinan akun tanpa rahasia, aman untuk UI/log."""
    if not acc:
        return {}
    return {"id": acc["id"], "platform": acc.get("platform") or "youtube", "mode": acc.get("mode", ""),
            "label": acc.get("label", ""), "channel_id": acc.get("channel_id", ""),
            "channel_title": acc.get("channel_title", ""), "connected": bool(acc.get("refresh_token")),
            "has_own_credentials": bool(acc.get("client_id") and acc.get("client_secret"))}


class AccountStore:
    path: Path = ACCOUNTS_FILE
    legacy_path: Path = LEGACY_TOKEN_FILE

    # ---- baca/tulis (atomik)
    @classmethod
    def _read(cls) -> dict:
        try:
            data = json.loads(Path(cls.path).read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("accounts"), list):
                return data
        except Exception:
            pass
        return {"version": 1, "accounts": []}

    @classmethod
    def _write(cls, data: dict) -> None:
        p = Path(cls.path)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
        try:
            os.chmod(p, 0o600)       # di Windows tidak berpengaruh; aman diabaikan
        except OSError:
            pass

    # ---- API
    @classmethod
    def list(cls, platform: Optional[str] = None) -> List[dict]:
        """Semua akun; `platform` ('youtube'/'tiktok') menyaring. Akun lama tanpa field platform = youtube."""
        with _LOCK:
            return [dict(a) for a in cls._read()["accounts"]
                    if platform is None or (a.get("platform") or "youtube") == platform]

    @classmethod
    def get(cls, account_id: Optional[str]) -> Optional[dict]:
        if not account_id:
            return None
        with _LOCK:
            for a in cls._read()["accounts"]:
                if a.get("id") == account_id:
                    return dict(a)
        return None

    @classmethod
    def default(cls, platform: str = "youtube") -> Optional[dict]:
        """Akun yang dipakai bila sebuah job belum menunjuk channel: akun terhubung pertama (YouTube)."""
        with _LOCK:
            accs = [a for a in cls._read()["accounts"] if (a.get("platform") or "youtube") == platform]
            for a in accs:
                if a.get("refresh_token"):
                    return dict(a)
            return dict(accs[0]) if accs else None

    @classmethod
    def find_by_channel(cls, channel_id: str, platform: str = "youtube") -> Optional[dict]:
        if not channel_id:
            return None
        with _LOCK:
            for a in cls._read()["accounts"]:
                if a.get("channel_id") == channel_id and (a.get("platform") or "youtube") == platform:
                    return dict(a)
        return None

    @classmethod
    def add(cls, **fields) -> dict:
        with _LOCK:
            data = cls._read()
            acc = {"id": uuid.uuid4().hex[:8], "platform": "youtube", "label": "", "channel_id": "", "channel_title": "", "client_id": "",
                   "client_secret": "", "access_token": "", "refresh_token": "", "expires_at": 0.0,
                   "added_at": time.strftime("%Y-%m-%d %H:%M:%S")}
            acc.update({k: v for k, v in fields.items() if k != "id"})
            if not acc["label"]:
                acc["label"] = acc["channel_title"] or f"Channel {len(data['accounts']) + 1}"
            data["accounts"].append(acc)
            cls._write(data)
            return dict(acc)

    @classmethod
    def update(cls, account_id: str, **fields) -> Optional[dict]:
        with _LOCK:
            data = cls._read()
            for a in data["accounts"]:
                if a.get("id") == account_id:
                    a.update({k: v for k, v in fields.items() if k != "id"})
                    cls._write(data)
                    return dict(a)
        return None

    @classmethod
    def remove(cls, account_id: str) -> bool:
        with _LOCK:
            data = cls._read()
            kept = [a for a in data["accounts"] if a.get("id") != account_id]
            if len(kept) == len(data["accounts"]):
                return False
            data["accounts"] = kept
            cls._write(data)
            return True

    @classmethod
    def any_connected(cls, platform: str = "youtube") -> bool:
        return any(a.get("refresh_token") for a in cls.list(platform))

    @classmethod
    def unique_label(cls, wanted: str) -> str:
        """Nama tampilan unik (tabel Publish memakainya untuk membedakan channel)."""
        labels = {a.get("label", "").casefold() for a in cls.list()}
        base, n, label = (wanted or "Channel").strip() or "Channel", 2, (wanted or "Channel").strip() or "Channel"
        while label.casefold() in labels:
            label = f"{base} ({n})"
            n += 1
        return label

    # ---- migrasi token tunggal lama -> akun pertama
    @classmethod
    def migrate_legacy(cls, settings: Optional[dict] = None) -> Optional[dict]:
        """Bila belum ada file akun tetapi youtube_token.json berisi refresh token, jadikan akun 'Channel utama'.
        Return akun hasil migrasi (atau None bila tidak ada yang perlu dimigrasikan)."""
        with _LOCK:
            if Path(cls.path).exists():
                return None
            try:
                tok = json.loads(Path(cls.legacy_path).read_text(encoding="utf-8"))
            except Exception:
                return None
            if not tok.get("refresh_token"):
                return None
            s = settings or {}
            acc = cls.add(label="Channel utama", client_id=(s.get("youtube_client_id") or "").strip(),
                          client_secret=(s.get("youtube_client_secret") or "").strip(),
                          access_token=tok.get("access_token", ""), refresh_token=tok["refresh_token"],
                          expires_at=float(tok.get("expires_at", 0.0)))
            logger.info("Akun YouTube lama dimigrasikan menjadi 'Channel utama'.")
            return acc
