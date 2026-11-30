"""Editor thumbnail manual: ubah gaya, palet, judul, latar, ikon/stiker, badge, warna, dan watermark dengan pratinjau langsung.

Hasil disimpan sebagai pengaturan (override) per klip di `.meta.json`, sehingga thumbnail dapat dibuat ulang persis sama
(mis. setelah mengedit judul di Video Editor). Penyusunan tetap lokal, tanpa AI/token.
"""
import random
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QTimer, Qt, QThread, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QSlider, QVBoxLayout, QWidget,
)

from config import TEMP_DIR
from app.core.clip_sidecar import ClipSidecar
from app.core.thumbnail_assets import PALETTE_KEYS, AssetLibrary
from app.core.thumbnail_generator import ThumbnailGenerator
from app.core.thumbnail_layouts import LAYOUTS
from app.utils.logger import logger

INPUT_STYLE = "background-color: #121214; border: 1px solid #27272A; padding: 6px; border-radius: 6px; color: #F3F4F6;"
HINT = "color: #9CA3AF; font-size: 11px;"
LABEL = "color: #F3F4F6; font-weight: bold; font-size: 12px;"
PICK_FILE = "__file__"
PREVIEW_W, PREVIEW_H = 360, 640


class _RenderThread(QThread):
    finished_signal = Signal(bool, str, dict)

    def __init__(self, args: dict):
        super().__init__()
        self.args = args

    def run(self):
        a = self.args
        try:
            result = ThumbnailGenerator.generate(
                a["clip"], a["out"], a["text"], keywords=a["keywords"], settings=a["settings"], frame_time=a["frame_time"],
                base_path=a["base"], layout=a["layout"], seed=a["seed"], palette=a["palette"], overrides=a["overrides"])
            self.finished_signal.emit(True, a["out"], result)
        except Exception as e:
            logger.error(f"Pratinjau thumbnail gagal: {e}")
            self.finished_signal.emit(False, str(e), {})


class _ClickLabel(QLabel):
    clicked = Signal(float, float)           # posisi relatif 0-1 pada gambar

    def mousePressEvent(self, event):
        pos = event.position()
        self.clicked.emit(max(0.0, min(1.0, pos.x() / max(1, self.width()))),
                          max(0.0, min(1.0, pos.y() / max(1, self.height()))))


