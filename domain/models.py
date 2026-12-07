from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

PresetKey = Literal["standard", "exhaust", "strong_wind"]
ExportMode = Literal["video_mp4", "audio_wav_only"]
JobStatus = Literal["queued", "running", "completed", "cancelled", "failed"]

PRESET_LABELS: dict[PresetKey, str] = {
    "standard": "標準均衡",
    "exhaust": "排氣聲浪強化",
    "strong_wind": "高速強風抑制",
}


def default_concurrency() -> int:
    """依系統邏輯核心數回傳最佳化高效能預設平行數（自動善用半數核心，最高預設 8）。"""
    cores = os.cpu_count() or 4
    return min(8, max(2, cores // 2))


def max_recommended_concurrency() -> int:
    """依系統邏輯核心數計算最大平行處理數（最高支援 16 支同時平行）。"""
    cores = os.cpu_count() or 4
    return min(16, max(2, cores))


@dataclass(frozen=True, slots=True)
class TunerOverrides:
    """專業調音師微調參數覆寫結構。"""

    highpass_hz: float = 65.0
    exhaust_warmth_db: float = 2.5
    engine_clarity_db: float = 2.0
    coherence_strength: float = 0.65

    def clamped(self) -> TunerOverrides:
        """確保所有調音參數落在安全商業範圍內。"""
        return TunerOverrides(
            highpass_hz=min(140.0, max(20.0, float(self.highpass_hz))),
            exhaust_warmth_db=min(10.0, max(-2.0, float(self.exhaust_warmth_db))),
            engine_clarity_db=min(8.0, max(-2.0, float(self.engine_clarity_db))),
            coherence_strength=min(1.0, max(0.0, float(self.coherence_strength))),
        )

    def to_dict(self) -> dict[str, float]:
        """序列化為 JSON 相容字典。"""
        return {
            "highpass_hz": self.highpass_hz,
            "exhaust_warmth_db": self.exhaust_warmth_db,
            "engine_clarity_db": self.engine_clarity_db,
            "coherence_strength": self.coherence_strength,
        }

    @classmethod
    def from_dict(cls, data: dict[str, float | int]) -> TunerOverrides:
        """從字典反序列化並執行範圍夾限。"""
        return cls(
            highpass_hz=float(data.get("highpass_hz", 65.0)),
            exhaust_warmth_db=float(data.get("exhaust_warmth_db", 2.5)),
            engine_clarity_db=float(data.get("engine_clarity_db", 2.0)),
            coherence_strength=float(data.get("coherence_strength", 0.65)),
        ).clamped()


@dataclass(frozen=True, slots=True)
class CustomPreset:
    """使用者儲存的自訂調音預設檔。"""

    name: str
    base_preset: PresetKey
    overrides: TunerOverrides

    def to_dict(self) -> dict[str, str | dict[str, float]]:
        """序列化為 JSON 相容字典。"""
        return {
            "name": self.name,
            "base_preset": self.base_preset,
            "overrides": self.overrides.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> CustomPreset:
        """從字典反序列化自訂預設檔。"""
        raw_name = str(data.get("name", "自訂預設")).strip() or "自訂預設"
        raw_base = str(data.get("base_preset", "standard"))
        base: PresetKey = (
            raw_base if raw_base in ("standard", "exhaust", "strong_wind") else "standard"  # type: ignore[assignment]
        )
        raw_overrides = data.get("overrides")
        overrides_dict: dict[str, float | int] = {}
        if isinstance(raw_overrides, dict):
            for key, val in raw_overrides.items():
                if isinstance(key, str) and isinstance(val, (int, float)):
                    overrides_dict[key] = val
        return cls(
            name=raw_name,
            base_preset=base,
            overrides=TunerOverrides.from_dict(overrides_dict),
        )


@dataclass(frozen=True, slots=True)
class ProcessConfig:
    """七階段聲學處理管線完整組態。"""

    preset: PresetKey = "standard"
    highpass_hz: float = 75.0
    denoise_prop_decrease: float = 0.72
    coherence_floor: float = 0.36
    coherence_exponent: float = 1.25
    coherence_cutoff_hz: float = 650.0
    asymmetric_trigger_db: float = 4.0
    harmonic_restore_strength: float = 0.75
    low_shelf_hz: float = 160.0
    low_shelf_db: float = -1.0
    mid_peak_hz: float = 2800.0
    mid_peak_db: float = 1.8
    mid_peak_q: float = 0.90
    high_shelf_hz: float = 5500.0
    high_shelf_db: float = 2.0
    drive_db: float = 0.0
    compressor_threshold_db: float = -14.0
    compressor_ratio: float = 2.0
    limiter_threshold_db: float = -1.0
    normalize_lufs: bool = True
    target_lufs: float = -14.0
    target_true_peak_dbtp: float = -1.0
    keep_original_track: bool = False
    export_mode: ExportMode = "video_mp4"

    def default_tuner_overrides(self) -> TunerOverrides:
        """依據目前組態反推對應的調音師滑桿預設值。"""
        # 將 coherence_floor (0.85 -> 0.20) 映射回 0.0 ~ 1.0 強度
        strength = (0.85 - self.coherence_floor) / (0.85 - 0.20)
        return TunerOverrides(
            highpass_hz=self.highpass_hz,
            exhaust_warmth_db=self.low_shelf_db,
            engine_clarity_db=self.mid_peak_db,
            coherence_strength=min(1.0, max(0.0, strength)),
        ).clamped()

    def with_tuner_overrides(self, overrides: TunerOverrides) -> ProcessConfig:
        """將調音師面板數值平滑映射至管線組態（含相干抑風 floor 與 exponent）。"""
        ov = overrides.clamped()
        s = ov.coherence_strength
        # 平滑映射：strength 0.0 -> floor=0.85, exponent=0.55；strength 1.0 -> floor=0.20, exponent=1.95
        mapped_floor = 0.85 - s * (0.85 - 0.20)
        mapped_exponent = 0.55 + (s ** 1.15) * (1.95 - 0.55)
        return replace(
            self,
            highpass_hz=ov.highpass_hz,
            low_shelf_db=ov.exhaust_warmth_db,
            mid_peak_db=ov.engine_clarity_db,
            coherence_floor=round(mapped_floor, 4),
            coherence_exponent=round(mapped_exponent, 4),
        )


def get_preset_config(preset: PresetKey) -> ProcessConfig:
    """取得內建三種模式對應的基礎聲學組態。"""
    if preset == "exhaust":
        return ProcessConfig(
            preset="exhaust",
            highpass_hz=55.0,
            denoise_prop_decrease=0.62,
            coherence_floor=0.45,
            coherence_exponent=1.10,
            coherence_cutoff_hz=550.0,
            harmonic_restore_strength=0.88,
            low_shelf_db=1.5,
            mid_peak_db=2.2,
            high_shelf_db=1.5,
            drive_db=0.6,
            compressor_threshold_db=-13.5,
            compressor_ratio=2.2,
        )
    if preset == "strong_wind":
        return ProcessConfig(
            preset="strong_wind",
            highpass_hz=105.0,
            denoise_prop_decrease=0.82,
            coherence_floor=0.26,
            coherence_exponent=1.55,
            coherence_cutoff_hz=720.0,
            harmonic_restore_strength=0.68,
            low_shelf_db=-2.5,
            mid_peak_db=1.6,
            high_shelf_db=2.2,
            drive_db=0.0,
            compressor_threshold_db=-15.0,
            compressor_ratio=2.0,
        )
    return ProcessConfig(preset="standard")


@dataclass(frozen=True, slots=True)
class AcousticReport:
    """單支影片或試聽片段的量化聲學處理報告。"""

    wind_reduction_db: float = 0.0
    declipped_bursts: int = 0
    asymmetric_shield_pct: float = 0.0
    harmonic_protection_pct: float = 0.0
    raw_sidecar_used: bool = False
    telemetry_preserved: bool = False
    output_true_peak_dbtp: float = -1.0
    output_lufs: float = -14.0
    backend_name: str = "Pro DSP"

    def format_summary(self, speed_ratio: float | None = None) -> str:
        """格式化為卡片顯示用的繁體中文精簡量化摘要。"""
        parts = [
            f"降風噪 -{self.wind_reduction_db:.1f} dB",
            f"修爆音 {self.declipped_bursts} 次",
            f"避風融合 {self.asymmetric_shield_pct:.0f}%",
            f"諧波保護 {self.harmonic_protection_pct:.0f}%",
        ]
        if self.raw_sidecar_used:
            parts.append("RAW音軌")
        if self.telemetry_preserved:
            parts.append("GPMF遙測")
        if speed_ratio is not None and speed_ratio > 0.0:
            parts.append(f"{speed_ratio:.1f}x")
        parts.append(f"{self.output_lufs:.1f} LUFS / {self.output_true_peak_dbtp:.1f} dBTP")
        return " ｜ ".join(parts)


@dataclass(slots=True)
class JobRecord:
    """排程任務即時狀態與報告紀錄。"""

    job_id: str
    input_path: Path
    output_path: Path | None = None
    raw_sidecar_path: Path | None = None
    status: JobStatus = "queued"
    progress: float = 0.0
    stage_message: str = "等待排程"
    error_message: str = ""
    duration_sec: float = 0.0
    elapsed_sec: float = 0.0
    report: AcousticReport | None = None

    @property
    def speed_ratio(self) -> float | None:
        """計算處理速度倍率（影片長度 / 耗時秒數）。"""
        if self.duration_sec > 0.0 and self.elapsed_sec > 0.0:
            return self.duration_sec / self.elapsed_sec
        return None


@dataclass(slots=True)
class AppSettings:
    """使用者偏好設定，將持久化於 %APPDATA%/WindCutStudio/settings.json。"""

    preset: PresetKey = "standard"
    auto_start_on_drop: bool = True
    normalize_lufs: bool = True
    keep_original_track: bool = False
    export_mode: ExportMode = "video_mp4"
    concurrency: int = field(default_factory=default_concurrency)
    watch_folder_path: str = ""
    watch_folder_enabled: bool = False
    tuner_overrides: TunerOverrides = field(default_factory=lambda: get_preset_config("standard").default_tuner_overrides())
    active_custom_preset: str = ""
    language: str = ""
    eula_accepted_version: str = ""
    custom_ffmpeg_dir: str = ""

    def to_process_config(self) -> ProcessConfig:
        """組裝目前設定與調音覆寫後的完整管線組態。"""
        base = get_preset_config(self.preset)
        configured = base.with_tuner_overrides(self.tuner_overrides)
        return replace(
            configured,
            normalize_lufs=self.normalize_lufs,
            keep_original_track=self.keep_original_track,
            export_mode=self.export_mode,
        )

    def to_dict(self) -> dict[str, object]:
        """序列化為 JSON 相容字典。"""
        return {
            "preset": self.preset,
            "auto_start_on_drop": self.auto_start_on_drop,
            "normalize_lufs": self.normalize_lufs,
            "keep_original_track": self.keep_original_track,
            "export_mode": self.export_mode,
            "concurrency": self.concurrency,
            "watch_folder_path": self.watch_folder_path,
            "watch_folder_enabled": self.watch_folder_enabled,
            "tuner_overrides": self.tuner_overrides.to_dict(),
            "active_custom_preset": self.active_custom_preset,
            "language": self.language,
            "eula_accepted_version": self.eula_accepted_version,
            "custom_ffmpeg_dir": self.custom_ffmpeg_dir,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> AppSettings:
        """從字典安全反序列化偏好設定。"""
        raw_preset = str(data.get("preset", "standard"))
        preset: PresetKey = (
            raw_preset if raw_preset in ("standard", "exhaust", "strong_wind") else "standard"  # type: ignore[assignment]
        )
        raw_export = str(data.get("export_mode", "video_mp4"))
        export_mode: ExportMode = (
            raw_export if raw_export in ("video_mp4", "audio_wav_only") else "video_mp4"  # type: ignore[assignment]
        )
        raw_conc = data.get("concurrency", default_concurrency())
        conc = int(raw_conc) if isinstance(raw_conc, (int, float)) else default_concurrency()
        conc = min(max_recommended_concurrency(), max(1, conc))

        raw_ov = data.get("tuner_overrides")
        ov_dict: dict[str, float | int] = {}
        if isinstance(raw_ov, dict):
            for key, val in raw_ov.items():
                if isinstance(key, str) and isinstance(val, (int, float)):
                    ov_dict[key] = val
        overrides = (
            TunerOverrides.from_dict(ov_dict)
            if ov_dict
            else get_preset_config(preset).default_tuner_overrides()
        )

        return cls(
            preset=preset,
            auto_start_on_drop=bool(data.get("auto_start_on_drop", True)),
            normalize_lufs=bool(data.get("normalize_lufs", True)),
            keep_original_track=bool(data.get("keep_original_track", False)),
            export_mode=export_mode,
            concurrency=conc,
            watch_folder_path=str(data.get("watch_folder_path", "")),
            watch_folder_enabled=bool(data.get("watch_folder_enabled", False)),
            tuner_overrides=overrides,
            active_custom_preset=str(data.get("active_custom_preset", "")),
            language=str(data.get("language", "")),
            eula_accepted_version=str(data.get("eula_accepted_version", "")),
            custom_ffmpeg_dir=str(data.get("custom_ffmpeg_dir", "")),
        )


@dataclass(frozen=True, slots=True)
class PreviewClipResult:
    """10 秒即時試聽產出結果。"""

    job_id: str
    start_sec: float
    duration_sec: float
    raw_wav_path: Path
    enhanced_wav_path: Path
    report: AcousticReport
