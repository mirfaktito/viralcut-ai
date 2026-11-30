"""Parser JSON toleran untuk balasan LLM.

Model kecil/gratis (mis. gpt-oss-20b di Groq) sering mengirim JSON yang hampir benar: tanda kutip ganda tak di-escape di
dalam teks narasi (dialog dikutip), koma berlebih, atau terpotong di tengah. `json.loads` biasa langsung gagal
(\"Expecting ',' delimiter\"). Di sini balasan dibersihkan dulu, dan bila tetap gagal, isi yang valid DISELAMATKAN dengan
regex sehingga satu kesalahan kecil tidak membuang seluruh naskah satu part.
"""
import json
import re
from typing import Dict, Optional


def _strip_fences(raw: str) -> str:
    raw = (raw or "").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I)
    return raw.strip()


def _unescape(text: str) -> str:
    text = text.replace('\\"', '"').replace("\\n", " ").replace("\\t", " ").replace("\\/", "/")
    return re.sub(r"\s+", " ", text).strip()


def lenient_json_object(raw: str) -> Optional[dict]:
    """Objek JSON dari balasan LLM, atau None bila tidak bisa dibaca (tanpa salvage)."""
    raw = _strip_fences(raw)
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    if not m:
        return None
    cand = m.group(0)
    for text in (cand, re.sub(r",\s*([}\]])", r"\1", cand)):         # kedua: buang koma menggantung
        try:
            obj = json.loads(text)
            return obj if isinstance(obj, dict) else None
        except (json.JSONDecodeError, ValueError):
            continue
    return None


_ITEM = re.compile(r'"id"\s*:\s*"?(\d+)"?\s*,\s*"text"\s*:\s*"(.*?)"\s*(?:}|,\s*"id")', re.DOTALL)
_TITLE = re.compile(r'"part_title"\s*:\s*"(.*?)"\s*,\s*"(?:summary|narrations)"', re.DOTALL)
_SUMMARY = re.compile(r'"summary"\s*:\s*"(.*?)"\s*,\s*"narrations"', re.DOTALL)


def salvage_narrations(raw: str) -> Dict:
    """Selamatkan {title, summary, map{id: teks}} dari balasan yang JSON-nya rusak/terpotong."""
    raw = _strip_fences(raw)
    mapping = {m.group(1): _unescape(m.group(2)) for m in _ITEM.finditer(raw)}
    t = _TITLE.search(raw)
    s = _SUMMARY.search(raw)
    return {"title": _unescape(t.group(1)) if t else "", "summary": _unescape(s.group(1)) if s else "", "map": mapping}


def parse_narration_reply(raw: str) -> Dict:
    """{title, summary, map{id(str): teks}}. Raise ValueError bila tidak ada narasi yang bisa dipakai."""
    obj = lenient_json_object(raw)
    if obj is not None:
        items = obj.get("narrations")
        mapping = {}
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and "id" in it and "text" in it:
                    mapping[str(it["id"])] = str(it["text"])
        elif isinstance(items, dict):
            mapping = {str(k): str(v) for k, v in items.items()}
        if mapping:
            return {"title": str(obj.get("part_title", "") or ""), "summary": str(obj.get("summary", "") or ""),
                    "map": mapping}
    salv = salvage_narrations(raw)
    if salv["map"]:
        return salv
    raise ValueError("Balasan LLM tidak berisi narasi yang bisa dibaca.")
