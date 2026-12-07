from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from domain.licensing import (
    FREE_MAX_EXPORT_SECONDS,
    OFFLINE_GRACE_DAYS,
    LicenseRecord,
    evaluate_license_record,
    get_entitlements,
)
from services.license_service import (
    LicenseService,
    decrypt_license_blob,
    encrypt_license_blob,
)


def test_feature_entitlements_free_vs_pro() -> None:
    free_ent = get_entitlements("free")
    assert free_ent.tier == "free"
    assert free_ent.max_export_duration_sec == FREE_MAX_EXPORT_SECONDS
    assert free_ent.max_concurrency == 1
    assert free_ent.allow_watch_folder is False
    assert free_ent.allow_wav_only_export is False
    assert free_ent.allow_custom_preset_save is False
    assert free_ent.allow_ai_onnx_backend is False
    assert free_ent.allow_ab_preview is True

    pro_ent = get_entitlements("pro")
    assert pro_ent.tier == "pro"
    assert pro_ent.max_export_duration_sec is None
    assert pro_ent.max_concurrency >= 1
    assert pro_ent.allow_watch_folder is True
    assert pro_ent.allow_wav_only_export is True
    assert pro_ent.allow_custom_preset_save is True
    assert pro_ent.allow_ai_onnx_backend is True
    assert pro_ent.allow_ab_preview is True


def test_license_blob_roundtrip_and_tamper_detection() -> None:
    machine = "abcdef1234567890abcdef1234567890"
    plaintext = b'{"license_key":"TEST-KEY-1234","tier":"pro"}'
    blob = encrypt_license_blob(plaintext, machine_id=machine)
    assert blob != plaintext

    decoded = decrypt_license_blob(blob, machine_id=machine)
    assert decoded == plaintext

    # 篡改密文最後一個位元組應觸發 HMAC / DPAPI 驗證失敗
    tampered = blob[:-1] + bytes([blob[-1] ^ 0xFF])
    with pytest.raises(ValueError):
        decrypt_license_blob(tampered, machine_id=machine)

    # 不同機器指紋應無法解密
    with pytest.raises(ValueError):
        decrypt_license_blob(blob, machine_id="00000000000000000000000000000000")


def test_offline_grace_14_days_and_expiry() -> None:
    machine = "machine-fp-0123456789abcdef01234"
    t0 = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
    rec = LicenseRecord(
        license_key="PRO-KEY-9999",
        instance_id="inst-01",
        machine_id=machine,
        tier="pro",
        status="active",
        activated_at_iso=t0.isoformat(),
        last_verified_at_iso=t0.isoformat(),
        expires_at_iso="",
    )

    # 第 0 天：有效 Pro，剩餘 14 天
    tier0, st0, days0 = evaluate_license_record(rec, machine, now_utc=t0)
    assert (tier0, st0, days0) == ("pro", "active", OFFLINE_GRACE_DAYS)

    # 第 10 天（離線寬限）：仍為 Pro，剩餘 4 天
    rec_grace = LicenseRecord(
        license_key=rec.license_key,
        instance_id=rec.instance_id,
        machine_id=rec.machine_id,
        tier="pro",
        status="offline_grace",
        activated_at_iso=rec.activated_at_iso,
        last_verified_at_iso=rec.last_verified_at_iso,
    )
    tier10, st10, days10 = evaluate_license_record(
        rec_grace, machine, now_utc=t0 + timedelta(days=10)
    )
    assert (tier10, st10, days10) == ("pro", "offline_grace", 4)

    # 超過 14 天：自動回退 Free 與 expired
    tier15, st15, days15 = evaluate_license_record(
        rec_grace, machine, now_utc=t0 + timedelta(days=14, seconds=1)
    )
    assert (tier15, st15, days15) == ("free", "expired", 0)

    # 到期時間已過：回退 Free 與 expired
    rec_exp = LicenseRecord(
        license_key=rec.license_key,
        instance_id=rec.instance_id,
        machine_id=rec.machine_id,
        tier="pro",
        status="active",
        activated_at_iso=t0.isoformat(),
        last_verified_at_iso=t0.isoformat(),
        expires_at_iso=(t0 - timedelta(hours=1)).isoformat(),
    )
    tier_exp, st_exp, _ = evaluate_license_record(rec_exp, machine, now_utc=t0)
    assert (tier_exp, st_exp) == ("free", "expired")

    # 硬體指紋不符：回退 Free 與 invalid
    tier_bad, st_bad, _ = evaluate_license_record(rec, "other-machine", now_utc=t0)
    assert (tier_bad, st_bad) == ("free", "invalid")


def test_dev_mode_activation_and_deactivation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WINDCUT_DEV_MODE", "1")
    svc = LicenseService(base_dir=tmp_path)

    tier_init, status_init, _, _ = svc.current_state()
    assert (tier_init, status_init) == ("free", "unactivated")

    act_res = svc.activate("WINDCUT-DEV-PRO-2026")
    assert act_res.success is True
    assert act_res.tier == "pro"
    assert svc.license_file_path.is_file()

    tier_pro, status_pro, grace_pro, _ = svc.current_state()
    assert tier_pro == "pro"
    assert status_pro == "active"
    assert grace_pro == 14

    deact_res = svc.deactivate()
    assert deact_res.success is True
    assert deact_res.tier == "free"
    assert not svc.license_file_path.exists()
