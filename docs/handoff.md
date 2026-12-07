# 交接單（更新 2026-12-07）

> 回到 [README](../README.md#技術文件)。進度細節以 [PROGRESS.md](../PROGRESS.md) 為準；這份是「下次從哪裡接」。

## 一句話現況

12/02 那輪的功能（三刷 bug、安全性、刷法分析、匯出、移調／Capo、存回曲庫、和弦分軌）與使用者 12/03–12/06 自己做的 31 個 commit（本機匯入、歌詞管線改 faster-whisper、和弦 simple 複雜度、歌譜頁練習改版、拍點折半修正）**都在 `main`**。進行中：**安裝包**（rebase 到新 main）與**曲庫縮圖**。第三輪（分析開關、不確定顏色、鋼琴譜）**已規劃、程式未開始**。

## 進行中（接手時先看這兩條）

| 分支 | worktree | 狀態 | 接手步驟 |
|---|---|---|---|
| `feat/packaging` | `../chord_catcher-packaging` | 3 個舊 commit（`8239388`）＋ agent 正在 rebase 到 12/06 main、解 `server.py` 衝突、補第三方授權彙整、跑 CP4 冒煙 | 讀 agent 回報 → 審查變更清單 → 重跑 home/security/export/player E2E → `--no-ff` 合併 |
| `feat/thumbnails` | `../chord_catcher-thumbs` | 下載時存 `library/<slug>/thumb.jpg`、`/api/library`／`/api/song` 回 `thumb`、白名單、卡片與工作區顯示、`?fetch=1` 補抓舊歌 | 同上；合併後**舊歌要在工作區按一次重新讀取（?fetch=1）才有縮圖** |

兩條都改 `server.py`／`index.html`：後合併的那條要 rebase，保留 main 的行為、只加自己的。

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
