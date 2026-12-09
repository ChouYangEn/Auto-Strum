# AutoStrum：安裝程式打包 + 匯出功能 + 匯出頁面 —— 開發規劃

> 規劃／調查文件（2026-12-02），保留決策脈絡用；實際狀態以 [PROGRESS.md](../../PROGRESS.md) 為準。

> 規劃者／前端設計者產出，2026-12-02。只含研究、設計、規劃；未修改 repo。
> 實作者一律：**Opus 5.5 extra-high（xhigh）**。合併一律 `git merge --no-ff`。
> 基準：`main` @ 679a01c，`karastrum.__version__` 0.1.0 + Unreleased。

## 0. 產品邊界（使用者已決定，本規劃遵守）

- AutoStrum 只做「**分析 + 樂手練習**」。不加動態背景、多螢幕、排歌單等放映功能；`show.html` 放映模式維持現狀、不擴充。
- 匯出頁與匯出功能**不含任何放映類功能**；歌詞匯出的定位是「把分析結果交給教會既有的放映軟體（OpenLP / FreeShow / ProPresenter / PowerPoint）」。
- 不直接產出專有格式（ProPresenter `.pro`、EasyWorship、FreeShow `.show`）。
- 文件工作新增 `docs/scope.md` 寫下這條邊界（列在 core 軌道）。

---

## 1. 研究結論

### 1.1 本機實測（這台開發機，可重現）

| 項目 | 實測值 | 意義 |
|---|---|---|
| `.venv/Lib/site-packages` 總計 | 約 8.0 GB，其中 `torch`（cu126）6.6 GB | CUDA 版凍結打包不可行（>4 GB） |
| torch 2.8.0 cp311 win_amd64 wheel 下載大小（HTTP HEAD） | CPU 版 619 MB；cu126 版 2,915 MB | 兩者差 2.3 GB；安裝時再依硬體選 |
| torch 以外的依賴 | 磁碟約 1.4 GB（含測試用 selenium、matplotlib 等） | 下載估 0.4–0.5 GB |
| Hugging Face 快取 | faster-whisper large-v3 3.09 GB；wav2vec2 中文 2.55 GB（`pytorch_model.bin` 與 `model.safetensors` **各一份**，重複下載 1.2 GB） | 文件寫的 4.5 GB 低估；可用只抓一份省 1.2 GB（列為 hotfix H2） |
| torch hub 快取 | beat_this + 英文 wav2vec2 共 0.46 GB、silero 31 MB | |
| `imageio-ffmpeg` 內含的 ffmpeg | `ffmpeg 9.0.2-essentials_build-www.gyan.dev`，`--enable-gpl --enable-version3`，含 libx264、libass、libmp3lame、h264_mf/nvenc/qsv/amf | **該執行檔是 GPLv3**（套件本身 BSD-2）。以子行程呼叫不構成衍生著作，但**若由我們放進安裝包轉散布，就要履行 GPL（附條文、提供原始碼取得方式）** |
| 已安裝套件中的非寬鬆授權 | `lameenc` LGPL-3、`soxr` LGPL-2.1、`certifi` MPL-2.0、`tqdm` MPL-2.0+MIT | 都是未修改的獨立 wheel，動態載入，可用；轉散布時要附授權 |
| Edge headless | `msedge.exe --headless --print-to-pdf` 與 `--screenshot` 在本機成功產出 PDF（22,980 bytes）與 PNG | 樂譜 PDF/PNG 可用系統內建 Edge 產生，零新依賴 |
| NVIDIA 驅動 | 610.88（RTX 4070） | cu126 可用 |
| `server.py` | 只用標準庫；yt-dlp、torch 都是延後 import；分析用 `sys.executable analyze.py` 子行程 | 伺服器與網頁可在重型依賴裝好**之前**先啟動 → 首次設定可以做成網頁 |
| 播放器改和弦 | 只能下載 `timeline.json`，**不會存回曲庫** | 匯出若讀曲庫的 timeline 會拿到未修正的和弦（見 4.1 與待決 Q8） |
| `requirements.txt` 的 beat-this | 指向 `archive/main.zip`（未釘版本） | 打包無法重現，列為 hotfix H1 |

### 1.2 打包方案比較

| 方案 | 做法 | 優點 | 問題 | 結論 |
|---|---|---|---|---|
| A. PyInstaller onedir + Inno Setup | 把 Python、torch、全部依賴凍結成資料夾 | 完全離線安裝；授權可行（bootloader 例外：產物可用任何授權散布） | torch+whisperx+transformers+pyannote 的 hidden import 很難收斂；`analyze.py` 以 `sys.executable` 當子行程，要改成多入口；CPU/CUDA 要兩個安裝包（約 1.3 GB／4 GB 以上，超過 GitHub Release 單檔 2 GB 與 Windows exe 4 GB 上限）；yt-dlp 無法單獨更新；未簽章的 PyInstaller 執行檔最常被防毒誤判；**我們變成 GPL ffmpeg、NVIDIA CUDA DLL 的轉散布者** | 不推薦 |
| B. Nuitka | 編譯成 C 再連結 | Apache-2.0；誤判較少（單一部落格說法，未驗證） | 需要 C 編譯器；含 torch 的編譯時間以小時計；體積問題同 A | 不推薦 |
| C. **內嵌 Python + 首次啟動安裝元件 + Inno Setup**（推薦） | 安裝包只放：應用程式原始碼、可重新定位的 CPython 3.11（python-build-standalone）、鎖定版本的需求檔。首次啟動在網頁上依硬體下載 torch、其餘依賴與模型 | 安裝包小（估 30–50 MB）；CPU/CUDA 同一個安裝包；與開發環境同一條程式路徑（沒有凍結專屬 bug）；yt-dlp 可一鍵更新；**不轉散布** torch／NVIDIA／ffmpeg／模型，授權最單純；沒有自製 exe（捷徑指向 `pythonw.exe`），誤判面最小；應用程式更新只換幾 MB | 首次設定需要網路（模型本來就要）；需做好斷線重試與進度；版本漂移要用含雜湊的鎖定檔防止 | **推薦** |
| D. Briefcase（MSI） | 建置時 pip 安裝後包成 MSI | BSD；官方工具 | 依賴在建置時就包進去，體積問題同 A | 不推薦 |
| E. MSIX | Store／側載 | 乾淨移除 | **必須簽章**；執行期下載並執行程式碼與封裝模型不合 | 不推薦 |

安裝程式工具：**Inno Setup**（授權寬鬆；非商業使用免費，官方對商業使用者「請求」購買授權，本專案屬非商業）。NSIS（zlib 授權）也可行，但 Inno 的中文介面、每使用者安裝、解除安裝腳本較省事。

