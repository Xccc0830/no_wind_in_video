from __future__ import annotations

import threading
from pathlib import Path
from typing import Literal

import numpy as np
import sounddevice as sd
import soundfile as sf
from numpy.typing import NDArray

TrackMode = Literal["raw", "enhanced"]
Float32Array = NDArray[np.float32]


def _load_stereo_float32(path: Path) -> tuple[Float32Array, int]:
    """讀取音訊檔案並正規化為立體聲 float32 陣列。"""
    data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    elif data.shape[1] > 2:
        data = data[:, :2]
    return np.ascontiguousarray(data, dtype=np.float32), int(sr)


class SeamlessABPlayer:
    """基於 sounddevice.OutputStream 的零延遲雙軌無縫切換 A/B 播放器。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._raw_audio: Float32Array = np.zeros((0, 2), dtype=np.float32)
        self._enh_audio: Float32Array = np.zeros((0, 2), dtype=np.float32)
        self._sample_rate: int = 48000
        self._total_frames: int = 0
        self._cursor: int = 0
        self._active_track: TrackMode = "enhanced"
        self._is_playing: bool = False
        self._stream: sd.OutputStream | None = None

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    @property
    def duration_sec(self) -> float:
        return self._total_frames / float(self._sample_rate) if self._total_frames > 0 else 0.0

    @property
    def position_sec(self) -> float:
        with self._lock:
            return self._cursor / float(self._sample_rate) if self._sample_rate > 0 else 0.0

    @property
    def active_track(self) -> TrackMode:
        with self._lock:
            return self._active_track

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return self._is_playing

    @property
    def has_media(self) -> bool:
        return self._total_frames > 0

    def load_pair(self, raw_wav_path: Path, enhanced_wav_path: Path) -> None:
        """載入一組原音與強化音 WAV，準備進行即時無縫 A/B 監聽。"""
        self.stop()
        raw_data, raw_sr = _load_stereo_float32(raw_wav_path)
        enh_data, enh_sr = _load_stereo_float32(enhanced_wav_path)
        sr = enh_sr if enh_sr > 0 else raw_sr
        min_len = min(raw_data.shape[0], enh_data.shape[0])

        with self._lock:
            self._raw_audio = raw_data[:min_len]
            self._enh_audio = enh_data[:min_len]
            self._sample_rate = sr
            self._total_frames = min_len
            self._cursor = 0
            self._is_playing = False

    def _ensure_stream(self) -> None:
        if self._stream is not None:
            return

        def _callback(
            outdata: Float32Array,
            frames: int,
            _time_info: object,
            _status: sd.CallbackFlags,
        ) -> None:
            with self._lock:
                if not self._is_playing or self._total_frames == 0:
                    outdata.fill(0.0)
                    return

                src = self._enh_audio if self._active_track == "enhanced" else self._raw_audio
                start = self._cursor
                end = min(self._total_frames, start + frames)
                valid = end - start
                if valid > 0:
                    outdata[:valid] = src[start:end]
                if valid < frames:
                    outdata[valid:] = 0.0
                    self._cursor = 0
                    self._is_playing = False
                else:
                    self._cursor = end

        self._stream = sd.OutputStream(
            samplerate=self._sample_rate,
            channels=2,
            dtype="float32",
            blocksize=1024,
            callback=_callback,
        )
        self._stream.start()

    def play(self) -> None:
        """開始或繼續播放。"""
        if self._total_frames == 0:
            return
        self._ensure_stream()
        with self._lock:
            if self._cursor >= self._total_frames:
                self._cursor = 0
            self._is_playing = True

    def pause(self) -> None:
        """暫停播放並保留目前進度位置。"""
        with self._lock:
            self._is_playing = False

    def toggle_play(self) -> bool:
        """切換播放／暫停，回傳切換後是否為播放狀態。"""
        if self._total_frames == 0:
            return False
        if self.is_playing:
            self.pause()
            return False
        self.play()
        return True

    def set_track(self, track: TrackMode) -> None:
        """於同取樣點零延遲無縫切換監聽音軌。"""
        with self._lock:
            self._active_track = track

    def toggle_track(self) -> TrackMode:
        """在原音 (raw) 與強化音 (enhanced) 之間瞬切，回傳切換後音軌。"""
        with self._lock:
            self._active_track = "raw" if self._active_track == "enhanced" else "enhanced"
            return self._active_track

    def seek(self, seconds: float) -> None:
        """跳轉至指定秒數位置。"""
        with self._lock:
            if self._total_frames == 0:
                return
            target = int(round(seconds * self._sample_rate))
            self._cursor = min(self._total_frames - 1, max(0, target))

    def stop(self) -> None:
        """停止播放並釋放音訊串流裝置。"""
        with self._lock:
            self._is_playing = False
            self._cursor = 0
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
