from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import secrets
import sys
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from domain.app_meta import (
    APP_NAME,
    LEMON_SQUEEZY_API_BASE,
    LEMON_SQUEEZY_PRODUCT_ID,
    LEMON_SQUEEZY_STORE_ID,
)
from domain.licensing import (
    FeatureEntitlements,
    LicenseRecord,
    LicenseStatus,
    LicenseTier,
    evaluate_license_record,
    get_entitlements,
)
from services.settings_store import get_app_data_dir

_DEV_PRO_KEY: str = "WINDCUT-DEV-PRO-2026"
_BLOB_MAGIC: bytes = b"WCLIC1\x00\x01"
_DPAPI_ENTROPY: bytes = b"WindCutStudioV2LicenseDPAPI"
_API_TIMEOUT_SEC: float = 8.0


@dataclass(frozen=True, slots=True)
class LicenseOperationResult:
    """授權操作（啟用／驗證／反啟用）結果。"""

    success: bool
    tier: LicenseTier
    status: LicenseStatus
    grace_days_left: int
    message: str
    record: LicenseRecord | None = None


def is_dev_mode_enabled() -> bool:
    """僅在非正式打包且設定 WINDCUT_DEV_MODE=1 時啟用本地測試序號後門。"""
    if getattr(sys, "frozen", False):
        return False
    return os.environ.get("WINDCUT_DEV_MODE", "").strip() == "1"


def compute_machine_id() -> str:
    """產生綁定本機硬體與主機名稱的 SHA-256 指紋（32 碼 hex，不蒐集隱私）。"""
    node_name = platform.node() or "unknown-host"
    hw_uuid = str(uuid.getnode())
    arch = platform.machine() or "unknown-arch"
    raw = f"WindCutStudioV2|{node_name}|{hw_uuid}|{arch}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:32]


def _derive_fallback_key(machine_id: str) -> bytes:
    return hashlib.sha256(f"WindCutStudioFallback|{machine_id}".encode("utf-8")).digest()


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    blocks: list[bytes] = []
    counter = 0
    total = 0
    while total < length:
        digest = hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest()
        blocks.append(digest)
        total += len(digest)
        counter += 1
    return b"".join(blocks)[:length]


def _dpapi_entropy_bytes(machine_id: str) -> bytes:
    return _DPAPI_ENTROPY + b"|" + machine_id.encode("utf-8")


def _dpapi_protect(plaintext: bytes, machine_id: str) -> bytes:
    import ctypes
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    entropy = _dpapi_entropy_bytes(machine_id)
    in_buf = (ctypes.c_ubyte * len(plaintext)).from_buffer_copy(plaintext)
    ent_buf = (ctypes.c_ubyte * len(entropy)).from_buffer_copy(entropy)
    in_blob = _DataBlob(len(plaintext), in_buf)
    ent_blob = _DataBlob(len(entropy), ent_buf)
    out_blob = _DataBlob()

    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "WindCutStudioLicense",
        ctypes.byref(ent_blob),
        None,
        None,
        0x1,  # CRYPTPROTECT_UI_FORBIDDEN
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"DPAPI 加密失敗 (WinError {ctypes.get_last_error()})")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(ciphertext: bytes, machine_id: str) -> bytes:
    import ctypes
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    entropy = _dpapi_entropy_bytes(machine_id)
    in_buf = (ctypes.c_ubyte * len(ciphertext)).from_buffer_copy(ciphertext)
    ent_buf = (ctypes.c_ubyte * len(entropy)).from_buffer_copy(entropy)
    in_blob = _DataBlob(len(ciphertext), in_buf)
    ent_blob = _DataBlob(len(entropy), ent_buf)
    out_blob = _DataBlob()

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        0x1,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise ValueError(f"DPAPI 解密失敗 (WinError {ctypes.get_last_error()})")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def encrypt_license_blob(plaintext: bytes, machine_id: str | None = None) -> bytes:
    """加密授權憑證（Windows 使用綁定 Machine ID 之 DPAPI，其餘平台使用 HMAC 認證加密）。"""
    mid = machine_id or compute_machine_id()
    if sys.platform == "win32":
        return b"WCDPAPI1" + _dpapi_protect(plaintext, mid)

    key = _derive_fallback_key(mid)
    nonce = secrets.token_bytes(16)
    stream = _keystream(key, nonce, len(plaintext))
    cipher = bytes(a ^ b for a, b in zip(plaintext, stream))
    mac = hmac.new(key, _BLOB_MAGIC + nonce + cipher, hashlib.sha256).digest()
    return _BLOB_MAGIC + nonce + cipher + mac