class ThumbnailEditorDialog(QDialog):
    def __init__(self, parent, clip_path, meta: dict, settings: dict):
        super().__init__(parent)
        self.setWindowTitle("🎨 Edit Thumbnail Manual")
        self.clip_path = Path(clip_path)
        self.meta = meta
        self.settings = settings
        self.lib = AssetLibrary(settings)
        self.seed = int(meta.get("thumbnail_seed", 0))
        self.ov = dict(meta.get("thumbnail_overrides") or {})
        self.result_data: Optional[dict] = None
        self._thread: Optional[_RenderThread] = None
        self._dirty = False
        self._final_pending = False
        self._preview_file = str(TEMP_DIR / f"thumb_edit_{self.clip_path.stem}.jpg")
        self._size_touched = "sticker_size" in self.ov
        self._angle_touched = "sticker_angle" in self.ov

        root = QHBoxLayout(self)
        # ---------------- pratinjau
        left = QVBoxLayout()
        self.lbl_preview = _ClickLabel("Membuat pratinjau...")
        self.lbl_preview.setFixedSize(PREVIEW_W, PREVIEW_H)
        self.lbl_preview.setAlignment(Qt.AlignCenter)
        self.lbl_preview.setCursor(Qt.CrossCursor)
        self.lbl_preview.setStyleSheet("background-color: #09090B; border: 1px solid #3F3F46; border-radius: 6px; color: #6B7280;")
        self.lbl_preview.clicked.connect(self._on_preview_clicked)
        left.addWidget(self.lbl_preview)
        hint = QLabel("💡 Klik pada pratinjau untuk menaruh ikon/stiker di posisi itu.")
        hint.setWordWrap(True)
        hint.setStyleSheet(HINT)
        left.addWidget(hint)
        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet(HINT)
        left.addWidget(self.lbl_status)
        left.addStretch()
        root.addLayout(left)

        # ---------------- kontrol
        right = QVBoxLayout()
        right.setSpacing(4)
        w = QWidget()
        w.setMinimumWidth(430)
        form = QVBoxLayout(w)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(3)

        form.addWidget(self._lbl("Gaya tata letak:"))
        self.combo_layout = QComboBox()
        self.combo_layout.setStyleSheet(INPUT_STYLE)
        self.combo_layout.addItem("Otomatis (ikuti seed klip)", "auto")
        for k, label in LAYOUTS.items():
            self.combo_layout.addItem(label, k)
        form.addWidget(self.combo_layout)

        form.addWidget(self._lbl("Palet warna:"))
        self.combo_palette = QComboBox()
        self.combo_palette.setStyleSheet(INPUT_STYLE)
        self.combo_palette.addItem("Otomatis", "auto")
        for k in PALETTE_KEYS:
            self.combo_palette.addItem(k.capitalize(), k)
        form.addWidget(self.combo_palette)

        form.addWidget(self._lbl("Teks judul di thumbnail:"))
        self.txt_text = QLineEdit(meta.get("thumbnail_text") or meta.get("title", ""))
        self.txt_text.setStyleSheet(INPUT_STYLE)
        form.addWidget(self.txt_text)

        self.combo_bg = self._asset_combo("backgrounds", "Latar belakang (untuk gaya Bingkai warna & Neon):",
                                          none_label="Tanpa gambar (warna palet)", form=form)
        self.combo_sticker = self._asset_combo("overlays", "Ikon / stiker / logo:", none_label="Tanpa ikon", form=form)
        self.combo_badge = self._asset_combo("badges", "Badge / label:", none_label="Tanpa badge", form=form)

        form.addWidget(self._lbl("Teks badge (kosong = otomatis):"))
        self.txt_badge = QLineEdit(str(self.ov.get("badge_text") or ""))
        self.txt_badge.setPlaceholderText("mis. GRATIS, 100 JUTA, TIPS")
        self.txt_badge.setStyleSheet(INPUT_STYLE)
        form.addWidget(self.txt_badge)

        size_row = QHBoxLayout()
        size_row.addWidget(QLabel("Ukuran ikon:"))
        self.slider_size = QSlider(Qt.Horizontal)
        self.slider_size.setRange(120, 700)
        size_row.addWidget(self.slider_size, 1)
        size_row.addWidget(QLabel("Putar:"))
        self.slider_angle = QSlider(Qt.Horizontal)
        self.slider_angle.setRange(-60, 60)
        size_row.addWidget(self.slider_angle, 1)
        btn_reset_pos = QPushButton("↺ Posisi")
        btn_reset_pos.setProperty("class", "secondary-btn")
        btn_reset_pos.setToolTip("Kembalikan posisi, ukuran, dan sudut ikon ke otomatis")
        btn_reset_pos.clicked.connect(self._reset_sticker_geometry)
        size_row.addWidget(btn_reset_pos)
        form.addLayout(size_row)

        color_row = QHBoxLayout()
        self.btn_head = QPushButton("Warna judul")
        self.btn_hl = QPushButton("Warna sorot")
        for b, key in ((self.btn_head, "head_color"), (self.btn_hl, "hl_color")):
            b.setProperty("class", "secondary-btn")
            b.clicked.connect(lambda _=False, k=key: self._pick_color(k))
            color_row.addWidget(b)
        btn_reset_col = QPushButton("↺ Warna")
        btn_reset_col.setProperty("class", "secondary-btn")
        btn_reset_col.clicked.connect(lambda: (self.ov.pop("head_color", None), self.ov.pop("hl_color", None),
                                                self._paint_color_buttons(), self._schedule()))
        color_row.addWidget(btn_reset_col)
        form.addLayout(color_row)

        self.chk_watermark = QCheckBox("Tampilkan watermark")
        self.chk_watermark.setStyleSheet("color: #F3F4F6;")
        form.addWidget(self.chk_watermark)
        right.addWidget(w)

        row = QHBoxLayout()
        b_shuffle = QPushButton("🎲 Acak gaya")
        b_shuffle.setProperty("class", "secondary-btn")
        b_shuffle.clicked.connect(self._shuffle)
        b_reset = QPushButton("↺ Reset semua")
        b_reset.setProperty("class", "secondary-btn")
        b_reset.clicked.connect(self._reset_all)
        row.addWidget(b_shuffle)
        row.addWidget(b_reset)
        right.addLayout(row)
        row2 = QHBoxLayout()
        row2.addStretch()
        b_cancel = QPushButton("Batal")
        b_cancel.setProperty("class", "secondary-btn")
        b_cancel.clicked.connect(self.reject)
        self.btn_save = QPushButton("💾 Simpan & Terapkan")
        self.btn_save.setProperty("class", "primary-btn")
        self.btn_save.clicked.connect(self._save)
        row2.addWidget(b_cancel)
        row2.addWidget(self.btn_save)
        right.addLayout(row2)
        right.addStretch()
        root.addLayout(right)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(450)
        self._timer.timeout.connect(self._render)

        self._load_state()
        for sig in (self.combo_layout.currentIndexChanged, self.combo_palette.currentIndexChanged,
                    self.txt_text.textChanged, self.txt_badge.textChanged, self.slider_size.valueChanged,
                    self.slider_angle.valueChanged, self.chk_watermark.toggled):
            sig.connect(self._on_control_changed)
        self._render()

    # ------------------------------------------------------------------ helpers UI
    @staticmethod
    def _lbl(text: str) -> QLabel:
        l = QLabel(text)
        l.setStyleSheet(LABEL)
        return l

    def _asset_combo(self, category: str, caption: str, none_label: str, form: QVBoxLayout) -> QComboBox:
        form.addWidget(self._lbl(caption))
        combo = QComboBox()
        combo.setStyleSheet(INPUT_STYLE)
        combo.setProperty("category", category)
        combo.addItem("Otomatis (acak dari koleksi)", "auto")
        combo.addItem(none_label, "none")
        for p in self.lib.list(category):
            self._add_asset_item(combo, str(p))
        combo.addItem("📁 Pilih file gambar...", PICK_FILE)
        combo.setProperty("last_index", 0)
        combo.activated.connect(lambda idx, c=combo: self._on_asset_activated(c, idx))
        form.addWidget(combo)
        return combo

    @staticmethod
    def _add_asset_item(combo: QComboBox, path: str) -> None:
        pix = QPixmap(path)
        icon = QIcon(pix.scaled(32, 32, Qt.KeepAspectRatio, Qt.SmoothTransformation)) if not pix.isNull() else QIcon()
        idx = combo.count() - 1 if combo.itemData(combo.count() - 1) == PICK_FILE else combo.count()
        combo.insertItem(idx, icon, Path(path).name, path)

    def _on_asset_activated(self, combo: QComboBox, idx: int):
        if combo.itemData(idx) == PICK_FILE:
            start = str(self.lib.root / (combo.property("category") or ""))
            f, _ = QFileDialog.getOpenFileName(self, "Pilih gambar", start, "Gambar (*.png *.jpg *.jpeg *.webp)")
            if not f:
                combo.setCurrentIndex(int(combo.property("last_index") or 0))
                return
            existing = combo.findData(f)
            if existing < 0:
                self._add_asset_item(combo, f)
                existing = combo.findData(f)
            combo.setCurrentIndex(existing)
        combo.setProperty("last_index", combo.currentIndex())
        self._on_control_changed()

    def _select_asset(self, combo: QComboBox, value):
        value = value or "auto"
        idx = combo.findData(value)
        if idx < 0 and value not in ("auto", "none") and Path(str(value)).exists():
            self._add_asset_item(combo, str(value))
            idx = combo.findData(value)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.setProperty("last_index", combo.currentIndex())

    def _paint_color_buttons(self):
        for b, key in ((self.btn_head, "head_color"), (self.btn_hl, "hl_color")):
            c = self.ov.get(key)
            b.setStyleSheet(f"border-left: 14px solid {c};" if c else "")

    def _pick_color(self, key: str):
        c = QColorDialog.getColor(QColor(self.ov.get(key) or "#FFFFFF"), self, "Pilih warna")
        if c.isValid():
            self.ov[key] = c.name().upper()
            self._paint_color_buttons()
            self._schedule()

    # ------------------------------------------------------------------ state
    def _load_state(self):
        m = self.meta
        for combo, key in ((self.combo_layout, "thumbnail_layout_pref"), (self.combo_palette, "thumbnail_palette_pref")):
            idx = combo.findData(m.get(key, "auto"))
            combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._select_asset(self.combo_bg, self.ov.get("background"))
        self._select_asset(self.combo_sticker, self.ov.get("sticker"))
        self._select_asset(self.combo_badge, self.ov.get("badge"))
        self.slider_size.setValue(int(self.ov.get("sticker_size") or 340))
        self.slider_angle.setValue(int(self.ov.get("sticker_angle") or 0))
        self.chk_watermark.setChecked(self.ov.get("watermark") is not False)
        self._paint_color_buttons()

    def _collect_overrides(self) -> dict:
        ov = {k: v for k, v in self.ov.items() if k in ("head_color", "hl_color", "sticker_pos")}
        for key, combo in (("background", self.combo_bg), ("sticker", self.combo_sticker), ("badge", self.combo_badge)):
            v = combo.currentData()
            if v and v not in ("auto", PICK_FILE):
                ov[key] = v
        if self.txt_badge.text().strip():
            ov["badge_text"] = self.txt_badge.text().strip()
        if self._size_touched:
            ov["sticker_size"] = self.slider_size.value()
        if self._angle_touched:
            ov["sticker_angle"] = self.slider_angle.value()
        if not self.chk_watermark.isChecked():
            ov["watermark"] = False
        return ov

    def _on_control_changed(self, *_):
        sender = self.sender()
        if sender is self.slider_size:
            self._size_touched = True
        elif sender is self.slider_angle:
            self._angle_touched = True
        self._schedule()

    def _on_preview_clicked(self, nx: float, ny: float):
        if self.combo_sticker.currentData() == "none":
            self._select_asset(self.combo_sticker, "auto")
        self.ov["sticker_pos"] = [round(nx, 4), round(ny, 4)]
        self._schedule()

    def _reset_sticker_geometry(self):
        self.ov.pop("sticker_pos", None)
        self._size_touched = self._angle_touched = False
        self.slider_size.blockSignals(True)
        self.slider_angle.blockSignals(True)
        self.slider_size.setValue(340)
        self.slider_angle.setValue(0)
        self.slider_size.blockSignals(False)
        self.slider_angle.blockSignals(False)
        self._schedule()

    def _shuffle(self):
        self.seed = random.randint(1, 10**6)
        self.ov.pop("sticker_pos", None)
        self._schedule()

    def _reset_all(self):
        self.ov = {}
        self._size_touched = self._angle_touched = False
        for c in (self.combo_bg, self.combo_sticker, self.combo_badge):
            self._select_asset(c, "auto")
        self.combo_layout.setCurrentIndex(0)
        self.combo_palette.setCurrentIndex(0)
        self.txt_badge.clear()
        self.chk_watermark.setChecked(True)
        self.slider_size.setValue(340)
        self.slider_angle.setValue(0)
        self._paint_color_buttons()
        self._schedule()

    # ------------------------------------------------------------------ render
    def _schedule(self):
        self._dirty = True
        self._timer.start()

    def _args(self, out: str) -> dict:
        base = ClipSidecar.base_path(self.clip_path)
        return {"clip": str(self.clip_path), "out": out, "text": self.txt_text.text().strip() or self.meta.get("title", ""),
                "keywords": self.meta.get("keywords", []), "settings": self.settings,
                "frame_time": self.meta.get("thumbnail_frame_time"), "base": str(base),
                "layout": self.combo_layout.currentData() or "auto", "seed": self.seed,
                "palette": self.combo_palette.currentData() or "auto", "overrides": self._collect_overrides()}

    def _render(self, final: bool = False):
        if self._thread is not None and self._thread.isRunning():
            self._dirty = True                      # jalankan lagi setelah yang sekarang selesai
            self._final_pending = self._final_pending or final
            return
        self._dirty = False
        out = str(ClipSidecar.thumb_path(self.clip_path)) if final else self._preview_file
        self.lbl_status.setText("⏳ Menyusun thumbnail..." if not final else "💾 Menyimpan...")
        self._thread = _RenderThread(self._args(out))
        self._thread.finished_signal.connect(lambda ok, info, res, f=final: self._on_rendered(ok, info, res, f))
        self._thread.start()

    def _on_rendered(self, ok: bool, info: str, res: dict, final: bool):
        if ok:
            self._last_result = res
            if final and not self._dirty:
                self._finish(res)
                return
            if not final:
                pix = QPixmap(info)
                if not pix.isNull():
                    self.lbl_preview.setPixmap(pix.scaled(PREVIEW_W, PREVIEW_H, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                self.lbl_status.setText(f"Gaya: {LAYOUTS.get(res.get('layout'), '')} · palet {res.get('palette', '')}")
        else:
            self.lbl_status.setText(f"⚠️ Gagal: {info[:140]}")
            self.btn_save.setEnabled(True)
            self._final_pending = False
        if self._dirty or self._final_pending:
            final_next = final or self._final_pending
            self._final_pending = False
            self._render(final=final_next)

    def _save(self):
        self.btn_save.setEnabled(False)
        self._timer.stop()
        self._render(final=True)

    def _finish(self, res: dict):
        ov = self._collect_overrides()
        self.result_data = {
            "thumbnail_text": self.txt_text.text().strip(),
            "thumbnail_layout_pref": self.combo_layout.currentData() or "auto",
            "thumbnail_palette_pref": self.combo_palette.currentData() or "auto",
            "thumbnail_seed": self.seed,
            "thumbnail_overrides": ov,
            "thumbnail_layout": res.get("layout", ""),
            "thumbnail_palette": res.get("palette", ""),
            "thumbnail_frame_time": res.get("frame_time"),
        }
        self.accept()
