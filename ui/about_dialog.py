from __future__ import annotations

import tempfile
from pathlib import Path

from PySide6.QtCore import QObject, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from domain.app_meta import APP_VERSION, PUBLISHER, SUPPORT_EMAIL, WEBSITE_URL
from domain.models import AppSettings
from i18n.translator import tr
from services.diagnostics_service import export_diagnostics_zip
from services.license_service import LicenseService
from services.updater_service import ReleaseInfo, download_and_verify_release_asset


def _resolve_third_party_path() -> Path | None:
    import sys

    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if isinstance(meipass, str) and meipass:
        candidates.append(Path(meipass) / "legal" / "THIRD_PARTY_LICENSES.txt")
    candidates.append(Path(__file__).resolve().parent.parent / "legal" / "THIRD_PARTY_LICENSES.txt")
    for p in candidates:
        if p.is_file():
            return p
    return None


class AboutDialog(QDialog):
    """關於、第三方開源授權檢視與一鍵匯出客服診斷包 (.zip) 視窗。"""

    def __init__(
        self,
        settings: AppSettings,
        license_service: LicenseService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._license_service = license_service

        self.setWindowTitle(tr("about.title"))
        self.setMinimumSize(600, 480)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        ver_lbl = QLabel(tr("about.version", version=APP_VERSION, publisher=PUBLISHER))
        ver_lbl.setStyleSheet("font-size: 15px; font-weight: 700; color: #F8FAFC;")
        root.addWidget(ver_lbl)

        tier, status, _, _ = self._license_service.current_state()
        lic_lbl = QLabel(tr("about.license_summary", tier=tier.upper(), status=status))
        lic_lbl.setStyleSheet("color: #34D399; font-weight: 600;")
        root.addWidget(lic_lbl)

        links_lbl = QLabel(tr("about.links", web=WEBSITE_URL, email=SUPPORT_EMAIL))
        links_lbl.setStyleSheet("color: #94A3B8; font-size: 12px;")
        root.addWidget(links_lbl)

        root.addWidget(QLabel(tr("about.third_party_label")))
        notice_view = QTextEdit()
        notice_view.setReadOnly(True)
        tp_path = _resolve_third_party_path()
        if tp_path is not None:
            notice_view.setPlainText(tp_path.read_text(encoding="utf-8", errors="replace"))
        else:
            notice_view.setPlainText("PySide6 (LGPLv3) / NumPy / SciPy / SoundFile (BSD) / SoundDevice / Noisereduce (MIT)")
        root.addWidget(notice_view, stretch=1)

        btn_row = QHBoxLayout()
        btn_export = QPushButton(tr("about.btn_export_diag"))
        btn_export.setObjectName("PrimaryBtn")
        btn_export.clicked.connect(self._on_export_diagnostics)
        btn_row.addWidget(btn_export)

        btn_row.addStretch(1)

        btn_close = QPushButton(tr("about.btn_close"))
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)
        root.addLayout(btn_row)

    def _on_export_diagnostics(self) -> None:
        default_name = str(Path.home() / f"WindCutStudio_Diagnostics_v{APP_VERSION}.zip")
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            tr("about.diag_save_title"),
            default_name,
            "ZIP Archive (*.zip)",
        )
        if not out_path:
            return
        tier, status, _, _ = self._license_service.current_state()
        try:
            saved = export_diagnostics_zip(
                output_zip_path=Path(out_path),
                settings=self._settings,
                license_tier=tier,
                license_status=status,
                machine_id_prefix=self._license_service.machine_id,
            )
            QMessageBox.information(self, tr("about.title"), tr("about.diag_success", path=str(saved)))
        except Exception as exc:
            QMessageBox.warning(self, tr("about.title"), tr("about.diag_failed", error=str(exc)))


class _UpdateDownloadWorker(QObject):
    progress = Signal(int)
    succeeded = Signal(Path)
    failed = Signal(str)

    def __init__(self, release: ReleaseInfo) -> None:
        super().__init__()
        self._release = release

    def run(self) -> None:
        try:
            dest_dir = Path(tempfile.gettempdir()) / "WindCutStudioUpdates"
            saved = download_and_verify_release_asset(
                self._release,
                dest_dir=dest_dir,
                progress_cb=self.progress.emit,
            )
            self.succeeded.emit(saved)
        except Exception as exc:
            self.failed.emit(str(exc))


class UpdateDialog(QDialog):
    """新版本提示、Release Notes 瀏覽與 SHA-256 驗證下載對話框。"""

    def __init__(self, release: ReleaseInfo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._release = release
        self._dl_thread: QThread | None = None
        self._dl_worker: _UpdateDownloadWorker | None = None

        self.setWindowTitle(tr("update.dialog_title", version=release.version))
        self.setMinimumSize(540, 400)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        root.addWidget(QLabel(tr("update.notes_label")))
        notes = QTextEdit()
        notes.setReadOnly(True)
        notes.setPlainText(release.body or f"WindCut Studio v{release.version}")
        root.addWidget(notes, stretch=1)

        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setVisible(False)
        root.addWidget(self._progress)

        self._status_lbl = QLabel("")
        self._status_lbl.setWordWrap(True)
        root.addWidget(self._status_lbl)

        btn_row = QHBoxLayout()
        self._btn_download = QPushButton(tr("update.btn_download"))
        self._btn_download.setObjectName("PrimaryBtn")
        self._btn_download.setEnabled(bool(release.installer_url))
        self._btn_download.clicked.connect(self._on_download)
        btn_row.addWidget(self._btn_download)

        btn_page = QPushButton(tr("update.btn_open_page"))
        btn_page.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(release.html_url or WEBSITE_URL))
        )
        btn_row.addWidget(btn_page)

        btn_row.addStretch(1)

        btn_close = QPushButton(tr("update.btn_close"))
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)
        root.addLayout(btn_row)

    def _on_download(self) -> None:
        if self._dl_thread is not None:
            return
        self._btn_download.setEnabled(False)
        self._progress.setValue(0)
        self._progress.setVisible(True)
        self._status_lbl.setStyleSheet("color: #38BDF8;")
        self._status_lbl.setText(tr("update.downloading"))

        thread = QThread(self)
        worker = _UpdateDownloadWorker(self._release)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._progress.setValue)
        worker.succeeded.connect(self._on_dl_ok)
        worker.failed.connect(self._on_dl_err)
        worker.succeeded.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._dl_thread = thread
        self._dl_worker = worker
        thread.start()

    def _on_dl_ok(self, path: Path) -> None:
        self._dl_thread = None
        self._dl_worker = None
        self._status_lbl.setStyleSheet("color: #34D399;")
        self._status_lbl.setText(tr("update.download_ok", path=str(path)))

    def _on_dl_err(self, err: str) -> None:
        self._dl_thread = None
        self._dl_worker = None
        self._btn_download.setEnabled(True)
        self._status_lbl.setStyleSheet("color: #F87171;")
        self._status_lbl.setText(tr("update.download_err", error=err))
