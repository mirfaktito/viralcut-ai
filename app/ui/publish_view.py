"""Halaman Publish: antrean unggahan ke YouTube (privasi default PRIVAT, bisa dijadwalkan)."""
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QDateTime, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateTimeEdit, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QInputDialog, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QTabBar, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.ui.link_preview import LinkPreviewLabel
from app.ui.tiktok_panel import TikTokPanel
from app.core.publish_queue import (
    SCHEDULE_FMT, STATUS_GROUP_LABELS, channel_counts, filter_jobs, jobs_signature, STATUS_LABELS, CheckOrder, candidate_visible, collect_candidates, connected_accounts, create_jobs, ensure_accounts, is_due,
    prefill_from_clip, queue_sort_key, queued_ids_for, schedule_times,
)
from app.core import publish_smart, topic_router
from app.core.publish_worker import PublishWorkerThread, StatsThread, ThumbThread, TopicRouteThread, YouTubeAuthThread
from app.core.youtube_accounts import AccountStore
from app.core.youtube_uploader import PRIVACY_LABELS, PRIVACY_VALUES, YouTubeAuth, normalize_privacy
from app.database.repository import PublishRepository
from app.utils.logger import logger
from app.utils.settings_manager import SettingsManager

QT_DT_FORMAT = "yyyy-MM-dd HH:mm"      # sama dengan SCHEDULE_FMT di publish_queue
INPUT_STYLE = "background-color: #121214; border: 1px solid #27272A; padding: 6px; border-radius: 6px; color: #F3F4F6;"
COL_FILE, COL_CHANNEL, COL_TITLE, COL_PRIVACY, COL_SCHEDULE, COL_STATUS, COL_VIEWS, COL_TOPIC, COL_MSG = range(9)

HELP_TEXT = (
    "Cara mendapatkan Client ID (sekali saja, gratis): "
    "① buka console.cloud.google.com → buat project → "
    "② APIs & Services → Library → aktifkan <b>YouTube Data API v3</b> → "
    "③ OAuth consent screen → pilih External, lalu tambahkan akun Google Anda di <b>Test users</b> → "
    "④ Credentials → Create credentials → OAuth client ID → tipe <b>Desktop app</b> → "
    "⑤ salin Client ID &amp; Client Secret ke kolom di atas, lalu klik <b>Tambah Channel</b>.<br>"
    "<b>Banyak channel:</b> ulangi Tambah Channel dan pilih akun/channel Google lain di browser (semua akun harus ada di "
    "Test users). Kuota API YouTube dihitung per project Google Cloud; bila ingin kuota terpisah, tempel Client ID/Secret "
    "dari project lain sebelum menambah channel berikutnya (tiap channel mengingat kredensialnya sendiri)."
)


def make_privacy_combo(current: str = "private") -> QComboBox:
    combo = QComboBox()
    for value in PRIVACY_VALUES:                 # urutan: private (default), unlisted, public
        combo.addItem(PRIVACY_LABELS[value], value)
    combo.setCurrentIndex(PRIVACY_VALUES.index(normalize_privacy(current)))
    combo.setStyleSheet(INPUT_STYLE)
    return combo


def make_datetime_edit(value: str = "") -> QDateTimeEdit:
    edit = QDateTimeEdit()
    edit.setDisplayFormat(QT_DT_FORMAT)
    edit.setCalendarPopup(True)
    dt = QDateTime.fromString(value, QT_DT_FORMAT) if value else QDateTime.currentDateTime().addSecs(3600)
    if not dt.isValid():
        dt = QDateTime.currentDateTime().addSecs(3600)
    edit.setDateTime(dt)
    edit.setStyleSheet(INPUT_STYLE)
    return edit


