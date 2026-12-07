from __future__ import annotations

import math
import os
import threading
from pathlib import Path
from typing import Callable

import numpy as np
import soundfile as sf
from numpy.typing import NDArray
from scipy import signal

from domain.models import AcousticReport, ProcessConfig
from engine.backends import WindBackend, create_wind_backend
from engine.dsp_pro import (
    StreamingTruePeakLufsMeter,
    declip_audio_with_stats,
    fuse_asymmetric_wind_stereo,
    protect_engine_harmonics,
    suppress_uncorrelated_stereo_wind,
)
from engine.dsp_rack import CommercialDspRack

Float32Array = NDArray[np.float32]
ProgressCallback = Callable[[float, str], None]


class ProcessingCancelledError(Exception):
    """使用者主動中斷處理管線時拋出的例外。"""


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ProcessingCancelledError("使用者已取消處理")


def _compute_spectral_flatness(audio: Float32Array, sr: int) -> float:
    """計算低中頻段 (30~1500Hz) 頻譜平坦度 (0.0~1.0)，越接近 1 代表寬頻風噪越多。"""
    if audio.size < 512:
        return 0.5
    mono = np.mean(audio, axis=1) if audio.ndim == 2 else audio
    n_fft = min(2048, mono.shape[0])
    if n_fft < 256:
        return 0.5
    freqs, psd = signal.welch(mono, fs=sr, nperseg=n_fft)
    band = (freqs >= 30.0) & (freqs <= 1500.0)
    vals = np.maximum(psd[band], 1e-12)
    if vals.size == 0:
        return 0.5
    geo_mean = float(np.exp(np.mean(np.log(vals))))
    arith_mean = float(np.mean(vals))
    if arith_mean <= 1e-12:
        return 0.0
    return float(min(1.0, max(0.0, geo_mean / arith_mean)))


def _measure_low_band_ratio_db(audio: Float32Array, sr: int) -> float:
    """測量 25~120Hz 殘餘低頻能量相對於 200~2000Hz 的 dB 差值。"""
    if audio.size < 512:
        return -10.0
    mono = np.mean(audio, axis=1) if audio.ndim == 2 else audio
    n_fft = min(2048, mono.shape[0])
    freqs, psd = signal.welch(mono, fs=sr, nperseg=n_fft)
    low_band = (freqs >= 25.0) & (freqs <= 120.0)
    mid_band = (freqs >= 200.0) & (freqs <= 2000.0)
    e_low = float(np.mean(psd[low_band])) if np.any(low_band) else 1e-12
    e_mid = float(np.mean(psd[mid_band])) if np.any(mid_band) else 1e-12
    return 10.0 * math.log10(max(e_low, 1e-12) / max(e_mid, 1e-12))


def _measure_wind_band_rms_db(audio: Float32Array, sr: int) -> float:
    """測量 20~115Hz 低頻風壓主頻帶均方根能量 (dBFS)。"""
    if audio.size < 256:
        return -90.0
    mono = np.mean(audio, axis=1) if audio.ndim == 2 else audio
    sos = signal.butter(2, [20.0, min(115.0, sr * 0.45)], btype="bandpass", fs=sr, output="sos")
    filtered = signal.sosfilt(sos, mono.astype(np.float64))
    rms = float(np.sqrt(np.mean(filtered * filtered) + 1e-12))
    return 20.0 * math.log10(max(rms, 1e-9))


def _build_dsp_rack(config: ProcessConfig, sr: int, adaptive_hp_hz: float) -> CommercialDspRack:
    """組裝純 BSD 授權 NumPy / SciPy CommercialDspRack 車輛聲浪重塑機櫃。"""
    return CommercialDspRack(
        sample_rate=sr,
        highpass_hz=adaptive_hp_hz,
        low_shelf_hz=config.low_shelf_hz,
        low_shelf_db=config.low_shelf_db,
        mid_peak_hz=config.mid_peak_hz,
        mid_peak_db=config.mid_peak_db,
        mid_peak_q=config.mid_peak_q,
        high_shelf_hz=config.high_shelf_hz,
        high_shelf_db=config.high_shelf_db,
        drive_db=config.drive_db,
        compressor_threshold_db=config.compressor_threshold_db,
        compressor_ratio=config.compressor_ratio,
        attack_ms=8.0,
        release_ms=95.0,
        limiter_threshold_db=config.limiter_threshold_db,
        limiter_release_ms=60.0,
    )


