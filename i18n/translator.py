from __future__ import annotations

import json
import locale
import sys
from pathlib import Path
from typing import Literal

LanguageCode = Literal["zh_TW", "en_US"]

_CURRENT_LANG: LanguageCode = "zh_TW"
_CACHE: dict[LanguageCode, dict[str, str]] = {}


def _resolve_i18n_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if isinstance(meipass, str) and meipass:
        cand = Path(meipass) / "i18n"
        if cand.is_dir():
            return cand
    return Path(__file__).resolve().parent


def detect_system_language() -> LanguageCode:
    """自動偵測作業系統語系（繁體中文環境預設 zh_TW，其餘預設 en_US）。"""
    candidates: list[str] = []
    try:
        loc_lang, _ = locale.getlocale()
        if loc_lang:
            candidates.append(loc_lang)
    except Exception:
        pass
    try:
        default_loc = locale.getdefaultlocale()  # type: ignore[deprecated]
        if default_loc and default_loc[0]:
            candidates.append(default_loc[0])
    except Exception:
        pass

    for item in candidates:
        low = item.lower().replace("-", "_")
        if any(tag in low for tag in ("zh_tw", "zh_hk", "zh_mo", "zh_hant", "chinese (traditional)")):
            return "zh_TW"
    return "en_US"


def load_translation_table(lang: LanguageCode) -> dict[str, str]:
    """載入並快取指定語系的 JSON 翻譯對照表。"""
    if lang in _CACHE:
        return _CACHE[lang]

    path = _resolve_i18n_dir() / f"{lang}.json"
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    table: dict[str, str] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(k, str) and isinstance(v, str):
                table[k] = v
    _CACHE[lang] = table
    return table


def set_language(lang: str) -> LanguageCode:
    """切換目前全域顯示語系，無效語系代碼將回退至 zh_TW。"""
    global _CURRENT_LANG
    normalized: LanguageCode = "en_US" if lang == "en_US" else "zh_TW"
    _CURRENT_LANG = normalized
    load_translation_table(normalized)
    return normalized


def get_language() -> LanguageCode:
    """取得目前作用中的顯示語系代碼。"""
    return _CURRENT_LANG


def tr(key: str, **kwargs: object) -> str:
    """依目前語系查找翻譯鍵並格式化參數；找不到鍵時回退英文表或原始鍵名。"""
    table = load_translation_table(_CURRENT_LANG)
    template = table.get(key)
    if template is None and _CURRENT_LANG != "en_US":
        template = load_translation_table("en_US").get(key)
    if template is None:
        return key
    if not kwargs:
        return template
    try:
        return template.format(**kwargs)
    except (KeyError, ValueError):
        return template
