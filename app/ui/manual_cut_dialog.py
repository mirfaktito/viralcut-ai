"""Dialog potong klip manual: tentukan awal/akhir (mm:ss atau detik); rentang > batas Short bisa dibagi otomatis."""
from typing import List, Optional, Tuple

from PySide6.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from app.core.clip_limits import MIN_CLIP_SECONDS, SHORT_MAX_SECONDS, format_time, parse_time, split_range

INPUT_STYLE = ("background-color: #121214; border: 1px solid #27272A; padding: 6px; border-radius: 6px; color: #F3F4F6;")
HINT = "color: #9CA3AF; font-size: 12px;"


class ManualCutDialog(QDialog):
    def __init__(self, parent=None, units=None, video_duration: Optional[float] = None,
                 start: Optional[float] = None, end: Optional[float] = None, title: str = "✂️ Potong Klip Manual",
                 auto_split: bool = True):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(460)
        self.units = units or []
        self.video_duration = video_duration
        self._ranges: List[Tuple[float, float]] = []

        lay = QVBoxLayout(self)
        info = QLabel(f"Isi waktu mulai & selesai (contoh 12:30 atau 750.5). Batas satu video Short: "
                      f"{SHORT_MAX_SECONDS:.1f} detik."
                      + (f"\nDurasi video sumber: {format_time(video_duration)}" if video_duration else ""))
        info.setWordWrap(True)
        info.setStyleSheet(HINT)
        lay.addWidget(info)

        row = QHBoxLayout()
        self.txt_start = QLineEdit(format_time(start) if start is not None else "")
        self.txt_start.setPlaceholderText("Mulai, mis. 12:30")
        self.txt_end = QLineEdit(format_time(end) if end is not None else "")
        self.txt_end.setPlaceholderText("Selesai, mis. 14:05")
        for w in (self.txt_start, self.txt_end):
            w.setStyleSheet(INPUT_STYLE)
            w.textChanged.connect(self._refresh)
            row.addWidget(w)
        lay.addLayout(row)

        self.chk_split = QCheckBox(f"Bagi otomatis jadi beberapa bagian (di batas kalimat) bila lebih dari {SHORT_MAX_SECONDS:.1f} detik")
        self.chk_split.setChecked(auto_split)
        self.chk_split.setStyleSheet("color: #F3F4F6; font-size: 13px;")
        self.chk_split.toggled.connect(self._refresh)
        lay.addWidget(self.chk_split)

        self.lbl_result = QLabel("")
        self.lbl_result.setWordWrap(True)
        self.lbl_result.setStyleSheet("color: #F3F4F6; font-size: 13px;")
        lay.addWidget(self.lbl_result)

        btns = QHBoxLayout()
        btns.addStretch()
        self.btn_cancel = QPushButton("Batal")
        self.btn_cancel.setProperty("class", "secondary-btn")
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok = QPushButton("✅ Simpan")
        self.btn_ok.setProperty("class", "primary-btn")
        self.btn_ok.clicked.connect(self.accept)
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_ok)
        lay.addLayout(btns)
        self._refresh()

    # ------------------------------------------------------------------
    def _refresh(self, *_):
        self._ranges, msg, ok = self.compute()
        self.lbl_result.setText(msg)
        self.btn_ok.setEnabled(ok)

    def compute(self):
        """Return (rentang, pesan, valid?). Murni terhadap isi field; dipakai juga untuk pengujian."""
        a, b = parse_time(self.txt_start.text()), parse_time(self.txt_end.text())
        if a is None or b is None:
            return [], "Isi waktu mulai dan selesai dengan format mm:ss atau detik.", False
        if self.video_duration and b > self.video_duration + 0.01:
            b = self.video_duration
        if b - a < MIN_CLIP_SECONDS:
            return [], f"Durasi minimal {MIN_CLIP_SECONDS:.0f} detik (saat ini {max(0.0, b - a):.1f} d).", False
        total = b - a
        if total <= SHORT_MAX_SECONDS:
            return [(a, b)], f"✅ Durasi {total:.1f} detik — masuk batas Short.", True
        if self.chk_split.isChecked():
            parts = split_range(a, b, self.units)
            lines = [f"• Part {i}: {format_time(x)} – {format_time(y)} ({y - x:.1f} d)" for i, (x, y) in enumerate(parts, 1)]
            return parts, f"⚠️ {total:.1f} detik melebihi batas. Dibagi jadi {len(parts)} klip:\n" + "\n".join(lines), True
        cut = (a, round(a + SHORT_MAX_SECONDS, 2))
        return [cut], (f"⚠️ {total:.1f} detik melebihi batas Short. Hanya {SHORT_MAX_SECONDS:.1f} detik pertama "
                       f"yang diambil ({format_time(cut[0])} – {format_time(cut[1])})."), True

    def ranges(self) -> List[Tuple[float, float]]:
        return list(self._ranges)
