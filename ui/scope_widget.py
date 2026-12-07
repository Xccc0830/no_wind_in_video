from __future__ import annotations

from pathlib import Path
from typing import Literal

import numpy as np
import soundfile as sf
from numpy.typing import NDArray
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPaintEvent, QPen, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from engine.dsp_pro import compute_log_spectrogram_grid
from i18n.translator import tr

ScopeMode = Literal["waveform", "spectrogram"]
TrackMode = Literal["raw", "enhanced"]
Float32Array = NDArray[np.float32]


def _downsample_envelope(audio: Float32Array, num_cols: int = 240) -> Float32Array:
    """將音訊下採樣為振幅包絡峰值陣列 (num_cols,)。"""
    if audio.size == 0:
        return np.zeros(num_cols, dtype=np.float32)
    mono = np.mean(audio, axis=1) if audio.ndim == 2 else audio
    abs_sig = np.abs(mono)
    n = abs_sig.shape[0]
    if n < num_cols:
        padded = np.pad(abs_sig, (0, num_cols - n), mode="constant")
        return padded[:num_cols].astype(np.float32)
    step = n // num_cols
    trimmed = abs_sig[: step * num_cols].reshape(num_cols, step)
    return np.max(trimmed, axis=1).astype(np.float32)


def _grid_to_qimage(grid_db: Float32Array) -> QImage:
    """將 (n_freq, n_time) dB 矩陣轉為深海藍至翡翠綠高對比熱力圖 QImage。"""
    n_freq, n_time = grid_db.shape
    norm = np.clip((grid_db + 85.0) / 80.0, 0.0, 1.0)
    norm = np.flipud(norm)

    rgb = np.zeros((n_freq, n_time, 3), dtype=np.uint8)
    r = np.where(norm < 0.5, norm * 2.0 * 16.0, 16.0 + (norm - 0.5) * 2.0 * 235.0)
    g = np.where(norm < 0.35, norm / 0.35 * 60.0, 60.0 + (norm - 0.35) / 0.65 * 175.0)
    b = np.where(norm < 0.55, 22.0 + (norm / 0.55) * 145.0, 167.0 - (norm - 0.55) / 0.45 * 130.0)

    rgb[:, :, 0] = np.clip(r, 0, 255).astype(np.uint8)
    rgb[:, :, 1] = np.clip(g, 0, 255).astype(np.uint8)
    rgb[:, :, 2] = np.clip(b, 0, 255).astype(np.uint8)

    contiguous = np.ascontiguousarray(rgb)
    img = QImage(contiguous.data, n_time, n_freq, n_time * 3, QImage.Format.Format_RGB888)
    return img.copy()


