# WindCut Studio v2.0

**專為 Windows 運動相機（針對 GoPro Hero 8 等裝置最佳化）打造的商業級降風噪與車輛聲浪強化桌面工作站**

[![Release Build](https://img.shields.io/github/v/release/Xccc0830/no_wind_in_video?label=GitHub%20Release&color=10B981)](https://github.com/Xccc0830/no_wind_in_video/releases)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)](https://www.python.org/)
[![License Compliance](https://img.shields.io/badge/Dependencies-BSD%20%2F%20MIT%20%2F%20LGPLv3-38BDF8)](legal/THIRD_PARTY_LICENSES.txt)

WindCut Studio v2.0 結合 **七階段常數記憶體聲學處理管線**、**雙麥非對稱側風避風融合**、**立體聲相干抑風** 與 **引擎諧波保護**，在大幅衰減高速騎乘／行車風切聲的同時，完整保留摩托車與汽車排氣聲浪的飽滿厚實與高轉速清脆層次，並透過無損視訊封裝（`-c:v copy`）保留原廠畫質與 GoPro GPMF 遙測數據。

---

## 一、快速下載與安裝

### 方式 A：直接下載 Windows 安裝精靈（推薦一般使用者）

1. 前往本專案的 **[GitHub Releases 頁面](https://github.com/Xccc0830/no_wind_in_video/releases)**。
2. 下載最新版本的 **`WindCutStudio_Setup_2.0.0.exe`**（可對照 `SHA256SUMS.txt` 驗證檔案完整性）。
3. 執行安裝精靈：
   - 閱讀並同意 EULA 最終使用者授權合約。
   - 建議勾選 **「建立桌面捷徑」** 與 **「在影片檔案右鍵選單加入『使用 WindCut 去風噪』」**。
4. 安裝完成後啟動程式，依 **首次啟動精靈** 一鍵下載 LGPL 共享版 FFmpeg 至本機即可開始使用。

### 方式 B：從原始碼執行（開發者適用）

> 環境需求：Windows 10/11 或 Linux、Python 3.11 / 3.12。

```bash
# 1. 複製專案
git clone https://github.com/Xccc0830/no_wind_in_video.git
cd no_wind_in_video

# 2. 建立虛擬環境並安裝商業合規依賴套件
python -m venv .venv

# Windows (PowerShell):
.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install --upgrade pip
pip install -r requirements.txt

# 3. 產生應用程式圖示與安裝精靈橫幅（選用）
python scripts/generate_assets.py

# 4. 啟動 WindCut Studio v2.0
python main.py
```

> 若希望於本地端無網路測試完整 Pro 功能，請參閱下方 [開發測試模式](#七開發測試模式與商業發版設定)。

---

## 二、完整操作教學

### 1. 首次啟動精靈（Onboarding Wizard）

首次開啟 WindCut Studio v2.0 時會顯示兩步驟引導精靈：

- **步驟 1（授權合約 EULA）**：顯示產品核心亮點與最終使用者授權合約，勾選「我已閱讀並同意上述最終使用者授權合約 (EULA)」後點選 **「下一步」**。
- **步驟 2（硬體與 FFmpeg 檢測）**：
  - 自動偵測本機 CPU 邏輯核心數與建議平行數。
  - 若系統尚未安裝 FFmpeg，可直接點擊 **「一鍵下載 LGPL 版 FFmpeg」**（自動下載至 `%LOCALAPPDATA%\WindCutStudio\bin\`），或點擊 **「指定本機 FFmpeg 資料夾」** 指向您既有的 FFmpeg / FFprobe 路徑。

---

### 2. 三大預設模式與匯出選項

主視窗頂部提供針對不同騎乘／駕駛情境最佳化的三種一鍵模式：

| 模式名稱 | 適用場景 | 聲學調校重點 |
| :--- | :--- | :--- |
| **標準均衡** (`Balanced`) | 日常街騎、山道錄影、行車記錄 | 65 Hz 適度高通、均衡相干抑風與適度排氣飽滿感 |
| **排氣聲浪強化** (`Exhaust Boost`) | 改裝排氣管、高轉拉轉聲浪錄製 | 45 Hz 低切保留低頻共鳴、強化 160 Hz 厚實度與 2.4 kHz 清晰度、較高諧波保護權重 |
| **高速強風抑制** (`High-Speed Wind`) | 西濱高速、無風鏡重機、強側風環境 | 95 Hz 陡峭高通、高強度相干抑風與深度頻譜降噪，優先保證語音與車聲乾淨度 |

**匯出控制選項說明：**
- **拖入即自動開始**：開啟後，只要拖曳影片或透過監控資料夾偵測到新檔，立即自動排程處理。
- **-14 LUFS 標準化**：依照 ITU-R BS.1770-4 雙閘門量測響度並以兩階段串流精準標準化至 `-14.0 LUFS`，同時將 4x 超取樣真實峰值鎖定在 `-1.0 dBTP` 以下，避免上傳 YouTube 遭平台壓縮破音。
- **保留原音軌**：於輸出的 MP4 檔中保留原始音訊為第 2 音軌（Track 1 為降風噪強化音軌 AAC 320k，Track 2 為原始音軌 AAC 192k），方便後期剪輯軟體自由切換。
- **僅輸出 24-bit WAV** *(Pro)*：跳過視訊封裝，直接輸出未壓縮 `48kHz / 24-bit` 母帶級 WAV 音檔。
- **平行數 (Workers)** *(Pro)*：依 CPU 核心數同時處理多支影片（4 核心以上建議預設 `2`，最高可設 `6`）。程式啟動時已內建 BLAS 執行緒節流 (`OMP_NUM_THREADS=2`)，防止平行運算互相搶佔 CPU。

---

### 3. GoPro Hero 8 RAW `.WAV` 側錄與 GPMF 遙測自動保護

- **RAW `.WAV` 無損音軌接管**：當 GoPro 開啟「RAW 音訊」功能錄影時，記憶卡同目錄會產生同名 `.WAV` 檔（例如 `GH010123.MP4` 搭配 `GH010123.WAV`）。拖入 MP4 時，WindCut Studio 會**自動偵測並優先接管未經 AAC 壓縮的 `.WAV` 進行處理**，再重新封裝回影片。
- **零重編碼畫質與遙測保留**：影像串流採用 `-c:v copy` 無損直通封裝，並自動保留 GoPro GPMF GPS／加速度／陀螺儀遙測資料軌（`-map 0:d? -copy_unknown -c:d copy`），輸出卡片將顯示 **`RAW音軌`** 與 **`GPMF遙測`** 徽章。

---

### 4. 專業調音師面板與 10 秒即時試聽

點擊頂部 **「專業調音師 ▸」** 可展開進階微調面板（預設收合維持介面極簡）：

1. **自訂預設檔管理**：可將微調參數儲存為自訂名稱（如「山道重機 9000 轉」）或隨時恢復模式預設值 *(儲存／刪除需 Pro 授權)*。
2. **2×2 精準微調滑桿**：
   - **高通濾波截止頻率 (`20–140 Hz`)**：控制低頻風壓切除起點。
   - **排氣厚實度 (`-2.0 ~ +10.0 dB` @ 160 Hz)**：調整排氣管低中頻共鳴厚度。
   - **拉轉清脆度 (`-2.0 ~ +8.0 dB` @ 2.4 kHz)**：強化引擎機械與高轉咬合細節。
   - **立體聲相干抑風強度 (`0% – 100%`)**：調整雙麥克風隨機非相干風噪的壓制力度。
3. **10 秒即時快取試聽**：
   - 選擇清單中的影片與起始秒數，點擊 **「套用目前參數試聽 10 秒」**。
   - 系統會將抽取的原始 10 秒 WAV 快取至暫存目錄；之後反覆調整滑桿試聽**免重跑 FFmpeg 抽音**，數秒內即可立即試聽比較！

---

### 5. 底部 A/B 零延遲監聽工作台與快捷鍵

- **雙模式聲學示波器**：
  - **振幅波形**：鋼藍色為原始音訊包絡、翡翠綠色為降風噪強化版包絡，直觀對比風噪消除幅度。
  - **頻譜熱力圖**：以 `30 Hz – 12 kHz` 對數頻率刻度繪製高對比時頻熱力圖，清楚檢視低頻風切聲是否已被乾淨濾除且引擎諧波完整保留。
  - **點擊／拖曳跳轉**：在示波器畫布任意水平位置點擊或拖曳，立即跳轉播放進度。
- **零延遲無縫切換**：播放途中可隨時切換 **`A 原音`** 與 **`B 降風噪強化版`**，在完全相同的取樣點瞬間切換不卡頓。

| 全域快捷鍵 | 功能 |
| :---: | :--- |
| **`Space`** | 播放 / 暫停 A/B 試聽 |
| **`Tab`** | 於同取樣點瞬時切換 **A 原音** ↔ **B 降風噪強化版** |

---

### 6. 監控資料夾與 Windows 右鍵選單批次整合

- **監控資料夾 *(Pro)***：點擊 **「監控資料夾」** 選擇運動相機記憶卡匯入目錄後，服務每 `2.5 秒` 掃描一次；透過**雙重靜止檢測**（檔案大小與修改時間連續兩次掃描完全一致）確認複製完成後自動加入排程並略過 `_WindCut` 產出檔。
- **Windows 檔案總管右鍵選單**：安裝精靈會為 `.mp4` / `.mov` / `.mkv` / `.avi` / `.m4v` 註冊 **「使用 WindCut 去風噪」**。框選多支影片按右鍵啟動時，內建的 `QLocalServer / QLocalSocket` 單實例 IPC 會將所有檔案彙整至同一個工作站視窗排程處理，不會重複開啟多個程式視窗。

---

## 三、七階段常數記憶體聲學管線架構

本引擎以 **`60 秒核心段 + 2 秒前後緩衝 + 150 ms 餘弦 Overlap-Save`** 分段串流處理，無論處理 1 分鐘或 2 小時的長片皆維持常數記憶體佔用，且輸出總取樣數與原音逐取樣精確對齊：

```mermaid
flowchart LR
    A["輸入音訊<br/>(GoPro RAW WAV / 影片抽音)"] --> S1["1. 短時削波修復<br/>CubicSpline 重建 <=56 samples"]
    S1 --> S2["2. 雙麥側風避風融合<br/>25~200Hz >4dB 自動借用背風側"]
    S2 --> S3["3. 立體聲相干抑風<br/>MSC <2400Hz 壓制非相干風噪"]
    S3 --> S4["4. 核心降風噪與動態混音<br/>Pro DSP / ONNX U-Net + 頻譜平坦度"]
    S4 --> S5["5. 引擎諧波保護<br/>15-bin 中位數基底補回 115~4800Hz 尖峰"]
    S5 --> S6["6. CommercialDspRack 母帶重塑<br/>4階高通 + 3段EQ + Tanh + RMS壓縮 + Lookahead限幅"]
    S6 --> S7["7. 雙閘門響度標準化 (Pass 2)<br/>-14 LUFS / 4x超取樣 <= -1.0 dBTP"]
    S7 --> OUT["無損封裝輸出<br/>_WindCut.mp4 (AAC 320k + GPMF) / 24-bit WAV"]
```

> 註：若將自訓練的 `wind_unet.onnx` 模型檔放入 `models/` 並安裝 `onnxruntime-directml`（需 Pro 授權），引擎將自動無縫升級為 AI 加速推論後端。

---

## 四、商業授權方案比較（Free vs. Pro）

| 功能項目 | Free 試用版 | Pro 專業買斷版 |
| :--- | :---: | :---: |
| A/B 波形／對數頻譜示波器檢視 | ✅ 完整支援 | ✅ 完整支援 |
| 專業調音師面板 & 10 秒即時快取試聽 | ✅ 完整支援 | ✅ 完整支援 |
| 單支影片／音訊匯出長度 | 最長前 **45 秒** | **無限制** |
| 多核心平行處理排程數 | 鎖定 **1 支** | **1 – 6 支**（依 CPU 核心） |
| 監控資料夾（Watch Folder）自動轉檔 | ❌ | ✅ |
| 僅輸出 `24-bit / 48kHz` 母帶 WAV | ❌ | ✅ |
| 儲存／管理自訂調音預設檔 | ❌ | ✅ |
| ONNX AI 加速推論後端（DirectML/CUDA） | ❌ | ✅ |
| 離線驗證寬限期 | — | **14 天離線正常使用** |

- 所有授權憑證於 Windows 使用原生 **DPAPI** (`CryptProtectData`) 加密綁定硬體指紋儲存於 `%APPDATA%\WindCutStudio\license.dat`，更換電腦可隨時於授權視窗執行 **「反啟用移機」** 釋放名額。

---

## 五、語言切換與客服除錯支援

- **即時雙語切換**：支援 **繁體中文（`zh_TW`）** 與 **英文（`en_US`）**，首次啟動自動依系統語系判斷，亦可隨時點擊右上角語系按鈕即時切換並保存偏好。
- **一鍵匯出客服診斷包**：點擊右上角 **「說明 / 關於」 → 「一鍵匯出客服診斷包 (.zip)」**，自動彙整系統硬體資訊、**已自動遮罩個人路徑與媒體檔名**的脫敏 `settings.json` 與 `windcut.log`，安全寄送至技術支援信箱排查問題。
- **自動檢查更新**：啟動後 3 秒自動於背景檢查 GitHub Releases 最新版本；若有新版將在右上角顯示通知徽章，支援瀏覽 Release Notes 與 SHA-256 校驗下載安裝檔。

---

## 六、自動化驗收測試與專案架構

```bash
# 執行商業驗收測試套件（包含聲學管線、授權與 DPAPI、雙語 i18n 對齊測試）
pytest -v
```

```text
windcut-studio/
├── domain/          # 強型別模型、商業授權策略與 app_meta.py
├── engine/          # 七階段串流管線、CommercialDspRack (BSD)、DSP Pro 與 AI 後端
├── services/        # FFmpeg LGPL 管理、Lemon Squeezy 授權、更新檢查、診斷包、A/B 播放器
├── ui/              # PySide6 深色商業工作站介面、示波器、調音面板、精靈與對話框
├── i18n/            # zh_TW.json / en_US.json 多國語系表與 translator.py
├── legal/           # 雙語 EULA 與第三方開源授權聲明 (無 GPL 捆綁風險)
├── tests/           # pytest 自動化商業驗收測試
├── scripts/         # QPainter + Pillow 圖示與安裝精靈橫幅產生器
├── installer/       # Inno Setup 6 安裝精靈腳本 (UTF-8 with BOM)
└── .github/workflows/release.yml  # CI 測試、PyInstaller 打包、選配數位簽章與自動發版
```

---

## 七、開發測試模式與商業發版設定

### 本地測試 Pro 功能（無須連網序號）
僅於非正式打包環境下設定環境變數 `WINDCUT_DEV_MODE=1`：
```powershell
# Windows PowerShell
$env:WINDCUT_DEV_MODE="1"
python main.py
```
開啟右上角授權視窗並輸入測試序號 **`WINDCUT-DEV-PRO-2026`**，即可在本地完整測試 Pro 解鎖與反啟用流程（正式 PyInstaller 封裝版已強制停用此後門）。

### 上架商業販售前設定檢查清單
1. 修改 [`domain/app_meta.py`](domain/app_meta.py)：填入您的 `LEMON_SQUEEZY_STORE_ID`、`LEMON_SQUEEZY_PRODUCT_ID`、`BUY_PRO_URL`、`WEBSITE_URL` 與 `SUPPORT_EMAIL`。
2. （選配）於 GitHub Repository **Settings → Secrets** 新增 `WINDOWS_CERT_PFX_BASE64` 與 `WINDOWS_CERT_PASSWORD` 以啟用 Windows Authenticode 自動數位簽章。
3. 推送版本標籤即可自動觸發 CI 編譯與上架 GitHub Releases：
   ```bash
   git tag v2.0.0
   git push origin v2.0.0
   ```