def _compute_ai_speech_mask(ai_audio: Float32Array, sr: int) -> Float32Array:
    """依據 AI 降噪輸出能量計算 20ms 平滑語音活躍度遮罩 (0.0~1.0)。

    有人聲時權重趨近 1.0（採用 48kHz AI 純淨人聲）；
    無人聲（車聲／環境音／騎乘）時平滑回退至 Clean Pro DSP，避免語音 AI 把環境聲抹除至 -88dB。
    """
    n_samples = ai_audio.shape[0]
    if n_samples == 0:
        return np.zeros(0, dtype=np.float32)

    mono = np.mean(ai_audio, axis=1) if ai_audio.ndim == 2 else ai_audio
    hop = max(64, int(round(0.020 * sr)))
    n_frames = max(1, math.ceil(n_samples / hop))
    pad_len = n_frames * hop - n_samples
    sq = mono.astype(np.float64) ** 2
    if pad_len > 0:
        sq = np.pad(sq, (0, pad_len), mode="edge")
    rms = np.sqrt(np.mean(sq.reshape(n_frames, hop), axis=1) + 1e-12)

    # -44 dBFS (~0.0063) 起平滑啟動，-28 dBFS (~0.04) 達全權重 1.0
    raw_mask = np.clip((rms - 0.006) / 0.025, 0.0, 1.0)
    alpha_atk = math.exp(-0.020 / 0.020)
    alpha_rel = math.exp(-0.020 / 0.220)
    env = np.empty(n_frames, dtype=np.float64)
    cur = float(raw_mask[0])
    env[0] = cur
    for i in range(1, n_frames):
        tgt = float(raw_mask[i])
        if tgt > cur:
            cur = alpha_atk * cur + (1.0 - alpha_atk) * tgt
        else:
            cur = alpha_rel * cur + (1.0 - alpha_rel) * tgt
        env[i] = cur

    centers = (np.arange(n_frames, dtype=np.float64) + 0.5) * hop
    sample_idx = np.arange(n_samples, dtype=np.float64)
    return np.interp(sample_idx, centers, env).astype(np.float32)


