from __future__ import annotations

import json
import os
from pathlib import Path

from domain.models import AppSettings, CustomPreset


def get_app_data_dir() -> Path:
    """取得應用程式資料目錄（Windows 為 %APPDATA%/WindCutStudio，其餘平台回退 ~/.config/WindCutStudio）。"""
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        base = Path(appdata) / "WindCutStudio"
    else:
        base = Path.home() / ".config" / "WindCutStudio"
    base.mkdir(parents=True, exist_ok=True)
    return base


class SettingsStore:
    """負責持久化偏好設定 (settings.json) 與自訂預設檔 (custom_presets.json)。"""

    def __init__(self, base_dir: Path | None = None) -> None:
        self._dir: Path = base_dir or get_app_data_dir()
        self._dir.mkdir(parents=True, exist_ok=True)
        self._settings_path: Path = self._dir / "settings.json"
        self._presets_path: Path = self._dir / "custom_presets.json"

    @property
    def base_dir(self) -> Path:
        """回傳設定檔所在資料夾路徑。"""
        return self._dir

    def load_settings(self) -> AppSettings:
        """讀取使用者偏好設定，若檔案不存在或毀損則回傳預設值。"""
        if not self._settings_path.is_file():
            return AppSettings()
        try:
            raw_text = self._settings_path.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
            if isinstance(parsed, dict):
                typed_dict: dict[str, object] = {str(k): v for k, v in parsed.items()}
                return AppSettings.from_dict(typed_dict)
        except (OSError, ValueError, TypeError):
            pass
        return AppSettings()

    def save_settings(self, settings: AppSettings) -> None:
        """以原子寫入方式保存偏好設定至 settings.json。"""
        tmp_path = self._settings_path.with_suffix(".tmp.json")
        payload = json.dumps(settings.to_dict(), ensure_ascii=False, indent=2)
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self._settings_path)

    def load_custom_presets(self) -> list[CustomPreset]:
        """讀取所有使用者自訂調音預設檔。"""
        if not self._presets_path.is_file():
            return []
        try:
            raw_text = self._presets_path.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
            if isinstance(parsed, list):
                presets: list[CustomPreset] = []
                for item in parsed:
                    if isinstance(item, dict):
                        typed_item: dict[str, object] = {str(k): v for k, v in item.items()}
                        presets.append(CustomPreset.from_dict(typed_item))
                return presets
        except (OSError, ValueError, TypeError):
            pass
        return []

    def save_custom_presets(self, presets: list[CustomPreset]) -> None:
        """以原子寫入方式保存自訂調音預設檔至 custom_presets.json。"""
        tmp_path = self._presets_path.with_suffix(".tmp.json")
        payload = json.dumps([p.to_dict() for p in presets], ensure_ascii=False, indent=2)
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self._presets_path)
