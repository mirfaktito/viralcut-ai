"""Kartu TikTok di halaman Publish: hubungkan beberapa akun TikTok, pilih mode, baca panduan."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QSpinBox, QTextBrowser, QVBoxLayout, QWidget,
)

from app.core.publish_worker import TikTokAuthThread
from app.core.tiktok_guide import guide_html
from app.core.tiktok_uploader import DEFAULT_PORT, MODES, TikTokAuth
from app.core.youtube_accounts import AccountStore
from app.database.repository import PublishRepository
from app.utils.settings_manager import SettingsManager

INPUT_STYLE = "background-color: #121214; border: 1px solid #27272A; padding: 6px; border-radius: 6px; color: #F3F4F6;"


class TikTokGuideDialog(QDialog):
    def __init__(self, port: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Panduan menghubungkan TikTok")
        self.resize(760, 620)
        lay = QVBoxLayout(self)
        view = QTextBrowser()
        view.setOpenExternalLinks(True)
        view.setHtml(guide_html(port))
        lay.addWidget(view)
        row = QHBoxLayout()
        self.redirect = TikTokAuth.redirect_uri(port)
        btn = QPushButton("📋 Salin Redirect URI")
        btn.clicked.connect(lambda: QApplication.clipboard().setText(self.redirect))
        row.addWidget(QLabel(f"Redirect URI: {self.redirect}"))
        row.addStretch()
        row.addWidget(btn)
        lay.addLayout(row)
        box = QDialogButtonBox(QDialogButtonBox.Close)
        box.rejected.connect(self.reject)
        box.button(QDialogButtonBox.Close).clicked.connect(self.accept)
        lay.addWidget(box)


class TikTokPanel(QFrame):
    changed = Signal()                      # akun bertambah/berubah/dihapus -> halaman Publish menyegarkan tab

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("class", "card-widget")
        self.auth_thread = None
        s = SettingsManager.load_settings()
        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        head = QHBoxLayout()
        self.lbl = QLabel("")
        self.lbl.setStyleSheet("font-weight: bold;")
        head.addWidget(self.lbl)
        head.addStretch()
        self.btn_guide = QPushButton("📖 Panduan TikTok")
        self.btn_manage = QPushButton("⚙ Pengaturan ▾")
        self.btn_manage.setCheckable(True)
        self.btn_connect = QPushButton("➕ Hubungkan TikTok")
        self.btn_connect.setProperty("class", "primary-btn")
        for b in (self.btn_guide, self.btn_manage):
            b.setProperty("class", "secondary-btn")
        for b in (self.btn_guide, self.btn_manage, self.btn_connect):
            b.setCursor(Qt.PointingHandCursor)
            head.addWidget(b)
        lay.addLayout(head)
        self.list = QListWidget()
        self.list.setStyleSheet("QListWidget { background-color: #121214; border: 1px solid #27272A; border-radius: 6px; }"
                                "QListWidget::item { padding: 3px 6px; }")
        self.list.itemSelectionChanged.connect(self._buttons)
        lay.addWidget(self.list)

        self.panel = QWidget()
        pm = QVBoxLayout(self.panel)
        pm.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.txt_key = QLineEdit(s.get("tiktok_client_key", ""))
        self.txt_key.setPlaceholderText("Client Key")
        self.txt_secret = QLineEdit(s.get("tiktok_client_secret", ""))
        self.txt_secret.setPlaceholderText("Client Secret")
        self.txt_secret.setEchoMode(QLineEdit.Password)
        for w in (self.txt_key, self.txt_secret):
            w.setStyleSheet(INPUT_STYLE)
        row.addWidget(self.txt_key, 3)
        row.addWidget(self.txt_secret, 2)
        pm.addLayout(row)
        row2 = QHBoxLayout()
        self.combo_mode = QComboBox()
        for k, v in MODES.items():
            self.combo_mode.addItem(v, k)
        self.combo_mode.setCurrentIndex(max(0, self.combo_mode.findData(s.get("tiktok_mode", "direct"))))
        self.spin_port = QSpinBox()
        self.spin_port.setRange(1024, 65535)
        self.spin_port.setValue(int(s.get("tiktok_port", DEFAULT_PORT)))
        self.spin_port.setToolTip("Port lokal untuk menerima izin dari browser. Harus sama dengan Redirect URI di app TikTok.")
        row2.addWidget(QLabel("Mode:"))
        row2.addWidget(self.combo_mode, 3)
        row2.addWidget(QLabel("Port:"))
        row2.addWidget(self.spin_port)
        self.btn_rename = QPushButton("✏️ Ganti Nama")
        self.btn_remove = QPushButton("🗑️ Hapus Akun")
        for b in (self.btn_rename, self.btn_remove):
            b.setProperty("class", "secondary-btn")
            row2.addWidget(b)
        pm.addLayout(row2)
        hint = QLabel("Client Key/Secret didapat dari app Anda di developers.tiktok.com (lihat Panduan). Satu app bisa dipakai "
                      "untuk banyak akun TikTok: klik “Hubungkan TikTok” lagi untuk akun berikutnya.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #9CA3AF; font-size: 11px;")
        pm.addWidget(hint)
        lay.addWidget(self.panel)
        self.panel.setVisible(False)

        self.btn_guide.clicked.connect(self.show_guide)
        self.btn_manage.toggled.connect(self._set_manage)
        self.btn_connect.clicked.connect(lambda checked=False: self.connect_account())
        self.btn_rename.clicked.connect(self.rename)
        self.btn_remove.clicked.connect(self.remove)
        self.refresh()

    # ------------------------------------------------------------------
    def _set_manage(self, on: bool):
        self.panel.setVisible(bool(on))
        self.btn_manage.setText("⚙ Pengaturan ▴" if on else "⚙ Pengaturan ▾")

    def selected_id(self):
        it = self.list.currentItem()
        return it.data(Qt.UserRole) if it is not None else None

    def refresh(self):
        accs = TikTokAuth.accounts()
        keep = self.selected_id()
        self.list.clear()
        for a in accs:
            mode = "langsung" if a.get("mode") == "direct" else "draf"
            it = QListWidgetItem(f"{'🟢' if a['connected'] else '⚠️ hubungkan ulang:'} {a['label']}  ({mode})")
            it.setData(Qt.UserRole, a["id"])
            self.list.addItem(it)
            if a["id"] == keep:
                self.list.setCurrentItem(it)
        good = [a for a in accs if a["connected"]]
        self.lbl.setText(f"🎵 TikTok: {len(good)} akun terhubung" if good else "🎵 TikTok: belum ada akun terhubung")
        self.lbl.setStyleSheet("font-weight: bold; color: " + ("#84CC16;" if good else "#FBBF24;"))
        self.list.setVisible(bool(accs))
        self.list.setFixedHeight(min(110, 28 * max(1, len(accs)) + 8))
        if not (self.txt_key.text().strip() and self.txt_secret.text().strip()) and not accs:
            self.btn_manage.setChecked(True)
        self._buttons()

    def _buttons(self):
        busy = bool(self.auth_thread and self.auth_thread.isRunning())
        sel = self.selected_id() is not None
        self.btn_connect.setEnabled(not busy)
        self.btn_rename.setEnabled(sel)
        self.btn_remove.setEnabled(sel and not busy)

    def _save(self):
        SettingsManager.save_settings({"tiktok_client_key": self.txt_key.text().strip(),
                                       "tiktok_client_secret": self.txt_secret.text().strip(),
                                       "tiktok_mode": self.combo_mode.currentData(), "tiktok_port": self.spin_port.value()})

    def show_guide(self):
        TikTokGuideDialog(self.spin_port.value(), self).exec()

    def connect_account(self, account_id=None):
        if not self.txt_key.text().strip() or not self.txt_secret.text().strip():
            self.btn_manage.setChecked(True)
            QMessageBox.warning(self, "Client Key kosong", "Isi Client Key dan Client Secret app TikTok Anda dulu "
                                "(kolom sudah dibuka). Cara mendapatkannya ada di tombol “Panduan TikTok”.")
            return
        label = ""
        if not account_id:
            label, ok = QInputDialog.getText(self, "Tambah Akun TikTok", "Nama untuk akun ini (boleh kosong):")
            if not ok:
                return
        self._save()
        self.auth_thread = TikTokAuthThread(self.txt_key.text(), self.txt_secret.text(), self.combo_mode.currentData(),
                                            self.spin_port.value(), label.strip(), account_id or "")
        self.auth_thread.finished_signal.connect(self._done)
        self.auth_thread.start()
        self.lbl.setText("🌐 Browser dibuka. Login TikTok & izinkan akses, lalu kembali ke sini...")
        self._buttons()

    def _done(self, ok: bool, message: str):
        self.refresh()
        self.changed.emit()
        if not ok and message != "Dibatalkan.":
            QMessageBox.warning(self, "Gagal menghubungkan TikTok", message)
        else:
            self.lbl.setText(("✅ " if ok else "") + message)

    def rename(self):
        aid = self.selected_id()
        acc = AccountStore.get(aid)
        if not acc:
            return
        name, ok = QInputDialog.getText(self, "Ganti Nama Akun", "Nama tampilan:", text=acc.get("label", ""))
        if ok and name.strip():
            AccountStore.update(aid, label=name.strip())
            self.refresh()
            self.changed.emit()

    def remove(self):
        aid = self.selected_id()
        acc = AccountStore.get(aid)
        if not acc:
            return
        waiting = [j for j in PublishRepository.list_jobs() if j.get("account_id") == aid and j["status"] in ("pending", "failed")]
        extra = f"\n\n{len(waiting)} unggahan yang menunggu untuk akun ini tidak akan bisa diunggah sebelum Anda memilih akun lain (Edit)." if waiting else ""
        if QMessageBox.question(self, "Hapus akun TikTok", f"Putuskan dan hapus '{acc['label']}' dari aplikasi ini?{extra}",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            TikTokAuth.disconnect(aid)
            self.refresh()
            self.changed.emit()
