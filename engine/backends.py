from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Protocol

import noisereduce as nr
import numpy as np
from numpy.typing import NDArray
from scipy import signal

Float32Array = NDArray[np.float32]


def resolve_models_dir() -> Path:
    """解析 models/ 目錄位置，支援 PyInstaller 打包環境與原始碼執行。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if isinstance(meipass, str) and meipass:
        candidate = Path(meipass) / "models"
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parent.parent / "models"


class WindBackend(Protocol):
    """降風噪核心推論後端協定。"""

    @property
    def name(self) -> str:
        """後端顯示名稱。"""
        ...

    @property
    def is_ai(self) -> bool:
        """是否為 AI 模型推論後端。"""
        ...

    def denoise(
        self,
        audio: Float32Array,
        sr: int,
        highpass_hz: float,
        prop_decrease: float,
    ) -> Float32Array:
        """對輸入音訊執行核心降風噪處理，輸出與輸入相同形狀之 float32 陣列。"""
        ...


class SpectralWindBackend:
    """Pro DSP 頻譜降風噪後端（4 階零相位高通 + Non-Stationary NoiseReduce）。"""

    @property
    def name(self) -> str:
        return "Pro DSP 七階段聲學引擎"

    @property
    def is_ai(self) -> bool:
        return False

    def denoise(
        self,
        audio: Float32Array,
        sr: int,
        highpass_hz: float,
        prop_decrease: float,
    ) -> Float32Array:
        if audio.size == 0:
            return audio.astype(np.float32, copy=True)

        work = audio.astype(np.float32, copy=True)
        was_1d = work.ndim == 1
        if was_1d:
            work = work[:, np.newaxis]

        n_samples, n_channels = work.shape
        safe_hp = min(max(15.0, float(highpass_hz)), sr * 0.4)

        # 1. 4 階零相位高通濾波器
        if n_samples > 32:
            sos = signal.butter(4, safe_hp, btype="highpass", fs=sr, output="sos")
            for ch in range(n_channels):
                work[:, ch] = signal.sosfiltfilt(sos, work[:, ch]).astype(np.float32)

        # 2. Non-stationary noisereduce（僅針對風噪集中之低中頻處理，保留 2.2kHz 以上原音高頻清晰度）
        safe_prop = min(0.82, max(0.05, float(prop_decrease)))
        if n_samples >= 2048 and float(np.max(np.abs(work))) > 1e-6:
            n_fft = 2048
            hop = 512
            win = np.hanning(n_fft).astype(np.float32)
            for ch in range(n_channels):
                ch_sig = work[:, ch]
                if float(np.max(np.abs(ch_sig))) <= 1e-6:
                    continue
                reduced = nr.reduce_noise(
                    y=ch_sig,
                    sr=sr,
                    stationary=False,
                    prop_decrease=safe_prop,
                    n_fft=n_fft,
                    win_length=n_fft,
                    hop_length=hop,
                    time_constant_s=0.65,
                    freq_mask_smooth_hz=120.0,
                    time_mask_smooth_ms=25.0,
                    n_jobs=1,
                )
                cleaned = np.nan_to_num(reduced, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
                if cleaned.shape[0] > n_samples:
                    cleaned = cleaned[:n_samples]
                elif cleaned.shape[0] < n_samples:
                    cleaned = np.pad(cleaned, (0, n_samples - cleaned.shape[0]), mode="constant")

                # 頻域平滑混合：800Hz 以下套用完整降風噪，800~2200Hz 平滑過渡，2200Hz 以上 100% 保留原始清脆高頻
                freqs, _, z_orig = signal.stft(
                    ch_sig, fs=sr, window=win, nperseg=n_fft, noverlap=n_fft - hop, boundary="zeros", padded=True
                )
                _, _, z_clean = signal.stft(
                    cleaned, fs=sr, window=win, nperseg=n_fft, noverlap=n_fft - hop, boundary="zeros", padded=True
                )
                wet_w = np.ones_like(freqs, dtype=np.float32)
                trans = (freqs > 800.0) & (freqs <= 2200.0)
                if np.any(trans):
                    t_norm = (freqs[trans] - 800.0) / 1400.0
                    wet_w[trans] = (0.5 * (1.0 + np.cos(np.pi * t_norm))).astype(np.float32)
                wet_w[freqs > 2200.0] = 0.0

                w_col = wet_w[:, np.newaxis]
                z_merged = w_col * z_clean + (1.0 - w_col) * z_orig
                _, rec = signal.istft(
                    z_merged, fs=sr, window=win, nperseg=n_fft, noverlap=n_fft - hop, boundary=True
                )
                rec32 = np.nan_to_num(rec, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
                if rec32.shape[0] >= n_samples:
                    work[:, ch] = rec32[:n_samples]
                else:
                    work[: rec32.shape[0], ch] = rec32

        return work[:, 0] if was_1d else work


class OnnxUNetBackend:
    """ONNX U-Net AI 降風噪推論後端（1024-frame 重疊分塊推論）。"""

    def __init__(self, model_path: Path) -> None:
        ort = importlib.import_module("onnxruntime")
        sess_opts = ort.SessionOptions()
        sess_opts.intra_op_num_threads = 2
        sess_opts.inter_op_num_threads = 1

        available: list[str] = list(ort.get_available_providers())
        preferred_order = ["DmlExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider"]
        providers = [p for p in preferred_order if p in available]
        if not providers:
            providers = ["CPUExecutionProvider"]

        self._session = ort.InferenceSession(str(model_path), sess_options=sess_opts, providers=providers)
        self._input_name: str = self._session.get_inputs()[0].name
        self._active_provider: str = str(self._session.get_providers()[0])
        self._fallback = SpectralWindBackend()

    @property
    def name(self) -> str:
        if "Dml" in self._active_provider:
            return "AI Wind-UNet (DirectML)"
        if "CUDA" in self._active_provider:
            return "AI Wind-UNet (CUDA)"
        return "AI Wind-UNet (CPU)"

    @property
    def is_ai(self) -> bool:
        return True

    def denoise(
        self,
        audio: Float32Array,
        sr: int,
        highpass_hz: float,
        prop_decrease: float,
    ) -> Float32Array:
        if audio.size == 0:
            return audio.astype(np.float32, copy=True)

        work = audio.astype(np.float32, copy=True)
        was_1d = work.ndim == 1
        if was_1d:
            work = work[:, np.newaxis]

        n_samples, n_channels = work.shape
        # 先套用 4 階零相位高通去除極低頻直流與風壓偏置
        if n_samples > 32:
            safe_hp = min(max(15.0, float(highpass_hz)), sr * 0.4)
            sos = signal.butter(4, safe_hp, btype="highpass", fs=sr, output="sos")
            for ch in range(n_channels):
                work[:, ch] = signal.sosfiltfilt(sos, work[:, ch]).astype(np.float32)

        # 1024-frame STFT 重疊分塊推論
        n_fft = 1024
        hop = 256
        chunk_frames = 1024
        chunk_hop_frames = 512
        win = np.hanning(n_fft).astype(np.float32)

        try:
            for ch in range(n_channels):
                _, _, z = signal.stft(
                    work[:, ch],
                    fs=sr,
                    window=win,
                    nperseg=n_fft,
                    noverlap=n_fft - hop,
                    boundary="zeros",
                    padded=True,
                )
                mag = np.abs(z).astype(np.float32)
                phase = np.exp(1j * np.angle(z))
                total_frames = mag.shape[1]
                out_mag = np.zeros_like(mag)
                weight_acc = np.zeros(total_frames, dtype=np.float32)

                frame_win = np.hanning(chunk_frames).astype(np.float32)
                for start_f in range(0, max(1, total_frames), chunk_hop_frames):
                    end_f = min(total_frames, start_f + chunk_frames)
                    cur_len = end_f - start_f
                    block = mag[:, start_f:end_f]
                    if cur_len < chunk_frames:
                        block = np.pad(block, ((0, 0), (0, chunk_frames - cur_len)), mode="constant")

                    inp = block[np.newaxis, np.newaxis, :, :]
                    pred = self._session.run(None, {self._input_name: inp})[0]
                    pred_2d = np.squeeze(np.asarray(pred, dtype=np.float32))
                    if pred_2d.shape != block.shape:
                        raise RuntimeError("ONNX 模型輸出維度與 STFT 頻譜不相符")

                    pred_valid = pred_2d[:, :cur_len]
                    w_seg = frame_win[:cur_len]
                    out_mag[:, start_f:end_f] += pred_valid * w_seg[np.newaxis, :]
                    weight_acc[start_f:end_f] += w_seg

                out_mag /= np.maximum(weight_acc[np.newaxis, :], 1e-6)
                _, rec = signal.istft(
                    out_mag * phase,
                    fs=sr,
                    window=win,
                    nperseg=n_fft,
                    noverlap=n_fft - hop,
                    boundary=True,
                )
                rec32 = np.nan_to_num(rec, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
                if rec32.shape[0] >= n_samples:
                    work[:, ch] = rec32[:n_samples]
                else:
                    work[: rec32.shape[0], ch] = rec32
        except Exception:
            # 若模型形狀不相容或推論發生異常，安全無縫回退 Pro DSP
            return self._fallback.denoise(audio, sr, highpass_hz, prop_decrease)

        return work[:, 0] if was_1d else work


def detect_backend_status(models_dir: Path | None = None) -> tuple[bool, str]:
    """檢查是否具備可用的 AI 模型與 onnxruntime，回傳 (是否啟用AI, 顯示名稱)。"""
    target_dir = models_dir or resolve_models_dir()
    model_file = target_dir / "wind_unet.onnx"
    if not model_file.is_file():
        return False, "Pro DSP 七階段聲學引擎"
    try:
        ort = importlib.import_module("onnxruntime")
        providers = list(ort.get_available_providers())
        if "DmlExecutionProvider" in providers:
            return True, "AI Wind-UNet (DirectML)"
        if "CUDAExecutionProvider" in providers:
            return True, "AI Wind-UNet (CUDA)"
        return True, "AI Wind-UNet (CPU)"
    except Exception:
        return False, "Pro DSP 七階段聲學引擎"


def create_wind_backend(models_dir: Path | None = None, allow_ai: bool = True) -> WindBackend:
    """自動偵測並建立降風噪推論後端（優先使用 ONNX U-Net，否則無縫使用 Pro DSP）。"""
    if allow_ai:
        target_dir = models_dir or resolve_models_dir()
        model_file = target_dir / "wind_unet.onnx"
        if model_file.is_file():
            try:
                return OnnxUNetBackend(model_file)
            except Exception:
                pass
    return SpectralWindBackend()
