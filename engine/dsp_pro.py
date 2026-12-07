from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray
from scipy import ndimage, signal, special
from scipy.interpolate import CubicSpline

Float32Array = NDArray[np.float32]
Float64Array = NDArray[np.float64]


def _ensure_2d(audio: Float32Array) -> tuple[Float32Array, bool]:
    """將 1D 音訊暫時擴展為 (N, 1)，並回傳是否原本為 1D。"""
    if audio.ndim == 1:
        return audio[:, np.newaxis], True
    return audio, False


def _match_length(arr: Float32Array, target_len: int) -> Float32Array:
    """確保輸出音訊與目標取樣數完全一致。"""
    cur_len = arr.shape[0]
    if cur_len == target_len:
        return arr
    if cur_len > target_len:
        return arr[:target_len]
    pad_width = ((0, target_len - cur_len),) + ((0, 0),) * (arr.ndim - 1)
    return np.pad(arr, pad_width, mode="constant")


def declip_audio_with_stats(
    audio: Float32Array,
    threshold: float = 0.985,
    max_burst_samples: int = 56,
) -> tuple[Float32Array, int]:
    """偵測 >= threshold 連續短時削波區段（<= max_burst_samples），以 CubicSpline 重建波峰並回傳修復次數。"""
    if audio.size == 0:
        return audio.astype(np.float32, copy=True), 0

    work, was_1d = _ensure_2d(audio.astype(np.float32, copy=True))
    n_samples, n_channels = work.shape
    repaired_bursts = 0
    context = 6

    for ch in range(n_channels):
        sig = work[:, ch]
        clipped = np.abs(sig) >= threshold
        if not np.any(clipped):
            continue

        # 找出連續 True 區段的起訖索引
        padded = np.concatenate(([False], clipped, [False]))
        diffs = np.diff(padded.astype(np.int8))
        starts = np.flatnonzero(diffs == 1)
        ends = np.flatnonzero(diffs == -1)

        for start, end in zip(starts.tolist(), ends.tolist()):
            burst_len = end - start
            if burst_len <= 0 or burst_len > max_burst_samples:
                continue

            left_start = max(0, start - context)
            right_end = min(n_samples, end + context)

            left_idx = np.arange(left_start, start, dtype=np.float64)
            right_idx = np.arange(end, right_end, dtype=np.float64)

            # 確保前後都有足夠未削波點供三次樣條內插
            left_idx = left_idx[~clipped[left_start:start]]
            right_idx = right_idx[~clipped[end:right_end]]
            if left_idx.size < 2 or right_idx.size < 2:
                continue

            anchor_x = np.concatenate((left_idx, right_idx))
            anchor_y = sig[anchor_x.astype(np.int64)].astype(np.float64)

            spline = CubicSpline(anchor_x, anchor_y, bc_type="natural")
            target_x = np.arange(start, end, dtype=np.float64)
            reconstructed = spline(target_x)

            # 保留原始削波方向，避免過度震盪並限制在合理峰值範圍
            sign_ref = float(np.sign(np.mean(sig[start:end])))
            if sign_ref > 0:
                reconstructed = np.maximum(reconstructed, threshold * 0.92)
            elif sign_ref < 0:
                reconstructed = np.minimum(reconstructed, -threshold * 0.92)
            reconstructed = np.clip(reconstructed, -1.35, 1.35)

            sig[start:end] = reconstructed.astype(np.float32)
            repaired_bursts += 1

        work[:, ch] = sig

    result = work[:, 0] if was_1d else work
    return result.astype(np.float32, copy=False), repaired_bursts