### 1.3 推薦方案細節

**安裝包內容（估 30–50 MB）**

```
{app}\                         預設 %LOCALAPPDATA%\Programs\AutoStrum（不需系統管理員；可選擇「為所有使用者安裝」）
  python\                      python-build-standalone 3.11 install_only（含 pip、tkinter）
  app\                         server.py、analyze.py、karastrum\、tools\、*.html、launcher.pyw、karastrum.ico
  packaging\requirements-*.txt 鎖定檔（含 --hash）
  LICENSE.md、THIRD-PARTY-NOTICES.txt
開始功能表／桌面捷徑 → {app}\python\pythonw.exe "{app}\app\launcher.pyw"
```

**資料位置**

| 內容 | 位置 | 解除安裝時 |
|---|---|---|
| 曲庫（mp3、歌詞、分析結果、匯出快取） | `文件\AutoStrum\library`（可在設定頁改） | **預設保留**，詢問是否刪除 |
| Python 套件環境（torch 等） | `%LOCALAPPDATA%\AutoStrum\env` | 刪除 |
| 模型 | `%LOCALAPPDATA%\AutoStrum\models`（以 `HF_HOME`、`TORCH_HOME` 指過去，不用使用者全域快取，才刪得乾淨） | 詢問（顯示佔用大小） |
| 記錄、設定 | `%LOCALAPPDATA%\AutoStrum\logs`、`settings.json` | 刪除 |

**啟動器 `launcher.pyw`**：tkinter 小視窗（「AutoStrum 執行中」「開啟 AutoStrum」「結束」「開啟記錄資料夾」），設定環境變數（`PYTHONUTF8`、`HF_HOME`、`TORCH_HOME`、`HF_HUB_DISABLE_SYMLINKS_WARNING`）、挑可用的埠、啟動 `server.py` 子行程、開預設瀏覽器。已在執行就只開瀏覽器（沿用 `already_running`）。只綁 127.0.0.1，不會跳防火牆詢問。

**首次設定（網頁 `setup.html`，沿用 job 進度條與 log 面板）**，分三個可獨立安裝的元件：

| 元件 | 內容 | 下載 | 磁碟 | 沒裝時 |
|---|---|---|---|---|
| 基本 | yt-dlp、imageio-ffmpeg、python-pptx | 約 130 MB | 約 150 MB | 仍可開啟已分析的歌、播放器、歌譜、多數匯出 |
| 分析（CPU） | torch CPU + whisperx、demucs、beat_this… | 約 1.1 GB | 約 2.5–3 GB（未實測） | 不能分析新歌 |
| 分析（NVIDIA） | torch cu126 + 同上 | 約 3.4 GB | 約 8 GB | 同上 |
| 模型 | whisper + wav2vec2 + demucs + beat_this + silero | 約 4.9 GB（large-v3、修掉重複後）；CPU 預設改 medium 可再少約 1.5 GB | 同下載 | 第一次分析時才下載也可，但建議在設定頁先抓 |

- 硬體偵測：`nvidia-smi` 存在且驅動版本足夠 → 預設建議 NVIDIA 版，仍可改選 CPU 版；裝完後以 `torch.cuda.is_available()` 驗證，失敗則提示改裝 CPU 版。無 NVIDIA 顯卡 → 只顯示 CPU 版，並說明分析一首約數分鐘（本機 32 執行緒 CPU 實測 2.6 分；舊筆電會更久）。
- 斷線重試：pip `--retries 10 --timeout 60 --resume-retries 5`（或 uv）；模型用 `huggingface_hub.snapshot_download`（可續傳）；每個元件裝完寫 `installed.json`，重開後從未完成的元件繼續。beat_this 的 JKU 伺服器很慢（文件記錄首次約 8 分），進度要顯示位元組數而非只有轉圈。
- 磁碟空間：開始前檢查可用空間並顯示需求。
- 路徑：台灣教會電腦的 Windows 使用者名稱常是中文，`%LOCALAPPDATA%` 會含中文與空白。**驗收必須在含中文＋空白的安裝與資料路徑下跑完一次分析**；若 torch／ctranslate2／ffmpeg 有問題，設定頁要能把 env／models 改到純 ASCII 路徑。
- yt-dlp 更新：設定頁「更新下載元件」按鈕（`pip install -U yt-dlp`，不釘雜湊）；下載失敗的錯誤訊息直接附這顆按鈕。
- 應用程式更新：使用者按「檢查更新」時才查 GitHub Releases 最新版號（不送任何使用者資訊），有新版就給下載連結；Inno 同 AppId 原地升級，env／models／library 不動。
- 簽章：Azure Artifact Signing 個人身分目前只開放美、加（Microsoft Q&A，2026-06）；SignPath Foundation 免費簽章要求專案不含非開源成分，PolyForm NC 多半不符；傳統 OV 憑證每年約數千元台幣起且需硬體權杖。**建議先不簽**，Release 頁附 SHA-256 與「SmartScreen 出現時按『其他資訊 → 仍要執行』」的圖文說明（待決 Q3）。
- 離線版（選配、後續）：已安裝好的資料夾可重新定位，之後可另做「隨身碟版」；屆時我們會成為 ffmpeg（GPLv3）、NVIDIA DLL、模型的轉散布者，須附完整授權與原始碼取得方式，或改用 LGPL 的 ffmpeg 組建（BtbN lgpl 版不含 libx264，要改用 `h264_mf`）。

**授權整理（推薦方案下我們實際轉散布的東西）**：CPython（PSF-2.0，內含 OpenSSL、Tcl/Tk、SQLite、zlib 等）＋ AutoStrum 自己。`THIRD-PARTY-NOTICES.txt` 由建置腳本產生；應用程式內另有「授權資訊」頁，執行期用 `importlib.metadata` 列出使用者電腦上實際安裝的套件與授權，並固定說明：ffmpeg 執行檔為 GPLv3（來源 gyan.dev，經 imageio-ffmpeg 自 PyPI 取得）、NVIDIA CUDA 執行庫依 NVIDIA EULA、各模型授權。PyInstaller 不使用，故無 bootloader 議題。`docs/licensing.md` 的「本專案不轉散布任何第三方程式碼」要改寫成「安裝包只含 CPython」。

### 1.4 匯出格式研究

