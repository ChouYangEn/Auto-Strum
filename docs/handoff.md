# 交接單（更新 2026-12-07）

> 回到 [README](../README.md#技術文件)。進度細節以 [PROGRESS.md](../PROGRESS.md) 為準；這份是「下次從哪裡接」。

## 一句話現況

12/02 那輪的功能（三刷 bug、安全性、刷法分析、匯出、移調／Capo、存回曲庫、和弦分軌）與使用者 12/03–12/06 自己做的 31 個 commit（本機匯入、歌詞管線改 faster-whisper、和弦 simple 複雜度、歌譜頁練習改版、拍點折半修正）、**曲庫縮圖**（12/07）與**安裝包**（12/07，`a3e2ffb`）**都在 `main`**。第三輪（分析開關、不確定顏色、鋼琴譜）**已規劃、程式未開始**。

## 進行中

| 分支 | worktree | 狀態 | 接手步驟 |
|---|---|---|---|
| `feat/unsure-ui` | `../chord_catcher-unsure-ui` | 第三輪 R3：`--unsure` 灰藍＋點線（播放器、歌譜頁、樂譜匯出 `mark_unsure`）、`alt` 排第一、改和弦即確認 | 同上；與 R2 無共同檔（R2 只動 index.html／home_e2e） |
| `core/melody-fcpe` | `../chord_catcher-melody-fcpe` | FCPE 追蹤器比較（torchfcpe 已裝）；殘響資料明顯較好才換主追蹤器並加依賴，否則只寫比較表 | 讀回報 → 合併 |
| `feat/melody-export` | `../chord_catcher-melody-export` | R5：鋼琴左手三難度、OSMD 放 `vendor/`、headless 轉靜態 SVG、`exporters/score.py`（主旋律譜／鋼琴譜 PDF／PNG／HTML、MusicXML、MIDI） | 讀回報 → CP-M2 → 合併 → 派 R6 `hotfix/packaging-round3` |

已合併：安裝包文件與 `prepare_lyrics.py --asr-model`（`5841af4`）、R1 `core/round3-analysis`（`9cff961`：`/api/analyze strum`、CLI 預設 off、`has_strum`、歌詞沒變不重寫、和弦 `conf`／`alt`、`CHORD_LOW = 0.45`）、R2 `feat/analysis-toggle`（`e091145`：首頁刷法分析開關）、R4 `core/melody`（`c8adf28`：melody.json、MusicXML、MIDI；殘響版未達門檻記為限制）。

安裝包待使用者實測：使用者 12/07 回報舊版安裝包「failed to import／failed to run model」，agent 查出的根因（啟動器執行緒當掉、缺 VC++ 執行階段、選用 backend 的 import 訊息被當錯誤）已修並加自我檢查；**還沒拿到使用者的實際錯誤文字與安裝位置**。新安裝檔在 scratchpad `packaging\dist8\AutoStrum-Setup-0.1.0.exe`，重建用 `packaging/build.ps1`。

## 第三輪：從這裡開始

規劃書 [plans/2026-12-round3.md](plans/2026-12-round3.md)，待決已全部定案（CLI 預設改 `--strum-analysis off`；列印預設標示不確定和弦；五線譜用 OSMD；接受簡單模式和弦較不準；鋼琴譜是「可在 MuseScore 修改的草稿」）。

**開工前必做**：規劃書是對 12/02 的程式碼寫的，使用者之後改了 `chords.py`（重構、`--chord-complexity simple|full`）、`analyze.py`（`--arrange`）、`server.py`、工作區 UI。派工時要求 agent 先 diff `6ad5aeb..main` 校正規劃書，衝突處以 main 現況為準。

順序：`core/round3-analysis`（開關後端、快取補洞、和弦信心 `chord_changes[j].conf`）與 `core/melody`（SwiftF0 已裝在 venv，MIT）平行 → `feat/analysis-toggle`、`feat/unsure-ui`、`feat/melody-export` → `hotfix/packaging-round3`。worktree `../chord_catcher-round3-analysis`、`../chord_catcher-melody` 已存在但停在舊 commit，先 `git reset --hard main` 再派工。

## 需要使用者親自做的事

見 PROGRESS.md「待使用者回來時確認」：刷法真歌標註（`tools/strum_label.py`）、幾處抽聽、OpenLP／PowerPoint／PDF 實機驗收、非中英文歌與本機匯入實測。

## 開發規則（派工時帶給 agent）

- parallel-dev-orchestrator：worktree 開發、合併前 rebase＋重跑測試、`git merge --no-ff`、整合者才改 CHANGELOG／README／docs 連結。
- 規劃／設計 Fable；實作 Opus 5.5 extra-high（使用者 12/05 補充：簡單的交 Opus high，演算法交 Fable high）。
- **結束行程只能用 PID**；共用 venv 不讓 agent `pip install`（主線程查授權後裝）；終端機 cp950 → `PYTHONIOENCODING=utf-8`。
- 不可把 GPL 程式碼放進 repo；第三方檔案放 `vendor/` 附授權與 sha256。
- 產品邊界 [scope.md](scope.md)；**UI 維持簡潔乾淨**。測試全集 [testing.md](testing.md)。
