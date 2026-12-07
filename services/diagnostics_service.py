from __future__ import annotations

import json
import os
import platform
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from domain.app_meta import APP_NAME, APP_VERSION
from domain.models import AppSettings
from services.ffmpeg_service import check_ffmpeg_status
from services.settings_store import get_app_data_dir

_USER_HOME_RE = re.compile(r"([A-Za-z]:\\Users\\[^\\/:*?\"<>|\s]+|/home/[^/\s]+|/Users/[^/\s]+)")
_MEDIA_NAME_RE = re.compile(r"[^\s\\/:*?\"<>|]+\.(?:mp4|mov|mkv|avi|m4v|wav)\b", re.IGNORECASE)


def sanitize_diagnostic_text(text: str) -> str:
    """移除日誌中的個人使用者目錄與媒體檔名，確保客服除錯包不外洩隱私。"""
    redacted = _USER_HOME_RE.sub("<USER_HOME>", text)
    redacted = _MEDIA_NAME_RE.sub("<MEDIA_FILE>", redacted)
    return redacted


def sanitize_settings(settings: AppSettings) -> dict[str, object]:
    """回傳已遮罩本機路徑的脫敏偏好設定字典。"""
    data = settings.to_dict()
    if settings.watch_folder_path:
        data["watch_folder_path"] = "[REDACTED_FOLDER]"
    if settings.custom_ffmpeg_dir:
        data["custom_ffmpeg_dir"] = "[CUSTOM_FFMPEG_CONFIGURED]"
    return data


def export_diagnostics_zip(
    output_zip_path: Path,
    settings: AppSettings,
    license_tier: str,
    license_status: str,
    machine_id_prefix: str = "",
) -> Path:
    """將脫敏設定、錯誤日誌與系統軟硬體資訊打包為客服診斷包 (.zip)。"""
    output_zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = output_zip_path.with_name(f".{output_zip_path.stem}.tmp.zip")

    ff_ok, _, ff_msg = check_ffmpeg_status(settings.custom_ffmpeg_dir)
    sys_info: dict[str, object] = {
        "app_name": APP_NAME,
        "app_version": APP_VERSION,
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "os": platform.platform(),
        "machine_arch": platform.machine(),
        "python_version": sys.version.split()[0],
        "cpu_logical_cores": os.cpu_count() or 0,
        "license_tier": license_tier,
        "license_status": license_status,
        "machine_id_prefix": machine_id_prefix[:8] if machine_id_prefix else "",
        "ffmpeg_available": ff_ok,
        "ffmpeg_summary": sanitize_diagnostic_text(ff_msg),
    }

    log_path = get_app_data_dir() / "windcut.log"
    if log_path.is_file():
        raw_log = log_path.read_text(encoding="utf-8", errors="replace")
        # 僅取最後 120 KB 避免壓縮包過大
        tail_log = raw_log[-122880:]
        sanitized_log = sanitize_diagnostic_text(tail_log)
    else:
        sanitized_log = "(No windcut.log recorded yet)"

    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "system_info.json",
                json.dumps(sys_info, ensure_ascii=False, indent=2),
            )
            zf.writestr(
                "settings_sanitized.json",
                json.dumps(sanitize_settings(settings), ensure_ascii=False, indent=2),
            )
            zf.writestr("windcut_sanitized.log", sanitized_log)

        os.replace(tmp_zip, output_zip_path)
        return output_zip_path
    finally:
        if tmp_zip.exists():
            try:
                tmp_zip.unlink()
            except OSError:
                pass