def decrypt_license_blob(blob: bytes, machine_id: str | None = None) -> bytes:
    """解密授權憑證並驗證完整性。"""
    mid = machine_id or compute_machine_id()
    if blob.startswith(b"WCDPAPI1"):
        if sys.platform != "win32":
            raise ValueError("此授權憑證僅限於原 Windows 系統解密")
        return _dpapi_unprotect(blob[8:], mid)

    min_len = len(_BLOB_MAGIC) + 16 + 32
    if len(blob) < min_len or not blob.startswith(_BLOB_MAGIC):
        raise ValueError("無效的授權憑證格式")

    mid = machine_id or compute_machine_id()
    key = _derive_fallback_key(mid)
    nonce_start = len(_BLOB_MAGIC)
    nonce_end = nonce_start + 16
    nonce = blob[nonce_start:nonce_end]
    cipher = blob[nonce_end:-32]
    mac = blob[-32:]

    expected_mac = hmac.new(key, _BLOB_MAGIC + nonce + cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expected_mac):
        raise ValueError("授權憑證驗證失敗或檔案已遭篡改")

    stream = _keystream(key, nonce, len(cipher))
    return bytes(a ^ b for a, b in zip(cipher, stream))


class LicenseService:
    """負責 Lemon Squeezy 授權啟用、驗證、反啟用與本機加密憑證管理。"""

    def __init__(self, base_dir: Path | None = None, machine_id: str | None = None) -> None:
        self._dir: Path = base_dir or get_app_data_dir()
        self._dir.mkdir(parents=True, exist_ok=True)
        self._license_path: Path = self._dir / "license.dat"
        self._machine_id: str = machine_id or compute_machine_id()

    @property
    def machine_id(self) -> str:
        return self._machine_id

    @property
    def license_file_path(self) -> Path:
        return self._license_path

    def load_record(self) -> LicenseRecord | None:
        """讀取並解密本機 license.dat；若不存在或損毀則回傳 None。"""
        if not self._license_path.is_file():
            return None
        try:
            blob = self._license_path.read_bytes()
            raw_json = decrypt_license_blob(blob, machine_id=self._machine_id).decode("utf-8")
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict):
                typed: dict[str, object] = {str(k): v for k, v in parsed.items()}
                return LicenseRecord.from_dict(typed)
        except Exception:
            return None
        return None

    def save_record(self, record: LicenseRecord) -> None:
        """將授權憑證加密後以原子寫入保存至 license.dat。"""
        payload = json.dumps(record.to_dict(), ensure_ascii=False).encode("utf-8")
        encrypted = encrypt_license_blob(payload, machine_id=self._machine_id)
        tmp_path = self._license_path.with_suffix(".tmp.dat")
        tmp_path.write_bytes(encrypted)
        os.replace(tmp_path, self._license_path)

    def clear_record(self) -> None:
        """刪除本機保存的授權憑證。"""
        if self._license_path.exists():
            try:
                self._license_path.unlink()
            except OSError:
                pass

    def current_state(self, now_utc: datetime | None = None) -> tuple[LicenseTier, LicenseStatus, int, LicenseRecord | None]:
        """評估目前有效的授權層級、狀態、離線寬限剩餘天數與憑證紀錄。"""
        record = self.load_record()
        tier, status, grace_days = evaluate_license_record(
            record=record,
            current_machine_id=self._machine_id,
            now_utc=now_utc,
        )
        return tier, status, grace_days, record

    def current_entitlements(self, now_utc: datetime | None = None) -> FeatureEntitlements:
        """取得目前使用者實際可用的功能權限矩陣。"""
        tier, _, _, _ = self.current_state(now_utc=now_utc)
        return get_entitlements(tier)

    def _post_lemon_squeezy(self, endpoint: str, body: dict[str, str]) -> dict[str, object]:
        url = f"{LEMON_SQUEEZY_API_BASE.rstrip('/')}{endpoint}"
        data_bytes = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data_bytes,
            method="POST",
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": f"{APP_NAME}/2.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=_API_TIMEOUT_SEC) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return {str(k): v for k, v in parsed.items()}
                raise RuntimeError("授權伺服器回傳格式無效")
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            try:
                err_json = json.loads(err_body)
                if isinstance(err_json, dict) and err_json.get("error"):
                    raise RuntimeError(str(err_json["error"])) from exc
            except ValueError:
                pass
            raise RuntimeError(f"授權伺服器回應錯誤 (HTTP {exc.code})") from exc
        except urllib.error.URLError as exc:
            raise ConnectionError(f"無法連線至授權伺服器：{exc.reason}") from exc

    def _validate_meta(self, response: dict[str, object]) -> tuple[str, str]:
        """檢查 Store ID / Product ID（若有設定）並擷取 email 與到期日。"""
        meta = response.get("meta")
        email = ""
        if isinstance(meta, dict):
            if LEMON_SQUEEZY_STORE_ID is not None:
                store_id = meta.get("store_id")
                if store_id != LEMON_SQUEEZY_STORE_ID:
                    raise RuntimeError("此授權序號不屬於本商店產品")
            if LEMON_SQUEEZY_PRODUCT_ID is not None:
                product_id = meta.get("product_id")
                if product_id != LEMON_SQUEEZY_PRODUCT_ID:
                    raise RuntimeError("此授權序號不適用於 WindCut Studio Pro")
            email = str(meta.get("customer_email", "") or "")

        expires_at = ""
        lkey = response.get("license_key")
        if isinstance(lkey, dict):
            raw_exp = lkey.get("expires_at")
            if isinstance(raw_exp, str):
                expires_at = raw_exp
        return email, expires_at

    def activate(self, license_key: str) -> LicenseOperationResult:
        """啟用授權序號（對接 Lemon Squeezy /v1/licenses/activate）。"""
        cleaned_key = license_key.strip()
        if not cleaned_key:
            return LicenseOperationResult(
                success=False,
                tier="free",
                status="unactivated",
                grace_days_left=0,
                message="請輸入授權序號。",
            )

        now_iso = datetime.now(timezone.utc).isoformat()
        if is_dev_mode_enabled() and cleaned_key == _DEV_PRO_KEY:
            rec = LicenseRecord(
                license_key=cleaned_key,
                instance_id=f"dev-{self._machine_id[:12]}",
                machine_id=self._machine_id,
                tier="pro",
                status="active",
                customer_email="dev@windcut.local",
                activated_at_iso=now_iso,
                last_verified_at_iso=now_iso,
                expires_at_iso="",
            )
            self.save_record(rec)
            return LicenseOperationResult(
                success=True,
                tier="pro",
                status="active",
                grace_days_left=14,
                message="已透過開發模式測試序號啟用 WindCut Studio Pro。",
                record=rec,
            )

        instance_name = f"{platform.node() or 'Workstation'}-{self._machine_id[:8]}"
        try:
            resp = self._post_lemon_squeezy(
                "/v1/licenses/activate",
                {"license_key": cleaned_key, "instance_name": instance_name},
            )
            if not bool(resp.get("activated", False)):
                err_msg = str(resp.get("error", "授權啟用失敗，請確認序號與啟用裝置數量上限。"))
                return LicenseOperationResult(
                    success=False,
                    tier="free",
                    status="invalid",
                    grace_days_left=0,
                    message=err_msg,
                )

            email, expires_at = self._validate_meta(resp)
            inst = resp.get("instance")
            inst_id = ""
            if isinstance(inst, dict):
                inst_id = str(inst.get("id", ""))

            rec = LicenseRecord(
                license_key=cleaned_key,
                instance_id=inst_id,
                machine_id=self._machine_id,
                tier="pro",
                status="active",
                customer_email=email,
                activated_at_iso=now_iso,
                last_verified_at_iso=now_iso,
                expires_at_iso=expires_at,
            )
            self.save_record(rec)
            return LicenseOperationResult(
                success=True,
                tier="pro",
                status="active",
                grace_days_left=14,
                message="Pro 授權啟用成功！已解鎖全部商業專業功能。",
                record=rec,
            )
        except Exception as exc:
            return LicenseOperationResult(
                success=False,
                tier="free",
                status="unactivated",
                grace_days_left=0,
                message=str(exc),
            )

    def deactivate(self) -> LicenseOperationResult:
        """反啟用移機（對接 Lemon Squeezy /v1/licenses/deactivate），成功後清除本機憑證。"""
        rec = self.load_record()
        if rec is None:
            self.clear_record()
            return LicenseOperationResult(
                success=True,
                tier="free",
                status="unactivated",
                grace_days_left=0,
                message="目前無啟用中的授權。",
            )

        if is_dev_mode_enabled() and rec.license_key == _DEV_PRO_KEY:
            self.clear_record()
            return LicenseOperationResult(
                success=True,
                tier="free",
                status="unactivated",
                grace_days_left=0,
                message="已反啟用開發測試授權，目前已切換回 Free 試用版。",
            )

        try:
            resp = self._post_lemon_squeezy(
                "/v1/licenses/deactivate",
                {"license_key": rec.license_key, "instance_id": rec.instance_id},
            )
            if not bool(resp.get("deactivated", False)):
                err_msg = str(resp.get("error", "反啟用失敗，請確認網路連線後重試。"))
                return LicenseOperationResult(
                    success=False,
                    tier="pro",
                    status=rec.status,
                    grace_days_left=0,
                    message=err_msg,
                    record=rec,
                )
            self.clear_record()
            return LicenseOperationResult(
                success=True,
                tier="free",
                status="unactivated",
                grace_days_left=0,
                message="已成功釋放本機授權名額，您可在其他電腦重新啟用。",
            )
        except Exception as exc:
            return LicenseOperationResult(
                success=False,
                tier="pro",
                status=rec.status,
                grace_days_left=0,
                message=f"反啟用請求失敗：{exc}",
                record=rec,
            )

    def refresh_online_silently(self) -> LicenseOperationResult:
        """背景靜默續驗既有授權（支援離線 14 天寬限期保護）。"""
        rec = self.load_record()
        if rec is None:
            return LicenseOperationResult(
                success=False,
                tier="free",
                status="unactivated",
                grace_days_left=0,
                message="",
            )

        tier, status, grace_days = evaluate_license_record(rec, self._machine_id)
        if is_dev_mode_enabled() and rec.license_key == _DEV_PRO_KEY:
            return LicenseOperationResult(
                success=(tier == "pro"),
                tier=tier,
                status=status,
                grace_days_left=grace_days,
                message="",
                record=rec,
            )

        try:
            resp = self._post_lemon_squeezy(
                "/v1/licenses/validate",
                {"license_key": rec.license_key, "instance_id": rec.instance_id},
            )
            valid = bool(resp.get("valid", False))
            if not valid:
                self.clear_record()
                return LicenseOperationResult(
                    success=False,
                    tier="free",
                    status="invalid",
                    grace_days_left=0,
                    message=str(resp.get("error", "授權已失效或遭撤銷")),
                )

            email, expires_at = self._validate_meta(resp)
            now_iso = datetime.now(timezone.utc).isoformat()
            updated = LicenseRecord(
                license_key=rec.license_key,
                instance_id=rec.instance_id,
                machine_id=rec.machine_id,
                tier="pro",
                status="active",
                customer_email=email or rec.customer_email,
                activated_at_iso=rec.activated_at_iso or now_iso,
                last_verified_at_iso=now_iso,
                expires_at_iso=expires_at,
            )
            self.save_record(updated)
            return LicenseOperationResult(
                success=True,
                tier="pro",
                status="active",
                grace_days_left=14,
                message="",
                record=updated,
            )
        except ConnectionError:
            # 斷網時於 14 天離線寬限期內靜默保留 Pro 權益
            if tier == "pro":
                offline_rec = LicenseRecord(
                    license_key=rec.license_key,
                    instance_id=rec.instance_id,
                    machine_id=rec.machine_id,
                    tier=rec.tier,
                    status="offline_grace",
                    customer_email=rec.customer_email,
                    activated_at_iso=rec.activated_at_iso,
                    last_verified_at_iso=rec.last_verified_at_iso,
                    expires_at_iso=rec.expires_at_iso,
                )
                self.save_record(offline_rec)
            return LicenseOperationResult(
                success=(tier == "pro"),
                tier=tier,
                status="offline_grace" if tier == "pro" else status,
                grace_days_left=grace_days,
                message="",
                record=rec,
            )
        except Exception as exc:
            return LicenseOperationResult(
                success=(tier == "pro"),
                tier=tier,
                status=status,
                grace_days_left=grace_days,
                message=str(exc),
                record=rec,
            )