def confirm_public(parent, count: int) -> bool:
    answer = QMessageBox.question(
        parent, "Video akan dipublikasikan",
        f"{count} video diatur sebagai PUBLIK dan akan langsung tayang di YouTube saat diunggah.\n\nLanjutkan?",
        QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
    return answer == QMessageBox.Yes


# ======================================================================================================
class ChannelTopicDialog(QDialog):
    """Isi topik tiap channel (kata/frasa dipisah koma). Dipakai pengarah topik agar klip masuk ke channel yang cocok."""

    def __init__(self, accounts: list, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Topik Channel")
        self.resize(720, 460)
        self.accounts = list(accounts)
        cfg = SettingsManager.get("channel_topics", {}) or {}
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        info = QLabel("Isi <b>topik</b> tiap channel, dipisah koma. Klip diarahkan ke channel yang kata kuncinya paling banyak "
                      "muncul di judul/deskripsi/tag klip. Channel yang dikosongkan tidak ikut diarahkan.<br>"
                      "Contoh: <i>uang, investasi, saham, crypto, trading, menabung</i>")
        info.setWordWrap(True)
        info.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        lay.addWidget(info)
        self.edits = {}
        for acc in self.accounts:
            box = QFrame()
            box.setProperty("class", "card-widget")
            bl = QVBoxLayout(box)
            bl.setSpacing(6)
            row = QHBoxLayout()
            name = QLabel(acc.get("label") or acc["id"])
            name.setStyleSheet("font-weight: bold;")
            btn = QPushButton("💡 Saran dari video sebelumnya")
            btn.setProperty("class", "secondary-btn")
            btn.setToolTip("Ambil kata yang sering muncul di judul video channel ini sebelumnya (hanya saran; periksa dulu).")
            row.addWidget(name)
            row.addStretch()
            row.addWidget(btn)
            bl.addLayout(row)
            edit = QLineEdit((cfg.get(acc["id"]) or {}).get("topics", ""))
            edit.setPlaceholderText("mis. uang, investasi, saham, crypto")
            edit.setStyleSheet(INPUT_STYLE)
            bl.addWidget(edit)
            btn.clicked.connect(lambda checked=False, a=acc, e=edit: self._suggest(a, e))
            self.edits[acc["id"]] = edit
            lay.addWidget(box)

        self.chk_llm = QCheckBox("Pakai AI lokal (Ollama) untuk klip yang ragu-ragu atau tidak cocok dengan kata kunci")
        self.chk_llm.setChecked(bool(SettingsManager.get("topic_use_llm", True)))
        lay.addWidget(self.chk_llm)
        mode = SettingsManager.get("ai_metadata_mode", "heuristic")
        hint = ("✅ AI sudah aktif di Settings (model: %s)." % SettingsManager.get("llm_model", "-")) if mode == "llm" else \
               "ℹ️ AI belum aktif. Nyalakan di Settings → AI Metadata → pilih LLM → Ollama. Tanpa itu, pengarah memakai kata kunci saja."
        lbl = QLabel(hint)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        lay.addWidget(lbl)
        lay.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("Simpan")
        buttons.button(QDialogButtonBox.Cancel).setText("Batal")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _suggest(self, acc: dict, edit):
        titles = [j.get("title", "") for j in PublishRepository.list_jobs() if j.get("account_id") == acc["id"]]
        words = topic_router.suggest_keywords(titles)
        if not words:
            QMessageBox.information(self, "Belum ada saran", "Belum cukup video di antrean channel ini untuk dijadikan saran.")
            return
        have = topic_router.parse_keywords(edit.text())
        edit.setText(", ".join(have + [w for w in words if w not in have]))

    def _save(self):
        cfg = {aid: {"topics": ", ".join(topic_router.parse_keywords(e.text()))} for aid, e in self.edits.items()}
        SettingsManager.save_settings({"channel_topics": cfg, "topic_use_llm": self.chk_llm.isChecked()})
        self.accept()


# ======================================================================================================
class AddClipsDialog(QDialog):
    def __init__(self, candidates: list, accounts: list = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Tambah Klip ke Antrean")
        self.resize(1060, 720)
        self.setMinimumSize(900, 600)
        self.candidates = list(candidates)
        self.accounts = list(accounts or [])
        self._order = CheckOrder()               # urutan centang -> urutan antrean (dipertahankan saat daftar disaring ulang)
        self._ready = False

        root = QVBoxLayout(self)
        root.setSpacing(10)
        hint = QLabel("<b>① Centang klip</b> di kiri &nbsp;→&nbsp; <b>② Pilih channel & jadwal</b> di kanan &nbsp;→&nbsp; "
                      "<b>③ Klik “Tambahkan ke Antrean”</b>. Urutan centang = urutan unggah (nomor tampil di depan nama klip).")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        root.addWidget(hint)

        body = QHBoxLayout()
        body.setSpacing(14)
        root.addLayout(body, 1)

        # ------------------------------------------------ kiri: daftar klip (mendapat semua ruang yang tersisa)
        left = QVBoxLayout()
        body.addLayout(left, 1)
        top = QHBoxLayout()
        lbl_clips = QLabel("Klip yang tersedia")
        lbl_clips.setStyleSheet("font-weight: bold; font-size: 14px;")
        self.lbl_count = QLabel("")
        self.lbl_count.setStyleSheet("color: #84CC16; font-size: 12px;")
        top.addWidget(lbl_clips)
        top.addWidget(self.lbl_count)
        top.addStretch()
        for text, fn in (("Pilih semua", self._check_all), ("Kosongkan", self._check_none),
                         ("📂 Tambah file...", self._add_manual)):
            btn = QPushButton(text)
            btn.setProperty("class", "secondary-btn")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda checked=False, f=fn: f())
            top.addWidget(btn)
        left.addLayout(top)

        self.list = QListWidget()
        self.list.setMinimumHeight(380)
        self.list.setStyleSheet("QListWidget { background-color: #121214; border: 1px solid #27272A; border-radius: 6px; }"
                                "QListWidget::item { padding: 7px 6px; }")
        self.list.itemChanged.connect(self._on_item_changed)
        left.addWidget(self.list, 1)
        self.lbl_empty = QLabel("Tidak ada klip baru yang bisa ditambahkan. Render klip dulu, atau pilih file lewat “Tambah file...”.")
        self.lbl_empty.setWordWrap(True)
        self.lbl_empty.setStyleSheet("color: #FBBF24;")
        left.addWidget(self.lbl_empty)
        self.lbl_hidden = QLabel("")
        self.lbl_hidden.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        left.addWidget(self.lbl_hidden)
        self.chk_partial = QCheckBox("Tampilkan juga klip yang sudah ada di channel lain")
        self.chk_partial.setStyleSheet("font-size: 12px;")
        self.chk_partial.setToolTip("Untuk menambahkan klip yang sudah di antrean satu channel ke channel lain yang dicentang.")
        self.chk_partial.toggled.connect(self._rebuild_list)
        self.chk_partial.setVisible(any(c.get("queued_ids") for c in self.candidates))   # disembunyikan bila tak relevan
        left.addWidget(self.chk_partial)

        # ------------------------------------------------ kanan: pengaturan (lebar tetap)
        right = QFrame()
        right.setProperty("class", "card-widget")
        right.setFixedWidth(360)
        rl = QVBoxLayout(right)
        rl.setSpacing(8)

        def section(text):
            lbl = QLabel(text)
            lbl.setStyleSheet("font-weight: bold; font-size: 13px; margin-top: 4px;")
            rl.addWidget(lbl)

        section("Channel tujuan")
        self.chan_list = QListWidget()
        self.chan_list.setFixedHeight(min(120, 30 * max(1, len(self.accounts)) + 8))
        self.chan_list.setStyleSheet("QListWidget { background-color: #121214; border: 1px solid #27272A; border-radius: 6px; }")
        last = set(SettingsManager.get("publish_last_accounts", []) or [])
        for acc in self.accounts:
            item = QListWidgetItem(acc.get("label") or acc["id"])
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if (not last or acc["id"] in last) else Qt.Unchecked)
            item.setData(Qt.UserRole, acc["id"])
            item.setToolTip(acc.get("channel_title") or "")
            self.chan_list.addItem(item)
        self.chan_list.itemChanged.connect(self._rebuild_list)
        self.chan_list.itemChanged.connect(self._update_preview)
        rl.addWidget(self.chan_list)

        # pengarah topik: klip masuk ke channel yang topiknya cocok
        topic_row = QHBoxLayout()
        self.chk_topic = QCheckBox("🧭 Arahkan klip ke channel yang topiknya cocok")
        self.chk_topic.setChecked(bool(SettingsManager.get("publish_topic_routing", True)))
        self.chk_topic.setToolTip("Tiap klip hanya masuk ke channel yang topiknya paling cocok. Klip yang tidak cocok "
                                  "dengan channel mana pun akan ditanyakan.")
        self.btn_topic = QPushButton("Atur topik…")
        self.btn_topic.setProperty("class", "secondary-btn")
        self.btn_topic.setCursor(Qt.PointingHandCursor)
        self.btn_topic.clicked.connect(self._edit_topics)
        topic_row.addWidget(self.chk_topic, 1)
        topic_row.addWidget(self.btn_topic)
        rl.addLayout(topic_row)
        self.chk_topic.toggled.connect(self._on_topic_toggled)
        self._routes = {}
        self._routes_ai_done = False

        section("Privasi video")
        self.combo_privacy = make_privacy_combo("private")
        rl.addWidget(self.combo_privacy)

        section("Kapan diunggah?")
        self.combo_mode = QComboBox()
        self.combo_mode.setStyleSheet(INPUT_STYLE)
        self.combo_mode.addItem("Jadwal otomatis (disarankan)", "auto")
        self.combo_mode.addItem("Atur jarak waktu sendiri", "custom")
        self.combo_mode.addItem("Tanpa jadwal (unggah manual)", "manual")
        saved_mode = SettingsManager.get("publish_schedule_mode", "auto")
        self.combo_mode.setCurrentIndex(max(0, self.combo_mode.findData(saved_mode)))
        rl.addWidget(self.combo_mode)

        # -- mulai pada
        self.box_start = QWidget()
        f0 = QFormLayout(self.box_start)
        f0.setContentsMargins(0, 0, 0, 0)
        f0.setRowWrapPolicy(QFormLayout.WrapAllRows)
        self.dt_start = make_datetime_edit()
        f0.addRow("Mulai pada:", self.dt_start)
        rl.addWidget(self.box_start)

        # -- jadwal otomatis
        self.box_auto = QWidget()
        f1 = QFormLayout(self.box_auto)
        f1.setContentsMargins(0, 0, 0, 0)
        f1.setRowWrapPolicy(QFormLayout.WrapAllRows)
        self.spin_maxday = QSpinBox()
        self.spin_maxday.setRange(1, 20)
        self.spin_maxday.setValue(int(SettingsManager.get("publish_max_per_day", publish_smart.DEFAULT_MAX_PER_DAY)))
        self.spin_maxday.setSuffix(" klip per channel per hari")
        self.spin_maxday.setStyleSheet(INPUT_STYLE)
        saved_slots = SettingsManager.get("publish_slots", publish_smart.DEFAULT_SLOTS)
        self.edit_slots = QLineEdit(", ".join(publish_smart.parse_slots(saved_slots) or publish_smart.DEFAULT_SLOTS))
        self.edit_slots.setPlaceholderText("12:00, 18:00, 20:00")
        self.edit_slots.setToolTip("Jam unggah (waktu komputer). Sesuaikan dengan jam penonton Anda paling aktif "
                                   "(YouTube Studio > Audiens).")
        self.edit_slots.setStyleSheet(INPUT_STYLE)
        self.chk_distribute = QCheckBox("Bagi klip ke channel bergantian (tidak kembar)")
        self.chk_distribute.setToolTip("Tiap klip hanya masuk ke SATU channel. Matikan bila klip yang sama memang ingin "
                                       "diunggah ke semua channel.")
        self.chk_distribute.setChecked(bool(SettingsManager.get("publish_distribute", True)))
        f1.addRow("Batas harian:", self.spin_maxday)
        f1.addRow("Jam unggah (pisahkan dengan koma):", self.edit_slots)
        f1.addRow(self.chk_distribute)
        rl.addWidget(self.box_auto)

        # -- atur sendiri
        self.box_custom = QWidget()
        f2 = QFormLayout(self.box_custom)
        f2.setContentsMargins(0, 0, 0, 0)
        f2.setRowWrapPolicy(QFormLayout.WrapAllRows)
        self.spin_interval = QDoubleSpinBox()
        self.spin_interval.setRange(0, 720)
        self.spin_interval.setValue(24)
        self.spin_interval.setSuffix(" jam")
        self.spin_interval.setStyleSheet(INPUT_STYLE)
        self.spin_offset = QSpinBox()
        self.spin_offset.setRange(0, 1440)
        self.spin_offset.setSuffix(" menit")
        self.spin_offset.setStyleSheet(INPUT_STYLE)
        f2.addRow("Jarak antar video:", self.spin_interval)
        f2.addRow("Jeda antar channel (0 = bersamaan):", self.spin_offset)
        rl.addWidget(self.box_custom)

        self.lbl_preview = QLabel("")
        self.lbl_preview.setWordWrap(True)
        self.lbl_preview.setStyleSheet("background-color: #121214; border: 1px solid #27272A; border-radius: 6px; "
                                       "padding: 8px; color: #D1D5DB; font-size: 12px;")
        rl.addStretch()
        rl.addWidget(self.lbl_preview)
        body.addWidget(right, 0)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Tambahkan ke Antrean")
        buttons.button(QDialogButtonBox.Cancel).setText("Batal")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._topic_thread = None
        for sig in (self.combo_mode.currentIndexChanged, self.dt_start.dateTimeChanged, self.spin_maxday.valueChanged,
                    self.edit_slots.textChanged, self.chk_distribute.toggled, self.spin_interval.valueChanged,
                    self.spin_offset.valueChanged):
            sig.connect(self._update_preview)
        self.combo_mode.currentIndexChanged.connect(self._sync_mode_ui)
        self._ready = True
        self._rebuild_list()
        self._sync_mode_ui()

    def _sync_mode_ui(self, *_):
        mode = self.mode()
        self.box_start.setVisible(mode != "manual")
        self.box_auto.setVisible(mode == "auto")
        self.box_custom.setVisible(mode == "custom")
        self._update_preview()

    def mode(self) -> str:
        return self.combo_mode.currentData() or "auto"

    def _update_preview(self, *_):
        """Ringkasan singkat apa yang akan terjadi, supaya pengguna tidak perlu menebak."""
        if not getattr(self, "_ready", False):
            return
        n, n_acc = len(self.selected()), len(self.selected_accounts())
        self.lbl_count.setText(f"{n} dicentang" if n else "")
        if not n or not n_acc:
            self.lbl_preview.setText("Centang minimal satu klip dan satu channel untuk melihat ringkasan.")
            return
        mode, opts = self.mode(), self.smart_options()
        jobs = n if (opts and opts["distribute"]) else n * n_acc
        topic_note, per_acc_topic = "", None
        if self.topic_active():
            self._compute_routes()
            chosen = [c["path"] for c in self.selected()]
            labels = {a["id"]: a.get("label") or a["id"] for a in self.selected_accounts()}
            counts, unmatched = topic_router.summarize(self._routes, chosen, labels)
            jobs = sum(counts.values())
            per_acc_topic = max(counts.values()) if counts else 0
            topic_note = "<br>🧭 " + " · ".join(f"{k}: {v}" for k, v in counts.items()) if counts else "<br>🧭 tidak ada yang cocok"
            if unmatched:
                topic_note += f"<br>⚠ {unmatched} klip tidak cocok topik channel mana pun"
        text = f"<b>{n} klip → {jobs} unggahan</b>" + topic_note
        try:
            start = self.schedule_start()
            if mode == "auto" and start:
                per_acc = per_acc_topic if per_acc_topic is not None else (-(-n // n_acc) if opts["distribute"] else n)
                times = publish_smart.plan_schedule(per_acc, start, opts["max_per_day"], opts["slots"], {}) if per_acc else []
                if times:
                    days = len({t[:10] for t in times})
                    text += (f"<br>Tiap channel ±{per_acc} klip, selesai dalam {days} hari<br>"
                             f"{times[0]} → {times[-1]}")
            elif mode == "custom" and start:
                last = start + timedelta(hours=self.interval() * (n - 1), minutes=self.offset() * (n_acc - 1))
                text += f"<br>{start.strftime(SCHEDULE_FMT)} → {last.strftime(SCHEDULE_FMT)}"
            elif mode == "manual":
                text += "<br>Tidak dijadwalkan. Unggah lewat tombol ▶ di halaman Publish."
        except Exception as e:                       # ringkasan hanya pelengkap; jangan sampai mengganggu dialog
            logger.warning(f"Ringkasan jadwal gagal: {e}")
        self.lbl_preview.setText(text)

    def _checked_account_ids(self) -> set:
        return {self.chan_list.item(i).data(Qt.UserRole) for i in range(self.chan_list.count())
                if self.chan_list.item(i).checkState() == Qt.Checked}

    def _on_item_changed(self, item):
        """Mencatat urutan centang lalu menomori ulang klip yang dicentang."""
        path = self.candidates[item.data(Qt.UserRole)]["path"]
        self._order.set(path, item.checkState() == Qt.Checked)
        self._renumber()
        self._update_preview()

    def _renumber(self):
        self.list.blockSignals(True)
        for i in range(self.list.count()):
            it = self.list.item(i)
            c = self.candidates[it.data(Qt.UserRole)]
            it.setText(self._item_text(c))
        self.list.blockSignals(False)

    def _item_text(self, c: dict) -> str:
        extra = f"   |   skor viral {c['score']}" if c.get("score") is not None else ""
        n = self._order.number(c["path"])
        prefix = f"[{n}]  " if n else ""
        return f"{prefix}{c['name']}   |   {c['title'][:60]}{extra}"

    def _rebuild_list(self, *_):
        """Isi ulang daftar klip: yang sudah ada di antrean tidak ditampilkan (kecuali opsi 'tampilkan' dinyalakan)."""
        self.list.blockSignals(True)
        self.list.clear()
        checked_ids, show_partial = self._checked_account_ids(), self.chk_partial.isChecked()
        hidden = 0
        for idx, c in enumerate(self.candidates):
            if candidate_visible(c.get("queued_ids", []), checked_ids, show_partial):
                self._add_item(idx, c, self._order.contains(c["path"]))
            else:
                hidden += 1
        self.list.blockSignals(False)
        self._renumber()
        self.lbl_hidden.setText(f"{hidden} klip disembunyikan karena sudah ada di antrean." if hidden else "")
        self.lbl_hidden.setVisible(hidden > 0)
        self.lbl_empty.setVisible(self.list.count() == 0)
        self._update_preview()

    def _add_item(self, idx: int, c: dict, checked: bool):
        item = QListWidgetItem(self._item_text(c))
        item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
        item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        item.setData(Qt.UserRole, idx)
        item.setToolTip(c["path"])
        self.list.addItem(item)

    def _visible_candidates(self) -> list:
        return [self.candidates[self.list.item(i).data(Qt.UserRole)] for i in range(self.list.count())]

    def _check_all(self):
        self._order.add_many([c["path"] for c in self._visible_candidates()])    # urutan nama alami
        self._rebuild_list()

    def _check_none(self):
        self._order.remove_many([c["path"] for c in self._visible_candidates()])
        self._rebuild_list()

    def _add_manual(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Pilih video", SettingsManager.get_output_dir(),
                                                "Video (*.mp4 *.mov *.mkv)")
        known = {c["path"] for c in self.candidates}
        already = 0
        for f in files:
            path = str(Path(f))
            if path in known:
                continue
            qids = queued_ids_for(path)
            if qids:                                  # sudah ada di antrean: tidak ditambahkan lagi
                already += 1
                continue
            c = {"path": path, "name": Path(path).name, "project_id": None, "project_name": "-", "score": None,
                 "queued_ids": [], **prefill_from_clip(path)}
            self.candidates.append(c)
            self._order.set(path, True)
        if already:
            QMessageBox.information(self, "Sudah di antrean", f"{already} file dilewati karena sudah ada di antrean.")
        self._rebuild_list()

    def selected(self) -> list:
        """Klip terpilih (yang tampil & dicentang) dalam URUTAN CENTANG."""
        return self._order.pick(self._visible_candidates())

    def privacy(self) -> str:
        return normalize_privacy(self.combo_privacy.currentData())

    def selected_accounts(self) -> list:
        ids = [self.chan_list.item(i).data(Qt.UserRole) for i in range(self.chan_list.count())
               if self.chan_list.item(i).checkState() == Qt.Checked]
        return [a for a in self.accounts if a["id"] in ids]

    def schedule_start(self):
        """Waktu mulai, atau None bila 'Tanpa jadwal'."""
        if self.mode() == "manual":
            return None
        return datetime.strptime(self.dt_start.dateTime().toString(QT_DT_FORMAT), SCHEDULE_FMT)

    def interval(self) -> float:
        return float(self.spin_interval.value())

    def offset(self) -> float:
        return float(self.spin_offset.value())

    def smart_options(self):
        """Opsi jadwal otomatis, atau None bila mode lain."""
        if self.mode() != "auto":
            return None
        return {"max_per_day": int(self.spin_maxday.value()),
                "slots": publish_smart.parse_slots(self.edit_slots.text()) or list(publish_smart.DEFAULT_SLOTS),
                "distribute": self.chk_distribute.isChecked()}

    # ---------------- pengarah topik ----------------
    def _profiles(self) -> list:
        return topic_router.build_profiles(self.selected_accounts(), SettingsManager.get("channel_topics", {}))

    def topic_active(self) -> bool:
        """Aktif bila dicentang dan minimal satu channel terpilih sudah diisi topiknya."""
        has = bool(self._profiles())
        self.chk_topic.setEnabled(has)
        if not has:
            self.chk_topic.setToolTip("Isi topik channel dulu lewat tombol “Atur topik…”.")
        return has and self.chk_topic.isChecked()

    def _compute_routes(self):
        """Arah berdasarkan kata kunci (cepat). Hasil AI yang sudah ada dipertahankan selama klip & channel tidak berubah."""
        clips, profiles = self.selected(), self._profiles()
        sig = tuple(sorted((p.id, tuple(p.keywords)) for p in profiles)), tuple(c["path"] for c in clips)
        if getattr(self, "_routes_sig", None) == sig:
            return
        self._routes_sig = sig
        self._routes_ai_done = False
        self._routes = topic_router.route_offline(clips, profiles, int(SettingsManager.get("topic_threshold", 30)))

    def _on_topic_toggled(self, *_):
        self._update_preview()

    def _edit_topics(self):
        if ChannelTopicDialog(self.accounts, self).exec() == QDialog.Accepted:
            self._routes_sig = None
            self._update_preview()

    def assignments(self):
        """{path: account_id} untuk klip yang diarahkan, atau None bila pengarah topik tidak dipakai.
        Setelah dialog diterima, ini berisi keputusan akhir (termasuk klip tak cocok yang dibagi rata)."""
        if getattr(self, "_final_assign", None) is not None:
            return self._final_assign
        if not self.topic_active():
            return None
        self._compute_routes()
        return {p: r["account_id"] for p, r in self._routes.items() if r.get("account_id")}

    def _on_accept(self):
        chosen = self.selected()
        if not chosen:
            QMessageBox.warning(self, "Belum ada klip", "Centang minimal satu klip di daftar sebelah kiri.")
            return
        accs = self.selected_accounts()
        if not accs:
            QMessageBox.warning(self, "Belum ada channel", "Centang minimal satu channel tujuan.")
            return
        if self.mode() == "auto" and not publish_smart.parse_slots(self.edit_slots.text()):
            QMessageBox.warning(self, "Jam unggah tidak valid", "Isi jam dengan format seperti 12:00, 18:00, 20:00.")
            return
        if self.topic_active():
            self._compute_routes()
            use_llm = (SettingsManager.get("topic_use_llm", True) and SettingsManager.get("ai_metadata_mode") == "llm"
                       and not self._routes_ai_done
                       and any(self._routes.get(c["path"], {}).get("ambiguous") for c in chosen))
            if use_llm:
                self._run_topic_ai(chosen)
                return
        self._finish_accept(chosen, accs)

    def _run_topic_ai(self, chosen: list):
        """Jalankan AI lokal di thread terpisah untuk klip ragu-ragu; dialog tetap responsif."""
        self.lbl_preview.setText("🧭 AI menganalisis topik klip yang ragu-ragu... (bisa dilewati bila terlalu lama: tutup Ollama)")
        self.setEnabled(False)
        self._topic_thread = TopicRouteThread(chosen, self._routes, self._profiles())
        self._topic_thread.progress.connect(self.lbl_preview.setText)
        self._topic_thread.finished_signal.connect(self._on_topic_ai_done)
        self._topic_thread.start()

    def _on_topic_ai_done(self, routes: dict):
        self.setEnabled(True)
        self._routes.update(routes)
        self._routes_ai_done = True
        self._update_preview()
        self._finish_accept(self.selected(), self.selected_accounts())

    def _finish_accept(self, chosen: list, accs: list):
        opts = self.smart_options()
        n_jobs = len(chosen) if (opts and opts["distribute"]) else len(chosen) * len(accs)
        if self.topic_active():
            assign = self.assignments()
            unmatched = [c for c in chosen if c["path"] not in assign]
            if unmatched:
                box = QMessageBox(self)
                box.setWindowTitle("Klip tidak cocok topik")
                box.setIcon(QMessageBox.Question)
                box.setText(f"{len(unmatched)} klip tidak cocok dengan topik channel mana pun.")
                box.setInformativeText("Lewati saja (disarankan), atau tetap tambahkan dan bagi rata ke semua channel terpilih?")
                b_skip = box.addButton("Lewati klip itu", QMessageBox.AcceptRole)
                b_keep = box.addButton("Tetap tambahkan (bagi rata)", QMessageBox.ActionRole)
                box.addButton("Batal", QMessageBox.RejectRole)
                box.exec()
                clicked = box.clickedButton()
                if clicked is b_keep:
                    for i, c in enumerate(unmatched):
                        assign[c["path"]] = accs[i % len(accs)]["id"]
                elif clicked is not b_skip:
                    return
                self._final_assign = assign
            else:
                self._final_assign = assign
            n_jobs = len(self._final_assign)
            if n_jobs == 0:
                QMessageBox.information(self, "Tidak ada yang ditambahkan", "Tidak ada klip yang cocok dengan topik channel terpilih.")
                return
        else:
            self._final_assign = None
        if self.privacy() == "public" and not confirm_public(self, n_jobs):
            return
        saved = {"publish_schedule_mode": self.mode(), "publish_topic_routing": self.chk_topic.isChecked()}
        if opts:
            saved.update({"publish_max_per_day": opts["max_per_day"], "publish_slots": opts["slots"],
                          "publish_distribute": opts["distribute"]})
        SettingsManager.save_settings(saved)
        self.accept()


# ======================================================================================================
class EditJobDialog(QDialog):
    def __init__(self, job: dict, accounts: list = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Edit Unggahan")
        self.resize(560, 480)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.txt_title = QLineEdit(job["title"])
        self.txt_title.setMaxLength(100)
        self.txt_title.setStyleSheet(INPUT_STYLE)
        self.txt_desc = QPlainTextEdit(job["description"])
        self.txt_desc.setStyleSheet(INPUT_STYLE)
        self.txt_tags = QLineEdit(", ".join(job.get("tags") or []))
        self.txt_tags.setStyleSheet(INPUT_STYLE)
        self.combo_privacy = make_privacy_combo(job.get("privacy", "private"))
        self.chk_schedule = QCheckBox("Jadwalkan unggahan")
        self.chk_schedule.setChecked(bool(job.get("scheduled_at")))
        self.dt = make_datetime_edit(job.get("scheduled_at") or "")
        self.dt.setEnabled(self.chk_schedule.isChecked())
        self.chk_schedule.toggled.connect(self.dt.setEnabled)

        self.combo_channel = None
        self._platform_of = {a["id"]: (a.get("platform") or "youtube") for a in (accounts or [])}
        if accounts:
            self.combo_channel = QComboBox()
            self.combo_channel.setStyleSheet(INPUT_STYLE)
            for a in accounts:
                self.combo_channel.addItem(a.get("label") or a["id"], a["id"])
            current = job.get("account_id") or ""
            idx = self.combo_channel.findData(current)
            if current and idx < 0:         # channel tujuan sudah dihapus: tampilkan agar jelas, pengguna bisa menggantinya
                self.combo_channel.addItem(f"(dihapus) {job.get('account_label') or current}", current)
                idx = self.combo_channel.count() - 1
            self.combo_channel.setCurrentIndex(max(0, idx))
            form.addRow("Channel tujuan:", self.combo_channel)

        form.addRow("Judul (maks 100):", self.txt_title)
        form.addRow("Deskripsi:", self.txt_desc)
        form.addRow("", LinkPreviewLabel(self.txt_desc))
        form.addRow("Tag (pisahkan koma):", self.txt_tags)
        form.addRow("Privasi:", self.combo_privacy)
        form.addRow(self.chk_schedule)
        form.addRow("Waktu unggah:", self.dt)
        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("Simpan")
        buttons.button(QDialogButtonBox.Cancel).setText("Batal")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._original_privacy = normalize_privacy(job.get("privacy"))

    def _on_accept(self):
        if not self.txt_title.text().strip():
            QMessageBox.warning(self, "Judul kosong", "Isi judul video.")
            return
        privacy = normalize_privacy(self.combo_privacy.currentData())
        if privacy == "public" and self._original_privacy != "public" and not confirm_public(self, 1):
            return
        self.accept()

    def values(self) -> dict:
        tags = [t.strip().lstrip("#") for t in self.txt_tags.text().split(",") if t.strip().lstrip("#")]
        return {
            "title": self.txt_title.text().strip(),
            "description": self.txt_desc.toPlainText().strip(),
            "tags": tags,
            "privacy": normalize_privacy(self.combo_privacy.currentData()),
            "scheduled_at": self.dt.dateTime().toString(QT_DT_FORMAT) if self.chk_schedule.isChecked() else None,
            **({"account_id": self.combo_channel.currentData(),
                "account_label": self.combo_channel.currentText().replace("(dihapus) ", ""),
                **({"platform": self._platform_of[self.combo_channel.currentData()]}
                   if self.combo_channel.currentData() in self._platform_of else {})}
               if self.combo_channel is not None else {}),
        }


# ======================================================================================================
class PublishView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.worker = None
        self.auth_thread = None
        self._manual_run = False
        self._cancelled_by_user = False
        self._row_of = {}
        try:   # migrasi token tunggal lama -> "Channel utama" + arahkan job lama ke sana
            ensure_accounts(SettingsManager.load_settings())
        except Exception as e:
            logger.warning(f"Publish: migrasi akun gagal: {e}")
        self.setup_ui()
        try:
            PublishRepository.reset_stuck_jobs()
        except Exception as e:
            logger.warning(f"Publish: gagal mereset job tertunda: {e}")
        self.refresh()

        self.timer = QTimer(self)
        self.timer.setInterval(30_000)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

    # ------------------------------------------------------------------ UI
    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(10)

        lbl_title = QLabel("📤 Publish - Antrean Unggahan YouTube & TikTok")
        lbl_title.setStyleSheet("font-size: 20px; font-weight: bold; color: #F3F4F6;")
        lbl_sub = QLabel("Unggah klip hasil render ke YouTube Shorts dan TikTok, otomatis sesuai jadwal. Pilih privasi “Privat” bila ingin memeriksa dulu. "
                         "Satu klip bisa dikirim ke banyak channel/akun sekaligus.")
        lbl_sub.setStyleSheet("color: #9CA3AF; font-size: 13px;")
        lbl_sub.setWordWrap(True)
        layout.addWidget(lbl_title)
        layout.addWidget(lbl_sub)

        # ---- channel (ringkas). Kredensial Google API & petunjuk disembunyikan di "Pengaturan"; muncul otomatis bila belum diisi.
        acc = QFrame()
        acc.setProperty("class", "card-widget")
        al = QVBoxLayout(acc)
        al.setSpacing(8)
        head = QHBoxLayout()
        self.lbl_account = QLabel("")
        self.lbl_account.setStyleSheet("font-weight: bold;")
        head.addWidget(self.lbl_account)
        head.addStretch()
        self.btn_connect = QPushButton("➕ Tambah Channel")
        self.btn_manage = QPushButton("⚙ Pengaturan ▾")
        self.btn_manage.setCheckable(True)
        self.btn_manage.setToolTip("Client ID/Secret Google, ganti nama, hubungkan ulang, hapus channel.")
        self.btn_connect.setProperty("class", "primary-btn")
        self.btn_manage.setProperty("class", "secondary-btn")
        for b in (self.btn_connect, self.btn_manage):
            b.setCursor(Qt.PointingHandCursor)
        self.btn_connect.clicked.connect(lambda checked=False: self.connect_youtube())
        self.btn_manage.toggled.connect(self._set_manage)
        self.btn_topics = QPushButton("🧭 Topik Channel")
        self.btn_topics.setProperty("class", "secondary-btn")
        self.btn_topics.setCursor(Qt.PointingHandCursor)
        self.btn_topics.setToolTip("Isi kata kunci topik tiap channel agar klip diarahkan ke channel yang cocok.")
        self.btn_topics.clicked.connect(self.edit_topics)
        head.addWidget(self.btn_topics)
        head.addWidget(self.btn_manage)
        head.addWidget(self.btn_connect)
        al.addLayout(head)

        self.list_accounts = QListWidget()
        self.list_accounts.setStyleSheet(
            "QListWidget { background-color: #121214; border: 1px solid #27272A; border-radius: 6px; }"
            "QListWidget::item { padding: 3px 6px; }")
        self.list_accounts.itemSelectionChanged.connect(self._update_account_buttons)
        al.addWidget(self.list_accounts)

        # panel pengaturan (tersembunyi secara default)
        self.panel_manage = QWidget()
        pm = QVBoxLayout(self.panel_manage)
        pm.setContentsMargins(0, 0, 0, 0)
        pm.setSpacing(8)
        s = SettingsManager.load_settings()
        creds = QHBoxLayout()
        self.txt_client_id = QLineEdit(s.get("youtube_client_id", ""))
        self.txt_client_id.setPlaceholderText("Client ID (….apps.googleusercontent.com)")
        self.txt_client_id.setStyleSheet(INPUT_STYLE)
        self.txt_client_secret = QLineEdit(s.get("youtube_client_secret", ""))
        self.txt_client_secret.setPlaceholderText("Client Secret")
        self.txt_client_secret.setEchoMode(QLineEdit.Password)
        self.txt_client_secret.setStyleSheet(INPUT_STYLE)
        creds.addWidget(self.txt_client_id, 3)
        creds.addWidget(self.txt_client_secret, 2)
        pm.addLayout(creds)

        acc_btns = QHBoxLayout()
        self.btn_save_creds = QPushButton("💾 Simpan Kredensial")
        self.btn_disconnect = QPushButton("🗑️ Hapus Channel")
        self.btn_rename = QPushButton("✏️ Ganti Nama")
        self.btn_reconnect = QPushButton("🔄 Hubungkan Ulang")
        for b in (self.btn_save_creds, self.btn_disconnect, self.btn_rename, self.btn_reconnect):
            b.setProperty("class", "secondary-btn")
            b.setCursor(Qt.PointingHandCursor)
        self.btn_save_creds.clicked.connect(lambda checked=False: self.save_credentials())
        self.btn_disconnect.clicked.connect(self.disconnect_youtube)
        self.btn_rename.clicked.connect(self.rename_channel)
        self.btn_reconnect.clicked.connect(self.reconnect_channel)
        acc_btns.addWidget(self.btn_save_creds)
        acc_btns.addStretch()
        acc_btns.addWidget(self.btn_rename)
        acc_btns.addWidget(self.btn_reconnect)
        acc_btns.addWidget(self.btn_disconnect)
        pm.addLayout(acc_btns)

        self.btn_help = QPushButton("ℹ️ Cara mendapatkan Client ID & Secret (sekali saja, gratis)")
        self.btn_help.setCheckable(True)
        self.btn_help.setProperty("class", "secondary-btn")
        self.btn_help.setCursor(Qt.PointingHandCursor)
        pm.addWidget(self.btn_help)
        lbl_help = QLabel(HELP_TEXT)
        lbl_help.setWordWrap(True)
        lbl_help.setTextFormat(Qt.RichText)
        lbl_help.setStyleSheet("color: #9CA3AF; font-size: 11px;")
        lbl_help.setVisible(False)
        self.btn_help.toggled.connect(lbl_help.setVisible)
        pm.addWidget(lbl_help)
        al.addWidget(self.panel_manage)
        self.panel_manage.setVisible(False)
        layout.addWidget(acc)
        self.tiktok_panel = TikTokPanel()
        self.tiktok_panel.changed.connect(lambda: self.refresh(force=True))
        layout.addWidget(self.tiktok_panel)

        # ---- kategori channel + filter status (supaya antrean beberapa channel tidak bercampur dalam satu tabel)
        self._filter_account = str(s.get("publish_filter_account", "") or "")
        self._filter_status = str(s.get("publish_filter_status", "all") or "all")
        self._building_tabs = False
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        self.tabs.setCursor(Qt.PointingHandCursor)
        self.tabs.setStyleSheet("""
            QTabBar::tab { background: #1F1F23; color: #D1D5DB; padding: 7px 16px; margin-right: 6px; border: 1px solid #27272A;
                           border-radius: 6px; font-weight: bold; }
            QTabBar::tab:selected { background: #84CC16; color: #0B0B0C; border-color: #84CC16; }
            QTabBar::tab:hover:!selected { background: #2A2A30; }
        """)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.combo_status = QComboBox()
        for key, label in STATUS_GROUP_LABELS:
            self.combo_status.addItem(label, key)
        self.combo_status.setCurrentIndex(max(0, self.combo_status.findData(self._filter_status)))
        self.combo_status.currentIndexChanged.connect(self._on_status_filter)
        self.lbl_shown = QLabel("")
        self.lbl_shown.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        filter_row = QHBoxLayout()
        filter_row.addWidget(self.tabs)
        filter_row.addStretch()
        filter_row.addWidget(self.lbl_shown)
        filter_row.addWidget(self.combo_status)
        layout.addLayout(filter_row)

        # ---- antrean
        self.table = QTableWidget()
        self.table.setColumnCount(9)
        self.table.setHorizontalHeaderLabels(["Klip", "Channel", "Judul", "Privasi", "Jadwal", "Status", "Views", "Topik", "Keterangan"])
        header = self.table.horizontalHeader()
        # Kolom sempit: lebar dihitung SEKALI setelah tabel terisi (lihat refresh). ResizeToContents menghitung ulang
        # seluruh kolom tiap sel diisi dan membuat halaman sangat lambat saat antrean berisi ratusan baris.
        self._fit_cols = (COL_FILE, COL_CHANNEL, COL_PRIVACY, COL_SCHEDULE, COL_STATUS, COL_VIEWS, COL_TOPIC)
        for c in self._fit_cols:
            header.setSectionResizeMode(c, QHeaderView.Interactive)
        header.setSectionResizeMode(COL_TITLE, QHeaderView.Stretch)
        header.setSectionResizeMode(COL_MSG, QHeaderView.Stretch)
        header.setStretchLastSection(False)
        vh = self.table.verticalHeader()
        vh.setVisible(False)
        vh.setSectionResizeMode(QHeaderView.Fixed)             # tinggi baris tetap: tidak diukur per baris
        vh.setDefaultSectionSize(30)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.ExtendedSelection)
        self.table.setMinimumHeight(260)
        self.table.setStyleSheet("""
            QTableWidget { background-color: #121214; border: 1px solid #27272A; border-radius: 6px; color: #F3F4F6; gridline-color: #27272A; }
            QHeaderView::section { background-color: #1F1F23; color: #F3F4F6; padding: 6px; border: none; font-weight: bold; }
        """)
        self.table.cellDoubleClicked.connect(lambda *_: self.edit_selected())
        layout.addWidget(self.table, 1)

        row1 = QHBoxLayout()
        self.btn_add = QPushButton("➕ Tambah Klip")
        self.btn_edit = QPushButton("✏️ Edit")
        self.btn_delete = QPushButton("🗑 Hapus")
        self.btn_open = QPushButton("🌐 Buka Video")
        self.btn_check_topic = QPushButton("🧭 Cek Topik")
        self.btn_check_topic.setToolTip("Cocokkan semua video di antrean (termasuk yang sudah terunggah) dengan topik channel, "
                                        "lalu tampilkan ringkasan per topik dan video yang salah channel.")
        self.btn_thumb = QPushButton("🖼 Kirim Thumbnail")
        self.btn_thumb.setToolTip("Kirim thumbnail (file _thumb.jpg di folder klip) ke video yang sudah terunggah. "
                                  "Pilih baris tertentu, atau tanpa pilihan untuk semua yang belum.")
        self.btn_stats = QPushButton("📊 Statistik")
        self.btn_stats.setToolTip("Ambil views/like/komentar video yang sudah terunggah, lalu tampilkan ringkasan performa.")
        for b, fn, cls in ((self.btn_add, self.open_add_dialog, "primary-btn"), (self.btn_edit, self.edit_selected, "secondary-btn"),
                           (self.btn_delete, self.delete_selected, "secondary-btn"), (self.btn_open, self.open_selected, "secondary-btn"),
                           (self.btn_stats, self.update_stats, "secondary-btn"),
                           (self.btn_thumb, self.send_thumbs, "secondary-btn"),
                           (self.btn_check_topic, self.check_topics, "secondary-btn")):
            b.setProperty("class", cls)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda checked=False, f=fn: f())
            row1.addWidget(b)
        row1.addStretch()
        self.btn_cancel = QPushButton("⏹ Batalkan")
        self.btn_run_sel = QPushButton("▶ Unggah yang Dipilih")
        self.btn_run_all = QPushButton("▶▶ Unggah Semua")
        self.btn_run_all.setToolTip("Unggah semua klip berstatus Menunggu sekarang juga, tanpa menunggu jadwal.")
        self.btn_cancel.setProperty("class", "secondary-btn")
        self.btn_run_sel.setProperty("class", "secondary-btn")
        self.btn_run_all.setProperty("class", "primary-btn")
        self.btn_cancel.hide()
        for b in (self.btn_cancel, self.btn_run_sel, self.btn_run_all):
            b.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.cancel_upload)
        self.btn_run_sel.clicked.connect(lambda: self._start_jobs(self.selected_job_ids(), manual=True))
        self.btn_run_all.clicked.connect(self.run_all_pending)
        row1.addWidget(self.btn_cancel)
        row1.addWidget(self.btn_run_sel)
        row1.addWidget(self.btn_run_all)
        layout.addLayout(row1)

        row2 = QHBoxLayout()
        self.chk_auto = QCheckBox("Unggah otomatis sesuai jadwal (aplikasi harus tetap terbuka)")
        self.chk_auto.setChecked(bool(s.get("publish_auto_schedule", True)))
        self.chk_auto.toggled.connect(lambda v: SettingsManager.save_settings({"publish_auto_schedule": bool(v)}))
        self.chk_credit = QCheckBox("Cantumkan link video sumber di deskripsi")
        self.chk_credit.setChecked(bool(s.get("publish_source_credit", True)))
        self.chk_credit.setToolTip("Berlaku saat klip ditambahkan ke antrean (untuk klip yang diambil dari link). "
                                   "Deskripsi tetap bisa diedit lewat tombol Edit.")
        self.chk_credit.toggled.connect(lambda v: SettingsManager.save_settings({"publish_source_credit": bool(v)}))
        self.chk_thumb_auto = QCheckBox("Kirim thumbnail otomatis ke video yang sudah terunggah")
        self.chk_thumb_auto.setChecked(bool(s.get("thumb_backfill_enabled", True)))
        self.chk_thumb_auto.setToolTip("Setiap ±10 menit, video terunggah yang belum punya thumbnail dikirimi thumbnail-nya "
                                       "(maks 80 per hari agar kuota YouTube API cukup untuk unggahan). Butuh channel terverifikasi.")
        self.chk_thumb_auto.toggled.connect(lambda v: SettingsManager.save_settings({"thumb_backfill_enabled": bool(v)}))
        row2.addWidget(self.chk_auto)
        row2.addSpacing(20)
        row2.addWidget(self.chk_credit)
        row2.addWidget(self.chk_thumb_auto)
        row2.addStretch()
        layout.addLayout(row2)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setAlignment(Qt.AlignCenter)
        self.progress.hide()
        self.progress.setStyleSheet("""
            QProgressBar { background-color: #09090B; border: 1px solid #27272A; border-radius: 6px; height: 18px; color: #F3F4F6; }
            QProgressBar::chunk { background-color: #84CC16; border-radius: 5px; }
        """)
        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("color: #9CA3AF; font-size: 12px;")
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.progress)
        layout.addWidget(self.lbl_status)

        self._update_account_ui()

    # ------------------------------------------------------------------ akun / channel
    def _selected_account_id(self):
        item = self.list_accounts.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def _update_account_ui(self):
        accounts = YouTubeAuth.accounts()
        good = [a for a in accounts if a["connected"]]
        keep = self._selected_account_id()
        self.list_accounts.clear()
        for a in accounts:
            extra = f" — {a['channel_title']}" if a["channel_title"] and a["channel_title"] != a["label"] else ""
            mark = "🟢" if a["connected"] else "⚠️ perlu hubungkan ulang:"
            item = QListWidgetItem(f"{mark} {a['label']}{extra}")
            item.setData(Qt.UserRole, a["id"])
            item.setToolTip((a["channel_id"] or "ID channel belum terbaca") +
                            ("  |  memakai Client ID sendiri" if a["has_own_credentials"] else ""))
            self.list_accounts.addItem(item)
            if a["id"] == keep:
                self.list_accounts.setCurrentItem(item)
        if good:
            self.lbl_account.setText(f"🟢 {len(good)} channel YouTube terhubung")
            self.lbl_account.setStyleSheet("font-weight: bold; color: #84CC16;")
        else:
            self.lbl_account.setText("⚪ Belum ada channel YouTube terhubung")
            self.lbl_account.setStyleSheet("font-weight: bold; color: #FBBF24;")
        self.list_accounts.setVisible(bool(accounts))
        self.list_accounts.setFixedHeight(min(110, 28 * max(1, len(accounts)) + 8))
        if not accounts or not (self.txt_client_id.text().strip() and self.txt_client_secret.text().strip()):
            self.btn_manage.setChecked(True)          # belum siap: tampilkan kolom Client ID/Secret otomatis
        self._update_account_buttons()

    def _set_manage(self, visible: bool):
        self.panel_manage.setVisible(bool(visible))
        self.btn_manage.setText("⚙ Pengaturan ▴" if visible else "⚙ Pengaturan ▾")

    def _update_account_buttons(self):
        busy_auth = bool(self.auth_thread and self.auth_thread.isRunning())
        has_sel = self._selected_account_id() is not None
        self.btn_connect.setEnabled(not busy_auth)
        self.btn_disconnect.setEnabled(has_sel and not busy_auth)
        self.btn_rename.setEnabled(has_sel)
        self.btn_reconnect.setEnabled(has_sel and not busy_auth)

    def save_credentials(self, silent: bool = False):
        SettingsManager.save_settings({
            "youtube_client_id": self.txt_client_id.text().strip(),
            "youtube_client_secret": self.txt_client_secret.text().strip(),
        })
        if not silent:
            self.lbl_status.setText("💾 Kredensial disimpan.")

    def connect_youtube(self, account_id=None):
        if not self.txt_client_id.text().strip() or not self.txt_client_secret.text().strip():
            self.btn_manage.setChecked(True)
            self.btn_help.setChecked(True)
            QMessageBox.warning(self, "Kredensial kosong", "Isi Client ID dan Client Secret dulu (kolomnya sudah dibuka). "
                                                           "Petunjuk cara mendapatkannya ada di bawah kolom.")
            return
        label = ""
        if not account_id:
            label, ok = QInputDialog.getText(self, "Tambah Channel",
                                             "Nama untuk channel ini (boleh kosong; nama channel YouTube dipakai bila kosong):")
            if not ok:
                return
        self.save_credentials(silent=True)
        self.lbl_status.setText("🌐 Browser dibuka. Pilih akun/channel Google lalu izinkan akses, kemudian kembali ke sini...")
        self.auth_thread = YouTubeAuthThread(self.txt_client_id.text(), self.txt_client_secret.text(),
                                             label.strip(), account_id or "")
        self.auth_thread.finished_signal.connect(self._on_auth_finished)
        self.auth_thread.start()
        self._update_account_ui()

    def _on_auth_finished(self, ok: bool, message: str):
        self._update_account_ui()
        self.refresh()
        self.lbl_status.setText((("✅ " if ok else "❌ ") + message))
        if not ok and message != "Dibatalkan.":
            QMessageBox.warning(self, "Gagal menghubungkan YouTube", message)

    def reconnect_channel(self):
        acc_id = self._selected_account_id()
        if acc_id:
            self.connect_youtube(account_id=acc_id)

    def rename_channel(self):
        acc_id = self._selected_account_id()
        acc = AccountStore.get(acc_id)
        if not acc:
            return
        name, ok = QInputDialog.getText(self, "Ganti Nama Channel", "Nama tampilan:", text=acc.get("label", ""))
        if ok and name.strip():
            AccountStore.update(acc_id, label=name.strip())
            self._update_account_ui()
            self.refresh()

    def disconnect_youtube(self):
        acc_id = self._selected_account_id()
        acc = AccountStore.get(acc_id)
        if not acc:
            QMessageBox.information(self, "Hapus Channel", "Pilih channel di daftar terlebih dahulu.")
            return
        waiting = [j for j in PublishRepository.list_jobs()
                   if j.get("account_id") == acc_id and j["status"] in ("pending", "failed")]
        extra = (f"\n\n{len(waiting)} unggahan yang menunggu untuk channel ini tidak akan bisa diunggah sampai "
                 "Anda memilih channel lain lewat tombol Edit.") if waiting else ""
        if QMessageBox.question(self, "Hapus channel", f"Putuskan dan hapus channel '{acc['label']}' dari aplikasi ini?{extra}",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            YouTubeAuth.disconnect(acc_id)
            self._update_account_ui()
            self.refresh()
            self.lbl_status.setText(f"Channel '{acc['label']}' diputuskan.")

    # ------------------------------------------------------------------ antrean
    def _on_tab_changed(self, index: int):
        if self._building_tabs or index < 0:
            return
        self._filter_account = self.tabs.tabData(index) or ""
        SettingsManager.save_settings({"publish_filter_account": self._filter_account})
        self.refresh(force=True)
        self._update_run_all_label()

    def _on_status_filter(self, _=0):
        self._filter_status = self.combo_status.currentData() or "all"
        SettingsManager.save_settings({"publish_filter_status": self._filter_status})
        self.refresh(force=True)

    def _update_run_all_label(self):
        scope = self.tabs.tabText(self.tabs.currentIndex()).split("  ")[0] if self._filter_account else ""
        self.btn_run_all.setText(f"▶▶ Unggah Semua ({scope})" if scope else "▶▶ Unggah Semua")
        self.btn_run_all.setToolTip("Unggah semua klip berstatus Menunggu" + (f" milik channel {scope}" if scope else "")
                                    + " sekarang juga, tanpa menunggu jadwal.")

    def _sync_tabs(self, all_jobs: list, accounts: list):
        """Bangun ulang tab hanya bila channel/jumlahnya berubah."""
        info = channel_counts(all_jobs, accounts)
        key = (tuple(info), len(all_jobs))
        if key == getattr(self, "_tabs_key", None):
            return
        self._tabs_key = key
        self._building_tabs = True
        try:
            for _ in range(getattr(self, "_tab_n", 0)):
                self.tabs.removeTab(0)
            self._tab_n = 1 + len(info)
            self.tabs.addTab(f"Semua  ({len(all_jobs)})")
            self.tabs.setTabData(0, "")
            for aid, label, n in info:
                i = self.tabs.addTab(f"{label}  ({n})")
                self.tabs.setTabData(i, aid)
            ids = [""] + [aid for aid, _, _ in info]
            if self._filter_account not in ids:                     # channel yang disimpan sudah tidak ada
                self._filter_account = ""
            self.tabs.setCurrentIndex(ids.index(self._filter_account))
        finally:
            self._building_tabs = False
        self._update_run_all_label()

    def refresh(self, force: bool = False):
        """Isi ulang tabel antrean. Dilewati bila data tidak berubah sejak render terakhir (membuka halaman jadi instan)."""
        all_jobs = sorted(PublishRepository.list_jobs(), key=queue_sort_key)
        accounts = AccountStore.list()                            # dibaca SEKALI (dulu: satu kali baca file per baris)
        self._sync_tabs(all_jobs, accounts)
        jobs = filter_jobs(all_jobs, self._filter_account, self._filter_status)
        self.lbl_shown.setText(f"Menampilkan {len(jobs)} dari {len(all_jobs)}" if len(jobs) != len(all_jobs) else f"{len(all_jobs)} klip")
        sig = (jobs_signature(jobs, accounts), self._filter_account, self._filter_status)
        if not force and sig == getattr(self, "_last_sig", None):
            return
        self._last_sig = sig
        live_by_id = {a.get("id"): a for a in accounts}
        selected = set(self.selected_job_ids()) if self._row_of else set()

        self.table.setUpdatesEnabled(False)
        self.table.blockSignals(True)
        try:
            self._row_of = {}
            self.table.setRowCount(len(jobs))
            for row, job in enumerate(jobs):
                self._row_of[job["id"]] = row
                name = QTableWidgetItem(Path(job["file_path"]).name)
                name.setData(Qt.UserRole, job["id"])
                name.setToolTip(job["file_path"])
                self.table.setItem(row, COL_FILE, name)
                live = live_by_id.get(job.get("account_id") or "")
                if live:
                    chan_text = live.get("label") or job.get("account_label") or "-"
                elif job.get("account_id"):
                    chan_text = f"{job.get('account_label') or job['account_id']} (dihapus)"
                else:
                    chan_text = job.get("account_label") or "-"
                if job.get("platform") == "tiktok" and not chan_text.startswith("🎵"):
                    chan_text = "🎵 " + chan_text
                chan = QTableWidgetItem(chan_text)
                chan.setToolTip((live or {}).get("channel_title") or chan_text)
                self.table.setItem(row, COL_CHANNEL, chan)
                self.table.setItem(row, COL_TITLE, QTableWidgetItem(job["title"]))
                self.table.setItem(row, COL_PRIVACY, QTableWidgetItem(PRIVACY_LABELS.get(job["privacy"], job["privacy"])))
                self.table.setItem(row, COL_SCHEDULE, QTableWidgetItem(job["scheduled_at"] or "Manual"))
                self.table.setItem(row, COL_STATUS, QTableWidgetItem(STATUS_LABELS.get(job["status"], job["status"])))
                if job.get("views") is not None:
                    v = QTableWidgetItem(f"{int(job['views']):,}")
                    v.setToolTip(f"👍 {job.get('likes') or 0}   💬 {job.get('comments') or 0}   (diperbarui {job.get('stats_at') or '-'})")
                    v.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                else:
                    v = QTableWidgetItem("-")
                    v.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, COL_VIEWS, v)
                tp = QTableWidgetItem(job.get("topic") or "-")
                tp.setTextAlignment(Qt.AlignCenter)
                tp.setToolTip("Channel yang topiknya paling cocok dengan video ini (tombol 🧭 Cek Topik).")
                self.table.setItem(row, COL_TOPIC, tp)
                msg = QTableWidgetItem(job.get("message") or "")
                msg.setToolTip(job.get("message") or "")
                self.table.setItem(row, COL_MSG, msg)
            for c in self._fit_cols:                               # lebar kolom dihitung sekali per pengisian
                self.table.resizeColumnToContents(c)
                self.table.setColumnWidth(c, min(self.table.columnWidth(c) + 12, 360 if c == COL_FILE else 220))
            if selected:                                           # pertahankan pilihan pengguna
                for jid in selected:
                    row = self._row_of.get(jid)
                    if row is not None:
                        self.table.selectRow(row)
        finally:
            self.table.blockSignals(False)
            self.table.setUpdatesEnabled(True)

    def selected_job_ids(self) -> list:
        rows = sorted({i.row() for i in self.table.selectionModel().selectedRows()})
        ids = []
        for r in rows:
            item = self.table.item(r, COL_FILE)
            if item is not None:
                ids.append(item.data(Qt.UserRole))
        return ids

    def open_add_dialog(self, project_id=None):
        accounts = connected_accounts()
        if not accounts:
            QMessageBox.warning(self, "Belum ada channel", "Hubungkan minimal satu akun YouTube atau TikTok dulu (kartu di bagian atas).")
            return
        candidates = collect_candidates(project_id)
        dlg = AddClipsDialog(candidates, accounts, self)
        if dlg.exec() != QDialog.Accepted:
            return
        chosen, accs, privacy = dlg.selected(), dlg.selected_accounts(), dlg.privacy()
        smart = dlg.smart_options()
        assign = dlg.assignments()
        res = create_jobs(chosen, accs, privacy, dlg.schedule_start(), dlg.interval(), dlg.offset(), smart=smart,
                          assignments=assign)
        SettingsManager.save_settings({"publish_last_accounts": [a["id"] for a in accs]})
        self.refresh()
        skip = f" ({res['skipped']} dilewati karena sudah ada di antrean untuk channel itu)" if res["skipped"] else ""
        if assign is not None:
            pair = f"{len(assign)} dari {len(chosen)} klip diarahkan ke channel yang cocok topiknya"
        else:
            pair = (f"{len(chosen)} klip dibagi ke {len(accs)} channel" if smart and smart["distribute"]
                    else f"{len(chosen)} klip × {len(accs)} channel")
        extra = f", maks {smart['max_per_day']}/channel/hari" if smart else ""
        self.lbl_status.setText(f"✅ {res['created']} unggahan ditambahkan: {pair}, privasi {PRIVACY_LABELS[privacy]}{extra}.{skip}")

    def check_topics(self):
        """Beri label topik pada semua video di antrean (juga yang sudah terunggah) dan tampilkan ringkasannya."""
        accounts = connected_accounts()
        profiles = topic_router.build_profiles(accounts, SettingsManager.get("channel_topics", {}))
        if not profiles:
            QMessageBox.information(self, "Isi topik channel dulu", "Isi topik minimal satu channel dulu, lalu klik Cek Topik lagi.")
            self.edit_topics()
            return
        jobs = PublishRepository.list_jobs()
        if not jobs:
            QMessageBox.information(self, "Belum ada data", "Belum ada video di antrean.")
            return
        self._topic_jobs, self._topic_profiles = jobs, profiles
        self._topic_routes = topic_router.classify_jobs(jobs, profiles, int(SettingsManager.get("topic_threshold", 30)))
        use_llm = (SettingsManager.get("topic_use_llm", True) and SettingsManager.get("ai_metadata_mode") == "llm"
                   and any(r.get("ambiguous") for r in self._topic_routes.values()))
        if not use_llm:
            self._on_topic_check_done(self._topic_routes)
            return
        self.btn_check_topic.setEnabled(False)
        self.lbl_status.setText("🧭 AI menganalisis topik video yang ragu-ragu...")
        self._topic_thread = TopicRouteThread([topic_router.job_clip(j) for j in jobs], self._topic_routes, profiles)
        self._topic_thread.progress.connect(self.lbl_status.setText)
        self._topic_thread.finished_signal.connect(self._on_topic_check_done)
        self._topic_thread.start()

    def _on_topic_check_done(self, routes: dict):
        self.btn_check_topic.setEnabled(True)
        labels = {p.id: p.label for p in self._topic_profiles}
        for j in self._topic_jobs:
            r = routes.get(str(j["id"])) or {}
            PublishRepository.update_job(j["id"], topic=labels.get(r.get("account_id")) or "-")
        self.refresh()
        rep = topic_router.topic_report(self._topic_jobs, routes, labels)
        self.lbl_status.setText(f"Topik diperbarui untuk {rep['total']} video.")
        box = QMessageBox(self)
        box.setWindowTitle("Ringkasan Topik")
        box.setIcon(QMessageBox.Information)
        box.setText(topic_router.format_report(rep))
        btn_kw = box.addButton("🧭 Isi / ubah kata kunci channel", QMessageBox.ActionRole)
        box.addButton("OK", QMessageBox.AcceptRole)
        box.exec()
        if box.clickedButton() is btn_kw:
            self.edit_topics()

    def edit_topics(self):
        accounts = connected_accounts()
        if not accounts:
            QMessageBox.warning(self, "Belum ada channel", "Hubungkan minimal satu akun YouTube atau TikTok dulu.")
            return
        ChannelTopicDialog(accounts, self).exec()

    def send_thumbs(self):
        if getattr(self, "_thumb_thread", None) and self._thumb_thread.isRunning():
            self._thumb_thread.request_cancel()
            self.lbl_status.setText("Membatalkan pengiriman thumbnail...")
            return
        from app.core.publish_queue import thumb_candidates
        ids = self.selected_job_ids() or None
        todo = thumb_candidates(PublishRepository.list_jobs(), ids)
        if not todo:
            QMessageBox.information(self, "Kirim Thumbnail",
                                    "Tidak ada video terunggah yang thumbnail-nya belum terkirim (atau file _thumb.jpg-nya tidak ada di folder klip).")
            return
        limit = 100
        extra = (f"\n\nDibatasi {limit} video per proses karena tiap thumbnail memakai 50 unit kuota YouTube API "
                 f"(kuota harian bawaan 10.000, dibagi dengan unggahan). Sisanya {len(todo) - limit} bisa dikirim besok.") \
            if len(todo) > limit else ""
        if QMessageBox.question(self, "Kirim Thumbnail",
                                f"Kirim thumbnail untuk {min(len(todo), limit)} video yang sudah terunggah?{extra}") != QMessageBox.Yes:
            return
        self.btn_thumb.setText("⏹ Batalkan Kirim")
        self._thumb_thread = ThumbThread(ids, limit)
        self._thumb_thread.progress.connect(self.lbl_status.setText)
        self._thumb_thread.finished_signal.connect(self._on_thumbs_done)
        self._thumb_thread.start()

    def _on_thumbs_done(self, res: dict):
        self.btn_thumb.setText("🖼 Kirim Thumbnail")
        self.refresh()
        text = f"Thumbnail terkirim: {res.get('sent', 0)} video" + (f", gagal: {res['failed']}" if res.get("failed") else "") + "."
        if res.get("skipped_limit"):
            text += f"\n{res['skipped_limit']} video lagi belum dikirim (batas per proses); klik tombol ini lagi besok."
        if res.get("stopped"):
            text += f"\n\n⚠️ {res['stopped']}"
        elif res.get("errors"):
            text += "\n\n⚠️ " + "\n⚠️ ".join(res["errors"][:3])
        self.lbl_status.setText(text.splitlines()[0])
        QMessageBox.information(self, "Kirim Thumbnail", text)

    def update_stats(self):
        if getattr(self, "_stats_thread", None) and self._stats_thread.isRunning():
            return
        if not PublishRepository.list_jobs():
            QMessageBox.information(self, "Belum ada data", "Belum ada unggahan di antrean.")
            return
        self.btn_stats.setEnabled(False)
        self.lbl_status.setText("Mengambil statistik dari YouTube...")
        self._stats_thread = StatsThread()
        self._stats_thread.progress.connect(self.lbl_status.setText)
        self._stats_thread.finished_signal.connect(self._on_stats_done)
        self._stats_thread.start()

    def _on_stats_done(self, res: dict):
        self.btn_stats.setEnabled(True)
        self.refresh()
        summary = publish_smart.performance_summary(PublishRepository.list_jobs())
        text = publish_smart.format_summary(summary)
        if res.get("errors"):
            text += "\n\n⚠️ " + "\n⚠️ ".join(res["errors"])
        self.lbl_status.setText(f"Statistik diperbarui untuk {res.get('updated', 0)} video"
                                + (f" ({res['missing']} tidak ditemukan)" if res.get("missing") else "") + ".")
        QMessageBox.information(self, "Ringkasan Performa", text)

    def edit_selected(self):
        ids = self.selected_job_ids()
        if len(ids) != 1:
            QMessageBox.information(self, "Edit", "Pilih satu baris untuk diedit.")
            return
        job = PublishRepository.get_job(ids[0])
        if not job or job["status"] in ("uploading", "done"):
            QMessageBox.information(self, "Edit", "Unggahan yang sedang berjalan atau sudah selesai tidak bisa diedit.")
            return
        dlg = EditJobDialog(job, connected_accounts(), self)
        if dlg.exec() == QDialog.Accepted:
            vals = dlg.values()
            if job["status"] == "failed":
                vals["status"] = "pending"
                vals["message"] = ""
            PublishRepository.update_job(job["id"], **vals)
            self.refresh()

    def delete_selected(self):
        ids = self.selected_job_ids()
        if not ids:
            return
        if QMessageBox.question(self, "Hapus dari antrean", f"Hapus {len(ids)} item dari antrean?\n"
                                "(Video yang sudah terunggah di YouTube tidak ikut terhapus.)",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        for jid in ids:
            job = PublishRepository.get_job(jid)
            if job and job["status"] != "uploading":
                PublishRepository.delete_job(jid)
        self.refresh()

    def open_selected(self):
        for jid in self.selected_job_ids():
            job = PublishRepository.get_job(jid)
            if job and job.get("remote_url"):
                QDesktopServices.openUrl(QUrl(job["remote_url"]))
                return
        QMessageBox.information(self, "Buka Video", "Pilih item yang sudah terunggah (yang punya tautan).")

    # ------------------------------------------------------------------ eksekusi
    def run_all_pending(self):
        jobs = filter_jobs(PublishRepository.list_jobs(), self._filter_account, "all")     # hanya channel yang sedang dipilih
        ids = [j["id"] for j in reversed(jobs) if j["status"] == "pending"]
        self._start_jobs(ids, manual=True)

    def _ready_to_upload(self, manual: bool) -> bool:
        s = SettingsManager.load_settings()
        if not connected_accounts():
            if manual:
                QMessageBox.warning(self, "Belum terhubung", "Hubungkan minimal satu akun (YouTube atau TikTok) dulu (kartu di bagian atas).")
            return False
        yt = connected_accounts("youtube")
        has_own = any(a.get("client_id") and a.get("client_secret") for a in yt)
        if yt and not has_own and not (s.get("youtube_client_id") and s.get("youtube_client_secret")):
            if manual:
                QMessageBox.warning(self, "Kredensial kosong", "Client ID/Secret YouTube belum tersimpan. Klik 'Simpan Kredensial'.")
            return False
        return True

    def _start_jobs(self, job_ids: list, manual: bool):
        if self.worker and self.worker.isRunning():
            if manual:
                QMessageBox.information(self, "Sedang berjalan", "Unggahan lain masih berjalan. Tunggu selesai atau batalkan dulu.")
            return
        if not job_ids or not self._ready_to_upload(manual):
            if manual and not job_ids:
                QMessageBox.information(self, "Antrean kosong", "Tidak ada item yang bisa diunggah.")
            return
        jobs = [PublishRepository.get_job(i) for i in job_ids]
        jobs = [j for j in jobs if j and j["status"] in ("pending", "failed")]
        if not jobs:
            if manual:
                QMessageBox.information(self, "Antrean kosong", "Item terpilih sudah terunggah atau sedang berjalan.")
            return
        public = [j for j in jobs if j["privacy"] == "public"]
        if manual and public and not confirm_public(self, len(public)):
            return

        self._manual_run = manual
        self._cancelled_by_user = False
        self.worker = PublishWorkerThread([j["id"] for j in jobs])
        self.worker.job_progress.connect(self._on_job_progress)
        self.worker.job_finished.connect(self._on_job_finished)
        self.worker.all_finished.connect(self._on_all_finished)
        self._set_busy(True)
        self.lbl_status.setText(f"⬆️ Mengunggah {len(jobs)} video...")
        self.worker.start()

    def _set_busy(self, busy: bool):
        self.btn_run_all.setEnabled(not busy)
        self.btn_run_sel.setEnabled(not busy)
        self.btn_add.setEnabled(not busy)
        self.btn_cancel.setVisible(busy)
        self.btn_cancel.setEnabled(busy)
        self.progress.setVisible(busy)
        self.progress.setValue(0)

    def cancel_upload(self):
        if self.worker and self.worker.isRunning():
            self._cancelled_by_user = True
            self.worker.request_cancel()
            self.btn_cancel.setEnabled(False)
            self.lbl_status.setText("⏹ Membatalkan unggahan...")

    def _on_job_progress(self, job_id: int, percent: int, message: str):
        self.progress.setValue(percent)
        row = self._row_of.get(job_id)
        if row is not None and self.table.item(row, COL_STATUS) is not None:
            self.table.item(row, COL_STATUS).setText(f"⬆️ Mengunggah {percent}%")

    def _on_job_finished(self, job_id: int, status: str, message: str):
        self.refresh()

    def _on_all_finished(self, ok: int, failed: int):
        self._set_busy(False)
        self.refresh()
        summary = f"Selesai: {ok} berhasil, {failed} gagal."
        if self._cancelled_by_user:
            # Cegah jadwal otomatis langsung menjalankan ulang item yang baru dibatalkan.
            self.chk_auto.setChecked(False)
            summary = "⏹ Dibatalkan. Jadwal otomatis dimatikan; centang lagi bila ingin melanjutkan. " + summary
        self.lbl_status.setText(summary)
        if self._manual_run and not self._cancelled_by_user:
            box = QMessageBox.information if failed == 0 else QMessageBox.warning
            box(self, "Unggahan selesai", summary + ("\nLihat kolom Keterangan untuk detail kegagalan." if failed else ""))

    def _auto_thumbs(self):
        """Kirim thumbnail ke video lama secara otomatis (paling sering tiap 10 menit, sesuai jatah harian)."""
        import time as _t
        from datetime import date
        from app.core.publish_queue import BACKFILL_EVERY_SECONDS, backfill_budget, thumb_candidates
        if getattr(self, "_thumb_thread", None) and self._thumb_thread.isRunning():
            return
        if _t.monotonic() - getattr(self, "_last_backfill", -1e9) < BACKFILL_EVERY_SECONDS:
            return
        self._last_backfill = _t.monotonic()
        budget = backfill_budget(SettingsManager.load_settings(), date.today().isoformat())
        if budget <= 0 or not thumb_candidates(PublishRepository.list_jobs()):
            return
        self._thumb_auto = True
        self._thumb_thread = ThumbThread(None, budget, record=True)
        self._thumb_thread.progress.connect(self.lbl_status.setText)
        self._thumb_thread.finished_signal.connect(self._on_auto_thumbs_done)
        self._thumb_thread.start()

    def _on_auto_thumbs_done(self, res: dict):
        self.refresh()
        text = f"Thumbnail otomatis: {res.get('sent', 0)} video terkirim" + (f", {res['failed']} gagal" if res.get("failed") else "") + "."
        if res.get("stopped"):
            text += f" ⚠️ {res['stopped']}"
        self.lbl_status.setText(text)

    def _tick(self):
        """Dipanggil tiap 30 detik: jalankan job berjadwal yang waktunya sudah tiba."""
        try:
            self._auto_thumbs()
        except Exception as e:
            logger.warning(f"Publish: thumbnail otomatis dilewati: {e}")
        try:
            if (self.worker and self.worker.isRunning()) or not self.chk_auto.isChecked():
                return
            if not self._ready_to_upload(manual=False):
                return
            now = datetime.now()
            due = sorted((j for j in PublishRepository.list_jobs() if is_due(j, now)),
                         key=lambda j: (j["scheduled_at"], j["id"]))
            if due:
                self._start_jobs([j["id"] for j in due], manual=False)
        except Exception as e:
            logger.warning(f"Publish: pemeriksaan jadwal gagal: {e}")
