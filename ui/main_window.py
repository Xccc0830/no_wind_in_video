from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, QThread, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDragEnterEvent, QDropEvent, QKeySequence, QMouseEvent, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from domain.app_meta import APP_VERSION
from domain.licensing import FeatureEntitlements, LicenseStatus, LicenseTier
from domain.models import (
    AcousticReport,
    AppSettings,
    CustomPreset,
    JobRecord,
    PresetKey,
    PreviewClipResult,
    ProcessConfig,
    TunerOverrides,
    get_preset_config,
)
from engine.backends import detect_backend_status
from engine.pipeline import CommercialAudioPipeline, ProcessingCancelledError
from i18n.translator import detect_system_language, get_language, set_language, tr
from services.audio_player import SeamlessABPlayer, TrackMode
from services.ffmpeg_service import (
    FFmpegCancelledError,
    check_disk_space,
    check_ffmpeg_status,
    download_lgpl_ffmpeg,
    extract_audio_to_wav,
    find_gopro_raw_sidecar,
    mux_video_with_audio,
    open_in_file_manager,
    probe_video_info,
    release_reserved_output_path,
    reserve_unique_output_path,
    set_custom_ffmpeg_dir,
)
from services.license_service import LicenseService
from services.settings_store import SettingsStore
from services.updater_service import ReleaseInfo, check_github_release
from services.watch_folder import VIDEO_EXTENSIONS, WatchFolderService
from ui.about_dialog import AboutDialog, UpdateDialog
from ui.license_dialog import LicenseDialog
from ui.onboarding_dialog import OnboardingDialog
from ui.scope_widget import StudioAudioScopeWidget
from ui.theme import DARK_WORKSTATION_QSS
from ui.tuner_panel import ProTunerPanel