def fuse_asymmetric_wind_stereo(
    audio: Float32Array,
    sr: int,
    trigger_db: float = 4.0,
) -> tuple[Float32Array, float]:
    """雙麥非對稱側風避風融合。

    比較 25~200Hz 左右聲道風壓能量差（> trigger_db 時觸發）：
    - 500Hz 以下平滑融合複數頻譜（向背風側乾淨麥克風靠攏）
    - 500~1600Hz 僅以背風側幅度作為限幅上限，保留原始相位杜絕梳狀濾波失真
    """
    if audio.ndim != 2 or audio.shape[1] < 2 or audio.shape[0] < 1024:
        return audio.astype(np.float32, copy=True), 0.0

    n_samples = audio.shape[0]
    n_fft = 2048
    hop = 512
    win = np.hanning(n_fft).astype(np.float32)

    freqs, _, z_left = signal.stft(
        audio[:, 0], fs=sr, window=win, nperseg=n_fft, noverlap=n_fft - hop, boundary="zeros", padded=True
    )
    _, _, z_right = signal.stft(
        audio[:, 1], fs=sr, window=win, nperseg=n_fft, noverlap=n_fft - hop, boundary="zeros", padded=True
    )

    wind_band = (freqs >= 25.0) & (freqs <= 200.0)
    low_band = freqs < 500.0
    mid_band = (freqs >= 500.0) & (freqs <= 1600.0)

    eps = 1e-10
    p_left = np.mean(np.abs(z_left[wind_band, :]) ** 2, axis=0) + eps
    p_right = np.mean(np.abs(z_right[wind_band, :]) ** 2, axis=0) + eps
    diff_db = 10.0 * np.log10(p_left / p_right)

    active_mask = np.abs(diff_db) > trigger_db
    shield_pct = float(np.mean(active_mask) * 100.0)

    if not np.any(active_mask):
        return audio.astype(np.float32, copy=True), 0.0

    # 計算平滑時間權重，避免幀間切換產生突變
    # w_left_windy > 0 表示左側風較大（右側為背風側），反之亦然
    raw_strength = np.clip((np.abs(diff_db) - trigger_db) / 8.0, 0.0, 1.0)
    smooth_strength = ndimage.uniform_filter1d(raw_strength, size=5, mode="nearest")

    left_windy = diff_db > trigger_db
    right_windy = diff_db < -trigger_db

    z_out_l = z_left.copy()
    z_out_r = z_right.copy()

    # 500Hz 以下：向背風側平滑限幅與融合幅度，完全保留各自相位以杜絕梳狀濾波失真
    low_idx = np.flatnonzero(low_band)
    if low_idx.size > 0:
        mag_l_low = np.abs(z_left[low_idx, :])
        mag_r_low = np.abs(z_right[low_idx, :])
        phase_l_low = z_left[low_idx, :] / np.maximum(mag_l_low, eps)
        phase_r_low = z_right[low_idx, :] / np.maximum(mag_r_low, eps)

        alpha_l = (0.88 * smooth_strength * left_windy.astype(np.float64))[np.newaxis, :]
        alpha_r = (0.88 * smooth_strength * right_windy.astype(np.float64))[np.newaxis, :]

        new_mag_l_low = (1.0 - alpha_l) * mag_l_low + alpha_l * np.minimum(mag_l_low, mag_r_low * 1.05)
        new_mag_r_low = (1.0 - alpha_r) * mag_r_low + alpha_r * np.minimum(mag_r_low, mag_l_low * 1.05)

        z_out_l[low_idx, :] = new_mag_l_low * phase_l_low
        z_out_r[low_idx, :] = new_mag_r_low * phase_r_low

    # 220Hz 以下：輕柔 Mid-Side 側向非相干風噪衰減（真實風壓多位於 L-R 差值聲道）
    ms_idx = np.flatnonzero(freqs <= 220.0)
    if ms_idx.size > 0:
        mid = 0.5 * (z_out_l[ms_idx, :] + z_out_r[ms_idx, :])
        side = 0.5 * (z_out_l[ms_idx, :] - z_out_r[ms_idx, :])
        side_att = (1.0 - 0.65 * smooth_strength)[np.newaxis, :]
        side_clean = side * side_att
        z_out_l[ms_idx, :] = mid + side_clean
        z_out_r[ms_idx, :] = mid - side_clean

    # 500~1600Hz：僅以背風側幅度限幅，完全保留原聲道相位杜絕梳狀濾波
    mid_idx = np.flatnonzero(mid_band)
    if mid_idx.size > 0:
        mag_l = np.abs(z_left[mid_idx, :])
        mag_r = np.abs(z_right[mid_idx, :])
        phase_l = z_left[mid_idx, :] / np.maximum(mag_l, eps)
        phase_r = z_right[mid_idx, :] / np.maximum(mag_r, eps)

        cap_ratio = 1.12
        # 左側迎風時，左側幅度受限於右側幅度 * cap_ratio
        if np.any(left_windy):
            lw = left_windy
            capped_l = np.minimum(mag_l[:, lw], mag_r[:, lw] * cap_ratio)
            blend = smooth_strength[lw][np.newaxis, :]
            new_mag_l = (1.0 - blend) * mag_l[:, lw] + blend * capped_l
            z_out_l[np.ix_(mid_idx, lw)] = new_mag_l * phase_l[:, lw]

        # 右側迎風時，右側幅度受限於左側幅度 * cap_ratio
        if np.any(right_windy):
            rw = right_windy
            capped_r = np.minimum(mag_r[:, rw], mag_l[:, rw] * cap_ratio)
            blend = smooth_strength[rw][np.newaxis, :]
            new_mag_r = (1.0 - blend) * mag_r[:, rw] + blend * capped_r
            z_out_r[np.ix_(mid_idx, rw)] = new_mag_r * phase_r[:, rw]

    _, out_l = signal.istft(
        z_out_l, fs=sr, window=win, nperseg=n_fft, noverlap=n_fft - hop, boundary=True
    )
    _, out_r = signal.istft(
        z_out_r, fs=sr, window=win, nperseg=n_fft, noverlap=n_fft - hop, boundary=True
    )

    stacked = np.stack(
        (_match_length(out_l.astype(np.float32), n_samples), _match_length(out_r.astype(np.float32), n_samples)),
        axis=1,
    )
    return stacked.astype(np.float32, copy=False), round(shield_pct, 2)