| 類別 | 格式 | 做法 | 依賴（授權） |
|---|---|---|---|
| 樂譜 | HTML | Python 產生**自含的靜態單檔**（白底、和弦在字上方、內嵌 CSS、無 JS）；和弦位置與 `build_mst` 同一套規則 | 無 |
| 樂譜 | PDF | 伺服器用系統的 Edge／Chrome headless `--print-to-pdf` 列印上面那份靜態 HTML（文字可選取、A4、段落不跨頁） | 系統瀏覽器；找不到時退回「在瀏覽器開啟並列印」 |
| 樂譜 | PNG | 同一份 HTML 用 headless `--screenshot`；預設一張長圖，選配 A4 分頁（CSS 欄位排成橫向頁再用 Pillow 切） | 系統瀏覽器、Pillow（HPND，已是既有依賴） |
| 樂譜 | ChordPro `.cho` | 標準指令 `{title}` `{key}` `{capo}` `{start_of_verse}`／`{start_of_chorus}` + `[和弦]`；與 `.mst` 共用和弦放置，只差檔頭與段落寫法 | 無 |
| 樂譜 | `.mst` | 既有 `build_mst`，改為依目前選項即時產生 | 無 |
| 音樂 | MP3 原曲 | 曲庫既有檔，加上以歌名命名的 `Content-Disposition` | 無 |
| 音樂 | MP3 伴奏／人聲 | `<slug>_work/no_vocals.wav`、`vocals.wav` 用 ffmpeg 轉 mp3（練唱、練團用） | imageio-ffmpeg 的 ffmpeg（子行程） |
| 影片 | MP4 詮釋 A：原影片 | yt-dlp 重新下載 `mp4` 影像 + `m4a` 聲音後合併（曲庫只留 mp3） | yt-dlp、ffmpeg |
| 影片 | MP4 詮釋 B：音樂 + 卡拉OK字幕 | ffmpeg 純色背景 + 既有 `.ass`（`ass` 濾鏡）+ 音檔；本機 ffmpeg 已確認有 libass 與 libx264，另以 `h264_mf` 當後備 | ffmpeg（子行程） |
| 歌詞 | OpenLyrics XML | 規格 v0.9：`<verse name="v1|c1|b1">`、`<verseOrder>`、`<chord name="G"/>`、`xml:lang`；用標準庫 `xml.etree` | 無 |
| 歌詞 | 純文字 `.txt` | `[Verse 1]` 標籤 + 空行分頁（ProPresenter、FreeShow 可匯入）；選項：是否含標籤、每頁行數 | 無 |
| 歌詞 | `.pptx` | python-pptx；16:9、黑底白字、微軟正黑體粗體、每頁 2 行（可選 1／2／4）、字級依最長行自動縮放、文字放在版面配置的預留位置（方便貼進教會自己的簡報套用佈景）；**純靜態，不做動態背景** | python-pptx（MIT），其依賴 lxml（BSD）、XlsxWriter（BSD）、Pillow |
| 歌詞 | `.srt` | 行級：起點 = 首字、終點 = 末字 + 延長，不重疊、最短顯示時間 | 無 |
| 歌詞 | `.lrc`／`.ass` | 既有 `write_lrc`、`write_ass`，改為即時產生並整合進同一頁 | 無 |
| 進階 | `timeline.json` | 曲庫現值 | 無 |
| 組合 | ZIP | 勾選多個格式一次打包（標準庫 `zipfile`） | 無 |

- **樂譜為何不直接重用 `show.html`**：`show.html` 是互動頁（要載入 timeline、跑 JS），headless 列印要猜等待時間；而且 (b) 軌會重寫它的移調區。改由 Python 產生靜態 HTML，預覽、HTML 匯出、PDF、PNG 四者是同一份文件，所見即所得，也不碰 `show.html`。視覺上沿用 `show.html` 的列印樣式（白底、黑色和弦、段落 `break-inside:avoid`）。
- **瀏覽器列印 vs 伺服器產生**：瀏覽器列印要使用者自己選「另存為 PDF」，對不熟電腦的人多三個步驟；伺服器端 headless 一鍵得到檔案。兩者都保留，前者當後備。
- **MP4 兩種詮釋都可做**，成本：A 小（yt-dlp 已具備）、B 中（主要是 Windows 路徑在 `ass=` 濾鏡的跳脫與字型快取，解法是在歌曲資料夾內以相對檔名執行）。B 是練唱用的靜態字幕影片，背景為純色，符合產品邊界。列為待決 Q5。
- **既有 `.lrc`／`.ass`／`.mst` 全部整合進匯出頁**，且改為依目前 timeline 與選項即時產生，不再提供分析當下的舊檔（分析流程照舊寫檔，CLI 使用者不受影響）。

### 1.5 來源

- PyInstaller 授權：https://pyinstaller.org/en/stable/license.html
- imageio-ffmpeg（BSD-2，二進位檔來自上游組建）：https://github.com/imageio/imageio-ffmpeg
- FFmpeg 組建的 gpl／lgpl 變體：https://github.com/BtbN/FFmpeg-Builds
- PyTorch wheel 索引（大小以 HEAD 實測）：https://download.pytorch.org/whl/torch/
- python-build-standalone：https://astral.sh/blog/python-build-standalone 、https://docs.astral.sh/python-build-standalone/running/
- 內嵌 Python + Inno Setup 的前例：https://github.com/Ricardo1356/Distributing-standalone-Python-applications 、https://discuss.python.org/t/how-to-create-a-windows-command-line-application-and-its-installer-from-wheels/76136
- Inno Setup 授權與商業授權說明：https://jrsoftware.org/isorder.php 、https://spdx.org/licenses/InnoSetup.html
- Azure Artifact Signing 資格：https://learn.microsoft.com/en-us/azure/artifact-signing/faq 、https://learn.microsoft.com/en-us/answers/questions/5915697/can-an-irish-sole-trader-(non-incorporated)-qualif
- SignPath Foundation 條件：https://signpath.org/terms
- PyInstaller 防毒誤判討論：https://discuss.python.org/t/pyinstaller-false-positive/43171
- beat_this：https://pypi.org/project/beat-this/ （程式與權重 MIT 的說法來自下游轉檔頁，實作者須到 CPJKU/beat_this 的 LICENSE 確認）
- OpenLyrics 資料格式：https://docs.openlyrics.org/en/latest/dataformat.html
- OpenLP 歌曲匯入：https://manual.openlp.org/songs.html ；FreeShow 匯入：https://freeshow.app/docs/importing
- ProPresenter 純文字匯入：https://support.renewedvision.com/hc/en-us/articles/360011789393-How-do-I-import-plain-text-files-into-ProPresenter
- 放映軟體完整調查：[docs/research/worship-presentation.md](../research/worship-presentation.md)

