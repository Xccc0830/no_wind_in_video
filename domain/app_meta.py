from __future__ import annotations

APP_NAME: str = "WindCut Studio"
APP_VERSION: str = "2.1.0"
PUBLISHER: str = "WindCut Audio Lab"

WEBSITE_URL: str = "https://windcut.audio"
BUY_PRO_URL: str = "https://store.windcut.audio/checkout/buy/windcut-studio-pro"
SUPPORT_EMAIL: str = "support@windcut.audio"

GITHUB_OWNER: str = "Xccc0830"
GITHUB_REPO: str = "no_wind_in_video"
GITHUB_REPO_FULL: str = f"{GITHUB_OWNER}/{GITHUB_REPO}"

# Lemon Squeezy 授權 API 設定（正式上線時填入商店與商品 ID 即可啟用嚴格跨品項校驗）
LEMON_SQUEEZY_API_BASE: str = "https://api.lemonsqueezy.com"
LEMON_SQUEEZY_STORE_ID: int | None = None
LEMON_SQUEEZY_PRODUCT_ID: int | None = None

# 使用者端一鍵下載的 LGPL 共享建置版本 FFmpeg（不含 GPL 靜態元件）
FFMPEG_LGPL_WIN64_URL: str = (
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
    "ffmpeg-master-latest-win64-lgpl-shared.zip"
)
