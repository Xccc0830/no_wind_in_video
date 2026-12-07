from __future__ import annotations

from pathlib import Path
from typing import Literal

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from i18n.translator import tr
from services.audio_player import SeamlessABPlayer, TrackMode
from ui.scope_widget import StudioAudioScopeWidget

MonitorMode = Literal["ab_preview", "full_video"]


def _format_seconds(sec: float) -> str:
    sec = max(0.0, sec)
    mins = int(sec // 60)
    rem = sec - mins * 60
    return f"{mins:02d}:{rem:04.1f}"


class VideoMonitorWidget(QFrame):
    """整合影片畫面、A/B 雙軌零延遲音訊與聲學示波器的嵌入式影音工作台。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("MonitorDock")

        self._mode: MonitorMode = "ab_preview"
        self._ab_start_sec: float = 0.0
        self._ab_duration_sec: float = 0.0
        self._full_duration_sec: float = 0.0
        self._seeking_slider: bool = False

        self._ab_player = SeamlessABPlayer()
        self._audio_out = QAudioOutput(self)
        self._audio_out.setVolume(1.0)
        self._media_player = QMediaPlayer(self)
        self._media_player.setAudioOutput(self._audio_out)

        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(40)
        self._sync_timer.timeout.connect(self._on_tick)

        self._build_ui()
        self._media_player.durationChanged.connect(self._on_media_duration_changed)
        self._media_player.playbackStateChanged.connect(self._on_media_state_changed)
        self.retranslate_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # 頂部狀態標籤列
        header = QHBoxLayout()
        header.setSpacing(8)
        self._title_lbl = QLabel()
        self._title_lbl.setStyleSheet("color: #E2E8F0; font-size: 13px; font-weight: 700;")
        header.addWidget(self._title_lbl, stretch=1)

        self._mode_badge = QLabel()
        self._mode_badge.setObjectName("EngineBadge")
        header.addWidget(self._mode_badge)
        root.addLayout(header)

        # 16:9 嵌入式影片播放區（無影片時顯示引導文字）
        self._video_frame = QFrame()
        self._video_frame.setStyleSheet("background-color: #070A0F; border: 1px solid #1E293B; border-radius: 8px;")
        self._video_frame.setMinimumHeight(240)
        self._video_stack = QStackedLayout(self._video_frame)
        self._video_stack.setContentsMargins(0, 0, 0, 0)

        self._placeholder_lbl = QLabel()
        self._placeholder_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder_lbl.setWordWrap(True)
        self._placeholder_lbl.setStyleSheet("color: #64748B; font-size: 13px; padding: 20px;")

        self._video_widget = QVideoWidget()
        self._media_player.setVideoOutput(self._video_widget)

        self._video_stack.addWidget(self._placeholder_lbl)
        self._video_stack.addWidget(self._video_widget)
        self._video_stack.setCurrentIndex(0)
        root.addWidget(self._video_frame, stretch=3)

        # 影片時間軸滑桿
        self._timeline_slider = QSlider(Qt.Orientation.Horizontal)
        self._timeline_slider.setRange(0, 1000)
        self._timeline_slider.setValue(0)
        self._timeline_slider.sliderPressed.connect(self._on_slider_pressed)
        self._timeline_slider.sliderReleased.connect(self._on_slider_released)
        root.addWidget(self._timeline_slider)

        # 波形與對數頻譜示波器
        self._scope = StudioAudioScopeWidget()
        self._scope.seek_requested.connect(self.seek)
        root.addWidget(self._scope, stretch=2)

        # 底部控制列
        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(8)

        self._btn_play = QPushButton()
        self._btn_play.setObjectName("PrimaryBtn")
        self._btn_play.setMinimumWidth(96)
        self._btn_play.clicked.connect(self.toggle_play)
        ctrl_row.addWidget(self._btn_play)

        self._time_lbl = QLabel("00:00.0 / 00:00.0")
        self._time_lbl.setStyleSheet("color: #CBD5E1; font-family: Consolas, monospace; font-size: 12px;")
        ctrl_row.addWidget(self._time_lbl)

        ctrl_row.addStretch(1)

        self._btn_track_a = QPushButton()
        self._btn_track_a.setObjectName("ABBtn")
        self._btn_track_a.setCheckable(True)
        self._btn_track_a.clicked.connect(lambda: self.set_ab_track("raw"))
        ctrl_row.addWidget(self._btn_track_a)

        self._btn_track_b = QPushButton()
        self._btn_track_b.setObjectName("ABBtn")
        self._btn_track_b.setCheckable(True)
        self._btn_track_b.setChecked(True)
        self._btn_track_b.clicked.connect(lambda: self.set_ab_track("enhanced"))
        ctrl_row.addWidget(self._btn_track_b)

        self._shortcut_hint = QLabel()
        self._shortcut_hint.setStyleSheet("color: #64748B; font-size: 12px;")
        ctrl_row.addWidget(self._shortcut_hint)

        root.addLayout(ctrl_row)

    def retranslate_ui(self) -> None:
        self._placeholder_lbl.setText(tr("monitor.placeholder"))
        self._btn_play.setText(tr("app.monitor.pause") if self.is_playing() else tr("app.monitor.play"))
        self._btn_track_a.setText(tr("app.monitor.track_a"))
        self._btn_track_b.setText(tr("app.monitor.track_b"))
        self._shortcut_hint.setText(tr("app.monitor.shortcut_hint"))
        if self._mode == "full_video":
            self._mode_badge.setText(tr("monitor.mode_full"))
        else:
            self._mode_badge.setText(tr("monitor.mode_ab"))
        if self._video_stack.currentIndex() == 0:
            self._title_lbl.setText(tr("monitor.title_idle"))
        self._scope.retranslate_ui()

    def is_playing(self) -> bool:
        if self._mode == "full_video":
            return self._media_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        return self._ab_player.is_playing

    def has_media(self) -> bool:
        if self._mode == "full_video":
            return self._media_player.source().isValid()
        return self._ab_player.has_media

    def load_ab_preview(
        self,
        video_path: Path,
        raw_wav_path: Path,
        enhanced_wav_path: Path,
        start_sec: float,
        label: str,
        auto_play: bool = True,
    ) -> None:
        """載入同步影片畫面與 A/B 雙軌無縫音訊。"""
        self.stop()
        self._mode = "ab_preview"
        self._ab_start_sec = max(0.0, start_sec)

        self._ab_player.load_pair(raw_wav_path, enhanced_wav_path)
        self._ab_duration_sec = self._ab_player.duration_sec
        self._scope.load_audio_pair(raw_wav_path, enhanced_wav_path, label=label)

        # 靜音 QMediaPlayer 內建音軌，由 SeamlessABPlayer 負責瞬切 A/B 音訊
        self._audio_out.setMuted(True)
        self._media_player.setSource(QUrl.fromLocalFile(str(video_path.resolve())))
        self._media_player.setPosition(int(round(self._ab_start_sec * 1000.0)))

        self._video_stack.setCurrentIndex(1)
        self._title_lbl.setText(label)
        self._btn_track_a.setEnabled(True)
        self._btn_track_b.setEnabled(True)
        self.set_ab_track("enhanced")
        self.retranslate_ui()
        self._update_time_display(0.0, self._ab_duration_sec)

        if auto_play:
            self.play()

    def load_full_video(self, video_path: Path, auto_play: bool = True) -> None:
        """載入完整成品 MP4 直接播放影音。"""
        self.stop()
        self._mode = "full_video"
        self._ab_start_sec = 0.0
        self._full_duration_sec = 0.0
        self._scope.clear()

        self._audio_out.setMuted(False)
        self._audio_out.setVolume(1.0)
        self._media_player.setSource(QUrl.fromLocalFile(str(video_path.resolve())))
        self._media_player.setPosition(0)

        self._video_stack.setCurrentIndex(1)
        self._title_lbl.setText(video_path.name)
        self._btn_track_a.setEnabled(False)
        self._btn_track_b.setEnabled(False)
        self.retranslate_ui()

        if auto_play:
            self.play()

    def play(self) -> None:
        if not self.has_media():
            return
        if self._mode == "full_video":
            self._media_player.play()
        else:
            pos = self._ab_player.position_sec
            self._media_player.setPosition(int(round((self._ab_start_sec + pos) * 1000.0)))
            self._media_player.play()
            self._ab_player.play()
        self._btn_play.setText(tr("app.monitor.pause"))
        self._sync_timer.start()

    def pause(self) -> None:
        if self._mode == "full_video":
            self._media_player.pause()
        else:
            self._ab_player.pause()
            self._media_player.pause()
        self._btn_play.setText(tr("app.monitor.play"))
        self._sync_timer.stop()

    def toggle_play(self) -> None:
        if not self.has_media():
            return
        if self.is_playing():
            self.pause()
        else:
            self.play()

    def set_ab_track(self, track: TrackMode) -> None:
        if self._mode != "ab_preview":
            return
        self._ab_player.set_track(track)
        self._scope.set_active_track(track)
        self._btn_track_a.setChecked(track == "raw")
        self._btn_track_b.setChecked(track == "enhanced")

    def toggle_ab_track(self) -> None:
        if self._mode != "ab_preview":
            return
        new_track = self._ab_player.toggle_track()
        self._scope.set_active_track(new_track)
        self._btn_track_a.setChecked(new_track == "raw")
        self._btn_track_b.setChecked(new_track == "enhanced")

    def seek(self, target_sec: float) -> None:
        if not self.has_media():
            return
        if self._mode == "full_video":
            clamped = min(self._full_duration_sec, max(0.0, target_sec))
            self._media_player.setPosition(int(round(clamped * 1000.0)))
            self._update_time_display(clamped, self._full_duration_sec)
        else:
            clamped = min(self._ab_duration_sec, max(0.0, target_sec))
            self._ab_player.seek(clamped)
            self._media_player.setPosition(int(round((self._ab_start_sec + clamped) * 1000.0)))
            self._scope.update_position(clamped)
            self._update_time_display(clamped, self._ab_duration_sec)

    def stop(self) -> None:
        self._sync_timer.stop()
        self._ab_player.stop()
        self._media_player.stop()
        self._btn_play.setText(tr("app.monitor.play"))

    def _on_slider_pressed(self) -> None:
        self._seeking_slider = True

    def _on_slider_released(self) -> None:
        self._seeking_slider = False
        dur = self._full_duration_sec if self._mode == "full_video" else self._ab_duration_sec
        if dur > 0.0:
            ratio = self._timeline_slider.value() / 1000.0
            self.seek(ratio * dur)

    def _on_media_duration_changed(self, duration_ms: int) -> None:
        if self._mode == "full_video":
            self._full_duration_sec = max(0.0, duration_ms / 1000.0)
            self._update_time_display(0.0, self._full_duration_sec)

    def _on_media_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        if self._mode == "full_video" and state == QMediaPlayer.PlaybackState.StoppedState:
            self._sync_timer.stop()
            self._btn_play.setText(tr("app.monitor.play"))

    def _update_time_display(self, pos: float, dur: float) -> None:
        self._time_lbl.setText(f"{_format_seconds(pos)} / {_format_seconds(dur)}")
        if not self._seeking_slider and dur > 0.0:
            self._timeline_slider.setValue(int(round(min(1.0, max(0.0, pos / dur)) * 1000.0)))

    def _on_tick(self) -> None:
        if self._mode == "full_video":
            pos = self._media_player.position() / 1000.0
            self._update_time_display(pos, self._full_duration_sec)
            return

        pos = self._ab_player.position_sec
        dur = self._ab_duration_sec
        self._scope.update_position(pos)
        self._update_time_display(pos, dur)

        if not self._ab_player.is_playing:
            self._media_player.pause()
            self._btn_play.setText(tr("app.monitor.play"))
            self._sync_timer.stop()
            return

        # 檢查影音時間差，若漂移超過 250ms 則自動微調對齊
        expected_ms = (self._ab_start_sec + pos) * 1000.0
        actual_ms = float(self._media_player.position())
        if abs(actual_ms - expected_ms) > 250.0:
            self._media_player.setPosition(int(round(expected_ms)))
