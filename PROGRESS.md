# 開發進度

協調流程：parallel-dev-orchestrator（規劃 → 使用者核准 → core → 平行軌道 → 檢查節點）。合併一律 `git merge --no-ff`。

## 目前任務

1. 刷法自動分析 + 4/4 三刷 bug
2. 架成網站的評估 + 安全性檢查
3. exe 安裝包、匯出功能（樂譜／音樂／歌詞）、匯出頁面

| 軌道 | 分支 | worktree 路徑 | 負責 agent | 狀態 | 最後更新 | 阻塞原因 |
|---|---|---|---|---|---|---|
| 規劃：刷法分析與三刷 bug | —（不改 repo） | — | Fable（medium）規劃者 | 完成（計畫在 scratchpad/plan-strum.md，待整合） | 2026-12-02 | |
| 調查：教會敬拜放映軟體與匯入格式 | —（只調查） | — | Sonnet 5.5（medium） | 完成（報告在 scratchpad/worship-presentation-research.md；匯入格式已轉給匯出規劃者） | 2026-12-02 | |
| 評估：架站可行性與安全性檢查 | —（只檢查） | — | Opus 5.5（medium） | 完成（報告在 scratchpad/security-review.md，待整合） | 2026-12-02 | |
| 規劃與 UI 設計：exe 打包、匯出、匯出頁 | —（不改 repo） | — | Fable（medium）規劃者／設計者 | 進行中 | 2026-12-02 | |

三份結果回來後，由協調者整合成一份總計畫（統一軌道、檔案範圍、合併順序），交使用者核准後才開工。

## 已決定

- 2026-12-02 產品邊界：AutoStrum 只做「分析＋樂手練習」。教會放映功能（動態背景、多螢幕、排歌單、現場操作）不放進本專案，只輸出放映軟體能用的格式；`show.html` 放映模式維持現狀、不再擴充。這條邊界要寫成 `docs/scope.md`，排進總計畫的文件工作。

## 待使用者決定

- 實作者設定：skill 預設 Opus 5.5 medium，使用者指定 Opus 5.5 extra-high（xhigh），待規劃審核時確認。
- 移調／Capo 重設計：音檔變調方式 A（瀏覽器 Signalsmith）或 B（伺服器），見 [docs/transpose-capo.md](docs/transpose-capo.md)。

## 備註

- Agent 工具只能指定 `fable`（目前對應的 Fable 版本），無法指定 5.1；規劃者實際使用 `fable` + `medium`。
