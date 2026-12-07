from __future__ import annotations

import json
from pathlib import Path

from i18n.translator import get_language, load_translation_table, set_language, tr


def test_translation_keys_100_percent_aligned() -> None:
    i18n_dir = Path(__file__).resolve().parent.parent / "i18n"
    zh_data = json.loads((i18n_dir / "zh_TW.json").read_text(encoding="utf-8"))
    en_data = json.loads((i18n_dir / "en_US.json").read_text(encoding="utf-8"))

    assert isinstance(zh_data, dict)
    assert isinstance(en_data, dict)

    zh_keys = set(zh_data.keys())
    en_keys = set(en_data.keys())

    assert zh_keys == en_keys, f"語系鍵不一致：zh獨有={zh_keys - en_keys}，en獨有={en_keys - zh_keys}"
    assert len(zh_keys) > 50

    for key in zh_keys:
        assert isinstance(zh_data[key], str) and zh_data[key].strip()
        assert isinstance(en_data[key], str) and en_data[key].strip()


def test_translator_switching_and_formatting() -> None:
    prev = get_language()
    try:
        load_translation_table("zh_TW")
        load_translation_table("en_US")

        set_language("en_US")
        assert get_language() == "en_US"
        assert "Stereo Wind Shield" in tr("report.wind_shield", pct=85.0)
        assert tr("app.chk.wav_only") == "Master 24-bit WAV Only"

        set_language("zh_TW")
        assert get_language() == "zh_TW"
        assert "避風融合" in tr("report.wind_shield", pct=85.0)
        assert tr("app.chk.wav_only") == "僅輸出 24-bit WAV"
    finally:
        set_language(prev)