未驗證、需實作者確認的項目：CPU 版環境的實際磁碟用量；python-build-standalone 的 `python.exe` 未經 PSF 簽章（python.org 的 embeddable 版有簽章但沒有 pip 與 tkinter）對防毒的實際影響；cu126 的最低驅動版本；Edge headless 在受群組原則管理的電腦上是否被停用。

---

## 2. 匯出頁面 UI 設計規格（`export.html`）

### 2.1 原則

- 視覺沿用 `index.html`：同一組 CSS 變數（`--bg #111316`、`--panel`、`--panel2`、`--line`、`--hl #ffb547`、`--ok`、`--bad`、`--r 12px`、`--font`）、同樣的 `header`（品牌 + 導覽 + `.cur`）、`.panel`、`.btn`／`.btn.primary`／`.btn.go`、`.badge`、`.err`／`.okmsg`／`.note`、job 進度條與 log 面板。
- 需要伺服器；用 file:// 開啟時顯示與首頁相同的紅色 `.banner`（請用 start.bat／捷徑啟動）。
- **畫面由伺服器回傳的格式描述驅動**：`GET /api/export/<slug>` 回傳每個格式的 `id、group、label、說明、可用與否與原因、選項 schema、預覽型別、direct|job`。頁面是通用渲染器，平行軌道新增格式時**不需要改 `export.html`**。
- 不含任何放映功能；pptx 的預覽只是靜態縮圖。

### 2.2 入口

| 位置 | 元件 | 連結 |
|---|---|---|
| 首頁曲庫卡片 | 第四顆按鈕「匯出」（已下載即可按；未分析時頁內只開放 MP3） | `export.html?slug=<slug>` |
| 首頁工作區步驟 5 | 標題改「練習／放映／匯出」，加 `.btn`「匯出」 | 同上 |
| `player.html` 標題列 | 導覽連結「匯出」，由目前的 `?audio=library/<slug>/…` 推出 slug；沒有 slug（拖檔案進來）時隱藏 | 同上 |
| `show.html` 標題列 | 導覽連結「匯出」；既有「列印」鈕保留 | 同上 |
| 各頁導覽列 | `export.html` 自己的導覽：首頁／播放器／歌譜／放映／匯出（cur） | |

播放器既有的「匯出 timeline.json」「匯出 .mst」按鈕保留不動（它們匯出的是瀏覽器內尚未存回的修改）。

### 2.3 版面（桌面 ≥ 1000 px）

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│ AutoStrum   [首頁] [播放器] [歌譜／放映] [匯出]●                                      │ header（sticky）
├──────────────────────────────────────────────────────────────────────────────────────┤
│ ┌─ 歌曲 ───────────────────────────────────────────────────────────────────────────┐ │
│ │ [▼ 主我神（選歌下拉，來自 /api/library）        ]   3:42  已分析 ✓  有歌詞 ✓      │ │
│ │ 歌名（用在檔名與標題）[ 主我神                      ]  [↺ 還原影片標題]            │ │
│ │ 和弦來源：曲庫分析結果（2026-12-01）   [改用修正過的 timeline.json…]               │ │
│ └──────────────────────────────────────────────────────────────────────────────────┘ │
│ ┌─ 選項（左欄 420px）──────────────┐ ┌─ 預覽（右欄，sticky）─────────────────────────┐ │
│ │ [ 樂譜 ]●[ 音樂／影片 ][ 歌詞 ]  │ │ 樂譜 · PDF · A4 直式 · 共 2 頁      [⟳]       │ │
│ │                                  │ │ ┌───────────────────────────────────────────┐ │ │
│ │ 格式                             │ │ │  主我神                 Key G · Capo 2    │ │ │
│ │ (●) PDF   可列印、最常用         │ │ │                                           │ │ │
│ │ ( ) PNG   貼到 LINE／講義        │ │ │  [Verse 1]                                │ │ │
│ │ ( ) HTML  單檔，手機也能開       │ │ │   G          D/F#      Em                 │ │ │
│ │ ( ) ChordPro  給 OpenLP/FreeShow │ │ │  清晨的風吹過山岡                         │ │ │
│ │ ( ) .mst  Mustisheet             │ │ │   C          G                            │ │ │
│ │                                  │ │ │  陽光灑在小路上                           │ │ │
│ │ 調與 Capo                        │ │ │                                           │ │ │
│ │ 調   [▼ G（原調）]               │ │ │  （白底紙張樣式，iframe 顯示伺服器         │ │ │
│ │ Capo [▼ 2 → 指型 F]              │ │ │    產生的同一份靜態 HTML）                │ │ │
│ │ 和弦寫法 (●) 指型  ( ) 實際音    │ │ └───────────────────────────────────────────┘ │ │
│ │                                  │ │                                               │ │
│ │ 版面                             │ │                                               │ │
│ │ 紙張 [A4 直式▼]  欄數 (●)1 ( )2  │ │                                               │ │
│ │ 字級 [A−] 中 [A＋]               │ │                                               │ │
│ │ [✓] 和弦   [ ] 和弦圖總表        │ │                                               │ │
│ │ [✓] 段落名稱  [ ] 頁尾版權文字   │ │                                               │ │
│ │                                  │ │                                               │ │
│ ├──────────────────────────────────┤ │                                               │ │
│ │ [ 下載 PDF ]（primary）          │ │                                               │ │
│ │ [＋ 加入打包清單]                │ │                                               │ │
│ │ 檔名：主我神 - 歌譜 (G, Capo 2).pdf │                                             │ │
│ └──────────────────────────────────┘ └───────────────────────────────────────────────┘ │
│ ┌─ 打包清單（有項目時才出現）──────────────────────────────────────────────────────┐ │
│ │ 歌譜 PDF ✕   歌詞 PPTX ✕   MP3 原曲 ✕                      [ 下載 ZIP（3 個檔）] │ │
│ │ 常用組合：[樂手包：PDF + MP3 伴奏]  [交給放映同工：OpenLyrics + TXT + PPTX]      │ │
│ └──────────────────────────────────────────────────────────────────────────────────┘ │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

手機／窄螢幕（< 1000 px）：單欄，順序為 歌曲 → 分頁 → 格式與選項 → 預覽（可收合，預設收起並顯示「看預覽」）→ 下載鈕固定在畫面底部。無水平捲動（390 px 驗收）。

### 2.4 三個分頁的格式與選項

**樂譜**

