from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from domain.models import max_recommended_concurrency
from i18n.translator import get_language, tr
from services.ffmpeg_service import (
    check_ffmpeg_status,
    download_lgpl_ffmpeg,
    get_user_ffmpeg_dir,
    set_custom_ffmpeg_dir,
)


def _resolve_legal_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if isinstance(meipass, str) and meipass:
        cand = Path(meipass) / "legal"
        if cand.is_dir():
            return cand
    return Path(__file__).resolve().parent.parent / "legal"


class _FfmpegDownloadWorker(QObject):
    progress = Signal(int)
    succeeded = Signal(Path)
    failed = Signal(str)

    def run(self) -> None:
        try:
            dest = download_lgpl_ffmpeg(progress_cb=self.progress.emit)
            self.succeeded.emit(dest)
        except Exception as exc:
            self.failed.emit(str(exc))


class OnboardingDialog(QDialog):
    """首次啟動精靈：步驟 1 EULA 合約同意；步驟 2 硬體與 LGPL FFmpeg 狀態檢測。"""

    def __init__(self, custom_ffmpeg_dir: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._custom_ffmpeg_dir = custom_ffmpeg_dir
        self._dl_thread: QThread | None = None
        self._dl_worker: _FfmpegDownloadWorker | None = None

        self.setWindowTitle(tr("onboarding.title"))
        self.setMinimumSize(640, 480)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        self._stack = QStackedWidget()
        root.addWidget(self._stack, stretch=1)

        # ── 步驟 1：產品亮點與 EULA 條款 ──
        step1 = QWidget()
        s1_layout = QVBoxLayout(step1)
        s1_layout.setContentsMargins(0, 0, 0, 0)
        s1_layout.setSpacing(10)

        h1 = QLabel(tr("onboarding.step1_heading"))
        h1.setStyleSheet("font-size: 15px; font-weight: 700; color: #F8FAFC;")
        s1_layout.addWidget(h1)

        highlights = QLabel(tr("onboarding.highlights"))
        highlights.setWordWrap(True)
        highlights.setStyleSheet("color: #8BE0C3; font-size: 12px;")
        s1_layout.addWidget(highlights)

        eula_view = QTextEdit()
        eula_view.setReadOnly(True)
        eula_view.setPlainText(self._load_eula_text())
        s1_layout.addWidget(eula_view, stretch=1)

        self._chk_agree = QCheckBox(tr("onboarding.chk_agree_eula"))
        self._chk_agree.toggled.connect(lambda checked: self._btn_next.setEnabled(checked))
        s1_layout.addWidget(self._chk_agree)

        s1_btns = QHBoxLayout()
        s1_btns.addStretch(1)
        self._btn_next = QPushButton(tr("onboarding.btn_next"))
        self._btn_next.setObjectName("PrimaryBtn")
        self._btn_next.setEnabled(False)
        self._btn_next.clicked.connect(self._go_step2)
        s1_btns.addWidget(self._btn_next)
        s1_layout.addLayout(s1_btns)

        self._stack.addWidget(step1)

        # ── 步驟 2：硬體檢測與 FFmpeg 一鍵下載/指定 ──
        step2 = QWidget()
        s2_layout = QVBoxLayout(step2)
        s2_layout.setContentsMargins(0, 0, 0, 0)
        s2_layout.setSpacing(10)

        h2 = QLabel(tr("onboarding.step2_heading"))
        h2.setStyleSheet("font-size: 15px; font-weight: 700; color: #F8FAFC;")
        s2_layout.addWidget(h2)

        cores = os.cpu_count() or 2
        hw_lbl = QLabel(tr("onboarding.hw_info", cores=cores, max_conc=max_recommended_concurrency()))
        hw_lbl.setStyleSheet("color: #CBD5E1;")
        s2_layout.addWidget(hw_lbl)

        self._ff_status_lbl = QLabel()
        self._ff_status_lbl.setWordWrap(True)
        s2_layout.addWidget(self._ff_status_lbl)

        self._dl_progress = QProgressBar()
        self._dl_progress.setRange(0, 100)
        self._dl_progress.setVisible(False)
        s2_layout.addWidget(self._dl_progress)

        ff_actions = QHBoxLayout()
        ff_actions.setSpacing(8)
        self._btn_dl_ffmpeg = QPushButton(tr("onboarding.btn_download_ffmpeg"))
        self._btn_dl_ffmpeg.setObjectName("PrimaryBtn")
        self._btn_dl_ffmpeg.clicked.connect(self._on_download_ffmpeg)
        ff_actions.addWidget(self._btn_dl_ffmpeg)

        self._btn_browse_ffmpeg = QPushButton(tr("onboarding.btn_browse_ffmpeg"))
        self._btn_browse_ffmpeg.clicked.connect(self._on_browse_ffmpeg)
        ff_actions.addWidget(self._btn_browse_ffmpeg)

        self._btn_recheck = QPushButton(tr("onboarding.btn_recheck"))
        self._btn_recheck.clicked.connect(self._refresh_ffmpeg_status)
        ff_actions.addWidget(self._btn_recheck)
        ff_actions.addStretch(1)
        s2_layout.addLayout(ff_actions)

        s2_layout.addStretch(1)

        s2_btns = QHBoxLayout()
        btn_back = QPushButton(tr("onboarding.btn_back"))
        btn_back.clicked.connect(lambda: self._stack.setCurrentIndex(0))
        s2_btns.addWidget(btn_back)
        s2_btns.addStretch(1)
        self._btn_finish = QPushButton(tr("onboarding.btn_finish"))
        self._btn_finish.setObjectName("PrimaryBtn")
        self._btn_finish.clicked.connect(self.accept)
        s2_btns.addWidget(self._btn_finish)
        s2_layout.addLayout(s2_btns)

        self._stack.addWidget(step2)
        self._refresh_ffmpeg_status()

    @property
    def selected_ffmpeg_dir(self) -> str:
        return self._custom_ffmpeg_dir

    def _load_eula_text(self) -> str:
        legal_dir = _resolve_legal_dir()
        lang = get_language()
        primary = legal_dir / ("EULA_en_US.txt" if lang == "en_US" else "EULA_zh_TW.txt")
        fallback = legal_dir / "EULA_zh_TW.txt"
        target = primary if primary.is_file() else fallback
        if target.is_file():
            return target.read_text(encoding="utf-8", errors="replace")
        return "WindCut Studio v2.0 EULA"

    def _go_step2(self) -> None:
        self._refresh_ffmpeg_status()
        self._stack.setCurrentIndex(1)

    def _refresh_ffmpeg_status(self) -> None:
        ok, path, _ = check_ffmpeg_status(self._custom_ffmpeg_dir)
        if ok:
            self._ff_status_lbl.setStyleSheet("color: #34D399; font-weight: 600;")
            self._ff_status_lbl.setText(tr("onboarding.ffmpeg_found", path=path))
        else:
            self._ff_status_lbl.setStyleSheet("color: #FBBF24;")
            self._ff_status_lbl.setText(tr("onboarding.ffmpeg_missing"))

    def _on_browse_ffmpeg(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("onboarding.btn_browse_ffmpeg"))
        if not folder:
            return
        self._custom_ffmpeg_dir = folder
        set_custom_ffmpeg_dir(folder)
        self._refresh_ffmpeg_status()

    def _on_download_ffmpeg(self) -> None:
        if self._dl_thread is not None:
            return
        self._btn_dl_ffmpeg.setEnabled(False)
        self._dl_progress.setValue(0)
        self._dl_progress.setVisible(True)
        self._ff_status_lbl.setStyleSheet("color: #38BDF8;")
        self._ff_status_lbl.setText(tr("onboarding.ffmpeg_downloading"))

        thread = QThread(self)
        worker = _FfmpegDownloadWorker()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._dl_progress.setValue)
        worker.succeeded.connect(self._on_download_ok)
        worker.failed.connect(self._on_download_err)
        worker.succeeded.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._dl_thread = thread
        self._dl_worker = worker
        thread.start()

    def _on_download_ok(self, dest: Path) -> None:
        self._dl_thread = None
        self._dl_worker = None
        self._btn_dl_ffmpeg.setEnabled(True)
        self._custom_ffmpeg_dir = str(dest if dest else get_user_ffmpeg_dir())
        set_custom_ffmpeg_dir(self._custom_ffmpeg_dir)
        self._ff_status_lbl.setStyleSheet("color: #34D399;")
        self._ff_status_lbl.setText(tr("onboarding.ffmpeg_download_ok", path=self._custom_ffmpeg_dir))
        self._refresh_ffmpeg_status()

    def _on_download_err(self, err: str) -> None:
        self._dl_thread = None
        self._dl_worker = None
        self._btn_dl_ffmpeg.setEnabled(True)
        self._dl_progress.setVisible(False)
        self._ff_status_lbl.setStyleSheet("color: #F87171;")
        self._ff_status_lbl.setText(tr("onboarding.ffmpeg_download_err", error=err))
