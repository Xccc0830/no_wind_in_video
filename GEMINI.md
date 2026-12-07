# WindCut Studio v2.0 開發規範與商業發行架構上下文

## 專案定位
WindCut Studio v2.0 是一款專為 Windows 運動相機（針對 GoPro Hero 8 等裝置最佳化）設計的市售商業級降風噪與車輛聲浪強化桌面應用程式，全面採用 BSD / MIT / LGPL 相容依賴架構。

## 架構分層規範
本專案採用嚴格的四層分離架構，禁止跨層違規呼叫：

1. `domain/`（領域模型與商業授權策略層）
   - `app_meta.py`：集中管理產品名稱、版本號、出版商、官網、購買結帳網址、客服信箱、GitHub 倉庫與 Lemon Squeezy 商店/商品 ID。
   - `licensing.py`：定義 `LicenseTier`（Free / Pro）、`LicenseRecord`、`FeatureEntitlements` 與 14 天離線寬限期評估函式 `evaluate_license_record`。
   - `models.py`：定義不可變／強型別資料結構（`PresetKey`、`ExportMode`、`TunerOverrides`、`CustomPreset`、`ProcessConfig`、`AcousticReport`、`JobRecord`、`AppSettings`、`PreviewClipResult`）與並行排程建議函式。
   - 不依賴 `engine/`、`services/` 或 `ui/`。

2. `engine/`（核心聲學演算法與串流管線層）
   - `dsp_pro.py`：純訊號處理演算法（短時削波修復 `declip_audio_with_stats`、雙麥非對稱側風避風融合 `fuse_asymmetric_wind_stereo`、立體聲相干抑風 `suppress_uncorrelated_stereo_wind`、引擎諧波保護 `protect_engine_harmonics`、ITU-R BS.1770-4 常數記憶體串流響度與 4x 超取樣真實峰值量測 `StreamingTruePeakLufsMeter`、對數頻譜熱力圖 `compute_log_spectrogram_grid`）。
   - `dsp_rack.py`：純 NumPy / SciPy (BSD 授權) 實作的 `CommercialDspRack`，包含 Audio EQ Cookbook 四段雙二階等化（4 階高通、LowShelf、Peaking EQ、HighShelf）、類比軟飽和激勵器、前饋式 RMS 跨區塊動態壓縮器與 Lookahead 防破音峰值限制器。
   - `backends.py`：降風噪推論後端抽象與實作（`SpectralWindBackend`、`OnnxUNetBackend`、`create_wind_backend` 自動偵測 `models/wind_unet.onnx` 與 `onnxruntime`）。
   - `pipeline.py`：七階段常數記憶體串流管線 `CommercialAudioPipeline`（60 秒核心段 + 2 秒前後緩衝 + 150ms Overlap-Save 餘弦淡入淡出、Pass 2 串流響度標準化與 -1.0 dBTP 峰值鎖定、支援試用版長度上限與 `threading.Event` 即時取消）。

3. `services/`（系統整合與外部商業服務層）
   - `ffmpeg_service.py`：動態解析 FFmpeg / FFprobe（含 `%LOCALAPPDATA%/WindCutStudio/bin/` 與 LGPL 共享建置一鍵下載）、GoPro RAW `.WAV` 側錄自動偵測接管、磁碟空間預檢、`-c:v copy` 無損封裝、GPMF 遙測保留與自動降級、原子寫入、檔案總管定位。
   - `license_service.py`：Lemon Squeezy License API 對接（`/v1/licenses/activate`、`/v1/licenses/validate`、`/v1/licenses/deactivate`）、SHA-256 本機硬體指紋、Windows DPAPI（非 Windows 回退 HMAC 認證加密）儲存於 `%APPDATA%/WindCutStudio/license.dat`、14 天離線寬限與靜默續驗。
   - `updater_service.py`：背景查詢 GitHub Releases API、SemVer 比對與 `SHA256SUMS.txt` 驗證下載。
   - `diagnostics_service.py`：一鍵匯出脫敏客服診斷包（`.zip`），自動遮罩個人路徑與媒體檔名。
   - `audio_player.py`、`watch_folder.py`、`settings_store.py`。

4. `i18n/` & `legal/`
   - `i18n/`：`translator.py`、`zh_TW.json`、`en_US.json`（雙語完整對齊，啟動自動偵測系統語系並支援即時切換）。
   - `legal/`：`EULA_zh_TW.txt`、`EULA_en_US.txt`、`THIRD_PARTY_LICENSES.txt`。

5. `ui/`（PySide6 深色商業工作站介面層）
   - `theme.py`、`scope_widget.py`、`tuner_panel.py`、`main_window.py`、`license_dialog.py`、`onboarding_dialog.py`、`about_dialog.py`。
   - **硬性禁令**：`ui/` 禁止直接撰寫訊號處理公式或呼叫 `subprocess`。

## 程式設計硬性規則
- 所有 `.py` 檔案必須在最上方使用 `from __future__ import annotations`。
- 所有函式與類別皆需完整 Python 3.11+ 型別註解，禁止使用 `Any`。
- 所有註解與預設繁中字串使用台灣繁體中文，英文語系符合專業音訊術語。
- `main.py` 必須在匯入 `numpy`、`scipy`、`PySide6` 之前設定 `OMP_NUM_THREADS=2`、`OPENBLAS_NUM_THREADS=2`、`MKL_NUM_THREADS=2`、`NUMEXPR_NUM_THREADS=2`。
- `installer/windcut_studio.iss` 必須以 `UTF-8 with BOM`（`utf-8-sig`）編碼儲存。