| 格式 | 選項 | 預覽 |
|---|---|---|
| PDF | 調、Capo、和弦寫法（指型／實際音）、紙張（A4 直／橫）、欄數、字級（小／中／大）、和弦開關、和弦圖總表、段落名稱、頁尾文字 | iframe（靜態 HTML） |
| PNG | 同上 + 輸出（一張長圖／依 A4 分頁，多頁時自動打包 ZIP）、解析度（一般／高） | iframe |
| HTML | 同 PDF（無紙張） | iframe |
| ChordPro | 調、Capo、和弦寫法 | 等寬文字框 |
| .mst | 調、Capo、和弦寫法 | 等寬文字框 |

**音樂／影片**

| 格式 | 選項 | 預覽 |
|---|---|---|
| MP3 | 內容：原曲／伴奏（去人聲）／只有人聲；伴奏與人聲需要分析時留下的分軌，沒有時該選項停用並說明 | `<audio>` |
| MP4（依 Q5 決定出現哪些） | 類型：字幕影片（音樂 + 逐字變色歌詞）／原影片；字幕影片：解析度 720p／1080p、背景 黑／深灰、內容 原曲／伴奏；原影片：畫質上限 720p／1080p | 字幕影片：以時間軸中段產生的一張靜態預覽圖；原影片：縮圖 |

**歌詞**（描述文字直接寫出「給哪個軟體用」）

| 格式 | 說明文字 | 選項 | 預覽 |
|---|---|---|---|
| OpenLyrics XML | 給 OpenLP（FreeShow 也能匯入），保留段落與順序 | 含和弦開關、調／Capo（含和弦時） | 等寬文字框 |
| 純文字 TXT | ProPresenter、FreeShow 或直接貼上 | 段落標籤開關、每頁行數（不分頁／2／4，空行分頁） | 文字框 |
| PowerPoint PPTX | 黑底大字，每頁 2 行 | 每頁行數 1／2／4、主題 黑底白字／白底黑字、段落名小字開關、首頁歌名頁開關、段落間空白頁開關、頁尾文字 | 前 6 頁的靜態縮圖格（HTML 模擬） |
| SRT | 影片字幕（行級時間） | 每句延長秒數 | 文字框 |
| LRC | 音樂播放器歌詞 | 逐字時間開關 | 文字框 |
| ASS | 卡拉OK字幕（逐字變色） | 無 | 文字框 |
| timeline.json（收在「進階」摺疊內） | AutoStrum 分析結果 | 無 | 無 |

調與 Capo 的控制依 (b) 軌結果定名（見第 7 節）；API 參數固定為 `transpose`（相對原調的半音數）、`capo`（0–9）、`chords=shape|actual`，不隨 UI 改名而變。

### 2.5 下載流程

```
即時類（txt、srt、lrc、ass、cho、mst、xml、html、mp3 原曲、pptx）
  按「下載 X」→ 瀏覽器直接下載（Content-Disposition，檔名用歌名）→ 按鈕下方 .okmsg：
  「已下載：主我神 - 歌詞.pptx（在瀏覽器的『下載』資料夾）」

工作類（pdf、png、mp3 伴奏／人聲、mp4、zip）
  按「下載 X」→ 按鈕變成進度區：
  ┌──────────────────────────────────────────────┐
  │ 產生中… 產生字幕影片 62%   ▓▓▓▓▓▓▓░░░░ [取消] │
  │ ▸ 顯示記錄                                    │
  └──────────────────────────────────────────────┘
  完成 → 自動觸發下載，並留下「再下載一次」連結；同樣選項再按一次直接用快取。
```

- 選項改變後預覽以 300 ms 防抖更新；預覽載入中在預覽框右上顯示小轉圈，不清空舊畫面。
- 選項（每頁行數、紙張、主題等）記在 `localStorage`（`autostrum.export.*`）；調與 Capo 每首歌重設。
- 檔名規則：`<歌名> - <類型>[ (<調>[, Capo n])].<副檔名>`，去除 Windows 不允許的字元；歌名可在頁面上改，存回 `meta.json` 的 `display_title`，不覆蓋原始 `title`。

### 2.6 狀態與錯誤

| 情況 | 呈現 |
|---|---|
| 沒帶 `slug` 或曲庫是空的 | 歌曲區顯示選歌下拉；空曲庫顯示 `.empty`「還沒有歌曲」+ 回首頁的按鈕 |
| 歌曲尚未分析 | 樂譜、歌詞分頁顯示鎖定訊息「分析完成後才能匯出」+「前往工作區」；有歌詞檔時 TXT 仍可用；MP3 原曲可用 |
| 沒有分軌（伴奏／人聲） | 該選項停用，說明「重新分析一次即可產生」 |
| 找不到 Edge／Chrome 或 headless 失敗 | PDF／PNG 顯示 `.err`「這台電腦無法自動產生 PDF」+ 按鈕「改用瀏覽器列印」（新分頁開靜態 HTML 並呼叫列印） |
| 元件未安裝（如 python-pptx、yt-dlp） | 格式列顯示灰色徽章「需要安裝元件」+ 連到設定頁（開發環境則顯示 `pip install` 指令） |
| 原影片下載失敗（網路、影片下架、YouTube 改版） | `.err` 顯示原因 + 「更新下載元件後再試」 |
| 產生失敗 | `.err` 一句話原因 + 可展開的記錄尾段 + 「再試一次」 |
| 磁碟空間不足 | 開始前檢查，`.err` 顯示需要與剩餘空間 |
| 伺服器連不上 | 與首頁相同的 `.banner` |
| 上傳的 timeline.json 不合格式 | `.err` 指出缺少的欄位；曲庫檔不變 |

版權提醒：歌曲區下方一行 `.note`「匯出的歌詞、歌譜與音檔仍屬原著作權人；聚會中使用請確認教會的 CCLI 等授權。」

---

## 3. 軌道劃分

### 3.1 總表

| 軌道 | 分支 | 性質 | 內容 | 依賴 |
|---|---|---|---|---|
| H1 | `hotfix/pin-beat-this` | hotfix | `requirements.txt` 的 beat-this 釘到 commit SHA | 無 |
| H2 | `hotfix/wav2vec2-single-weight` | hotfix | 中文對齊模型只下載一種權重檔（省 1.2 GB） | 無；改 `karastrum/align.py` 載入參數 |
| Core | `feat/export-core` | core，先行 | 匯出框架、路徑模組、和弦放置共用化、`export.html` 完整通用 UI、基本格式、首頁入口、`docs/scope.md` | H1 不必等 |
| T1 | `feat/export-sheet` | 平行 | 樂譜 HTML／PDF／PNG／ChordPro | Core |
| T2 | `feat/export-lyrics` | 平行 | OpenLyrics、TXT、PPTX、SRT | Core |
| T3 | `feat/export-media` | 平行 | MP3 伴奏／人聲、MP4（依 Q5） | Core |
| T4 | `feat/packaging` | 平行 | 啟動器、首次設定頁、模型預抓、Inno Setup 安裝程式、授權資訊頁 | Core（用到路徑模組）、H1、H2 |
| T5 | `feat/export-entry` | 收尾 | `player.html`、`show.html` 導覽列加「匯出」；選配：播放器「存回曲庫」 | Core；排在 (a)(b) 合併之後 |

