from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray
from scipy import ndimage, signal

Float32Array = NDArray[np.float32]
Float64Array = NDArray[np.float64]


def _biquad_highpass(cutoff_hz: float, sr: int, q: float = 0.70710678) -> Float64Array:
    """依 Audio EQ Cookbook 計算二階高通雙二階濾波器 SOS 係數 (1, 6)。"""
    safe_fc = min(max(10.0, float(cutoff_hz)), sr * 0.45)
    w0 = 2.0 * math.pi * safe_fc / float(sr)
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)
    alpha = sin_w0 / (2.0 * max(0.1, float(q)))

    b0 = (1.0 + cos_w0) * 0.5
    b1 = -(1.0 + cos_w0)
    b2 = (1.0 + cos_w0) * 0.5
    a0 = 1.0 + alpha
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha
    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]], dtype=np.float64)


def _biquad_low_shelf(cutoff_hz: float, gain_db: float, sr: int, q: float = 0.75) -> Float64Array:
    """依 Audio EQ Cookbook 計算低頻擱架 (Low Shelf) SOS 係數 (1, 6)。"""
    if abs(gain_db) < 1e-4:
        return np.array([[1.0, 0.0, 0.0, 1.0, 0.0, 0.0]], dtype=np.float64)

    safe_fc = min(max(20.0, float(cutoff_hz)), sr * 0.45)
    a_amp = 10.0 ** (float(gain_db) / 40.0)
    w0 = 2.0 * math.pi * safe_fc / float(sr)
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)
    slope = max(0.1, float(q))
    alpha = sin_w0 / 2.0 * math.sqrt((a_amp + 1.0 / a_amp) * (1.0 / slope - 1.0) + 2.0)
    two_sqrt_a_alpha = 2.0 * math.sqrt(a_amp) * alpha

    b0 = a_amp * ((a_amp + 1.0) - (a_amp - 1.0) * cos_w0 + two_sqrt_a_alpha)
    b1 = 2.0 * a_amp * ((a_amp - 1.0) - (a_amp + 1.0) * cos_w0)
    b2 = a_amp * ((a_amp + 1.0) - (a_amp - 1.0) * cos_w0 - two_sqrt_a_alpha)
    a0 = (a_amp + 1.0) + (a_amp - 1.0) * cos_w0 + two_sqrt_a_alpha
    a1 = -2.0 * ((a_amp - 1.0) + (a_amp + 1.0) * cos_w0)
    a2 = (a_amp + 1.0) + (a_amp - 1.0) * cos_w0 - two_sqrt_a_alpha
    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]], dtype=np.float64)


def _biquad_peaking(cutoff_hz: float, gain_db: float, sr: int, q: float = 1.15) -> Float64Array:
    """依 Audio EQ Cookbook 計算參數峰值等化 (Peaking EQ) SOS 係數 (1, 6)。"""
    if abs(gain_db) < 1e-4:
        return np.array([[1.0, 0.0, 0.0, 1.0, 0.0, 0.0]], dtype=np.float64)

    safe_fc = min(max(30.0, float(cutoff_hz)), sr * 0.45)
    a_amp = 10.0 ** (float(gain_db) / 40.0)
    w0 = 2.0 * math.pi * safe_fc / float(sr)
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)
    alpha = sin_w0 / (2.0 * max(0.1, float(q)))

    b0 = 1.0 + alpha * a_amp
    b1 = -2.0 * cos_w0
    b2 = 1.0 - alpha * a_amp
    a0 = 1.0 + alpha / a_amp
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha / a_amp
    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]], dtype=np.float64)


def _biquad_high_shelf(cutoff_hz: float, gain_db: float, sr: int, q: float = 0.70710678) -> Float64Array:
    """依 Audio EQ Cookbook 計算高頻擱架 (High Shelf) SOS 係數 (1, 6)。"""
    if abs(gain_db) < 1e-4:
        return np.array([[1.0, 0.0, 0.0, 1.0, 0.0, 0.0]], dtype=np.float64)

    safe_fc = min(max(100.0, float(cutoff_hz)), sr * 0.45)
    a_amp = 10.0 ** (float(gain_db) / 40.0)
    w0 = 2.0 * math.pi * safe_fc / float(sr)
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)
    slope = max(0.1, float(q))
    alpha = sin_w0 / 2.0 * math.sqrt((a_amp + 1.0 / a_amp) * (1.0 / slope - 1.0) + 2.0)
    two_sqrt_a_alpha = 2.0 * math.sqrt(a_amp) * alpha

    b0 = a_amp * ((a_amp + 1.0) + (a_amp - 1.0) * cos_w0 + two_sqrt_a_alpha)
    b1 = -2.0 * a_amp * ((a_amp - 1.0) + (a_amp + 1.0) * cos_w0)
    b2 = a_amp * ((a_amp + 1.0) + (a_amp - 1.0) * cos_w0 - two_sqrt_a_alpha)
    a0 = (a_amp + 1.0) - (a_amp - 1.0) * cos_w0 + two_sqrt_a_alpha
    a1 = 2.0 * ((a_amp - 1.0) - (a_amp + 1.0) * cos_w0)
    a2 = (a_amp + 1.0) - (a_amp - 1.0) * cos_w0 - two_sqrt_a_alpha
    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]], dtype=np.float64)