def _format_seconds(sec: float) -> str:
    sec = max(0.0, sec)
    mins = int(sec // 60)
    rem = sec - mins * 60
    return f"{mins:02d}:{rem:04.1f}"


def _format_localized_report(
    report: AcousticReport,
    speed_ratio: float | None = None,
    free_capped: bool = False,
) -> str:
    parts = [
        tr("report.wind_reduction", db=report.wind_reduction_db),
        tr("report.declipped", count=report.declipped_bursts),
        tr("report.wind_shield", pct=report.asymmetric_shield_pct),
        tr("report.harmonic", pct=report.harmonic_protection_pct),
    ]
    if report.raw_sidecar_used:
        parts.append(tr("report.raw_sidecar"))
    if report.telemetry_preserved:
        parts.append(tr("report.gpmf"))
    if speed_ratio is not None and speed_ratio > 0.0:
        parts.append(f"{speed_ratio:.1f}x")
    parts.append(f"{report.output_lufs:.1f} LUFS / {report.output_true_peak_dbtp:.1f} dBTP")
    if free_capped:
        parts.append(tr("app.job.free_limit_note"))
    return " ｜ ".join(parts)


class _UpdateCheckWorker(QObject):
    """背景非同步檢查 GitHub Releases 最新版本與靜默續驗授權。"""

    update_found = Signal(ReleaseInfo)
    license_refreshed = Signal()

    def __init__(self, license_service: LicenseService) -> None:
        super().__init__()
        self._license_service = license_service

    def run(self) -> None:
        self._license_service.refresh_online_silently()
        self.license_refreshed.emit()
        rel = check_github_release()
        if rel is not None:
            self.update_found.emit(rel)


class _JobWorker(QObject):
    """背景執行單支影片或 RAW 音訊七階段處理與封裝的工作者。"""

    progress_changed = Signal(str, float, str)
    finished = Signal(str, Path, AcousticReport, float, float, bool)
    cancelled = Signal(str)
    failed = Signal(str, str)

    def __init__(
        self,
        job_id: str,
        input_path: Path,
        config: ProcessConfig,
        cancel_event: threading.Event,
        max_duration_sec: float | None,
        allow_ai_backend: bool,
    ) -> None:
        super().__init__()
        self._job_id = job_id
        self._input_path = input_path
        self._config = config
        self._cancel_event = cancel_event
        self._max_duration_sec = max_duration_sec
        self._allow_ai_backend = allow_ai_backend

    def run(self) -> None:
        t0 = time.perf_counter()
        output_path: Path | None = None
        tmp_dir = Path(tempfile.mkdtemp(prefix="windcut_job_"))
        try:
            ff_ok, _, _ = check_ffmpeg_status()
            if not ff_ok:
                self.progress_changed.emit(self._job_id, 1.0, "首次自動下載 LGPL 媒體引擎 (FFmpeg)...")
                dl_dir = download_lgpl_ffmpeg()
                set_custom_ffmpeg_dir(str(dl_dir))

            self.progress_changed.emit(self._job_id, 2.0, "解析媒體結構與偵測 GoPro RAW 音軌")
            probe = probe_video_info(self._input_path)
            raw_sidecar = find_gopro_raw_sidecar(self._input_path)
            audio_source = raw_sidecar if raw_sidecar is not None else self._input_path

            effective_cap: float | None = None
            was_capped = False
            if self._max_duration_sec is not None and self._max_duration_sec > 0.0:
                effective_cap = self._max_duration_sec
                if probe.duration_sec > self._max_duration_sec:
                    was_capped = True

            output_path = reserve_unique_output_path(self._input_path, self._config.export_mode)
            src_bytes = self._input_path.stat().st_size
            required = int(src_bytes * 1.25) + 64 * 1024 * 1024
            check_disk_space(output_path.parent, required)

            if self._cancel_event.is_set():
                raise ProcessingCancelledError("作業已取消")

            raw_wav = tmp_dir / "extracted_raw.wav"
            enh_wav = tmp_dir / "processed_enhanced.wav"

            src_label = (
                f"接管 GoPro RAW 音軌 ({raw_sidecar.name})"
                if raw_sidecar
                else "抽取原始音訊 (48kHz / 24-bit)"
            )
            self.progress_changed.emit(self._job_id, 6.0, src_label)
            extract_audio_to_wav(
                source_path=audio_source,
                dest_wav_path=raw_wav,
                duration_sec=effective_cap,
                sample_rate=48000,
                cancel_event=self._cancel_event,
            )

            pipeline = CommercialAudioPipeline(allow_ai=self._allow_ai_backend)

            def _on_pipe_progress(pct: float, msg: str) -> None:
                mapped = 12.0 + (pct / 100.0) * 76.0
                self.progress_changed.emit(self._job_id, mapped, msg)

            report = pipeline.process_wav_file(
                input_wav_path=raw_wav,
                output_wav_path=enh_wav,
                config=self._config,
                raw_sidecar_used=raw_sidecar is not None,
                telemetry_preserved=probe.has_data_stream,
                max_duration_sec=effective_cap,
                progress_cb=_on_pipe_progress,
                cancel_event=self._cancel_event,
            )

            if self._cancel_event.is_set():
                raise ProcessingCancelledError("作業已取消")

            if self._config.export_mode == "audio_wav_only":
                self.progress_changed.emit(self._job_id, 94.0, "寫出 24-bit / 48kHz 母帶 WAV")
                tmp_final = output_path.with_name(f".{output_path.stem}.tmp.wav")
                shutil.copyfile(enh_wav, tmp_final)
                os.replace(tmp_final, output_path)
                report = replace(report, telemetry_preserved=False)
            else:
                self.progress_changed.emit(self._job_id, 92.0, "無損封裝影像與 AAC 320k 音軌")
                telemetry_ok = mux_video_with_audio(
                    input_video_path=self._input_path,
                    enhanced_wav_path=enh_wav,
                    output_mp4_path=output_path,
                    keep_original_track=self._config.keep_original_track,
                    preserve_telemetry=probe.has_data_stream,
                    max_duration_sec=effective_cap,
                    cancel_event=self._cancel_event,
                )
                report = replace(report, telemetry_preserved=telemetry_ok)

            elapsed = max(0.01, time.perf_counter() - t0)
            processed_dur = (
                min(probe.duration_sec, effective_cap)
                if effective_cap is not None
                else probe.duration_sec
            )
            self.progress_changed.emit(self._job_id, 100.0, "處理完成")
            self.finished.emit(self._job_id, output_path, report, processed_dur, elapsed, was_capped)
        except (ProcessingCancelledError, FFmpegCancelledError):
            if output_path is not None:
                release_reserved_output_path(output_path)
            self.cancelled.emit(self._job_id)
        except Exception as exc:
            if output_path is not None:
                release_reserved_output_path(output_path)
            self.failed.emit(self._job_id, str(exc))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


class _PreviewWorker(QObject):
    """背景執行 10 秒即時試聽抽取與管線處理（支援原始片段快取）。"""

    completed = Signal(PreviewClipResult)
    failed = Signal(str)

    def __init__(
        self,
        job_id: str,
        input_path: Path,
        start_sec: float,
        config: ProcessConfig,
        cache_dir: Path,
        allow_ai_backend: bool,
    ) -> None:
        super().__init__()
        self._job_id = job_id
        self._input_path = input_path
        self._start_sec = max(0.0, start_sec)
        self._config = config
        self._cache_dir = cache_dir
        self._allow_ai_backend = allow_ai_backend

    def run(self) -> None:
        try:
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            key = f"{self._job_id}_{int(round(self._start_sec * 10))}"
            raw_cached = self._cache_dir / f"{key}_raw.wav"
            enh_out = self._cache_dir / f"{key}_enh.wav"

            raw_sidecar = find_gopro_raw_sidecar(self._input_path)
            source = raw_sidecar if raw_sidecar is not None else self._input_path

            if not raw_cached.is_file():
                extract_audio_to_wav(
                    source_path=source,
                    dest_wav_path=raw_cached,
                    start_sec=self._start_sec,
                    duration_sec=10.0,
                    sample_rate=48000,
                )

            pipeline = CommercialAudioPipeline(allow_ai=self._allow_ai_backend)
            report = pipeline.process_wav_file(
                input_wav_path=raw_cached,
                output_wav_path=enh_out,
                config=self._config,
                raw_sidecar_used=raw_sidecar is not None,
                telemetry_preserved=False,
            )
            self.completed.emit(
                PreviewClipResult(
                    job_id=self._job_id,
                    start_sec=self._start_sec,
                    duration_sec=10.0,
                    raw_wav_path=raw_cached,
                    enhanced_wav_path=enh_out,
                    report=report,
                )
            )
        except Exception as exc:
            self.failed.emit(str(exc))


class _DropZoneWidget(QFrame):
    """中央大面積拖曳區，支援多檔拖入與點擊選檔。"""

    files_dropped = Signal(list)
    browse_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("DropZone")
        self.setAcceptDrops(True)
        self.setMinimumHeight(88)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(4)

        self._title = QLabel()
        self._title.setStyleSheet("color: #E2E8F0; font-size: 14px; font-weight: 700;")
        self._title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._sub = QLabel()
        self._sub.setStyleSheet("color: #7D8B9D; font-size: 12px;")
        self._sub.setAlignment(Qt.AlignmentFlag.AlignCenter)

        layout.addWidget(self._title)
        layout.addWidget(self._sub)
        self.retranslate_ui()

    def retranslate_ui(self) -> None:
        self._title.setText(tr("app.drop.title"))
        self._sub.setText(tr("app.drop.sub"))

    def _extract_valid_paths(self, urls: list[QUrl]) -> list[Path]:
        paths: list[Path] = []
        for url in urls:
            if url.isLocalFile():
                p = Path(url.toLocalFile())
                if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS:
                    paths.append(p)
        return paths

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls() and self._extract_valid_paths(event.mimeData().urls()):
            self.setProperty("dragActive", True)
            self.style().unpolish(self)
            self.style().polish(self)
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event: object) -> None:
        _ = event
        self.setProperty("dragActive", False)
        self.style().unpolish(self)
        self.style().polish(self)

    def dropEvent(self, event: QDropEvent) -> None:
        self.setProperty("dragActive", False)
        self.style().unpolish(self)
        self.style().polish(self)
        paths = self._extract_valid_paths(event.mimeData().urls())
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.browse_clicked.emit()
        super().mousePressEvent(event)


