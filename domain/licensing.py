from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from domain.models import max_recommended_concurrency

LicenseTier = Literal["free", "pro"]
LicenseStatus = Literal["unactivated", "active", "offline_grace", "expired", "invalid"]

OFFLINE_GRACE_DAYS: int = 14
FREE_MAX_EXPORT_SECONDS: float = 45.0


def _parse_iso_utc(value: str) -> datetime | None:
    """安全解析 ISO-8601 時間字串為 UTC datetime。"""
    cleaned = value.strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class LicenseRecord:
    """加密保存於本機的商業授權憑證紀錄。"""

    license_key: str
    instance_id: str
    machine_id: str
    tier: LicenseTier = "pro"
    status: LicenseStatus = "active"
    customer_email: str = ""
    activated_at_iso: str = ""
    last_verified_at_iso: str = ""
    expires_at_iso: str = ""

    def to_dict(self) -> dict[str, str]:
        """序列化為字典。"""
        return {
            "license_key": self.license_key,
            "instance_id": self.instance_id,
            "machine_id": self.machine_id,
            "tier": self.tier,
            "status": self.status,
            "customer_email": self.customer_email,
            "activated_at_iso": self.activated_at_iso,
            "last_verified_at_iso": self.last_verified_at_iso,
            "expires_at_iso": self.expires_at_iso,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> LicenseRecord:
        """從字典反序列化授權憑證。"""
        raw_tier = str(data.get("tier", "free"))
        tier: LicenseTier = "pro" if raw_tier == "pro" else "free"
        raw_status = str(data.get("status", "unactivated"))
        valid_statuses = ("unactivated", "active", "offline_grace", "expired", "invalid")
        status: LicenseStatus = (
            raw_status if raw_status in valid_statuses else "invalid"  # type: ignore[assignment]
        )
        return cls(
            license_key=str(data.get("license_key", "")),
            instance_id=str(data.get("instance_id", "")),
            machine_id=str(data.get("machine_id", "")),
            tier=tier,
            status=status,
            customer_email=str(data.get("customer_email", "")),
            activated_at_iso=str(data.get("activated_at_iso", "")),
            last_verified_at_iso=str(data.get("last_verified_at_iso", "")),
            expires_at_iso=str(data.get("expires_at_iso", "")),
        )


@dataclass(frozen=True, slots=True)
class FeatureEntitlements:
    """依授權層級決定的軟體功能權限矩陣。"""

    tier: LicenseTier
    max_export_duration_sec: float | None
    max_concurrency: int
    allow_watch_folder: bool
    allow_wav_only_export: bool
    allow_custom_preset_save: bool
    allow_ai_onnx_backend: bool
    allow_ab_preview: bool = True


def get_entitlements(tier: LicenseTier) -> FeatureEntitlements:
    """依 Free / Pro 層級回傳對應的功能權限設定。"""
    if tier == "pro":
        return FeatureEntitlements(
            tier="pro",
            max_export_duration_sec=None,
            max_concurrency=max_recommended_concurrency(),
            allow_watch_folder=True,
            allow_wav_only_export=True,
            allow_custom_preset_save=True,
            allow_ai_onnx_backend=True,
            allow_ab_preview=True,
        )
    return FeatureEntitlements(
        tier="free",
        max_export_duration_sec=FREE_MAX_EXPORT_SECONDS,
        max_concurrency=1,
        allow_watch_folder=False,
        allow_wav_only_export=False,
        allow_custom_preset_save=False,
        allow_ai_onnx_backend=False,
        allow_ab_preview=True,
    )


def evaluate_license_record(
    record: LicenseRecord | None,
    current_machine_id: str,
    now_utc: datetime | None = None,
) -> tuple[LicenseTier, LicenseStatus, int]:
    """評估本機授權紀錄的有效性，回傳 (有效層級, 授權狀態, 剩餘離線寬限天數)。"""
    if record is None or not record.license_key.strip():
        return "free", "unactivated", 0

    if record.machine_id != current_machine_id:
        return "free", "invalid", 0

    if record.tier != "pro":
        return "free", "unactivated", 0

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    # 若為訂閱或限期授權，先檢查到期時間
    if record.expires_at_iso.strip():
        expires_dt = _parse_iso_utc(record.expires_at_iso)
        if expires_dt is None or now > expires_dt:
            return "free", "expired", 0

    # 檢查最近一次線上驗證時間是否仍在 14 天離線寬限期內
    last_verified_dt = _parse_iso_utc(record.last_verified_at_iso)
    if last_verified_dt is None:
        return "free", "invalid", 0

    elapsed = now - last_verified_dt
    grace_limit = timedelta(days=OFFLINE_GRACE_DAYS)
    if elapsed > grace_limit:
        return "free", "expired", 0

    elapsed_days = max(0, int(elapsed.total_seconds() // 86400))
    remaining_grace = max(0, OFFLINE_GRACE_DAYS - elapsed_days)
    effective_status: LicenseStatus = (
        "offline_grace" if record.status == "offline_grace" else "active"
    )
    return "pro", effective_status, remaining_grace
