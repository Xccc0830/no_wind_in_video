from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import soundfile as sf
from numpy.typing import NDArray
from scipy import signal

from domain.models import TunerOverrides, get_preset_config
from engine.dsp_pro import StreamingTruePeakLufsMeter
from engine.dsp_rack import CommercialDspRack
from engine.pipeline import CommercialAudioPipeline

Float32Array = NDArray[np.float32]


def _low_band_rms_db(audio: Float32Array, sr: int) -> float:
    mono = np.mean(audio, axis=1) if audio.ndim == 2 else audio
    sos = signal.butter(2, [20.0, 115.0], btype="bandpass", fs=sr, output="sos")
    filtered = signal.sosfilt(sos, mono.astype(np.float64))
    rms = float(np.sqrt(np.mean(filtered * filtered) + 1e-12))
    return 20.0 * math.log10(max(rms, 1e-9))


def _synthesize_wind_engine_clip(
    dur_sec: float = 4.5,
    sr: int = 48000,
    with_clipping: bool = True,
) -> Float32Array:
    n_samples = int(sr * dur_sec)
    t = np.linspace(0.0, dur_sec, n_samples, endpoint=False, dtype=np.float64)

    engine = (
        0.11 * np.sin(2.0 * np.pi * 150.0 * t)
        + 0.13 * np.sin(2.0 * np.pi * 300.0 * t)
        + 0.08 * np.sin(2.0 * np.pi * 450.0 * t)
        + 0.05 * np.sin(2.0 * np.pi * 600.0 * t)
        + 0.03 * np.sin(2.0 * np.pi * 1200.0 * t)
    )

    rng = np.random.default_rng(2026)
    sos_wind = signal.butter(3, [20.0, 115.0], btype="bandpass", fs=sr, output="sos")
    wind_raw_l = signal.sosfilt(sos_wind, rng.normal(0.0, 1.0, n_samples))
    wind_raw_r = signal.sosfilt(sos_wind, rng.normal(0.0, 1.0, n_samples))
    wind_l = wind_raw_l / (np.std(wind_raw_l) + 1e-9) * 0.42
    wind_r = wind_raw_r / (np.std(wind_raw_r) + 1e-9) * 0.06

    left = np.clip(engine + wind_l, -0.98, 0.98).astype(np.float32)
    right = np.clip(engine + wind_r, -0.98, 0.98).astype(np.float32)

    if with_clipping:
        for pos in (12000, 48000, 96000, 144000):
            if pos + 20 < n_samples:
                left[pos : pos + 18] = 0.996
                right[pos + 500 : pos + 514] = -0.995

    return np.stack((left, right), axis=1).astype(np.float32)


def test_commercial_dsp_rack_stateful_streaming_and_limiter() -> None:
    sr = 48000
    t = np.linspace(0.0, 2.0, sr * 2, endpoint=False, dtype=np.float64)
    # 高振幅引擎 + 40Hz 風噪，測試高通與 Lookahead Limiter 真實峰值控制
    sig = (0.75 * np.sin(2.0 * np.pi * 300.0 * t) + 0.55 * np.sin(2.0 * np.pi * 45.0 * t)).astype(np.float32)
    stereo = np.stack((sig, sig), axis=1)

    rack = CommercialDspRack(
        sample_rate=sr,
        highpass_hz=70.0,
        low_shelf_db=3.0,
        mid_peak_db=2.0,
        high_shelf_db=1.0,
        drive_db=2.2,
        compressor_threshold_db=-16.0,
        compressor_ratio=3.0,
        limiter_threshold_db=-1.0,
    )

    c1 = rack.process(stereo[:sr], preserve_state=True)
    c2 = rack.process(stereo[sr:], preserve_state=True)
    out = np.vstack((c1, c2))
    assert out.shape == stereo.shape

    meter = StreamingTruePeakLufsMeter(sample_rate=sr, channels=2)
    meter.process_chunk(out)
    _, true_peak_dbtp = meter.finalize()
    assert true_peak_dbtp <= -0.95


def test_seven_stage_pipeline_wind_declip_and_lufs(tmp_path: Path) -> None:
    sr = 48000
    stereo = _synthesize_wind_engine_clip(dur_sec=4.5, sr=sr, with_clipping=True)

    in_wav = tmp_path / "input_sidewind.wav"
    out_wav = tmp_path / "output_clean.wav"
    sf.write(str(in_wav), stereo, sr, subtype="PCM_24")

    cfg = get_preset_config("standard").with_tuner_overrides(
        TunerOverrides(highpass_hz=65.0, exhaust_warmth_db=2.5, engine_clarity_db=2.0, coherence_strength=0.70)
    )
    pipeline = CommercialAudioPipeline()
    report = pipeline.process_wav_file(in_wav, out_wav, cfg)

    out_data, out_sr = sf.read(str(out_wav), dtype="float32", always_2d=True)
    assert out_sr == sr
    assert out_data.shape == stereo.shape

    before_wind_db = _low_band_rms_db(stereo, sr)
    after_wind_db = _low_band_rms_db(out_data, sr)
    measured_drop_db = before_wind_db - after_wind_db

    assert report.wind_reduction_db > 8.0
    assert measured_drop_db > 8.0
    assert report.declipped_bursts > 0
    assert report.asymmetric_shield_pct > 0.0
    assert report.harmonic_protection_pct > 0.0
    assert report.output_true_peak_dbtp <= -0.95


def test_multi_segment_overlap_save_seamless(tmp_path: Path, monkeypatch: object) -> None:
    sr = 48000
    stereo = _synthesize_wind_engine_clip(dur_sec=7.5, sr=sr, with_clipping=False)

    in_wav = tmp_path / "long_clip.wav"
    out_wav = tmp_path / "long_clip_out.wav"
    sf.write(str(in_wav), stereo, sr, subtype="PCM_24")

    # 縮小核心分段為 3.0s（強迫切成 3 段並驗證 150ms Overlap-Save 接縫無爆點）
    pipeline = CommercialAudioPipeline()
    setattr(pipeline, "CORE_SECONDS", 3.0)
    setattr(pipeline, "PAD_SECONDS", 0.5)
    setattr(pipeline, "XFADE_SECONDS", 0.150)

    cfg = get_preset_config("standard")
    report = pipeline.process_wav_file(in_wav, out_wav, cfg)
    out_data, out_sr = sf.read(str(out_wav), dtype="float32", always_2d=True)

    assert out_sr == sr
    assert out_data.shape == stereo.shape
    assert report.output_true_peak_dbtp <= -0.95

    # 檢查 3.0s 與 6.0s 接縫前後 ±200ms 區間的相鄰取樣一階差分無異常尖波爆點
    for boundary_sec in (3.0, 6.0):
        idx = int(boundary_sec * sr)
        window = out_data[idx - 9600 : idx + 9600, :]
        max_step = float(np.max(np.abs(np.diff(window, axis=0))))
        assert max_step < 0.25