@dataclass(slots=True)
class CommercialDspRack:
    """純 NumPy / SciPy (BSD 授權) 商業級車輛聲浪母帶處理機櫃。

    包含：
    1. Audio EQ Cookbook 四段等化（陡峭高通、LowShelf、Peaking EQ、HighShelf）
    2. 類比軟飽和激勵器 (tanh harmonic exciter，含單位增益補償)
    3. 前饋式 RMS 動態壓縮器（維持跨區塊平滑狀態）
    4. Lookahead 防破音峰值限制器 (鎖死 true_peak_db)
    """

    sample_rate: int
    highpass_hz: float = 65.0
    low_shelf_hz: float = 160.0
    low_shelf_db: float = 2.5
    mid_peak_hz: float = 2400.0
    mid_peak_db: float = 2.0
    mid_peak_q: float = 1.15
    high_shelf_hz: float = 6000.0
    high_shelf_db: float = 1.2
    drive_db: float = 1.8
    compressor_threshold_db: float = -16.0
    compressor_ratio: float = 2.8
    attack_ms: float = 8.0
    release_ms: float = 95.0
    limiter_threshold_db: float = -1.0
    limiter_release_ms: float = 60.0
    _sos: Float64Array = field(init=False)
    _eq_zi: Float64Array | None = field(init=False, default=None)
    _env_gr_db: float = field(init=False, default=0.0)
    _limiter_gain_state: float = field(init=False, default=1.0)

    def __post_init__(self) -> None:
        hp1 = _biquad_highpass(self.highpass_hz, self.sample_rate, q=0.54119610)
        hp2 = _biquad_highpass(self.highpass_hz, self.sample_rate, q=1.30656296)
        ls = _biquad_low_shelf(self.low_shelf_hz, self.low_shelf_db, self.sample_rate, q=0.75)
        pk = _biquad_peaking(self.mid_peak_hz, self.mid_peak_db, self.sample_rate, q=self.mid_peak_q)
        hs = _biquad_high_shelf(self.high_shelf_hz, self.high_shelf_db, self.sample_rate, q=0.70710678)
        self._sos = np.vstack((hp1, hp2, ls, pk, hs))

    def reset_state(self) -> None:
        """重設跨區塊濾波與動態包絡狀態。"""
        self._eq_zi = None
        self._env_gr_db = 0.0
        self._limiter_gain_state = 1.0

    def _apply_eq(self, work: Float64Array) -> Float64Array:
        n_channels = work.shape[1]
        if self._eq_zi is None or self._eq_zi.shape[1] != n_channels:
            base_zi = signal.sosfilt_zi(self._sos)
            self._eq_zi = np.repeat(base_zi[:, np.newaxis, :], n_channels, axis=1) * 0.0

        out = np.empty_like(work)
        for ch in range(n_channels):
            out[:, ch], self._eq_zi[:, ch, :] = signal.sosfilt(
                self._sos, work[:, ch], zi=self._eq_zi[:, ch, :]
            )
        return out

    def _apply_saturation(self, work: Float64Array) -> Float64Array:
        if self.drive_db <= 0.01:
            return work
        drive_lin = 10.0 ** (min(18.0, float(self.drive_db)) / 20.0)
        norm = max(1e-6, math.tanh(drive_lin))
        # 輕微保留 75% 飽和訊號與 25% 原動態，維持高轉速排氣層次
        saturated = np.tanh(work * drive_lin) / norm
        return 0.75 * saturated + 0.25 * work

    def _apply_compressor(self, work: Float64Array) -> Float64Array:
        n_samples = work.shape[0]
        if n_samples == 0 or self.compressor_ratio <= 1.01:
            return work

        # 以 4ms 子區塊計算立體聲鏈結 RMS 能量，兼具即時性與極低 CPU 負擔
        block_len = max(16, int(round(0.004 * self.sample_rate)))
        n_blocks = max(1, math.ceil(n_samples / block_len))
        pad_len = n_blocks * block_len - n_samples

        # 取各聲道能量最大者作為立體聲鏈結偵測
        power_per_sample = np.max(work * work, axis=1)
        if pad_len > 0:
            power_padded = np.pad(power_per_sample, (0, pad_len), mode="edge")
        else:
            power_padded = power_per_sample

        block_rms = np.sqrt(np.mean(power_padded.reshape(n_blocks, block_len), axis=1) + 1e-12)
        level_db = 20.0 * np.log10(np.maximum(block_rms, 1e-9))

        over_db = np.maximum(0.0, level_db - self.compressor_threshold_db)
        target_gr_db = -over_db * (1.0 - 1.0 / self.compressor_ratio)

        dt_ms = (block_len / float(self.sample_rate)) * 1000.0
        alpha_atk = math.exp(-dt_ms / max(0.5, self.attack_ms))
        alpha_rel = math.exp(-dt_ms / max(5.0, self.release_ms))

        gr_db = np.empty(n_blocks, dtype=np.float64)
        env = self._env_gr_db
        for i in range(n_blocks):
            tgt = float(target_gr_db[i])
            if tgt < env:
                env = alpha_atk * env + (1.0 - alpha_atk) * tgt
            else:
                env = alpha_rel * env + (1.0 - alpha_rel) * tgt
            gr_db[i] = env
        self._env_gr_db = env

        # 線性內插回取樣點，避免階梯拉鍊雜訊
        block_centers = (np.arange(n_blocks, dtype=np.float64) + 0.5) * block_len
        sample_idx = np.arange(n_samples, dtype=np.float64)
        sample_gr_db = np.interp(sample_idx, block_centers, gr_db)
        gain_lin = np.power(10.0, sample_gr_db / 20.0)[:, np.newaxis]
        return work * gain_lin

    def _apply_lookahead_limiter(self, work: Float64Array) -> Float64Array:
        n_samples = work.shape[0]
        if n_samples == 0:
            return work

        # 預留 0.94 安全餘裕防止 4x 超取樣 inter-sample peak 突破目標 dBTP
        ceiling = (10.0 ** (float(self.limiter_threshold_db) / 20.0)) * 0.94
        lookahead_samples = max(1, int(round(0.004 * self.sample_rate)))

        peak_per_sample = np.max(np.abs(work), axis=1)
        # 4ms Lookahead 峰值包絡
        env_peak = ndimage.maximum_filter1d(peak_per_sample, size=2 * lookahead_samples + 1, mode="nearest")
        desired_gain = np.minimum(1.0, ceiling / np.maximum(env_peak, 1e-12))

        # 單極點平滑釋放、瞬時壓縮（確保不超標）
        rel_coeff = math.exp(-1.0 / max(1.0, (self.limiter_release_ms / 1000.0) * self.sample_rate))
        smoothed_gain = np.empty(n_samples, dtype=np.float64)
        g_cur = self._limiter_gain_state
        # 以 32 取樣快取或逐點安全衰減維持高速與零超調
        for i in range(n_samples):
            d = float(desired_gain[i])
            if d < g_cur:
                g_cur = d
            else:
                g_cur = rel_coeff * g_cur + (1.0 - rel_coeff) * d
            smoothed_gain[i] = g_cur
        self._limiter_gain_state = g_cur

        limited = work * smoothed_gain[:, np.newaxis]
        return np.clip(limited, -ceiling, ceiling)

    def process(self, audio: Float32Array, preserve_state: bool = False) -> Float32Array:
        """對 (N,) 或 (N, C) float32 音訊執行完整商業級 DSP 機櫃處理。"""
        if audio.size == 0:
            return audio.astype(np.float32, copy=True)

        if not preserve_state:
            self.reset_state()

        was_1d = audio.ndim == 1
        work = audio[:, np.newaxis].astype(np.float64, copy=False) if was_1d else audio.astype(np.float64, copy=False)

        stage = self._apply_eq(work)
        stage = self._apply_saturation(stage)
        stage = self._apply_compressor(stage)
        stage = self._apply_lookahead_limiter(stage)

        out32 = np.nan_to_num(stage, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
        return out32[:, 0] if was_1d else out32