def suppress_uncorrelated_stereo_wind(
    audio: Float32Array,
    sr: int,
    floor: float = 0.25,
    exponent: float = 1.45,
    cutoff_hz: float = 2400.0,
) -> Float32Array:
    """計算左右聲道短時平均 Magnitude-Squared Coherence，在 cutoff_hz 以下依相干度壓制隨機風噪。"""
    if audio.ndim != 2 or audio.shape[1] < 2 or audio.shape[0] < 1024:
        return audio.astype(np.float32, copy=True)

    n_samples = audio.shape[0]
    n_fft = 2048
    hop = 512
    win = np.hanning(n_fft).astype(np.float32)

    freqs, _, z_l = signal.stft(
        audio[:, 0], fs=sr, window=win, nperseg=n_fft, noverlap=n_fft - hop, boundary="zeros", padded=True
    )
    _, _, z_r = signal.stft(
        audio[:, 1], fs=sr, window=win, nperseg=n_fft, noverlap=n_fft - hop, boundary="zeros", padded=True
    )

    eps = 1e-12
    # 沿時間軸做 7-frame 短時平均以穩定估計 MSC，杜絕水波顫音
    s_ll = ndimage.uniform_filter1d(np.abs(z_l) ** 2, size=7, axis=1, mode="nearest")
    s_rr = ndimage.uniform_filter1d(np.abs(z_r) ** 2, size=7, axis=1, mode="nearest")
    s_lr = ndimage.uniform_filter1d(np.real(z_l * np.conj(z_r)), size=7, axis=1, mode="nearest") + 1j * ndimage.uniform_filter1d(
        np.imag(z_l * np.conj(z_r)), size=7, axis=1, mode="nearest"
    )

    msc = np.clip((np.abs(s_lr) ** 2) / (s_ll * s_rr + eps), 0.0, 1.0)
    raw_gain = floor + (1.0 - floor) * (msc ** exponent)

    # 在 0.75 * cutoff_hz 至 cutoff_hz 之間平滑過渡至 1.0（保留高頻空間感）
    trans_start = cutoff_hz * 0.75
    freq_weight = np.ones_like(freqs, dtype=np.float64)
    below = freqs <= trans_start
    trans = (freqs > trans_start) & (freqs <= cutoff_hz)
    above = freqs > cutoff_hz
    freq_weight[below] = 1.0
    if np.any(trans):
        freq_weight[trans] = 1.0 - (freqs[trans] - trans_start) / max(1.0, cutoff_hz - trans_start)
    freq_weight[above] = 0.0

    fw = freq_weight[:, np.newaxis]
    final_gain = (1.0 - fw) * 1.0 + fw * raw_gain
    # 雙軸平滑防止低頻音樂噪聲
    final_gain = ndimage.uniform_filter(final_gain, size=(3, 5), mode="nearest").astype(np.float32)

    _, out_l = signal.istft(
        z_l * final_gain, fs=sr, window=win, nperseg=n_fft, noverlap=n_fft - hop, boundary=True
    )
    _, out_r = signal.istft(
        z_r * final_gain, fs=sr, window=win, nperseg=n_fft, noverlap=n_fft - hop, boundary=True
    )

    stacked = np.stack(
        (_match_length(out_l.astype(np.float32), n_samples), _match_length(out_r.astype(np.float32), n_samples)),
        axis=1,
    )
    return stacked.astype(np.float32, copy=False)


def protect_engine_harmonics(
    raw_audio: Float32Array,
    denoised_audio: Float32Array,
    sr: int,
    strength: float = 0.72,
) -> tuple[Float32Array, float]:
    """以 2048-point STFT 沿頻率軸做 15-bin median_filter 估計寬頻風噪基底，在 75~4800Hz 補回被過度壓低的引擎諧波。"""
    if raw_audio.size == 0 or strength <= 0.0:
        return denoised_audio.astype(np.float32, copy=True), 0.0

    raw_2d, was_1d = _ensure_2d(raw_audio.astype(np.float32, copy=False))
    den_2d, _ = _ensure_2d(denoised_audio.astype(np.float32, copy=False))
    n_samples, n_channels = raw_2d.shape
    if n_samples < 1024:
        res = den_2d[:, 0] if was_1d else den_2d
        return res.astype(np.float32, copy=True), 0.0

    n_fft = 2048
    hop = 512
    win = np.hanning(n_fft).astype(np.float32)
    eps = 1e-10
    protected_ratios: list[float] = []
    out_channels: list[Float32Array] = []

    for ch in range(n_channels):
        freqs, _, z_raw = signal.stft(
            raw_2d[:, ch], fs=sr, window=win, nperseg=n_fft, noverlap=n_fft - hop, boundary="zeros", padded=True
        )
        _, _, z_den = signal.stft(
            den_2d[:, ch], fs=sr, window=win, nperseg=n_fft, noverlap=n_fft - hop, boundary="zeros", padded=True
        )

        mag_raw = np.abs(z_raw)
        mag_den = np.abs(z_den)
        # 沿頻率軸做 15-bin 中位數濾波估計寬頻風噪基底
        noise_floor = ndimage.median_filter(mag_raw, size=(15, 1), mode="nearest")

        engine_band = (freqs >= 115.0) & (freqs <= 4800.0)
        band_idx = np.flatnonzero(engine_band)
        z_out = z_den.copy()

        if band_idx.size > 0:
            raw_band = mag_raw[band_idx, :]
            den_band = mag_den[band_idx, :]
            floor_band = noise_floor[band_idx, :]

            prev_bin = np.roll(mag_raw, 1, axis=0)[band_idx, :]
            next_bin = np.roll(mag_raw, -1, axis=0)[band_idx, :]
            local_avg = 0.5 * (prev_bin + next_bin)

            # 諧波尖峰判定：顯著高於寬頻風噪基底（> 2.1 倍）、為局部頻率尖峰且高於極小底噪門檻
            harmonic_mask = (raw_band > floor_band * 2.1) & (raw_band > local_avg * 1.02) & (raw_band > 1e-4)
            # 突出能量（扣除基底後仍屬諧波主體）
            prominence = np.maximum(0.0, raw_band - floor_band * 0.65)
            target_mag = np.maximum(den_band, prominence)
            blended_mag = den_band + strength * np.maximum(0.0, target_mag - den_band) * harmonic_mask

            phase_den = z_den[band_idx, :] / np.maximum(den_band, eps)
            z_out[band_idx, :] = blended_mag * phase_den

            total_harm = int(np.sum(harmonic_mask))
            if total_harm > 0:
                restored_count = int(np.sum(harmonic_mask & (blended_mag > den_band * 1.02)))
                protected_ratios.append((restored_count / total_harm) * 100.0)

        _, rec = signal.istft(
            z_out, fs=sr, window=win, nperseg=n_fft, noverlap=n_fft - hop, boundary=True
        )
        out_channels.append(_match_length(rec.astype(np.float32), n_samples))

    merged = out_channels[0] if was_1d else np.stack(out_channels, axis=1)
    avg_pct = float(np.mean(protected_ratios)) if protected_ratios else 0.0
    return merged.astype(np.float32, copy=False), round(min(100.0, avg_pct), 2)