### 3.2 各軌檔案範圍（只能改表列檔案；要動範圍外的檔案先回報協調者）

**Core `feat/export-core`**

- 新增 `karastrum/paths.py`：資料夾解析（library、匯出快取、models、env），讀環境變數 `AUTOSTRUM_DATA`，未設定時維持現在的行為（repo 內 `library/`）。
- 新增 `karastrum/sheet.py`：`place_chords(tl)`（自 `build_mst` 抽出的和弦放置，回傳每行 token 與和弦）、`transpose_chord`／`transpose_key`（JS 版的 Python 移植）、段落分組。
- 修改 `karastrum/export.py`：`build_mst` 改呼叫 `place_chords`，**輸出必須逐位元組不變**（`player_e2e.py`、`show_e2e.py` 都拿它當標準答案）。
- 新增 `karastrum/exporters/__init__.py`：格式登錄（自動掃描套件內模組的 `EXPORTERS`，平行軌新增檔案即可，不改共用檔）、參數白名單驗證、檔名產生、快取、歌曲載入。
- 新增 `karastrum/exporters/basic.py`：`timeline.json`、`.lrc`、`.ass`、`.mst`（含移調／Capo）、MP3 原曲。
- 修改 `server.py`（集中成三小段，其餘邏輯都在 `karastrum/exporters/`）：`GET /api/export/<slug>`、`GET /api/export/<slug>/<fmt>[/preview]`、`POST /api/export/<slug>/<fmt>` → job、`GET /api/export/result/<job>`、`POST /api/song/<slug>/timeline`（換上修正過的 timeline，原檔備份為 `.timeline.orig.json`）、`POST /api/song/<slug>/title`；`MIME` 加 `.pdf .pptx .srt .zip .mp4 .xml .cho`。
- 新增 `export.html`（第 2 節全部：通用渲染、五種預覽型別 iframe／文字／音訊／圖片／投影片縮圖、job 進度、打包清單、所有狀態）。
- 修改 `index.html`：卡片「匯出」按鈕、步驟 5 的匯出按鈕與標題。
- 修改 `requirements.txt`：加 `python-pptx`（先加，避免 T2 與 T4 同時改這個檔）。
- 新增 `tests/export_test.py`（純 Python）、`tests/export_e2e.py`（selenium，對真的 `server.py`，做法比照 `home_e2e.py` 用暫存曲庫）。
- 文件：`docs/api.md`（匯出 API 全部在這裡一次寫完）、新增 `docs/export.md`、新增 `docs/scope.md`、README 加一節、`CHANGELOG.md`。

**T1 `feat/export-sheet`**：新增 `karastrum/exporters/sheet.py`、`karastrum/headless.py`（尋找 Edge／Chrome、以暫存 profile 執行、逾時與錯誤處理）；`tests/export_test.py` 與 `tests/export_e2e.py` 各加自己的區段（每軌在檔內以獨立函式／區段新增，檔尾的註冊清單一軌一行）。

**T2 `feat/export-lyrics`**：新增 `karastrum/exporters/lyrics.py`（OpenLyrics、TXT、SRT）、`karastrum/exporters/pptx.py`；測試各加自己的區段。

**T3 `feat/export-media`**：新增 `karastrum/exporters/media.py`；測試各加自己的區段。

**T4 `feat/packaging`**：新增 `packaging/`（`build.ps1`、`karastrum.iss`、`requirements-base.txt`、`requirements-analysis-cpu.txt`、`requirements-analysis-cu126.txt`、`make_notices.py`、`karastrum.ico`、`smoke_test.ps1`）、`launcher.pyw`、`setup.html`、`about.html`（授權資訊）、`karastrum/setup_api.py`、`tools/fetch_models.py`；修改 `server.py`（一小段：`/api/setup/*`、`/api/about`、`/api/quit` 的分派）、`index.html`（頂端「分析元件尚未安裝」橫幅，與 Core 的修改不同區塊）、`.gitignore`（`dist/`、`packaging/_stage/`）；文件 `docs/install.md`（給教會同工的圖文安裝說明，含 SmartScreen）、`docs/packaging.md`（建置與發版）、`docs/licensing.md`（改寫第三方套件一節）、README 安裝一節。

**T5 `feat/export-entry`**：修改 `player.html`、`show.html` 的 `<header>` 導覽列各一處；`tests/player_e2e.py`、`tests/show_e2e.py` 各加一項檢查。

共用檔規則：`CHANGELOG.md` 只由協調者在每次合併時補寫（各軌把條目寫在合併請求說明裡），避免四條軌道都改同一段 `[Unreleased]`。

---

## 4. 驗收條件與新增測試

### 4.1 Core

- `build_mst` 重構前後，對 `tests/out/test_song.timeline.json`、英文測試歌與曲庫三首真歌輸出完全相同。
- `transpose_chord` 的 Python 版與 `show.html` 的 JS 版，對 12 個調 × 測試歌全部和弦結果相同（e2e 內以瀏覽器執行 JS 對照）。
- `GET /api/export/<slug>` 對未分析的歌回傳的格式中，需要 timeline 的全部標為不可用並附原因。
- 所有匯出端點：slug 不合規、未知格式、未知參數或超出白名單的值一律 400；非本機 Host／Origin 一律 403；檔名含中文時 `Content-Disposition` 用 RFC 5987 編碼且瀏覽器存檔名正確。
- `POST /api/song/<slug>/timeline`：合法檔換上並留下備份；缺 `bars` 或 `lyrics` 的檔回 400 且曲庫不變。
- `export.html`：390 px 與 1280 px 無水平溢出；改選項後預覽更新；file:// 顯示橫幅；未分析歌曲的鎖定狀態；打包清單下載的 ZIP 內檔名與數量正確。
- 首頁卡片與步驟 5 的匯出連結帶正確的 slug。

### 4.2 T1 樂譜