class CommercialAudioPipeline:
    """七階段常數記憶體串流聲學處理管線（60s 核心段 + 2s 緩衝 + 150ms Overlap-Save）。"""

    CORE_SECONDS: float = 60.0
    PAD_SECONDS: float = 2.0
    XFADE_SECONDS: float = 0.150
    PASS2_CHUNK_SECONDS: float = 10.0

    def __init__(self, backend: WindBackend | None = None, allow_ai: bool = True) -> None:
        self._backend: WindBackend = backend or create_wind_backend(allow_ai=allow_ai)

    @property
    def backend_name(self) -> str:
        """取得目前使用中的降風噪後端名稱。"""
        return self._backend.name

    def _process_segment(
        self,
        segment: Float32Array,
        sr: int,
        config: ProcessConfig,
        cancel_event: threading.Event | None,
    ) -> tuple[Float32Array, int, float, float]:
        """對單一緩衝片段執行七階段處理（階段 1~6），回傳 (處理後音訊, 削波修復數, 避風融合%, 諧波保護%)。"""
        _check_cancel(cancel_event)

        # 階段 1：短時削波修復
        stage1, declipped_count = declip_audio_with_stats(segment, threshold=0.985, max_burst_samples=56)
        _check_cancel(cancel_event)

        # 階段 2：雙麥非對稱側風避風融合（保留各自相位 + M/S 低頻側風衰減）
        stage2, shield_pct = fuse_asymmetric_wind_stereo(
            stage1, sr=sr, trigger_db=config.asymmetric_trigger_db
        )
        _check_cancel(cancel_event)

        # 階段 3：立體聲相干抑風（僅作用於風噪主頻帶）
        stage3 = suppress_uncorrelated_stereo_wind(
            stage2,
            sr=sr,
            floor=config.coherence_floor,
            exponent=config.coherence_exponent,
            cutoff_hz=config.coherence_cutoff_hz,
        )
        _check_cancel(cancel_event)

        # 階段 4：雙路徑融合降風噪（語音由 48kHz AI 精修；非語音／車聲／環境由零振鈴 Pro DSP 處理）
        from engine.backends import SpectralWindBackend

        dsp_denoised = SpectralWindBackend().denoise(
            stage3,
            sr=sr,
            highpass_hz=config.highpass_hz,
            prop_decrease=config.denoise_prop_decrease,
        )
        _check_cancel(cancel_event)

        speech_mask: Float32Array | None = None
        if self._backend.is_ai and config.preset != "exhaust":
            ai_denoised = self._backend.denoise(
                stage2,
                sr=sr,
                highpass_hz=max(75.0, config.highpass_hz),
                prop_decrease=config.denoise_prop_decrease,
            )
            speech_mask = _compute_ai_speech_mask(ai_denoised, sr=sr)
            w_ai = speech_mask[:, np.newaxis] if ai_denoised.ndim == 2 else speech_mask
            stage4 = (w_ai * ai_denoised + (1.0 - w_ai) * dsp_denoised).astype(np.float32)
        else:
            stage4 = dsp_denoised
        _check_cancel(cancel_event)

        # 階段 5：引擎諧波保護（僅針對非語音段落或純聲浪模式，避免把風噪尖峰貼回人聲）
        if config.preset == "exhaust":
            stage5, harmonic_pct = protect_engine_harmonics(
                raw_audio=stage2,
                denoised_audio=stage4,
                sr=sr,
                strength=config.harmonic_restore_strength,
            )
        else:
            dsp_harm, harmonic_pct = protect_engine_harmonics(
                raw_audio=stage2,
                denoised_audio=dsp_denoised,
                sr=sr,
                strength=config.harmonic_restore_strength * 0.65,
            )
            if speech_mask is not None:
                w_ai = speech_mask[:, np.newaxis] if stage4.ndim == 2 else speech_mask
                stage5 = (w_ai * stage4 + (1.0 - w_ai) * dsp_harm).astype(np.float32)
            else:
                stage5 = dsp_harm
        _check_cancel(cancel_event)

        # 階段 6：依剩餘低頻風壓微調高通 + CommercialDspRack 乾淨母帶重塑
        residual_low_db = _measure_low_band_ratio_db(stage5, sr=sr)
        extra_hp = max(0.0, min(35.0, (residual_low_db + 3.0) * 2.2))
        adaptive_hp = min(180.0, config.highpass_hz + extra_hp)
        rack = _build_dsp_rack(config, sr=sr, adaptive_hp_hz=adaptive_hp)
        stage6 = rack.process(stage5, preserve_state=False)

        if stage6.shape != segment.shape:
            # 確保形狀與輸入逐取樣一致
            if stage6.shape[0] > segment.shape[0]:
                stage6 = stage6[: segment.shape[0]]
            elif stage6.shape[0] < segment.shape[0]:
                pad_len = segment.shape[0] - stage6.shape[0]
                pad_cfg = ((0, pad_len),) if stage6.ndim == 1 else ((0, pad_len), (0, 0))
                stage6 = np.pad(stage6, pad_cfg, mode="constant")

        return stage6, declipped_count, shield_pct, harmonic_pct

    def process_wav_file(
        self,
        input_wav_path: Path,
        output_wav_path: Path,
        config: ProcessConfig,
        raw_sidecar_used: bool = False,
        telemetry_preserved: bool = False,
        max_duration_sec: float | None = None,
        progress_cb: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> AcousticReport:
        """串流處理 WAV 檔案並輸出 24-bit PCM WAV，回傳量化 AcousticReport。"""
        _check_cancel(cancel_event)
        info = sf.info(str(input_wav_path))
        sr = int(info.samplerate)
        source_frames = int(info.frames)
        channels = int(info.channels)

        if max_duration_sec is not None and max_duration_sec > 0.0:
            total_frames = min(source_frames, max(1, int(round(max_duration_sec * sr))))
        else:
            total_frames = source_frames

        if total_frames == 0:
            raise ValueError("輸入音訊長度為 0，無法處理。")

        core_frames = max(sr * 2, int(round(self.CORE_SECONDS * sr)))
        pad_frames = int(round(self.PAD_SECONDS * sr))
        xfade_frames = min(int(round(self.XFADE_SECONDS * sr)), max(1, core_frames // 4))

        # 建構不重疊核心分段區間 [start, end)，確保最後一段不會過短（< 2 * xfade_frames）
        segments: list[tuple[int, int]] = []
        cursor = 0
        while cursor < total_frames:
            end = min(total_frames, cursor + core_frames)
            if total_frames - end > 0 and (total_frames - end) < (2 * xfade_frames):
                end = total_frames
            segments.append((cursor, end))
            cursor = end

        pass1_tmp_path = output_wav_path.with_name(f".{output_wav_path.stem}.pass1.tmp.wav")
        pass2_tmp_path = output_wav_path.with_name(f".{output_wav_path.stem}.pass2.tmp.wav")
        output_wav_path.parent.mkdir(parents=True, exist_ok=True)

        meter = StreamingTruePeakLufsMeter(sample_rate=sr, channels=channels)
        total_declipped = 0
        shield_samples: list[float] = []
        harmonic_samples: list[float] = []
        wind_before_list: list[float] = []
        wind_after_list: list[float] = []

        # 150ms 餘弦淡入淡出窗
        t_xfade = np.linspace(0.0, math.pi, xfade_frames, endpoint=False, dtype=np.float32)
        fade_in = 0.5 * (1.0 - np.cos(t_xfade))
        fade_out = 1.0 - fade_in
        if channels > 1:
            fade_in_w: Float32Array = fade_in[:, np.newaxis]
            fade_out_w: Float32Array = fade_out[:, np.newaxis]
        else:
            fade_in_w = fade_in
            fade_out_w = fade_out

        prev_tail: Float32Array | None = None
        num_segs = len(segments)

        try:
            with (
                sf.SoundFile(str(input_wav_path), mode="r") as reader,
                sf.SoundFile(
                    str(pass1_tmp_path),
                    mode="w",
                    samplerate=sr,
                    channels=channels,
                    subtype="PCM_24",
                ) as writer,
            ):
                for idx, (core_start, core_end) in enumerate(segments):
                    _check_cancel(cancel_event)
                    is_first = idx == 0
                    is_last = idx == (num_segs - 1)

                    read_start = max(0, core_start - pad_frames)
                    read_end = min(total_frames, core_end + pad_frames)
                    reader.seek(read_start)
                    raw_buf = reader.read(read_end - read_start, dtype="float32", always_2d=(channels > 1))

                    if progress_cb is not None:
                        base_pct = (idx / max(1, num_segs)) * (75.0 if config.normalize_lufs else 95.0)
                        progress_cb(base_pct, f"七階段聲學處理（分段 {idx + 1}/{num_segs}）")

                    proc_buf, burst_cnt, shield_pct, harm_pct = self._process_segment(
                        raw_buf, sr=sr, config=config, cancel_event=cancel_event
                    )

                    # 取得核心區段於緩衝內的相對位移
                    rel_core_start = core_start - read_start
                    rel_core_end = core_end - read_start

                    core_raw = raw_buf[rel_core_start:rel_core_end]
                    core_proc = proc_buf[rel_core_start:rel_core_end]
                    wind_before_list.append(_measure_wind_band_rms_db(core_raw, sr))
                    wind_after_list.append(_measure_wind_band_rms_db(core_proc, sr))
                    total_declipped += burst_cnt
                    shield_samples.append(shield_pct)
                    harmonic_samples.append(harm_pct)

                    # Overlap-Save 150ms 餘弦接縫處理，保持總取樣數與原音逐取樣一致
                    chunks_to_write: list[Float32Array] = []
                    if not is_first and prev_tail is not None:
                        left_overlap = proc_buf[rel_core_start - xfade_frames : rel_core_start]
                        blended = (prev_tail * fade_out_w + left_overlap * fade_in_w).astype(np.float32)
                        chunks_to_write.append(blended)

                    if is_last:
                        chunks_to_write.append(core_proc)
                        prev_tail = None
                    else:
                        chunks_to_write.append(core_proc[:-xfade_frames])
                        prev_tail = core_proc[-xfade_frames:].copy()

                    for out_block in chunks_to_write:
                        if out_block.size == 0:
                            continue
                        meter.process_chunk(out_block)
                        writer.write(out_block)

            measured_lufs, measured_dbtp = meter.finalize()
            _check_cancel(cancel_event)

            # Pass 2：若啟用 -14 LUFS 標準化，以 10 秒區塊串流套用線性增益並鎖定 -1.0 dBTP
            if config.normalize_lufs:
                desired_gain_db = config.target_lufs - measured_lufs
                max_safe_gain_db = config.target_true_peak_dbtp - measured_dbtp
                # 避免大幅拉升純靜音底噪，並嚴格確保真實峰值不超過 target_true_peak_dbtp
                applied_gain_db = min(desired_gain_db, max_safe_gain_db, 8.0)
                linear_gain = float(10.0 ** (applied_gain_db / 20.0))
                peak_ceiling = float(10.0 ** (config.target_true_peak_dbtp / 20.0)) * 0.98

                pass2_meter = StreamingTruePeakLufsMeter(sample_rate=sr, channels=channels)
                chunk_frames = max(1024, int(round(self.PASS2_CHUNK_SECONDS * sr)))
                total_pass2_chunks = max(1, math.ceil(total_frames / chunk_frames))

                with (
                    sf.SoundFile(str(pass1_tmp_path), mode="r") as p1_reader,
                    sf.SoundFile(
                        str(pass2_tmp_path),
                        mode="w",
                        samplerate=sr,
                        channels=channels,
                        subtype="PCM_24",
                    ) as p2_writer,
                ):
                    c_idx = 0
                    while True:
                        _check_cancel(cancel_event)
                        blk = p1_reader.read(chunk_frames, dtype="float32", always_2d=(channels > 1))
                        if blk.size == 0:
                            break
                        scaled = np.clip(blk * linear_gain, -peak_ceiling, peak_ceiling).astype(np.float32)
                        pass2_meter.process_chunk(scaled)
                        p2_writer.write(scaled)
                        c_idx += 1
                        if progress_cb is not None:
                            pct = 75.0 + (c_idx / total_pass2_chunks) * 23.0
                            progress_cb(min(98.0, pct), "響度標準化與真實峰值鎖定 (-14 LUFS / -1.0 dBTP)")

                final_lufs, final_dbtp = pass2_meter.finalize()
                os.replace(pass2_tmp_path, output_wav_path)
            else:
                final_lufs = measured_lufs
                final_dbtp = measured_dbtp
                os.replace(pass1_tmp_path, output_wav_path)

            if progress_cb is not None:
                progress_cb(100.0, "音訊處理完成")

            avg_before = float(np.mean(wind_before_list)) if wind_before_list else -40.0
            avg_after = float(np.mean(wind_after_list)) if wind_after_list else -40.0
            wind_red_db = max(0.0, avg_before - avg_after)

            return AcousticReport(
                wind_reduction_db=round(wind_red_db, 2),
                declipped_bursts=total_declipped,
                asymmetric_shield_pct=round(float(np.mean(shield_samples)) if shield_samples else 0.0, 1),
                harmonic_protection_pct=round(float(np.mean(harmonic_samples)) if harmonic_samples else 0.0, 1),
                raw_sidecar_used=raw_sidecar_used,
                telemetry_preserved=telemetry_preserved,
                output_true_peak_dbtp=round(final_dbtp, 2),
                output_lufs=round(final_lufs, 2),
                backend_name=self._backend.name,
            )
        finally:
            for tmp in (pass1_tmp_path, pass2_tmp_path):
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