def _design_k_weighting_filters(sr: int) -> tuple[Float64Array, Float64Array, Float64Array, Float64Array]:
    """依 ITU-R BS.1770-4（支援常見取樣率與雙線性變換通用係數）建立 K-Weighting 雙二階濾波器。"""
    # Stage 1: High-shelf pre-filter (+4 dB @ ~1681.97 Hz)
    f0 = 1681.974450955533
    g_db = 3.999843853973347
    q1 = 0.7071752369554196
    k1 = math.tan(math.pi * f0 / sr)
    vh = 10.0 ** (g_db / 20.0)
    vb = vh ** 0.4996667741545416
    a0_1 = 1.0 + k1 / q1 + k1 * k1
    b1 = np.array(
        [
            (vh + vb * k1 / q1 + k1 * k1) / a0_1,
            2.0 * (k1 * k1 - vh) / a0_1,
            (vh - vb * k1 / q1 + k1 * k1) / a0_1,
        ],
        dtype=np.float64,
    )
    a1 = np.array(
        [
            1.0,
            2.0 * (k1 * k1 - 1.0) / a0_1,
            (1.0 - k1 / q1 + k1 * k1) / a0_1,
        ],
        dtype=np.float64,
    )

    # Stage 2: High-pass RLB weighting (~38.135 Hz)
    f2 = 38.13547087602444
    q2 = 0.5003270373238773
    k2 = math.tan(math.pi * f2 / sr)
    a0_2 = 1.0 + k2 / q2 + k2 * k2
    b2 = np.array([1.0, -2.0, 1.0], dtype=np.float64) / a0_2
    a2 = np.array(
        [
            1.0,
            2.0 * (k2 * k2 - 1.0) / a0_2,
            (1.0 - k2 / q2 + k2 * k2) / a0_2,
        ],
        dtype=np.float64,
    )
    return b1, a1, b2, a2


