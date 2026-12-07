# 交接單（更新 2026-12-07 晚）

> 回到 [README](../README.md#技術文件)。進度細節以 [PROGRESS.md](../PROGRESS.md) 為準；這份是「下次從哪裡接」。

## 一句話現況

**三輪都在 `main`，沒有進行中的分支或 worktree。** 12/02 那輪（三刷 bug、安全性、刷法分析、匯出、移調／Capo、存回曲庫、和弦分軌）、使用者 12/03–12/06 的 31 個 commit（本機匯入、faster-whisper、和弦 simple、歌譜頁練習改版、拍點折半）、12/07 的曲庫縮圖、安裝包（含文件與 `prepare_lyrics --asr-model`），以及**第三輪全部六條**：

| 軌道 | merge | 內容 |
|---|---|---|
| R1 `core/round3-analysis` | `9cff961` | `/api/analyze {"strum"}`、CLI 預設 `--strum-analysis off`、`has_strum`、歌詞沒變不重寫（A4 命中快取）、和弦 `conf`／`alt`、`CHORD_LOW = 0.45`（AUC 0.81） |
| R2 `feat/analysis-toggle` | `e091145` | 首頁步驟 3「🎸 吉他刷法分析」開關（預設關、localStorage、有刷法的歌自動開、「補上刷法分析」） |
| R3 `feat/unsure-ui` | `1cb61cb` | 不確定和弦灰藍 `#8fa3b8`／白底 `#6b6b6b`＋點線（播放器、歌譜頁、樂譜匯出 `mark_unsure`）；放映模式不標；改和弦即確認 |
| R4 `core/melody`＋`core/melody-fcpe` | `c8adf28`、`6b6065f` | `autostrum/melody.py`（SwiftF0 主、pYIN 退路、FCPE 選用）、`score.py`、`<slug>.melody.json`、MusicXML、MIDI；殘響版未達門檻記為限制 |
| R5 `feat/melody-export` | `ff92125` | 匯出頁主旋律譜／鋼琴譜 PDF（PNG／HTML／MusicXML／MIDI 在進階）；OSMD 3.0.0 在 `vendor/`，系統瀏覽器背景排成靜態頁 |
| R6 `hotfix/packaging-round3` | `e5304a5` | 安裝包帶 swift-f0 與 OSMD 授權、htdemucs_6s 改選用下載、自我檢查加旋律模組；CPU／GPU 冒煙全過 |

## 下次從這裡接

1. **先 `git fetch`、讀 PROGRESS.md「待使用者回來時確認」**。沒有程式工作在排隊；接下來的事都要使用者先看過實物：
   - 使用者 12/07 回報舊安裝包「failed to import／failed to run model」。agent 查出並修掉三個根因（啟動器執行緒當掉、缺 VC++ 執行階段、選用 backend 的 import 訊息被當錯誤），但**沒拿到使用者的實際錯誤文字**。新安裝檔：scratchpad `packaging\dist9\AutoStrum-Setup-0.1.0.exe`（重建 `packaging/build.ps1`）。若使用者再回報失敗，先拿 `%LOCALAPPDATA%\AutoStrum\logs\` 的 `launcher.log`／`setup.log`／`server.log` 與設定頁自我檢查結果。
   - CP-人工：不確定和弦顏色觀感（上刷箭頭原色與灰藍太接近）、練習視圖要不要標、主旋律低信心門檻（真歌約 45% 灰）、MuseScore 開 MusicXML、再補 2–3 首和弦參考解答。
2. **小尾巴都已合併**：`34f5a95`（ChordPro 跳脫、離線只試一次下載、demucs Meta 位置、export_sheet_test 既有失敗）、`4f45163`（模型齊全時 `--offline auto` 走 HF 離線模式，離線 396.7 s → 27.0 s）。剩下未做、不擋發版的：離線且對齊模型未下載時缺白話說明；smoke_test 可加 `offline mode` 檢查（見 PROGRESS）。
3. **發版**：CHANGELOG 的 Unreleased 已很長，`docs/development.md` 的發版檢查 → `autostrum/__init__.py` 版號 0.2.0、tag、用 `packaging/build.ps1` 建安裝檔附到 GitHub Release（README 安裝說明已指向 Releases）。遠端網址 remote 仍是舊的 `ChouYangEn0401`（redirect 可用），使用者可自行 `git remote set-url`。
4. **第四輪候選（未規劃）**：殘響歌旋律（RMVPE 或 align.py 用起音錨定）、重複段落多數決、播放器旋律引導音、英文音節、刷法真歌標註後重新校正。

## 需要使用者親自做的事

見 PROGRESS.md「待使用者回來時確認」：安裝包實測、CP-人工、刷法真歌標註（`tools/strum_label.py`）、幾處抽聽、OpenLP／PowerPoint／PDF 實機驗收、非中英文歌與本機匯入實測。

## 開發規則（派工時帶給 agent）

- parallel-dev-orchestrator：worktree 開發、合併前 rebase＋重跑測試、`git merge --no-ff`、整合者才改 CHANGELOG／README／docs 連結。
- 規劃／設計 Fable；實作 Opus 5.5 extra-high（使用者 12/05 補充：簡單的交 Opus high，演算法交 Fable high）。
- **結束行程只能用 PID**；共用 venv 不讓 agent `pip install`（主線程查授權後裝；12/07 裝了 music21、torchfcpe，都只給開發用）；終端機 cp950 → `PYTHONIOENCODING=utf-8`。
- 多個 agent 共用 GPU 時 faster-whisper 曾當掉（0xC0000005），重的分析改 `--device cpu` 或錯開。
- 不可把 GPL 程式碼放進 repo；第三方檔案放 `vendor/` 附授權與 sha256。
- 產品邊界 [scope.md](scope.md)；**UI 維持簡潔乾淨**（每個新功能主畫面最多多一個控制項、沒有資料就沒有新元件、舊資料畫面逐像素不變）。測試全集 [testing.md](testing.md)。