class _JobCardWidget(QFrame):
    """單支影片排程卡片元件。"""

    cancel_clicked = Signal(str)
    rerun_clicked = Signal(str)
    listen_clicked = Signal(str)
    open_clicked = Signal(str)
    remove_clicked = Signal(str)

    def __init__(self, record: JobRecord, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("JobCard")
        self._job_id = record.job_id
        self._free_capped = False

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)

        self._name_lbl = QLabel(record.input_path.name)
        self._name_lbl.setStyleSheet("color: #F1F5F9; font-size: 14px; font-weight: 700;")
        top.addWidget(self._name_lbl)

        self._status_lbl = QLabel()
        self._status_lbl.setStyleSheet("color: #94A3B8; font-size: 12px; font-weight: 600;")
        top.addWidget(self._status_lbl)
        top.addStretch(1)

        self._btn_listen = QPushButton()
        self._btn_listen.clicked.connect(lambda: self.listen_clicked.emit(self._job_id))
        top.addWidget(self._btn_listen)

        self._btn_rerun = QPushButton()
        self._btn_rerun.clicked.connect(lambda: self.rerun_clicked.emit(self._job_id))
        top.addWidget(self._btn_rerun)

        self._btn_open = QPushButton()
        self._btn_open.clicked.connect(lambda: self.open_clicked.emit(self._job_id))
        top.addWidget(self._btn_open)

        self._btn_cancel = QPushButton()
        self._btn_cancel.setObjectName("DangerBtn")
        self._btn_cancel.clicked.connect(lambda: self.cancel_clicked.emit(self._job_id))
        top.addWidget(self._btn_cancel)

        self._btn_remove = QPushButton()
        self._btn_remove.clicked.connect(lambda: self.remove_clicked.emit(self._job_id))
        top.addWidget(self._btn_remove)

        root.addLayout(top)

        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        root.addWidget(self._progress_bar)

        self._detail_lbl = QLabel(record.stage_message)
        self._detail_lbl.setObjectName("ReportLabel")
        self._detail_lbl.setWordWrap(True)
        root.addWidget(self._detail_lbl)

        self.refresh(record)

    def refresh(self, record: JobRecord, free_capped: bool | None = None) -> None:
        if free_capped is not None:
            self._free_capped = free_capped
        self._progress_bar.setValue(int(round(record.progress)))

        self._btn_listen.setText(tr("app.job.btn_listen"))
        self._btn_rerun.setText(tr("app.job.btn_rerun"))
        self._btn_open.setText(tr("app.job.btn_open"))
        self._btn_cancel.setText(tr("app.job.btn_cancel"))
        self._btn_remove.setText(tr("app.job.btn_remove"))

        status_map = {
            "queued": (tr("app.job.status_queued"), "#94A3B8"),
            "running": (tr("app.job.status_running"), "#38BDF8"),
            "completed": (tr("app.job.status_completed"), "#34D399"),
            "cancelled": (tr("app.job.status_cancelled"), "#FBBF24"),
            "failed": (tr("app.job.status_failed"), "#F87171"),
        }
        st_text, st_color = status_map[record.status]
        self._status_lbl.setText(st_text)
        self._status_lbl.setStyleSheet(f"color: {st_color}; font-size: 12px; font-weight: 700;")

        is_running = record.status == "running"
        is_done = record.status in ("completed", "cancelled", "failed")
        self._btn_cancel.setVisible(record.status in ("queued", "running"))
        self._btn_rerun.setVisible(is_done)
        self._btn_open.setVisible(record.status == "completed" and record.output_path is not None)
        self._btn_remove.setVisible(not is_running)
        self._btn_listen.setEnabled(not is_running)

        if record.status == "completed" and record.report is not None:
            self._detail_lbl.setObjectName("ReportLabel")
            self._detail_lbl.setText(
                _format_localized_report(
                    record.report,
                    speed_ratio=record.speed_ratio,
                    free_capped=self._free_capped,
                )
            )
        elif record.status == "failed":
            self._detail_lbl.setObjectName("ErrorLabel")
            self._detail_lbl.setText(tr("app.job.error_prefix", error=record.error_message))
        else:
            self._detail_lbl.setObjectName("ReportLabel")
            self._detail_lbl.setText(record.stage_message)

        self._detail_lbl.style().unpolish(self._detail_lbl)
        self._detail_lbl.style().polish(self._detail_lbl)


