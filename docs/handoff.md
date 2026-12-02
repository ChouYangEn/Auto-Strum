# 交接單（2026-12-02）

> 回到 [README](../README.md#技術文件)。進度細節以 [PROGRESS.md](../PROGRESS.md) 為準；這份是「下次從哪裡接」。

## 一句話現況

原計畫（三刷 bug、安全性、依賴、刷法分析、匯出、移調／Capo、存回曲庫、和弦分軌）**全部已合併進 `main`**，只剩 **exe 安裝包未合併**。第三輪（分析開關、不確定顯示、鋼琴譜）**已規劃、尚未開始寫程式**。`main` 領先 GitHub **70 個 commit，尚未 push**。

## 已合併進 main

| 項目 | 重點 | 文件 |
|---|---|---|
| 4/4 三刷 bug | 拍點整理＋小節相位；真歌不規則小節 12–20% → 0–1.2% | architecture.md |
| 安全性 | XSS、CSP、靜態白名單、請求限制、yt-dlp 上限 | security.md、api.md |
| 依賴 | beat-this 釘版、lock 檔、中文模型省 1.2 GB、繁中 Windows pip 修正 | architecture.md |
| 刷法分析 | htdemucs_6s 吉他分離、逐格偵測、55 種樣式庫歸納、段落格線、UI 三模式與段落覆寫 | strum.md |
| 匯出 | 匯出頁＋API；樂譜 PDF/PNG/HTML/ChordPro、歌詞 OpenLyrics/PPTX/SRT/TXT/LRC、MP3 分軌、MP4 字幕影片／原影片 | export.md |
| 移調／Capo | 音檔 Key（Signalsmith 即時變調）＋指型 Key＋自動 Capo | transpose-capo.md |
| 存回曲庫 | 播放器改的和弦與刷法存回、匯出入口 | export.md |
| 和弦分軌 | 預設讀 6s 分軌；《主我神》majmin 88.0 → 89.1% | architecture.md |

## 未完成：從這裡接

### 1. `feat/packaging`（exe 安裝包）——**有 3 個 commit，未合併、未審查**
- worktree：`../chord_catcher-packaging`（commit `8239388`），工作區乾淨。
- agent 在收尾時被停下（最後在補 `make_notices.py` 的 vendor 授權段落，可能未完成）。
- 接手步驟：讀 `packaging/` 與 diff 審查 → `git rebase main`（`server.py`、`index.html` 可能衝突：保留 main 的安全設定，只加它的路由與白名單）→ 確認第三方授權彙整含 Signalsmith Stretch、python-pptx、swift-f0 → 跑 CP4 冒煙測試（規劃書 [2026-12-packaging-export.md](plans/2026-12-packaging-export.md)）與 home/security/export/player E2E → `--no-ff` 合併。

### 2. 第三輪——規劃完成，程式 0%
規劃書：[plans/2026-12-round3.md](plans/2026-12-round3.md)（待決已全部定案）。建議順序：
1. `core/round3-analysis`：CLI／server 分析開關（預設 off）、快取補洞、和弦信心值 `chord_changes[j].conf`。
2. `core/melody`：與上一項平行；SwiftF0 已裝好（MIT）。
3. `feat/analysis-toggle`（等 packaging 合併）、`feat/unsure-ui`（等 1）、`feat/melody-export`（等 2）、`hotfix/packaging-round3`（最後）。

空的 worktree `../chord_catcher-round3-analysis`、`../chord_catcher-melody` 與分支已建好，可直接派工（或刪掉重建）。

### 3. 推上 GitHub
`main` 70 個 commit 未 push，使用者確認後 `git push origin main`。

## 需要使用者親自做的事

- **刷法真歌標註（CP4）**：挑 3 首以上刷奏明顯的歌，用 `python tools/strum_label.py page library/<id>/<id>.timeline.json` 標註（每首約 10 分鐘）。目前真歌三首都退回預設刷法。
- **抽聽**：hr9ZyP1SElE 89 秒附近 2 拍小節、skfvueij950 20–51 秒切分段小節線；hr9ZyP1SElE 和弦改讀分軌後 34% 拍子改變（變差就用 `--chord-source mix`）。
- **匯出人工驗收**：OpenLP 匯入 OpenLyrics／ChordPro、PowerPoint 開 PPTX、PDF 列印。
- **舊曲庫要重新分析**才會套用新功能（會蓋掉手改的和弦，除非已「存回曲庫」）。
- 可改的取捨：刷法方向預設「下上交替」（`LIB_PENDULUM`，見 PROGRESS「已決定」）。

## 開發規則（下次派工時要帶給 agent）

- 流程：parallel-dev-orchestrator skill；worktree 開發、合併前 rebase＋重跑測試、`git merge --no-ff`、整合者（主線程）才改 CHANGELOG／README／docs 連結。
- 規劃／設計：Fable（medium／low）；實作：Opus 5.5 extra-high。
- **結束行程只能用 PID**（曾有 agent 用 `taskkill /IM python.exe` 誤殺）。
- 共用 venv 不讓 agent `pip install`；新套件由主線程檢查授權後安裝。
- 終端機 cp950：跑測試設 `PYTHONIOENCODING=utf-8`，否則 ◐ ♩ 等符號讓測試誤報失敗。
- 不可把 GPL 程式碼放進 repo；第三方檔案放 `vendor/` 附授權與 sha256。
- 產品邊界：只做分析＋樂手練習，不做放映（[scope.md](scope.md)）；**UI 維持簡潔乾淨**。
- 測試全集見 [testing.md](testing.md)。