class _ScopeCanvas(QWidget):
    """內部 QPainter 繪圖畫布，支援點擊與拖曳跳轉進度。"""

    seek_ratio_requested = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(108)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._mode: ScopeMode = "waveform"
        self._active_track: TrackMode = "enhanced"
        self._progress_ratio: float = 0.0
        self._raw_env: Float32Array = np.zeros(0, dtype=np.float32)
        self._enh_env: Float32Array = np.zeros(0, dtype=np.float32)
        self._raw_spec_img: QImage | None = None
        self._enh_spec_img: QImage | None = None
        self._has_data: bool = False

    def set_data(
        self,
        raw_env: Float32Array,
        enh_env: Float32Array,
        raw_spec_img: QImage,
        enh_spec_img: QImage,
    ) -> None:
        self._raw_env = raw_env
        self._enh_env = enh_env
        self._raw_spec_img = raw_spec_img
        self._enh_spec_img = enh_spec_img
        self._has_data = True
        self.update()

    def clear_data(self) -> None:
        self._has_data = False
        self._progress_ratio = 0.0
        self.update()

    def set_mode(self, mode: ScopeMode) -> None:
        self._mode = mode
        self.update()

    def set_active_track(self, track: TrackMode) -> None:
        self._active_track = track
        self.update()

    def set_progress_ratio(self, ratio: float) -> None:
        self._progress_ratio = min(1.0, max(0.0, float(ratio)))
        self.update()

    def _emit_seek(self, x_pos: float) -> None:
        if not self._has_data or self.width() <= 0:
            return
        ratio = min(1.0, max(0.0, x_pos / float(self.width())))
        self.seek_ratio_requested.emit(ratio)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._emit_seek(event.position().x())
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._emit_seek(event.position().x())
        super().mouseMoveEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        _ = event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect())

        painter.fillRect(rect, QColor("#0B1017"))
        grid_pen = QPen(QColor("#1A2332"), 1.0)
        painter.setPen(grid_pen)
        for frac in (0.25, 0.5, 0.75):
            y = rect.height() * frac
            painter.drawLine(QPointF(0.0, y), QPointF(rect.width(), y))

        if not self._has_data:
            painter.setPen(QColor("#5C6B7F"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, tr("scope.empty"))
            return

        if self._mode == "spectrogram":
            img = self._enh_spec_img if self._active_track == "enhanced" else self._raw_spec_img
            if img is not None and not img.isNull():
                painter.drawImage(rect, img)
            painter.setPen(QColor("#94A3B8"))
            painter.drawText(QRectF(8, 4, 120, 18), Qt.AlignmentFlag.AlignLeft, "12 kHz")
            painter.drawText(QRectF(8, rect.height() - 20, 120, 18), Qt.AlignmentFlag.AlignLeft, tr("scope.axis_log"))
        else:
            self._paint_waveform(painter, rect)

        cursor_x = self._progress_ratio * rect.width()
        painter.setPen(QPen(QColor("#F8FAFC"), 2.0))
        painter.drawLine(QPointF(cursor_x, 0.0), QPointF(cursor_x, rect.height()))

    def _paint_waveform(self, painter: QPainter, rect: QRectF) -> None:
        mid_y = rect.height() * 0.5
        half_h = rect.height() * 0.44
        w = rect.width()

        def _draw_env(env: Float32Array, fill_color: QColor, line_color: QColor) -> None:
            n = env.shape[0]
            if n < 2:
                return
            top_pts: list[QPointF] = []
            bot_pts: list[QPointF] = []
            for i in range(n):
                x = (i / float(n - 1)) * w
                amp = float(env[i]) * half_h
                top_pts.append(QPointF(x, mid_y - amp))
                bot_pts.append(QPointF(x, mid_y + amp))

            poly = QPolygonF(top_pts + list(reversed(bot_pts)))
            painter.setPen(QPen(line_color, 1.2))
            painter.setBrush(fill_color)
            painter.drawPolygon(poly)

        raw_alpha = 150 if self._active_track == "raw" else 65
        enh_alpha = 170 if self._active_track == "enhanced" else 70

        _draw_env(
            self._raw_env,
            QColor(56, 189, 248, raw_alpha),
            QColor(56, 189, 248, min(255, raw_alpha + 60)),
        )
        _draw_env(
            self._enh_env,
            QColor(16, 185, 129, enh_alpha),
            QColor(52, 211, 153, min(255, enh_alpha + 70)),
        )


class StudioAudioScopeWidget(QWidget):
    """波形疊合 / 對數頻譜熱力圖雙模檢視器（支援點擊跳轉）。"""

    seek_requested = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._duration_sec: float = 0.0
        self._loaded_label: str = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)

        self._title_lbl = QLabel()
        self._title_lbl.setStyleSheet("color: #9FB0C4; font-size: 12px; font-weight: 600;")
        header.addWidget(self._title_lbl)
        header.addStretch(1)

        self._btn_wave = QPushButton()
        self._btn_wave.setObjectName("SegmentBtn")
        self._btn_wave.setCheckable(True)
        self._btn_wave.setChecked(True)

        self._btn_spec = QPushButton()
        self._btn_spec.setObjectName("SegmentBtn")
        self._btn_spec.setCheckable(True)

        self._btn_wave.clicked.connect(lambda: self.set_mode("waveform"))
        self._btn_spec.clicked.connect(lambda: self.set_mode("spectrogram"))

        header.addWidget(self._btn_wave)
        header.addWidget(self._btn_spec)
        layout.addLayout(header)

        self._canvas = _ScopeCanvas(self)
        self._canvas.seek_ratio_requested.connect(self._on_ratio_seek)
        layout.addWidget(self._canvas)

        self.retranslate_ui()

    def retranslate_ui(self) -> None:
        """依據目前語系刷新示波器標籤與按鈕文字。"""
        self._btn_wave.setText(tr("scope.btn_wave"))
        self._btn_spec.setText(tr("scope.btn_spec"))
        if self._loaded_label:
            self._title_lbl.setText(tr("scope.title_loaded", label=self._loaded_label))
        else:
            self._title_lbl.setText(tr("scope.title_empty"))
        self._canvas.update()

    def set_mode(self, mode: ScopeMode) -> None:
        self._btn_wave.setChecked(mode == "waveform")
        self._btn_spec.setChecked(mode == "spectrogram")
        self._canvas.set_mode(mode)

    def set_active_track(self, track: TrackMode) -> None:
        self._canvas.set_active_track(track)

    def update_position(self, pos_sec: float) -> None:
        if self._duration_sec <= 0.0:
            self._canvas.set_progress_ratio(0.0)
            return
        self._canvas.set_progress_ratio(pos_sec / self._duration_sec)

    def load_audio_pair(self, raw_wav_path: Path, enhanced_wav_path: Path, label: str = "") -> None:
        """載入原音與強化音 WAV，產生雙層波形包絡與 30Hz~12kHz 對數頻譜熱力圖。"""
        raw_data, raw_sr = sf.read(str(raw_wav_path), dtype="float32", always_2d=True)
        enh_data, enh_sr = sf.read(str(enhanced_wav_path), dtype="float32", always_2d=True)
        sr = int(enh_sr if enh_sr > 0 else raw_sr)
        n_frames = min(raw_data.shape[0], enh_data.shape[0])
        self._duration_sec = n_frames / float(sr) if sr > 0 else 0.0

        raw_env = _downsample_envelope(raw_data[:n_frames], num_cols=240)
        enh_env = _downsample_envelope(enh_data[:n_frames], num_cols=240)

        raw_grid = compute_log_spectrogram_grid(raw_data[:n_frames], sr=sr, n_freq_bins=96, n_time_cols=240)
        enh_grid = compute_log_spectrogram_grid(enh_data[:n_frames], sr=sr, n_freq_bins=96, n_time_cols=240)

        self._canvas.set_data(
            raw_env=raw_env,
            enh_env=enh_env,
            raw_spec_img=_grid_to_qimage(raw_grid),
            enh_spec_img=_grid_to_qimage(enh_grid),
        )
        self._loaded_label = label or "A/B"
        self.retranslate_ui()

    def clear(self) -> None:
        self._duration_sec = 0.0
        self._loaded_label = ""
        self._canvas.clear_data()
        self.retranslate_ui()

    def _on_ratio_seek(self, ratio: float) -> None:
        if self._duration_sec > 0.0:
            self.seek_requested.emit(ratio * self._duration_sec)