- 靜態 HTML：歌詞文字逐行等於輸入歌詞；每個和弦所在的字與 `place_chords` 一致；不含 `<script>`、不引用外部資源。
- PDF：檔頭 `%PDF`、頁數 ≥ 1、A4 尺寸；1 欄與 2 欄、直式與橫式都能產生；段落不跨頁（以 e2e 在 Chrome 開啟靜態 HTML 檢查 `break-inside`）。
- PNG：以 Pillow 讀回，寬度符合解析度設定；長圖模式高度 > 0 且底部沒有被截斷（最後一行歌詞下方有留白）；分頁模式每頁尺寸一致。
- ChordPro：`{title}`、`{key}`、`{capo}` 正確；去掉指令與 `[和弦]` 後的文字等於歌詞。
- 移調 +2、Capo 3、指型／實際音四種組合的和弦與 JS 版一致。
- 把瀏覽器路徑設成不存在時，API 回傳明確錯誤碼，頁面出現「改用瀏覽器列印」。

### 4.3 T2 歌詞

- OpenLyrics：可被 `xml.etree` 解析、命名空間與 `version="0.9"` 正確、`verseOrder` 與演唱順序一致、重複段落不重複定義、去標籤後文字等於歌詞、含和弦時 `<chord>` 位置與 `place_chords` 一致。另列一項**人工驗收**：在 OpenLP 實際匯入一次。
- TXT：每頁行數設定生效（空行分頁）、標籤開關生效、文字等於歌詞。
- PPTX：用 python-pptx 重新開啟；投影片數 = 預期；16:9；每頁行數正確且不跨段落；背景與字色符合主題；東亞字型設為微軟正黑體；最長行在預設字級下不超出版面（以字數 × 字級估算驗證）。另列人工驗收：PowerPoint 開啟目視一次。
- SRT：序號連續、時間遞增不重疊、每句起點與 timeline 首字時間差 < 10 ms、文字等於歌詞。

### 4.4 T3 音樂／影片

- MP3 伴奏／人聲：以 `soundfile` 讀回，長度與原曲相差 < 0.5 秒；沒有分軌時 API 回傳「不可用」而非 500。
- MP4 字幕影片：`ffmpeg -i` 的輸出顯示一條 h264 視訊與一條 aac 音訊、長度與音檔相差 < 0.5 秒、解析度符合選項；擷取歌詞演唱中的一格畫面，非全黑（有字幕）；路徑含中文與空白時仍成功；取消工作後子行程確實結束且不留半成品。
- MP4 原影片（若採用）：以測試影片網址下載成功且含視訊與音訊；網路失敗時錯誤訊息可讀。此項需要網路，標為選跑。

### 4.5 T4 打包

- `packaging/build.ps1` 在乾淨的 checkout 產出 `AutoStrum-Setup-<版本>.exe`，大小 ≤ 80 MB，下載的 Python 套件以 SHA-256 驗證。
- 靜默安裝到**含中文與空白**的路徑、資料夾也在含中文的使用者設定檔下：啟動器啟動後 `/api/library` 回 200；設定頁能裝完「基本」元件；`/api/about` 列出授權。
- 在該安裝環境裝「分析（CPU）」與模型後，分析合成測試歌，`evaluate.py` 達到 `docs/testing.md` 的水準（此項下載約 6 GB，發版前人工跑一次，並記錄實際磁碟用量回填文件）。
- 模型下載中途中斷（人為斷網）後重按，可從中斷處繼續。
- 無 NVIDIA 顯卡（或以環境變數模擬）時設定頁只提供 CPU 版。
- 解除安裝後：`{app}` 與 env 不存在；曲庫仍在（選擇保留時）；開始功能表與桌面捷徑消失。
- 升級安裝（同 AppId 裝新版）後 env、models、曲庫都還在。
- 既有 `start.bat` 開發流程不受影響。

### 4.6 T5

- 播放器與歌譜頁以 `?audio=library/<slug>/…` 開啟時出現匯出連結且 slug 正確；拖檔開啟時不顯示。

---

## 5. 檢查節點

共同前置（合成測試歌與分析輸出已存在時可略過前兩行）：

```powershell
.venv\Scripts\python.exe tests\make_test_song.py tests\data
.venv\Scripts\python.exe analyze.py tests\data\test_song.wav tests\data\test_song.lyrics.txt --out-dir tests\out
```

既有四項（每個節點都要跑，以下稱「既有四項」）：

```powershell
.venv\Scripts\python.exe tests\evaluate.py tests\out\test_song.timeline.json tests\data\test_song.truth.json tests\data\test_song.lyrics.txt
.venv\Scripts\python.exe tests\player_e2e.py tests\data\test_song.wav tests\out\test_song.timeline.json
.venv\Scripts\python.exe tests\show_e2e.py tests\data\test_song.wav tests\out\test_song.timeline.json
.venv\Scripts\python.exe tests\home_e2e.py library --skip-analyze --skip-prepare
```

| 節點 | 時機 | 指令 | 通過條件 |
|---|---|---|---|
| CP0 | 開工前，在 `main` | 既有四項 | 記錄各腳本的 PASS 數作為基準（`evaluate.py` 達 `docs/testing.md` 表列水準；三支 e2e 無 FAIL） |
| CP1 | Core 合併前 | 既有四項 + `tests\export_test.py` + `tests\export_e2e.py library` | 既有四項 PASS 數不少於 CP0；新測試無 FAIL；`build_mst` 輸出比對相同 |
| CP2 | T1、T2、T3 各自合併前（各跑一次） | 同 CP1（新測試含該軌區段） | 同上，且該軌 4.x 的自動項目全過 |
| CP3 | T1–T3 都合併後 | 同 CP1 + 人工：OpenLP 匯入 XML、PowerPoint 開 PPTX、PDF 列印一張 | 全過；人工三項目視正常 |
| CP4 | T4 合併前 | `packaging\build.ps1`；`packaging\smoke_test.ps1`（靜默安裝 → 啟動 → API 檢查 → 解除安裝）；既有四項 | 4.5 的自動項目全過；安裝包 ≤ 80 MB |
| CP5 | 發版前（(a)(b)(c) 與 T5 都合併後） | `docs/development.md` 的「打 tag 前的檢查」全套（含英文歌）+ 所有新測試 + 4.5 的 CPU 分析人工項 | 全過後才更新 `__version__`、CHANGELOG、打 tag、上傳安裝包與 SHA-256 |

`home_e2e.py` 是否加 `--skip-analyze` 由協調者依 GPU 是否被其他軌道佔用決定；CP5 不得略過。

---

## 6. 依賴圖