class MainWindow(QMainWindow):
    """WindCut Studio v2.0 商業級主工作站視窗。"""

    def __init__(self, initial_files: list[str] | None = None) -> None:
        super().__init__()
        self.resize(1240, 840)
        self.setMinimumSize(980, 700)

        self._store = SettingsStore()
        self._settings: AppSettings = self._store.load_settings()
        self._custom_presets: list[CustomPreset] = self._store.load_custom_presets()
        self._license_service = LicenseService(base_dir=self._store.base_dir)

        # 初始化多國語系（首次依作業系統語系自動選擇，繁體中文預設 zh_TW，其餘預設 en_US）
        if not self._settings.language:
            self._settings.language = detect_system_language()
        set_language(self._settings.language)

        if self._settings.custom_ffmpeg_dir:
            set_custom_ffmpeg_dir(self._settings.custom_ffmpeg_dir)

        self._jobs: dict[str, JobRecord] = {}
        self._job_order: list[str] = []
        self._cards: dict[str, _JobCardWidget] = {}
        self._active_threads: dict[str, tuple[QThread, _JobWorker, threading.Event]] = {}
        self._preview_thread: tuple[QThread, _PreviewWorker] | None = None
        self._update_thread: tuple[QThread, _UpdateCheckWorker] | None = None
        self._latest_release: ReleaseInfo | None = None
        self._preview_cache_dir = Path(tempfile.gettempdir()) / "windcut_preview_cache"

        self._player = SeamlessABPlayer()
        self._watch_service = WatchFolderService(self)
        self._watch_service.file_ready.connect(self._on_watch_file_ready)

        self._playhead_timer = QTimer(self)
        self._playhead_timer.setInterval(40)
        self._playhead_timer.timeout.connect(self._sync_playhead)

        self._build_ui()
        self.setStyleSheet(DARK_WORKSTATION_QSS)
        self._apply_settings_to_ui()
        self._apply_entitlements()
        self.retranslate_ui()
        self._setup_shortcuts()

        # 啟動後延遲 3 秒於背景靜默驗證授權並查詢 GitHub Releases 更新
        QTimer.singleShot(3000, self._start_background_checks)

        if initial_files:
            self.enqueue_external_files(initial_files)

    def maybe_show_onboarding(self) -> None:
        """若使用者尚未同意任何版本之 EULA，顯示兩步驟首次啟動精靈。"""
        if self._settings.eula_accepted_version:
            return
        dlg = OnboardingDialog(custom_ffmpeg_dir=self._settings.custom_ffmpeg_dir, parent=self)
        if dlg.exec():
            self._settings.eula_accepted_version = APP_VERSION
            if dlg.selected_ffmpeg_dir:
                self._settings.custom_ffmpeg_dir = dlg.selected_ffmpeg_dir
                set_custom_ffmpeg_dir(dlg.selected_ffmpeg_dir)
            self._save_settings()

    def _current_license_info(self) -> tuple[LicenseTier, LicenseStatus, int, FeatureEntitlements]:
        tier, status, grace_days, _ = self._license_service.current_state()
        entitlements = self._license_service.current_entitlements()
        return tier, status, grace_days, entitlements

    def _build_ui(self) -> None:
        root_widget = QWidget()
        root_widget.setObjectName("RootWindow")
        self.setCentralWidget(root_widget)

        main_layout = QVBoxLayout(root_widget)
        main_layout.setContentsMargins(14, 14, 14, 14)
        main_layout.setSpacing(10)

        # ── 頂部控制列 ──
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_vbox = QVBoxLayout(top_bar)
        top_vbox.setContentsMargins(14, 10, 14, 10)
        top_vbox.setSpacing(8)

        # 第一列：品牌、引擎徽章、插槽、更新提示、授權徽章、語系切換、關於、三模式按鈕
        row1 = QHBoxLayout()
        row1.setSpacing(8)

        brand_box = QVBoxLayout()
        brand_box.setSpacing(0)
        brand_title = QLabel("WindCut Studio v2.1")
        brand_title.setObjectName("BrandTitle")
        self._brand_sub = QLabel()
        self._brand_sub.setObjectName("BrandSub")
        brand_box.addWidget(brand_title)
        brand_box.addWidget(self._brand_sub)
        row1.addLayout(brand_box)

        self._engine_badge = QLabel()
        self._engine_badge.setObjectName("EngineBadge")
        row1.addWidget(self._engine_badge)

        self._slot_badge = QLabel()
        self._slot_badge.setObjectName("SlotBadge")
        row1.addWidget(self._slot_badge)

        row1.addStretch(1)

        self._btn_update_badge = QPushButton()
        self._btn_update_badge.setObjectName("UpdateBadgeBtn")
        self._btn_update_badge.setVisible(False)
        self._btn_update_badge.clicked.connect(self._on_open_update_dialog)
        row1.addWidget(self._btn_update_badge)

        self._btn_license_badge = QPushButton()
        self._btn_license_badge.setObjectName("LicenseBadgeBtn")
        self._btn_license_badge.setVisible(False)
        self._btn_license_badge.clicked.connect(self._on_open_license_dialog)
        row1.addWidget(self._btn_license_badge)

        self._btn_lang = QPushButton("繁中 / EN")
        self._btn_lang.clicked.connect(self._on_toggle_language)
        row1.addWidget(self._btn_lang)

        self._btn_about = QPushButton()
        self._btn_about.clicked.connect(self._on_open_about_dialog)
        row1.addWidget(self._btn_about)

        self._preset_buttons: dict[PresetKey, QPushButton] = {}
        for key in ("standard", "exhaust", "strong_wind"):
            p_key: PresetKey = key  # type: ignore[assignment]
            btn = QPushButton()
            btn.setObjectName("SegmentBtn")
            btn.setCheckable(True)
            btn.clicked.connect(lambda _checked, k=p_key: self._on_preset_selected(k))
            self._preset_buttons[p_key] = btn
            row1.addWidget(btn)

        top_vbox.addLayout(row1)

        # 第二列：選項 CheckBox、平行數、調音師收合、監控資料夾、排程控制
        row2 = QHBoxLayout()
        row2.setSpacing(10)

        self._chk_auto_start = QCheckBox()
        self._chk_auto_start.toggled.connect(self._on_option_changed)
        row2.addWidget(self._chk_auto_start)

        self._chk_lufs = QCheckBox()
        self._chk_lufs.toggled.connect(self._on_option_changed)
        row2.addWidget(self._chk_lufs)

        self._chk_keep_orig = QCheckBox()
        self._chk_keep_orig.toggled.connect(self._on_option_changed)
        row2.addWidget(self._chk_keep_orig)

        self._chk_wav_only = QCheckBox()
        self._chk_wav_only.toggled.connect(self._on_option_changed)
        row2.addWidget(self._chk_wav_only)

        self._lbl_concurrency = QLabel()
        row2.addWidget(self._lbl_concurrency)
        self._spin_concurrency = QSpinBox()
        self._spin_concurrency.setRange(1, 16)
        self._spin_concurrency.valueChanged.connect(self._on_option_changed)
        row2.addWidget(self._spin_concurrency)

        row2.addStretch(1)

        self._btn_tuner_toggle = QPushButton()
        self._btn_tuner_toggle.setCheckable(True)
        self._btn_tuner_toggle.toggled.connect(self._on_tuner_toggled)
        row2.addWidget(self._btn_tuner_toggle)

        self._btn_watch = QPushButton()
        self._btn_watch.setCheckable(True)
        self._btn_watch.clicked.connect(self._on_watch_clicked)
        row2.addWidget(self._btn_watch)

        self._btn_start_all = QPushButton()
        self._btn_start_all.setObjectName("PrimaryBtn")
        self._btn_start_all.clicked.connect(self._schedule_next_jobs)
        row2.addWidget(self._btn_start_all)

        self._btn_clear_done = QPushButton()
        self._btn_clear_done.clicked.connect(self._clear_done_jobs)
        row2.addWidget(self._btn_clear_done)

        self._btn_cancel_all = QPushButton()
        self._btn_cancel_all.setObjectName("DangerBtn")
        self._btn_cancel_all.clicked.connect(self._cancel_all_jobs)
        row2.addWidget(self._btn_cancel_all)

        top_vbox.addLayout(row2)
        main_layout.addWidget(top_bar)

        # ── 可收合專業調音師面板（預設隱藏） ──
        self._tuner_panel = ProTunerPanel()
        self._tuner_panel.setVisible(False)
        self._tuner_panel.overrides_changed.connect(self._on_tuner_overrides_changed)
        self._tuner_panel.custom_presets_changed.connect(self._on_custom_presets_changed)
        self._tuner_panel.preview_requested.connect(self._on_preview_requested)
        main_layout.addWidget(self._tuner_panel)

        # ── 中央拖曳區與排程卡片清單 ──
        self._drop_zone = _DropZoneWidget()
        self._drop_zone.files_dropped.connect(self._add_files)
        self._drop_zone.browse_clicked.connect(self._browse_files)
        main_layout.addWidget(self._drop_zone)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self._cards_container = QWidget()
        self._cards_layout = QVBoxLayout(self._cards_container)
        self._cards_layout.setContentsMargins(0, 0, 0, 0)
        self._cards_layout.setSpacing(8)
        self._cards_layout.addStretch(1)
        scroll.setWidget(self._cards_container)
        main_layout.addWidget(scroll, stretch=1)

        # ── 底部監聽工作台 ──
        monitor_dock = QFrame()
        monitor_dock.setObjectName("MonitorDock")
        mon_vbox = QVBoxLayout(monitor_dock)
        mon_vbox.setContentsMargins(14, 10, 14, 10)
        mon_vbox.setSpacing(8)

        self._scope = StudioAudioScopeWidget()
        self._scope.seek_requested.connect(self._on_scope_seek)
        mon_vbox.addWidget(self._scope)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(10)

        self._btn_play = QPushButton()
        self._btn_play.setObjectName("PrimaryBtn")
        self._btn_play.setMinimumWidth(96)
        self._btn_play.clicked.connect(self._toggle_play)
        ctrl_row.addWidget(self._btn_play)

        self._time_lbl = QLabel("00:00.0 / 00:00.0")
        self._time_lbl.setStyleSheet("color: #CBD5E1; font-family: Consolas, monospace; font-size: 12px;")
        ctrl_row.addWidget(self._time_lbl)

        ctrl_row.addStretch(1)

        self._btn_track_a = QPushButton()
        self._btn_track_a.setObjectName("ABBtn")
        self._btn_track_a.setCheckable(True)
        self._btn_track_a.clicked.connect(lambda: self._set_ab_track("raw"))
        ctrl_row.addWidget(self._btn_track_a)

        self._btn_track_b = QPushButton()
        self._btn_track_b.setObjectName("ABBtn")
        self._btn_track_b.setCheckable(True)
        self._btn_track_b.setChecked(True)
        self._btn_track_b.clicked.connect(lambda: self._set_ab_track("enhanced"))
        ctrl_row.addWidget(self._btn_track_b)

        self._shortcut_hint = QLabel()
        self._shortcut_hint.setStyleSheet("color: #64748B; font-size: 12px;")
        ctrl_row.addWidget(self._shortcut_hint)

        mon_vbox.addLayout(ctrl_row)
        main_layout.addWidget(monitor_dock)

    def _setup_shortcuts(self) -> None:
        sc_space = QShortcut(QKeySequence(Qt.Key.Key_Space), self)
        sc_space.setContext(Qt.ShortcutContext.WindowShortcut)
        sc_space.activated.connect(self._toggle_play)

        sc_tab = QShortcut(QKeySequence(Qt.Key.Key_Tab), self)
        sc_tab.setContext(Qt.ShortcutContext.WindowShortcut)
        sc_tab.activated.connect(self._toggle_ab_track)

    def retranslate_ui(self) -> None:
        """套用目前語系至主視窗所有介面元件與子面板。"""
        self.setWindowTitle(tr("app.window_title"))
        self._brand_sub.setText(tr("app.brand_sub"))

        tier, status, grace_days, entitlements = self._current_license_info()
        is_ai_avail, backend_desc = detect_backend_status()
        ai_active = is_ai_avail and entitlements.allow_ai_onnx_backend
        if ai_active:
            if "DirectML" in backend_desc:
                self._engine_badge.setText(tr("app.engine.ai_dml"))
            elif "CUDA" in backend_desc:
                self._engine_badge.setText(tr("app.engine.ai_cuda"))
            else:
                self._engine_badge.setText(tr("app.engine.ai_cpu"))
        else:
            self._engine_badge.setText(tr("app.engine.dsp"))
        self._engine_badge.setProperty("aiActive", ai_active)
        self._engine_badge.style().unpolish(self._engine_badge)
        self._engine_badge.style().polish(self._engine_badge)

        for key, btn in self._preset_buttons.items():
            btn.setText(tr(f"app.preset.{key}"))

        self._chk_auto_start.setText(tr("app.chk.auto_start"))
        self._chk_lufs.setText(tr("app.chk.lufs"))
        self._chk_keep_orig.setText(tr("app.chk.keep_orig"))
        self._chk_wav_only.setText(tr("app.chk.wav_only"))
        self._lbl_concurrency.setText(tr("app.lbl.concurrency"))
        self._btn_tuner_toggle.setText(
            tr("app.btn.tuner_expanded") if self._tuner_panel.isVisible() else tr("app.btn.tuner_collapsed")
        )
        if self._watch_service.is_running and self._watch_service.watch_dir is not None:
            self._btn_watch.setText(tr("app.btn.watch_active", folder=self._watch_service.watch_dir.name))
        else:
            self._btn_watch.setText(tr("app.btn.watch_idle"))

        self._btn_start_all.setText(tr("app.btn.start_all"))
        self._btn_cancel_all.setText(tr("app.btn.cancel_all"))
        self._btn_about.setText(tr("app.btn.about"))
        self._btn_lang.setText("EN / 繁中" if get_language() == "zh_TW" else "繁中 / EN")

        if self._latest_release is not None:
            self._btn_update_badge.setText(tr("app.badge.update", version=self._latest_release.version))

        if tier == "pro":
            if status == "offline_grace":
                self._btn_license_badge.setText(tr("app.badge.license_grace", days=grace_days))
            else:
                self._btn_license_badge.setText(tr("app.badge.license_pro"))
        else:
            self._btn_license_badge.setText(tr("app.badge.license_free"))
        self._btn_license_badge.setProperty("proActive", tier == "pro")
        self._btn_license_badge.style().unpolish(self._btn_license_badge)
        self._btn_license_badge.style().polish(self._btn_license_badge)

        self._btn_play.setText(tr("app.monitor.pause") if self._player.is_playing else tr("app.monitor.play"))
        self._btn_track_a.setText(tr("app.monitor.track_a"))
        self._btn_track_b.setText(tr("app.monitor.track_b"))
        self._shortcut_hint.setText(tr("app.monitor.shortcut_hint"))

        self._update_slot_badge()
        self._drop_zone.retranslate_ui()
        self._scope.retranslate_ui()
        self._tuner_panel.retranslate_ui()
        for jid, card in self._cards.items():
            if jid in self._jobs:
                card.refresh(self._jobs[jid])

    def _apply_entitlements(self) -> None:
        """依據目前授權層級即時套用功能解鎖或試用限制。"""
        _, _, _, ent = self._current_license_info()
        pro_tip = tr("app.pro_feature.tooltip")

        self._spin_concurrency.blockSignals(True)
        self._spin_concurrency.setRange(1, ent.max_concurrency)
        if self._settings.concurrency > ent.max_concurrency:
            self._settings.concurrency = ent.max_concurrency
        self._spin_concurrency.setValue(self._settings.concurrency)
        self._spin_concurrency.setEnabled(ent.max_concurrency > 1)
        self._spin_concurrency.setToolTip("" if ent.max_concurrency > 1 else pro_tip)
        self._spin_concurrency.blockSignals(False)

        self._btn_watch.setEnabled(ent.allow_watch_folder)
        self._btn_watch.setToolTip("" if ent.allow_watch_folder else pro_tip)
        if not ent.allow_watch_folder and self._watch_service.is_running:
            self._watch_service.stop()
            self._btn_watch.setChecked(False)
            self._settings.watch_folder_enabled = False

        self._chk_wav_only.setEnabled(ent.allow_wav_only_export)
        self._chk_wav_only.setToolTip("" if ent.allow_wav_only_export else pro_tip)
        if not ent.allow_wav_only_export and self._chk_wav_only.isChecked():
            self._chk_wav_only.blockSignals(True)
            self._chk_wav_only.setChecked(False)
            self._settings.export_mode = "video_mp4"
            self._chk_wav_only.blockSignals(False)

        self._tuner_panel.set_allow_custom_preset_save(ent.allow_custom_preset_save)
        self._update_slot_badge()

    def _apply_settings_to_ui(self) -> None:
        for key, btn in self._preset_buttons.items():
            btn.setChecked(key == self._settings.preset)
        self._chk_auto_start.setChecked(self._settings.auto_start_on_drop)
        self._chk_lufs.setChecked(self._settings.normalize_lufs)
        self._chk_keep_orig.setChecked(self._settings.keep_original_track)
        self._chk_wav_only.setChecked(self._settings.export_mode == "audio_wav_only")
        self._spin_concurrency.setValue(self._settings.concurrency)

        self._tuner_panel.set_base_preset(self._settings.preset)
        self._tuner_panel.set_overrides(self._settings.tuner_overrides)
        self._tuner_panel.set_custom_presets(self._custom_presets, self._settings.active_custom_preset)

        _, _, _, ent = self._current_license_info()
        if ent.allow_watch_folder and self._settings.watch_folder_enabled and self._settings.watch_folder_path:
            folder = Path(self._settings.watch_folder_path)
            if folder.is_dir():
                self._watch_service.start(folder)
                self._btn_watch.setChecked(True)

    def _save_settings(self) -> None:
        self._store.save_settings(self._settings)

    def _update_slot_badge(self) -> None:
        active = len(self._active_threads)
        _, _, _, ent = self._current_license_info()
        cap = min(self._settings.concurrency, ent.max_concurrency)
        self._slot_badge.setText(tr("app.slot_badge", active=active, max=cap))

    def _start_background_checks(self) -> None:
        if self._update_thread is not None:
            return
        thread = QThread(self)
        worker = _UpdateCheckWorker(self._license_service)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.update_found.connect(self._on_update_found)
        worker.license_refreshed.connect(self._on_license_refreshed)
        worker.license_refreshed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._update_thread = (thread, worker)
        thread.start()

    def _on_update_found(self, release: ReleaseInfo) -> None:
        self._latest_release = release
        self._btn_update_badge.setText(tr("app.badge.update", version=release.version))
        self._btn_update_badge.setVisible(True)

    def _on_license_refreshed(self) -> None:
        self._update_thread = None
        self._apply_entitlements()
        self.retranslate_ui()

    def _on_open_update_dialog(self) -> None:
        if self._latest_release is None:
            return
        dlg = UpdateDialog(self._latest_release, parent=self)
        dlg.exec()

    def _on_open_license_dialog(self) -> None:
        dlg = LicenseDialog(self._license_service, parent=self)
        dlg.license_updated.connect(self._on_license_updated)
        dlg.exec()

    def _on_license_updated(self) -> None:
        self._apply_entitlements()
        self.retranslate_ui()
        self._save_settings()

    def _on_open_about_dialog(self) -> None:
        dlg = AboutDialog(self._settings, self._license_service, parent=self)
        dlg.exec()

    def _on_toggle_language(self) -> None:
        new_lang = "en_US" if get_language() == "zh_TW" else "zh_TW"
        set_language(new_lang)
        self._settings.language = new_lang
        self._save_settings()
        self.retranslate_ui()

    def _on_preset_selected(self, preset: PresetKey) -> None:
        self._settings.preset = preset
        for key, btn in self._preset_buttons.items():
            btn.setChecked(key == preset)
        defaults = get_preset_config(preset).default_tuner_overrides()
        self._settings.tuner_overrides = defaults
        self._settings.active_custom_preset = ""
        self._tuner_panel.set_base_preset(preset)
        self._tuner_panel.set_overrides(defaults)
        self._save_settings()

    def _on_option_changed(self) -> None:
        _, _, _, ent = self._current_license_info()
        self._settings.auto_start_on_drop = self._chk_auto_start.isChecked()
        self._settings.normalize_lufs = self._chk_lufs.isChecked()
        self._settings.keep_original_track = self._chk_keep_orig.isChecked()
        self._settings.export_mode = (
            "audio_wav_only"
            if (ent.allow_wav_only_export and self._chk_wav_only.isChecked())
            else "video_mp4"
        )
        self._settings.concurrency = min(ent.max_concurrency, int(self._spin_concurrency.value()))
        self._chk_keep_orig.setEnabled(self._settings.export_mode == "video_mp4")
        self._update_slot_badge()
        self._save_settings()
        self._schedule_next_jobs()

    def _on_tuner_toggled(self, checked: bool) -> None:
        self._tuner_panel.setVisible(checked)
        self._btn_tuner_toggle.setText(
            tr("app.btn.tuner_expanded") if checked else tr("app.btn.tuner_collapsed")
        )

    def _on_tuner_overrides_changed(self, overrides: TunerOverrides) -> None:
        self._settings.tuner_overrides = overrides
        self._save_settings()

    def _on_custom_presets_changed(self, presets: list[CustomPreset]) -> None:
        self._custom_presets = list(presets)
        self._store.save_custom_presets(self._custom_presets)

    def _on_watch_clicked(self) -> None:
        _, _, _, ent = self._current_license_info()
        if not ent.allow_watch_folder:
            self._btn_watch.setChecked(False)
            return

        if self._watch_service.is_running:
            self._watch_service.stop()
            self._settings.watch_folder_enabled = False
            self._btn_watch.setChecked(False)
            self._btn_watch.setText(tr("app.btn.watch_idle"))
            self._save_settings()
            return

        folder_str = QFileDialog.getExistingDirectory(self, tr("app.dialog.select_watch_title"))
        if not folder_str:
            self._btn_watch.setChecked(False)
            return
        folder = Path(folder_str)
        self._settings.watch_folder_path = str(folder)
        self._settings.watch_folder_enabled = True
        self._watch_service.start(folder)
        self._btn_watch.setChecked(True)
        self._btn_watch.setText(tr("app.btn.watch_active", folder=folder.name))
        self._save_settings()

    def _on_watch_file_ready(self, path: Path) -> None:
        self._add_files([path], force_auto_start=True)

    def _browse_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            tr("app.dialog.select_files_title"),
            "",
            tr("app.dialog.select_files_filter"),
        )
        if files:
            self._add_files([Path(f) for f in files])

    def enqueue_external_files(self, paths: list[str]) -> None:
        """供單實例 IPC 呼叫：將檔案總管框選傳入的檔案或資料夾路徑彙整加入排程。"""
        valid: list[Path] = []
        for raw in paths:
            p = Path(raw)
            if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS:
                valid.append(p)
            elif p.is_dir():
                for child in sorted(p.rglob("*")):
                    if (
                        child.is_file()
                        and child.suffix.lower() in VIDEO_EXTENSIONS
                        and not child.name.startswith(".")
                        and "_windcut" not in child.stem.lower()
                    ):
                        valid.append(child)
        if valid:
            self._add_files(valid)
        self.raise_()
        self.activateWindow()

    def _add_files(self, paths: list[Path], force_auto_start: bool = False) -> None:
        existing_inputs = {
            rec.input_path.resolve() for rec in self._jobs.values() if rec.status in ("queued", "running")
        }
        added_any = False

        for p in paths:
            resolved = p.resolve()
            if not p.is_file() or resolved in existing_inputs:
                continue
            job_id = uuid.uuid4().hex[:10]
            sidecar = find_gopro_raw_sidecar(p)
            init_msg = (
                tr("app.job.stage_waiting_raw", name=sidecar.name)
                if sidecar
                else tr("app.job.stage_waiting")
            )
            record = JobRecord(
                job_id=job_id,
                input_path=p,
                raw_sidecar_path=sidecar,
                stage_message=init_msg,
            )
            self._jobs[job_id] = record
            self._job_order.append(job_id)

            card = _JobCardWidget(record)
            card.cancel_clicked.connect(self._cancel_job)
            card.rerun_clicked.connect(self._rerun_job)
            card.listen_clicked.connect(self._listen_job)
            card.open_clicked.connect(self._open_job_location)
            card.remove_clicked.connect(self._remove_job)
            self._cards[job_id] = card
            self._cards_layout.insertWidget(self._cards_layout.count() - 1, card)
            existing_inputs.add(resolved)
            added_any = True

        if added_any:
            self._refresh_preview_job_list()
            if force_auto_start or self._settings.auto_start_on_drop:
                self._schedule_next_jobs()

    def _refresh_preview_job_list(self) -> None:
        items = [(jid, self._jobs[jid].input_path.name) for jid in self._job_order if jid in self._jobs]
        self._tuner_panel.set_job_choices(items)

    def _schedule_next_jobs(self) -> None:
        _, _, _, ent = self._current_license_info()
        max_slots = min(self._settings.concurrency, ent.max_concurrency)
        while len(self._active_threads) < max_slots:
            next_id = next(
                (jid for jid in self._job_order if self._jobs.get(jid) and self._jobs[jid].status == "queued"),
                None,
            )
            if next_id is None:
                break
            self._start_job(next_id, ent)
        self._update_slot_badge()

    def _start_job(self, job_id: str, entitlements: FeatureEntitlements) -> None:
        record = self._jobs.get(job_id)
        if record is None or record.status != "queued":
            return
        record.status = "running"
        record.progress = 1.0
        record.stage_message = tr("app.job.stage_starting")
        record.error_message = ""
        self._cards[job_id].refresh(record, free_capped=False)

        cancel_evt = threading.Event()
        thread = QThread(self)
        worker = _JobWorker(
            job_id=job_id,
            input_path=record.input_path,
            config=self._settings.to_process_config(),
            cancel_event=cancel_evt,
            max_duration_sec=entitlements.max_export_duration_sec,
            allow_ai_backend=entitlements.allow_ai_onnx_backend,
        )
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.progress_changed.connect(self._on_job_progress)
        worker.finished.connect(self._on_job_finished)
        worker.cancelled.connect(self._on_job_cancelled)
        worker.failed.connect(self._on_job_failed)

        worker.finished.connect(thread.quit)
        worker.cancelled.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)

        self._active_threads[job_id] = (thread, worker, cancel_evt)
        self._update_slot_badge()
        thread.start()

    def _on_job_progress(self, job_id: str, pct: float, msg: str) -> None:
        record = self._jobs.get(job_id)
        if record is None:
            return
        record.progress = pct
        record.stage_message = msg
        if job_id in self._cards:
            self._cards[job_id].refresh(record)

    def _on_job_finished(
        self,
        job_id: str,
        output_path: Path,
        report: AcousticReport,
        duration_sec: float,
        elapsed_sec: float,
        was_capped: bool,
    ) -> None:
        self._active_threads.pop(job_id, None)
        record = self._jobs.get(job_id)
        if record is not None:
            record.status = "completed"
            record.progress = 100.0
            record.output_path = output_path
            record.report = report
            record.duration_sec = duration_sec
            record.elapsed_sec = elapsed_sec
            if job_id in self._cards:
                self._cards[job_id].refresh(record, free_capped=was_capped)
        self._update_slot_badge()
        self._schedule_next_jobs()

    def _on_job_cancelled(self, job_id: str) -> None:
        self._active_threads.pop(job_id, None)
        record = self._jobs.get(job_id)
        if record is not None:
            record.status = "cancelled"
            record.stage_message = tr("app.job.stage_cancelled_user")
            if job_id in self._cards:
                self._cards[job_id].refresh(record)
        self._update_slot_badge()
        self._schedule_next_jobs()

    def _on_job_failed(self, job_id: str, err: str) -> None:
        self._active_threads.pop(job_id, None)
        record = self._jobs.get(job_id)
        if record is not None:
            record.status = "failed"
            record.error_message = err
            if job_id in self._cards:
                self._cards[job_id].refresh(record)
        self._update_slot_badge()
        self._schedule_next_jobs()

    def _cancel_job(self, job_id: str) -> None:
        entry = self._active_threads.get(job_id)
        if entry is not None:
            _, _, cancel_evt = entry
            cancel_evt.set()
            record = self._jobs.get(job_id)
            if record is not None:
                record.stage_message = tr("app.job.stage_cancelling")
                self._cards[job_id].refresh(record)
        else:
            record = self._jobs.get(job_id)
            if record is not None and record.status == "queued":
                record.status = "cancelled"
                record.stage_message = tr("app.job.stage_cancelled_queue")
                self._cards[job_id].refresh(record)

    def _cancel_all_jobs(self) -> None:
        for job_id in list(self._job_order):
            self._cancel_job(job_id)

    def _clear_done_jobs(self) -> None:
        done_ids = [
            jid
            for jid in list(self._job_order)
            if jid in self._jobs and self._jobs[jid].status in ("completed", "cancelled", "failed")
        ]
        for jid in done_ids:
            self._remove_job(jid)

    def _rerun_job(self, job_id: str) -> None:
        record = self._jobs.get(job_id)
        if record is None or record.status == "running":
            return
        record.status = "queued"
        record.progress = 0.0
        record.error_message = ""
        record.report = None
        record.stage_message = tr("app.job.stage_rerun")
        self._cards[job_id].refresh(record, free_capped=False)
        self._schedule_next_jobs()

    def _open_job_location(self, job_id: str) -> None:
        record = self._jobs.get(job_id)
        if record is not None and record.output_path is not None:
            open_in_file_manager(record.output_path)

    def _remove_job(self, job_id: str) -> None:
        if job_id in self._active_threads:
            return
        self._jobs.pop(job_id, None)
        if job_id in self._job_order:
            self._job_order.remove(job_id)
        card = self._cards.pop(job_id, None)
        if card is not None:
            self._cards_layout.removeWidget(card)
            card.deleteLater()
        self._refresh_preview_job_list()

    def _listen_job(self, job_id: str) -> None:
        self._on_preview_requested(job_id, 0.0)

    def _on_preview_requested(self, job_id: str, start_sec: float) -> None:
        record = self._jobs.get(job_id)
        if record is None or self._preview_thread is not None:
            return
        _, _, _, ent = self._current_license_info()
        self._tuner_panel.set_preview_busy(True, tr("tuner.preview_busy"))

        thread = QThread(self)
        worker = _PreviewWorker(
            job_id=job_id,
            input_path=record.input_path,
            start_sec=start_sec,
            config=self._settings.to_process_config(),
            cache_dir=self._preview_cache_dir,
            allow_ai_backend=ent.allow_ai_onnx_backend,
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.completed.connect(self._on_preview_ready)
        worker.failed.connect(self._on_preview_failed)
        worker.completed.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._preview_thread = (thread, worker)
        thread.start()

    def _on_preview_ready(self, result: PreviewClipResult) -> None:
        self._preview_thread = None
        record = self._jobs.get(result.job_id)
        name = record.input_path.name if record is not None else result.job_id
        self._tuner_panel.set_preview_busy(
            False,
            tr("tuner.preview_ready", summary=_format_localized_report(result.report)),
        )
        self._player.load_pair(result.raw_wav_path, result.enhanced_wav_path)
        self._scope.load_audio_pair(
            result.raw_wav_path,
            result.enhanced_wav_path,
            label=f"{name} ({result.start_sec:.1f}s ~ {result.start_sec + result.duration_sec:.1f}s)",
        )
        self._set_ab_track("enhanced")
        self._player.play()
        self._btn_play.setText(tr("app.monitor.pause"))
        self._playhead_timer.start()

    def _on_preview_failed(self, err: str) -> None:
        self._preview_thread = None
        self._tuner_panel.set_preview_busy(False, "")
        QMessageBox.warning(
            self,
            tr("app.preview.failed_title"),
            tr("app.preview.failed_msg", error=err),
        )

    def _toggle_play(self) -> None:
        if not self._player.has_media:
            return
        playing = self._player.toggle_play()
        self._btn_play.setText(tr("app.monitor.pause") if playing else tr("app.monitor.play"))
        if playing:
            self._playhead_timer.start()
        else:
            self._playhead_timer.stop()

    def _set_ab_track(self, track: TrackMode) -> None:
        self._player.set_track(track)
        self._scope.set_active_track(track)
        self._btn_track_a.setChecked(track == "raw")
        self._btn_track_b.setChecked(track == "enhanced")

    def _toggle_ab_track(self) -> None:
        new_track = self._player.toggle_track()
        self._scope.set_active_track(new_track)
        self._btn_track_a.setChecked(new_track == "raw")
        self._btn_track_b.setChecked(new_track == "enhanced")

    def _on_scope_seek(self, target_sec: float) -> None:
        self._player.seek(target_sec)
        self._sync_playhead()

    def _sync_playhead(self) -> None:
        pos = self._player.position_sec
        dur = self._player.duration_sec
        self._scope.update_position(pos)
        self._time_lbl.setText(f"{_format_seconds(pos)} / {_format_seconds(dur)}")
        if not self._player.is_playing and self._playhead_timer.isActive():
            self._btn_play.setText(tr("app.monitor.play"))
            self._playhead_timer.stop()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._playhead_timer.stop()
        self._watch_service.stop()
        self._player.stop()
        self._cancel_all_jobs()
        for thread, _, _ in list(self._active_threads.values()):
            thread.quit()
            thread.wait(1500)
        if self._update_thread is not None:
            u_thread, _ = self._update_thread
            u_thread.quit()
            u_thread.wait(1000)
        shutil.rmtree(self._preview_cache_dir, ignore_errors=True)
        super().closeEvent(event)