@dataclass(slots=True)
class StreamingTruePeakLufsMeter:
    """常數記憶體串流版 ITU-R BS.1770-4 K-Weighting 雙閘門響度與 4x 超取樣真實峰值量測器。"""

    sample_rate: int
    channels: int = 2
    _b1: Float64Array = field(init=False)
    _a1: Float64Array = field(init=False)
    _b2: Float64Array = field(init=False)
    _a2: Float64Array = field(init=False)
    _zi1: list[Float64Array] = field(init=False, default_factory=list)
    _zi2: list[Float64Array] = field(init=False, default_factory=list)
    _step_samples: int = field(init=False)
    _step_energies: list[float] = field(init=False, default_factory=list)
    _pending_sq: list[Float64Array] = field(init=False, default_factory=list)
    _pending_len: int = field(init=False, default=0)
    _max_sample_peak: float = field(init=False, default=0.0)
    _max_true_peak: float = field(init=False, default=0.0)

    def __post_init__(self) -> None:
        self._b1, self._a1, self._b2, self._a2 = _design_k_weighting_filters(self.sample_rate)
        zi1_base = signal.lfilter_zi(self._b1, self._a1) * 0.0
        zi2_base = signal.lfilter_zi(self._b2, self._a2) * 0.0
        self._zi1 = [zi1_base.copy() for _ in range(self.channels)]
        self._zi2 = [zi2_base.copy() for _ in range(self.channels)]
        # 100ms 步進（400ms 視窗 = 4 個 100ms 子區塊）
        self._step_samples = max(1, int(round(self.sample_rate * 0.1)))

    def process_chunk(self, audio: Float32Array) -> None:
        """串流輸入一段音訊，更新跨段濾波狀態、100ms 子區塊能量與 4x 超取樣真實峰值。"""
        if audio.size == 0:
            return
        work, _ = _ensure_2d(audio.astype(np.float32, copy=False))
        n_samples, n_ch = work.shape
        if n_ch != self.channels:
            # 若聲道數不符，調整或截斷至初始化聲道數
            if n_ch < self.channels:
                work = np.repeat(work[:, :1], self.channels, axis=1)
            else:
                work = work[:, : self.channels]

        # 1. 4x 真實峰值（對高振幅區塊執行 4x resample_poly 超取樣）
        abs_work = np.abs(work)
        chunk_peak = float(np.max(abs_work))
        self._max_sample_peak = max(self._max_sample_peak, chunk_peak)

        if chunk_peak > 0.0:
            # 僅針對高振幅區段（>= 0.35 * chunk_peak 或 >= 0.25）切片進行 4x 超取樣，兼顧精度與速度
            gate = max(0.25, chunk_peak * 0.35)
            hot_rows = np.flatnonzero(np.max(abs_work, axis=1) >= gate)
            if hot_rows.size > 0:
                # 將相近熱區合併成視窗（前後各補 24 取樣給多相濾波器穩定）
                pad = 24
                block_start = max(0, int(hot_rows[0]) - pad)
                block_end = min(n_samples, int(hot_rows[-1]) + pad + 1)
                if block_end - block_start <= 65536:
                    sub = work[block_start:block_end, :]
                    up = signal.resample_poly(sub.astype(np.float64), up=4, down=1, axis=0)
                    self._max_true_peak = max(self._max_true_peak, float(np.max(np.abs(up))))
                else:
                    # 若整段都很高，分塊 32768 取樣進行 4x 超取樣維持常數記憶體
                    for s in range(0, n_samples, 32768):
                        e = min(n_samples, s + 32768)
                        sub = work[s:e, :]
                        if float(np.max(np.abs(sub))) >= gate:
                            up = signal.resample_poly(sub.astype(np.float64), up=4, down=1, axis=0)
                            self._max_true_peak = max(self._max_true_peak, float(np.max(np.abs(up))))

        # 2. K-Weighting 濾波（保留跨段 zi）
        total_sq = np.zeros(n_samples, dtype=np.float64)
        for ch in range(self.channels):
            y1, self._zi1[ch] = signal.lfilter(self._b1, self._a1, work[:, ch].astype(np.float64), zi=self._zi1[ch])
            y2, self._zi2[ch] = signal.lfilter(self._b2, self._a2, y1, zi=self._zi2[ch])
            total_sq += y2 * y2

        self._pending_sq.append(total_sq)
        self._pending_len += n_samples

        if self._pending_len >= self._step_samples:
            combined = np.concatenate(self._pending_sq)
            n_full = combined.size // self._step_samples
            usable = combined[: n_full * self._step_samples].reshape(n_full, self._step_samples)
            step_means = np.mean(usable, axis=1)
            self._step_energies.extend(step_means.tolist())

            rem = combined[n_full * self._step_samples :]
            self._pending_sq = [rem] if rem.size > 0 else []
            self._pending_len = int(rem.size)

    def finalize(self) -> tuple[float, float]:
        """計算雙閘門整合響度 (LUFS) 與真實峰值 (dBTP)。"""
        true_peak = max(self._max_true_peak, self._max_sample_peak)
        true_peak_dbtp = 20.0 * math.log10(max(true_peak, 1e-12))

        n_steps = len(self._step_energies)
        if n_steps < 4:
            # 音訊極短（< 400ms），以現有總均方能量估算
            if self._step_energies:
                mean_e = float(np.mean(self._step_energies))
            elif self._pending_sq:
                rem = np.concatenate(self._pending_sq)
                mean_e = float(np.mean(rem)) if rem.size > 0 else 0.0
            else:
                mean_e = 0.0
            lufs = -0.691 + 10.0 * math.log10(max(mean_e, 1e-12))
            return round(lufs, 2), round(true_peak_dbtp, 2)

        steps_arr = np.asarray(self._step_energies, dtype=np.float64)
        # 400ms 滑動視窗 = 4 個連續 100ms 子區塊平均
        block_energies = (
            steps_arr[:-3] + steps_arr[1:-2] + steps_arr[2:-1] + steps_arr[3:]
        ) / 4.0
        block_lufs = -0.691 + 10.0 * np.log10(np.maximum(block_energies, 1e-12))

        # 第一道絕對閘門：-70 LUFS
        abs_valid = block_lufs > -70.0
        if not np.any(abs_valid):
            return -70.0, round(true_peak_dbtp, 2)

        gamma_a = -0.691 + 10.0 * math.log10(max(float(np.mean(block_energies[abs_valid])), 1e-12))
        # 第二道相對閘門：gamma_a - 10 LU
        rel_valid = abs_valid & (block_lufs > (gamma_a - 10.0))
        if not np.any(rel_valid):
            return round(gamma_a, 2), round(true_peak_dbtp, 2)

        integrated = -0.691 + 10.0 * math.log10(max(float(np.mean(block_energies[rel_valid])), 1e-12))
        return round(integrated, 2), round(true_peak_dbtp, 2)


