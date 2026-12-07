from __future__ import annotations

from PySide6.QtCore import QObject, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from domain.app_meta import BUY_PRO_URL
from i18n.translator import tr
from services.license_service import LicenseOperationResult, LicenseService


class _LicenseWorker(QObject):
    finished = Signal(LicenseOperationResult)

    def __init__(self, service: LicenseService, action: str, key: str = "") -> None:
        super().__init__()
        self._service = service
        self._action = action
        self._key = key

    def run(self) -> None:
        if self._action == "activate":
            res = self._service.activate(self._key)
        else:
            res = self._service.deactivate()
        self.finished.emit(res)


class LicenseDialog(QDialog):
    """商業授權啟用、反啟用移機與方案狀態視窗。"""

    license_updated = Signal()

    def __init__(self, license_service: LicenseService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._service = license_service
        self._worker_thread: QThread | None = None
        self._worker: _LicenseWorker | None = None

        self.setWindowTitle(tr("license.dialog_title"))
        self.setMinimumWidth(520)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        card = QFrame()
        card.setObjectName("JobCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(6)

        self._tier_lbl = QLabel()
        self._tier_lbl.setStyleSheet("font-size: 14px; font-weight: 700; color: #F8FAFC;")
        card_layout.addWidget(self._tier_lbl)

        self._status_lbl = QLabel()
        self._status_lbl.setStyleSheet("color: #38BDF8; font-size: 12px;")
        card_layout.addWidget(self._status_lbl)

        self._email_lbl = QLabel()
        self._email_lbl.setStyleSheet("color: #94A3B8; font-size: 12px;")
        card_layout.addWidget(self._email_lbl)

        self._machine_lbl = QLabel(tr("license.machine_id", id=self._service.machine_id))
        self._machine_lbl.setStyleSheet("color: #64748B; font-family: Consolas, monospace; font-size: 11px;")
        card_layout.addWidget(self._machine_lbl)

        root.addWidget(card)

        self._key_input = QLineEdit()
        self._key_input.setPlaceholderText(tr("license.key_placeholder"))
        root.addWidget(self._key_input)

        self._msg_lbl = QLabel("")
        self._msg_lbl.setWordWrap(True)
        self._msg_lbl.setStyleSheet("color: #34D399; font-size: 12px;")
        root.addWidget(self._msg_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self._btn_activate = QPushButton(tr("license.btn_activate"))
        self._btn_activate.setObjectName("PrimaryBtn")
        self._btn_activate.clicked.connect(self._on_activate)
        btn_row.addWidget(self._btn_activate)

        self._btn_deactivate = QPushButton(tr("license.btn_deactivate"))
        self._btn_deactivate.setObjectName("DangerBtn")
        self._btn_deactivate.clicked.connect(self._on_deactivate)
        btn_row.addWidget(self._btn_deactivate)

        self._btn_buy = QPushButton(tr("license.btn_buy"))
        self._btn_buy.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(BUY_PRO_URL)))
        btn_row.addWidget(self._btn_buy)

        btn_row.addStretch(1)

        self._btn_close = QPushButton(tr("license.btn_close"))
        self._btn_close.clicked.connect(self.accept)
        btn_row.addWidget(self._btn_close)

        root.addLayout(btn_row)
        self._refresh_state()

    def _refresh_state(self) -> None:
        tier, status, grace_days, rec = self._service.current_state()
        self._tier_lbl.setText(tr("license.tier_pro") if tier == "pro" else tr("license.tier_free"))

        if status == "active":
            self._status_lbl.setText(tr("license.status_active"))
        elif status == "offline_grace":
            self._status_lbl.setText(tr("license.status_grace", days=grace_days))
        elif status == "expired":
            self._status_lbl.setText(tr("license.status_expired"))
        elif status == "invalid":
            self._status_lbl.setText(tr("license.status_invalid"))
        else:
            self._status_lbl.setText(tr("license.status_unactivated"))

        if rec is not None and rec.customer_email:
            self._email_lbl.setVisible(True)
            self._email_lbl.setText(tr("license.email", email=rec.customer_email))
        else:
            self._email_lbl.setVisible(False)

        if rec is not None and rec.license_key:
            self._key_input.setText(rec.license_key)

        self._btn_deactivate.setEnabled(rec is not None and bool(rec.license_key))

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self._btn_activate.setEnabled(not busy)
        self._btn_deactivate.setEnabled(not busy and self._service.load_record() is not None)
        self._key_input.setEnabled(not busy)
        if message:
            self._msg_lbl.setStyleSheet("color: #38BDF8; font-size: 12px;")
            self._msg_lbl.setText(message)

    def _on_activate(self) -> None:
        if self._worker_thread is not None:
            return
        key = self._key_input.text().strip()
        self._set_busy(True, tr("license.activating"))
        self._start_worker("activate", key)

    def _on_deactivate(self) -> None:
        if self._worker_thread is not None:
            return
        self._set_busy(True, tr("license.deactivating"))
        self._start_worker("deactivate")

    def _start_worker(self, action: str, key: str = "") -> None:
        thread = QThread(self)
        worker = _LicenseWorker(self._service, action=action, key=key)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_worker_finished)
        worker.finished.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._worker_thread = thread
        self._worker = worker
        thread.start()

    def _on_worker_finished(self, result: LicenseOperationResult) -> None:
        self._worker_thread = None
        self._worker = None
        self._set_busy(False)
        color = "#34D399" if result.success else "#F87171"
        self._msg_lbl.setStyleSheet(f"color: {color}; font-size: 12px;")
        self._msg_lbl.setText(result.message)
        self._refresh_state()
        if result.success:
            self.license_updated.emit()