```
H1 pin beat-this ───────────────────────────────┐
H2 wav2vec2 單一權重 ───────────────────────────┤
                                                ▼
(c) 安全性修正 ──► Core feat/export-core ──┬──► T1 export-sheet ──┐
   （建議先合併）                           ├──► T2 export-lyrics ─┼──► CP3 ──┐
                                            ├──► T3 export-media ──┘          │
                                            └──► T4 packaging ───► CP4 ───────┤
(a) 刷法分析 ──┐                                                              ▼
(b) 移調重設計 ┴──────────────────────────────► T5 export-entry ──────────► CP5 發版
```

T1–T4 互不相依，可同時進行；T4 的鎖定檔要在 T2（python-pptx）確定後再產生最後一版。

---

## 7. 與進行中工作的衝突與排序

| 進行中工作 | 會改的檔案 | 與本規劃的交集 | 處理 |
|---|---|---|---|
| (a) 刷法自動分析 + 三刷 bug | `karastrum/beats.py`、`analyze.py`、`player.html` 刷法列、可能 `separate.py`、`tests/` | 本規劃**不改** `beats.py`、`analyze.py`、`separate.py`。交集：① `player.html`（T5 只動 `<header>` 一行，與刷法列不同區塊）；② `tests/player_e2e.py`（T5 加一項）；③ timeline 若新增刷法欄位或改 `strum` 的型別，`.mst` 檔頭與樂譜頁首要能容忍（匯出端一律用 `tl.get`，未知欄位忽略）；④ 若 (a) 引入新模型，`tools/fetch_models.py` 與設定頁的大小估計要跟著加；⑤ H2 改 `align.py`，(a) 目前不碰它 | T5 排在 (a) 合併之後；(a) 合併時通知 T4 是否有新模型 |
| (b) 移調／Capo 重設計（待使用者決定） | `player.html`、`show.html` | ① T5 改這兩個檔的導覽列；② 匯出頁「調與 Capo」的用詞與模型要跟 (b) 一致；③ `.mst`／ChordPro 在有 Capo 時寫指型還是實際音（`docs/transpose-capo.md` 的未決問題） | 匯出 API 用中性參數（`transpose`、`capo`、`chords=shape|actual`），不論 (b) 結果如何都不用改；`export.html` 的標籤在 (b) 定案後由 T5 一併對齊。Core 不重用 `show.html` 的程式，所以 (b) 不會擋住 Core 與 T1。若 (b) 採伺服器端變調，T3 可再加「變調後的 MP3」，列為後續 |
| (c) 安全性修正 | 可能 `server.py` | Core 與 T4 都要在 `server.py` 加路由；新端點本身也是安全審查範圍 | **建議 (c) 先合併，Core 再從新的 `main` 分出**。Core 把邏輯放在 `karastrum/exporters/`，`server.py` 只加分派。請 (c) 一併看兩件事：① `_static` 目前以整個 repo 根目錄為靜態根，`/server.py`、`/requirements.txt`、`/music_answer`、`/PROGRESS.md` 等都讀得到，打包後應改成白名單；② 本規劃新增的端點（headless 瀏覽器只開本機固定網址、設定端點只執行固定指令、`/api/quit` 與所有 POST 檢查 Origin、上傳 timeline 的大小上限）在 Core 與 T4 合併前各做一次安全複查 |

本規劃內部的衝突點：`server.py`（Core、T4 → T4 在 Core 之後分出，各自的區段分開）；`index.html`（Core 改卡片與步驟 5、T4 加頂端橫幅 → 不同區塊）；`tests/export_*.py`（T1–T3 各加區段 → 以分區與一軌一行的註冊降低衝突）；`requirements.txt`（Core 一次加完）；`CHANGELOG.md`（只由協調者寫）。

---

## 8. 待使用者決定（每題附推薦）

| # | 問題 | 推薦 |
|---|---|---|
| Q1 | 打包方式：小安裝包 + 首次啟動下載元件（方案 C），還是完全離線的大安裝包？ | **方案 C**。安裝包約 30–50 MB；之後有需要再另做隨身碟離線版 |
| Q2 | 沒有 NVIDIA 顯卡的電腦，語音辨識模型預設用 large-v3 還是 medium？ | **CPU 預設 medium**（下載少約 1.5 GB、較快；辨識只用來找句子位置）；有顯卡維持 large-v3 |
| Q3 | 要不要買程式碼簽章憑證？ | **先不買**，附 SHA-256 與 SmartScreen 圖文說明；若多間教會反映被擋再評估 OV 憑證 |
| Q4 | 曲庫預設放哪裡？ | **`文件\AutoStrum\library`**，解除安裝預設保留；設定頁可改 |
| Q5 | MP4 指的是「原影片下載」還是「音樂 + 卡拉OK字幕影片」？ | **先做字幕影片（純色背景，練唱用）**，原影片下載列為同軌第二順位；若使用者認為字幕影片越過「不做放映」的邊界，就只做原影片 |
| Q6 | 樂譜 PDF／PNG 用系統 Edge／Chrome 在背景產生（零新依賴），可以嗎？ | **可以**，失敗時退回瀏覽器列印。替代方案是加 reportlab（BSD）自己排版，工作量大且要再維護一套版面 |
| Q7 | PPTX 預設每頁幾行、要不要可含和弦？ | **每頁 2 行、黑底白字、不含和弦**（樂手看 PDF 歌譜）；含和弦版不做 |
| Q8 | 播放器改過的和弦要怎麼進到匯出？ | Core 先在匯出頁提供「改用修正過的 timeline.json」上傳；**T5 再加播放器的「存回曲庫」按鈕**（等 (a)(b) 合併後，避免衝突） |
| Q9 | `.mst`／ChordPro 在有 Capo 時，和弦寫指型還是實際音？ | 匯出頁提供選項，**預設指型並在檔頭寫 `capo`**（照著彈就對）；`.mst` 維持現行寫實際音以免破壞既有測試，除非 (b) 另有決定 |
| Q10 | 啟動後的呈現：小控制視窗 + 預設瀏覽器，還是像獨立程式的 Edge 應用程式視窗？ | **小控制視窗 + 預設瀏覽器**（放映的觀眾視窗、列印、下載都靠一般瀏覽器行為） |
| Q11 | H2（中文對齊模型只抓一種權重）要不要做？ | **做**，省 1.2 GB 下載；需跑一次 `evaluate.py` 確認結果不變 |
| Q12 | 匯出頁要不要「頁尾版權文字」欄位（例如 CCLI 授權號）？ | **要，預設空白**，只是使用者自己填的一行字，印在歌譜頁尾與 PPTX 末頁 |
| Q13 | 版本號：這批功能發成 0.2.0 並作為第一個有安裝包的版本？ | **是** |
