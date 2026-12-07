from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Protocol

import numpy as np
from numpy.typing import NDArray
from scipy import signal

from engine.dsp_pro import adaptive_wiener_wind_denoise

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
    """Pro DSP 旗艦頻譜降風噪後端（MCRA 噪聲追蹤 + 雙麥互譜陣風抑制 + MMSE-LSA）。"""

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
        return adaptive_wiener_wind_denoise(
            audio=audio,
            sr=sr,
            highpass_hz=highpass_hz,
            suppression_strength=prop_decrease,
        )


class DpdfNetAiBackend:
    """48 kHz 全頻段高解析神經網路降風噪後端（DPDFNet2 48kHz HR + 4 階零相位高通）。"""

    def __init__(self, model_path: Path) -> None:
        sherpa = importlib.import_module("sherpa_onnx")
        cfg = sherpa.OfflineSpeechDenoiserConfig(
            model=sherpa.OfflineSpeechDenoiserModelConfig(
                dpdfnet=sherpa.OfflineSpeechDenoiserDpdfNetModelConfig(
                    model=str(model_path),
                ),
                num_threads=2,
                provider="cpu",
            )
        )
        self._denoiser = sherpa.OfflineSpeechDenoiser(cfg)
        self._fallback = SpectralWindBackend()

    @property
    def name(self) -> str:
        return "AI DPDFNet2 48kHz 高解析神經降噪引擎"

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
        safe_hp = min(max(15.0, float(highpass_hz)), sr * 0.4)
        if n_samples > 32:
            sos = signal.butter(4, safe_hp, btype="highpass", fs=sr, output="sos")
            for ch in range(n_channels):
                work[:, ch] = signal.sosfiltfilt(sos, work[:, ch]).astype(np.float32)

        if float(np.max(np.abs(work))) <= 1e-6:
            return work[:, 0] if was_1d else work

        try:
            for ch in range(n_channels):
                ch_sig = np.ascontiguousarray(work[:, ch], dtype=np.float32)
                result = self._denoiser(ch_sig, sr)
                out_arr = np.asarray(result.samples, dtype=np.float32)
                if out_arr.shape[0] > n_samples:
                    out_arr = out_arr[:n_samples]
                elif out_arr.shape[0] < n_samples:
                    out_arr = np.pad(out_arr, (0, n_samples - out_arr.shape[0]), mode="constant")
                work[:, ch] = np.nan_to_num(out_arr, nan=0.0, posinf=0.0, neginf=0.0)
        except Exception:
            return self._fallback.denoise(audio, sr, highpass_hz, prop_decrease)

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
        if n_samples > 32:
            safe_hp = min(max(15.0, float(highpass_hz)), sr * 0.4)
            sos = signal.butter(4, safe_hp, btype="highpass", fs=sr, output="sos")
            for ch in range(n_channels):
                work[:, ch] = signal.sosfiltfilt(sos, work[:, ch]).astype(np.float32)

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
            return self._fallback.denoise(audio, sr, highpass_hz, prop_decrease)

        return work[:, 0] if was_1d else work


def detect_backend_status(models_dir: Path | None = None) -> tuple[bool, str]:
    """檢查是否具備可用的 AI 模型與推論執行期，回傳 (是否啟用AI, 顯示名稱)。"""
    target_dir = models_dir or resolve_models_dir()

    dpdf_file = target_dir / "dpdfnet2_48khz_hr.onnx"
    if dpdf_file.is_file():
        try:
            importlib.import_module("sherpa_onnx")
            return True, "AI DPDFNet2 48kHz"
        except Exception:
            pass

    model_file = target_dir / "wind_unet.onnx"
    if model_file.is_file():
        try:
            ort = importlib.import_module("onnxruntime")
            providers = list(ort.get_available_providers())
            if "DmlExecutionProvider" in providers:
                return True, "AI Wind-UNet (DirectML)"
            if "CUDAExecutionProvider" in providers:
                return True, "AI Wind-UNet (CUDA)"
            return True, "AI Wind-UNet (CPU)"
        except Exception:
            pass

    return False, "Pro DSP 七階段聲學引擎"


def create_wind_backend(models_dir: Path | None = None, allow_ai: bool = True) -> WindBackend:
    """自動偵測並建立降風噪推論後端（優先使用 48kHz DPDFNet2 AI，其次 Wind-UNet，否則使用 Pro DSP）。"""
    if allow_ai:
        target_dir = models_dir or resolve_models_dir()
        dpdf_file = target_dir / "dpdfnet2_48khz_hr.onnx"
        if dpdf_file.is_file():
            try:
                return DpdfNetAiBackend(dpdf_file)
            except Exception:
                pass

        model_file = target_dir / "wind_unet.onnx"
        if model_file.is_file():
            try:
                return OnnxUNetBackend(model_file)
            except Exception:
                pass
    return SpectralWindBackend()