def compute_log_spectrogram_grid(
    audio: Float32Array,
    sr: int,
    n_freq_bins: int = 96,
    n_time_cols: int = 240,
    f_min: float = 30.0,
    f_max: float = 12000.0,
) -> Float32Array:
    """輸出 30Hz~12kHz 對數頻率刻度熱力圖矩陣 (n_freq_bins, n_time_cols)，單位為 dBFS。"""
    if audio.size == 0:
        return np.full((n_freq_bins, n_time_cols), -90.0, dtype=np.float32)

    mono = np.mean(audio, axis=1) if audio.ndim == 2 else audio
    mono = mono.astype(np.float32, copy=False)
    if mono.size < 256:
        return np.full((n_freq_bins, n_time_cols), -90.0, dtype=np.float32)

    n_fft = 2048
    hop = max(128, mono.size // max(1, n_time_cols))
    win = np.hanning(n_fft).astype(np.float32)
    freqs, _, z = signal.stft(
        mono, fs=sr, window=win, nperseg=n_fft, noverlap=max(0, n_fft - hop), boundary="zeros", padded=True
    )
    mag_db = 20.0 * np.log10(np.maximum(np.abs(z) / (n_fft * 0.5), 1e-5))

    # 對數頻率重採樣（30Hz ~ 12kHz）
    nyq_safe_max = min(f_max, sr * 0.48)
    log_freqs = np.geomspace(max(20.0, f_min), max(f_min + 10.0, nyq_safe_max), n_freq_bins)
    grid_freq = np.empty((n_freq_bins, mag_db.shape[1]), dtype=np.float32)
    for col in range(mag_db.shape[1]):
        grid_freq[:, col] = np.interp(log_freqs, freqs, mag_db[:, col]).astype(np.float32)

    # 時間軸重採樣至固定 n_time_cols
    if grid_freq.shape[1] == n_time_cols:
        return np.clip(grid_freq, -90.0, 0.0)

    src_x = np.linspace(0.0, 1.0, grid_freq.shape[1])
    dst_x = np.linspace(0.0, 1.0, n_time_cols)
    grid_out = np.empty((n_freq_bins, n_time_cols), dtype=np.float32)
    for row in range(n_freq_bins):
        grid_out[row, :] = np.interp(dst_x, src_x, grid_freq[row, :]).astype(np.float32)

    return np.clip(grid_out, -90.0, 0.0)


def dynamic_wind_highpass(
    audio: Float32Array,
    sr: int,
    base_hp_hz: float = 70.0,
    gust_hp_hz: float = 195.0,
    strength: float = 0.72,
) -> Float32Array:
    """時域零相位動態追蹤風壓高通濾波器（無 STFT 振鈴與水波音）。

    平時維持溫暖的 base_hp_hz；當偵測到 15~120Hz 風壓突波明顯高於 220~2400Hz 主體訊號時，
    於時域平滑交叉淡變至陡峭的 gust_hp_hz，徹底消除低頻轟隆風聲。
    """
    if audio.size == 0:
        return audio.astype(np.float32, copy=True)

    work, was_1d = _ensure_2d(audio.astype(np.float32, copy=True))
    n_samples, n_channels = work.shape
    if n_samples < 64:
        return work[:, 0] if was_1d else work

    safe_base = min(max(20.0, float(base_hp_hz)), sr * 0.4)
    safe_gust = min(max(safe_base + 20.0, float(gust_hp_hz)), sr * 0.42)

    sos_base = signal.butter(4, safe_base, btype="highpass", fs=sr, output="sos")
    base_sig = np.empty_like(work, dtype=np.float32)
    for ch in range(n_channels):
        base_sig[:, ch] = signal.sosfiltfilt(sos_base, work[:, ch]).astype(np.float32)

    if strength <= 0.05 or n_samples < int(sr * 0.1):
        return base_sig[:, 0] if was_1d else base_sig

    sos_gust = signal.butter(4, safe_gust, btype="highpass", fs=sr, output="sos")
    gust_sig = np.empty_like(work, dtype=np.float32)
    for ch in range(n_channels):
        gust_sig[:, ch] = signal.sosfiltfilt(sos_gust, base_sig[:, ch]).astype(np.float32)

    # 偵測 15~125Hz 風壓與 220~2400Hz 主體能量包絡（20ms 視窗）
    mono = np.mean(work, axis=1).astype(np.float64)
    sos_wind = signal.butter(2, [15.0, min(125.0, sr * 0.4)], btype="bandpass", fs=sr, output="sos")
    sos_body = signal.butter(2, [220.0, min(2400.0, sr * 0.4)], btype="bandpass", fs=sr, output="sos")
    e_wind_sq = signal.sosfiltfilt(sos_wind, mono) ** 2
    e_body_sq = signal.sosfiltfilt(sos_body, mono) ** 2

    hop = max(64, int(round(0.020 * sr)))
    n_frames = max(1, math.ceil(n_samples / hop))
    pad_len = n_frames * hop - n_samples
    if pad_len > 0:
        e_wind_sq = np.pad(e_wind_sq, (0, pad_len), mode="edge")
        e_body_sq = np.pad(e_body_sq, (0, pad_len), mode="edge")

    wind_rms = np.sqrt(np.mean(e_wind_sq.reshape(n_frames, hop), axis=1) + 1e-12)
    body_rms = np.sqrt(np.mean(e_body_sq.reshape(n_frames, hop), axis=1) + 1e-12)

    # 只要 15~125Hz 明顯強過主體或風壓達到絕對門檻，即平順推升動態高通權重
    ratio = wind_rms / (body_rms * 0.85 + 1e-5)
    raw_gust = np.clip((ratio - 0.75) * (0.95 * strength), 0.0, 1.0)
    # 絕對靜音微風保護：極小訊號不亂切
    raw_gust *= np.clip((wind_rms - 0.002) / 0.012, 0.0, 1.0)

    # 快攻（20ms）慢釋（180ms）包絡平滑，絕無突兀切換音
    alpha_atk = math.exp(-0.020 / 0.020)
    alpha_rel = math.exp(-0.020 / 0.180)
    env = np.empty(n_frames, dtype=np.float64)
    cur = float(raw_gust[0])
    env[0] = cur
    for i in range(1, n_frames):
        tgt = float(raw_gust[i])
        if tgt > cur:
            cur = alpha_atk * cur + (1.0 - alpha_atk) * tgt
        else:
            cur = alpha_rel * cur + (1.0 - alpha_rel) * tgt
        env[i] = cur

    centers = (np.arange(n_frames, dtype=np.float64) + 0.5) * hop
    sample_idx = np.arange(n_samples, dtype=np.float64)
    w_gust = np.interp(sample_idx, centers, env).astype(np.float32)[:, np.newaxis]

    out = ((1.0 - w_gust) * base_sig + w_gust * gust_sig).astype(np.float32)
    return out[:, 0] if was_1d else out


def adaptive_wiener_wind_denoise(
    audio: Float32Array,
    sr: int,
    highpass_hz: float = 65.0,
    suppression_strength: float = 0.72,
) -> Float32Array:
    """旗艦級雙麥互譜陣風追蹤 + MCRA 噪聲基底估計 + Decision-Directed Ephraim-Malah MMSE-LSA 降風噪。

    核心技術優勢：
    1. 時域零相位動態風壓高通（無 STFT 振鈴，徹底消除 20~200Hz 低頻轟隆與水波音）。
    2. 雙麥互譜非相干風噪瞬時估計：瞬間捕捉突發陣風，無須等待統計門檻。
    3. MCRA + Decision-Directed SNR + Ephraim-Malah MMSE-LSA + 2D 增益平滑：徹底消除音樂噪聲。
    4. 2200Hz 以上 100% 保留原始高頻瞬態與人聲／排氣清脆度，絕不悶音模糊。
    """
    if audio.size == 0:
        return audio.astype(np.float32, copy=True)

    strength = min(0.95, max(0.10, float(suppression_strength)))
    gust_hp = min(230.0, max(125.0, float(highpass_hz) + 95.0 + 40.0 * strength))
    work_in = dynamic_wind_highpass(
        audio, sr=sr, base_hp_hz=highpass_hz, gust_hp_hz=gust_hp, strength=strength
    )
    work, was_1d = _ensure_2d(work_in)
    n_samples, n_channels = work.shape

    if n_samples < 2048 or float(np.max(np.abs(work))) <= 1e-6:
        return work[:, 0] if was_1d else work

    n_fft = 2048
    hop = 512
    win = np.hanning(n_fft).astype(np.float32)
    eps = 1e-12

    stft_list: list[NDArray[np.complex64]] = []
    freqs: Float64Array = np.zeros(0, dtype=np.float64)
    for ch in range(n_channels):
        f_arr, _, z = signal.stft(
            work[:, ch],
            fs=sr,
            window=win,
            nperseg=n_fft,
            noverlap=n_fft - hop,
            boundary="zeros",
            padded=True,
        )
        freqs = f_arr.astype(np.float64)
        stft_list.append(z.astype(np.complex64))

    n_freq, n_frames = stft_list[0].shape

    # 頻帶權重：800Hz 以下 100% 作用，800~2200Hz 平滑餘弦過渡，2200Hz 以上 0% 減損（保留絕對通透）
    band_weight = np.ones(n_freq, dtype=np.float64)
    trans_mask = (freqs > 800.0) & (freqs <= 2200.0)
    if np.any(trans_mask):
        t_norm = (freqs[trans_mask] - 800.0) / 1400.0
        band_weight[trans_mask] = 0.5 * (1.0 + np.cos(math.pi * t_norm))
    band_weight[freqs > 2200.0] = 0.0
    active_bins = np.flatnonzero(band_weight > 0.001)

    # 若為立體聲，計算雙麥互譜非相干風噪能量 Phi_WW（專抓突發陣風）
    uncorr_wind_psd: Float64Array | None = None
    if n_channels >= 2:
        z_l = stft_list[0]
        z_r = stft_list[1]
        p_l = np.abs(z_l) ** 2
        p_r = np.abs(z_r) ** 2
        cross_re = np.abs(np.real(z_l * np.conj(z_r)))
        avg_p = 0.5 * (p_l + p_r)
        # 相干語音/車聲會使 cross_re 接近 avg_p；隨機風噪則使 cross_re 遠小於 avg_p
        raw_uncorr = np.maximum(0.0, avg_p - cross_re)
        uncorr_wind_psd = ndimage.uniform_filter1d(raw_uncorr, size=5, axis=1, mode="nearest")

    # MCRA + Decision-Directed Ephraim-Malah MMSE-LSA 參數
    min_win_frames = max(5, int(round(1.2 * sr / hop)))
    alpha_s = 0.82
    alpha_d = 0.88
    alpha_dd = 0.96
    # 增益底限確保極致自然、絕不產生空洞抽吸感
    gain_floor = 0.24 - 0.14 * strength  # ~0.11 ~ 0.23
    xi_min = 0.05

    out_channels: list[Float32Array] = []
    for ch in range(n_channels):
        z = stft_list[ch]
        y_pow = (np.abs(z) ** 2).astype(np.float64)

        # 1. 頻域 3-bin 平滑 + 時域遞迴平滑求 S(t, f)
        y_freq_smooth = ndimage.uniform_filter1d(y_pow[active_bins, :], size=3, axis=0, mode="nearest")
        s_smooth = np.empty_like(y_freq_smooth)
        s_cur = y_freq_smooth[:, 0].copy()
        s_smooth[:, 0] = s_cur
        for t_idx in range(1, n_frames):
            s_cur = alpha_s * s_cur + (1.0 - alpha_s) * y_freq_smooth[:, t_idx]
            s_smooth[:, t_idx] = s_cur

        # 2. MCRA 滑動最小值追蹤 + 語音／引擎出現機率 p(t, f)
        s_min = ndimage.minimum_filter1d(s_smooth, size=min_win_frames, axis=1, mode="nearest")
        sr_ratio = s_smooth / (s_min + eps)
        # 軟機率映射：比值 > 2.2 視為有引擎／人聲存在
        presence_prob = 1.0 / (1.0 + np.exp(-2.2 * (sr_ratio - 2.2)))

        # 3. 適應性噪聲功率譜估計 lambda_d(t, f)
        lambda_d = np.empty_like(y_freq_smooth)
        lam_cur = y_pow[active_bins, 0].copy()
        lambda_d[:, 0] = lam_cur
        for t_idx in range(1, n_frames):
            a_eff = alpha_d + (1.0 - alpha_d) * presence_prob[:, t_idx]
            lam_cur = a_eff * lam_cur + (1.0 - a_eff) * y_pow[active_bins, t_idx]
            lambda_d[:, t_idx] = lam_cur

        # 融合雙麥互譜非相干陣風估計（950Hz 以下權重高，快速鎖定突發側風／迎風）
        if uncorr_wind_psd is not None:
            low_f = freqs[active_bins] <= 950.0
            if np.any(low_f):
                w_uncorr = (0.65 * strength) * low_f.astype(np.float64)[:, np.newaxis]
                lambda_d = np.maximum(
                    lambda_d,
                    (1.0 - w_uncorr) * lambda_d + w_uncorr * uncorr_wind_psd[active_bins, :] * 1.45,
                )

        # 4. Decision-Directed 先驗 SNR + Ephraim-Malah MMSE-LSA 增益
        gain_active = np.ones_like(y_freq_smooth)
        prev_gain = np.ones(active_bins.size, dtype=np.float64)
        for t_idx in range(n_frames):
            lam_t = np.maximum(lambda_d[:, t_idx], eps)
            gamma_t = np.minimum(40.0, y_pow[active_bins, t_idx] / lam_t)

            if t_idx == 0:
                xi_t = np.maximum(xi_min, (1.0 - alpha_dd) * np.maximum(gamma_t - 1.0, 0.0))
            else:
                prev_clean_snr = (prev_gain * prev_gain) * np.minimum(
                    40.0, y_pow[active_bins, t_idx - 1] / np.maximum(lambda_d[:, t_idx - 1], eps)
                )
                xi_t = alpha_dd * prev_clean_snr + (1.0 - alpha_dd) * np.maximum(gamma_t - 1.0, 0.0)
                xi_t = np.maximum(xi_min, xi_t)

            v_t = np.clip((xi_t / (1.0 + xi_t)) * gamma_t, 1e-4, 35.0)
            g_lsa = (xi_t / (1.0 + xi_t)) * np.exp(0.5 * special.exp1(v_t))
            g_clamped = np.clip(g_lsa, gain_floor, 1.0)
            gain_active[:, t_idx] = g_clamped
            prev_gain = g_clamped

        # 2D 時頻域增益平滑（徹底杜絕低頻水聲／抽吸感）
        gain_active = ndimage.uniform_filter(gain_active, size=(3, 5), mode="nearest")
        full_gain = np.ones((n_freq, n_frames), dtype=np.float64)
        bw_col = band_weight[active_bins, np.newaxis]
        full_gain[active_bins, :] = (1.0 - bw_col) * 1.0 + bw_col * gain_active

        z_clean = z * full_gain.astype(np.float32)
        _, rec = signal.istft(
            z_clean,
            fs=sr,
            window=win,
            nperseg=n_fft,
            noverlap=n_fft - hop,
            boundary=True,
        )
        out_channels.append(_match_length(rec.astype(np.float32), n_samples))

    merged = out_channels[0] if was_1d else np.stack(out_channels, axis=1)
    return np.nan_to_num(merged, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32, copy=False)

