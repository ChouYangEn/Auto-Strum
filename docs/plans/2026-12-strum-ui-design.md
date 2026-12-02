# 設計規格：刷法 UI（`feat/strum-ui`）

> 設計規格（2026-12-02，Fable 設計者）。第 8 節待確認事項的協調者決定：(1) 舊 timeline 不提供段落覆寫；(2) 樣式庫先用暫代版，`feat/strum-pattern` 合併後對齊並開啟 P-20；(3) 自訂輸入上限 32 格、讀取依契約接受至 64 格；(4) 未匯出的覆寫帶到歌譜頁留給 `feat/export-entry`；(5) 本軌可在 `tests/security_e2e.py` 新增 XSS 案例（只新增）。段落交界預告與快捷鍵 M／S 保留、最後做。

對象：實作者（改 `player.html`、`show.html`、`tests/player_e2e.py`、`tests/show_e2e.py`）。
依據：`docs/strum.md`（欄位契約）、`docs/plans/2026-12-strum-analysis.md`（`feat/strum-ui`、CP3）、`PROGRESS.md` 已決定事項。
開發用資料：`tests/data/test_song.wav` + `tests/data/strum_fixture.timeline.json`（Intro preset/no_bars、Verse 8 分 auto 高、Pre-Chorus 16 分 auto 中、Chorus 三連音 auto 高＋`strum_user` 8 分、Bridge preset/arpeggio、Outro preset/low_confidence 且有 `detected`）。

本文件只規定畫面、互動、文案、驗證與驗收；不設計移調／Capo（第 7 節只標出保留區）。

---

## 0. 原則與名詞

| 名詞 | 意義 |
|---|---|
| 歌曲預設刷法 | 現有的 `S.pattern`（控制列「刷法」下拉＋自訂），8 分格循環套用。行為不變 |
| 段落代表刷法 | `sections[i]` 經顯示規則解析後的結果：`strum_user` > `strum.source=="auto"` > 歌曲預設 |
| 實際刷點 | `bars[i].strum.events`，實驗模式才用 |

三條不可違反的規則：

1. **舊 timeline 完全不變。** 沒有 `strum_analysis`、也沒有任何 `strum_user` 的 timeline：不出現模式切換、來源標籤、「改這段」；`#lane` 仍是 8 分格、`#patLabel` 仍是 `刷法 <S.pattern>`；原 23 項 E2E 不改就要通過。
2. **所有新元件都用現有視覺語言**：`--panel2` 底、`--line` 邊框、`8px`／`10px` 圓角、`button.on` 為選取狀態、說明字 `13px var(--dim)`、等寬字用 `ui-monospace,monospace`。不新增色票。
3. **狀態不只靠顏色**：來源標籤一定有文字，刷點種類一定有不同的字形。

顏色對應（沿用 `:root` 變數）：

| 用途 | 變數 |
|---|---|
| 亮起的格子、選取的模式 | `--hl` |
| 來源「自動」 | `--ok` |
| 來源「推測」、不規則／提醒 | `--warn` |
| 來源「你改的」、分解音 | `--cool` |
| 來源「預設」、說明字 | `--dim` |
| 悶音字形 | `--hl2` |

---

## 1. 播放器刷法列

### 1.1 版面（桌面，8 分格）

```
┌─ #strum.panel ───────────────────────────────────────────────────────────┐
│ ┌────────┬──────────────┬────────┐                 第 9 小節 · 96 BPM     │ ← #strumHead
│ │▓段落▓▓ │ 實際刷點 實驗 │ 固定   │                                        │   左：#strumMode　右：#bpmLabel（不變）
│ └────────┴──────────────┴────────┘                                        │
│ 刷法 D-DU-UDU  ·8分   [● 自動 ▮▮▮]   Verse                    [✎ 改這段]  │ ← #strumInfo（新的一列）
│                                                                           │
│ ┌────┐┌────┐ ┌────┐┌────┐ ┌────┐┌────┐ ┌────┐┌────┐                      │ ← #lane
│ │ ↓  ││ ·  │ │ ↓  ││ ↑  │ │ ·  ││ ↑  │ │ ↓  ││ ↑  │                      │
│ │ 1  ││ &  │ │ 2  ││ &  │ │ 3  ││ &  │ │ 4  ││ &  │                      │
│ └────┘└────┘ └────┘└────┘ └────┘└────┘ └────┘└────┘                      │
│ （說明列：只在需要時出現）                                                 │ ← #strumNote
│ 現有的 #barInfo 內容                                                       │
└───────────────────────────────────────────────────────────────────────────┘
```

- `#strumHead`：左邊由純文字改成分段按鈕 `#strumMode`；右邊 `#bpmLabel` 內容與現在相同。加 `flex-wrap:wrap; gap:6px 10px`，窄螢幕時 `#bpmLabel` 換到下一行靠右。
- `#strumInfo`（新）：`display:flex; align-items:center; gap:8px; flex-wrap:wrap; font-size:13px; margin-bottom:8px`。
  - `#patLabel` **保留 id，搬到這一列**，文字仍是 `刷法 <目前顯示的刷法>`（等寬字）。固定模式與舊 timeline 就是 `刷法 <S.pattern>`，與現在的斷言相容。
  - `#gridTag`：`·8分`／`·16分`／`·三連音`，`var(--dim)`。舊 timeline 不顯示。
  - `#srcChip`：來源標籤（1.5）。
  - `#secName`：目前段落的 `label || name`，`var(--dim)`。
  - `#strumEdit`：「✎ 改這段」，靠右（`margin-left:auto`）。
- `#strumNote`（新）：`font-size:12px; color:var(--dim); margin-top:8px; min-height:0`，沒有內容時 `hidden`。

### 1.2 三種模式

`S.strumMode`：`"section"`（預設）｜`"bars"`｜`"fixed"`。存進 `autostrum.settings`（`saveSettings()` 多寫這一個鍵）；讀回時不在白名單就當 `"section"`。

| 按鈕文字 | 值 | 刷法列顯示 | 亮起時間 | 合成吉他 |
|---|---|---|---|---|
| 段落 | `section` | 目前小節所屬段落的代表刷法，依該段的 `grid` 排格 | 格線時間（拍點間內插＋swing） | 照格線 |
| 實際刷點 `實驗` | `bars` | 這一小節偵測到的刷點（`bars[i].strum`） | **事件的 `t`** | 照事件的 `t`、`kind`、`vel` |
| 固定 | `fixed` | 全曲用歌曲預設刷法（`S.pattern`），等同現在的行為 | 8 分格線 | 照格線 |

- 元件：`<div id="strumMode" role="radiogroup" aria-label="刷法顯示模式">` 內三個 `<button role="radio" aria-checked>`，選取者加 `.on`。三個按鈕相連：中間的 `border-radius:0`、左右各留外側 8px 圓角、相鄰邊框重疊 1px。
- 「實驗」是按鈕內的小標：`font-size:10px; border:1px solid currentColor; border-radius:4px; padding:0 3px; margin-left:4px; opacity:.8`。
- `title`：
  - 段落：「每一段顯示一種代表刷法（建議）」
  - 實際刷點：「實驗功能：顯示每一小節偵測到的刷點，可能有錯」
  - 固定：「整首歌都用下方『刷法』選的那一種」
- **顯示條件**：`TL.strum_analysis` 存在、或任何段落有 `strum_user` 時才顯示 `#strumMode`、`#gridTag`、`#srcChip`、`#secName`、`#strumEdit`。否則全部 `hidden`，且不論 `S.strumMode` 存了什麼，一律走 `fixed` 的程式路徑（不改寫已存的偏好）。
- **「實際刷點」不可用時**（`strum_analysis.source !== "guitar_stem"`）：按鈕 `disabled`、`opacity:.45`，`title`＝「這首歌沒有偵測到刷點」。若存的偏好是 `bars`，這首歌以 `section` 顯示，偏好不改。
- 切換模式：`rebuildStrums()` → `D.laneBar = -1` → `resetSynthCursor()`；播放不中斷。鍵盤：`M` 依序切換可用的模式，並 `toast("刷法：段落")`（歡迎畫面的快捷鍵說明加上 `M`）。
- 切到「實際刷點」第一次時 toast 一次：「實驗功能：刷點由程式偵測，僅供參考」。

控制列現有的「刷法」那一列（`#patSel`、`#patCustom`）**位置與 id 不動**。有 `strum_analysis` 時把前面的 `.lab` 文字改成「預設刷法」，`title`＝「沒有偵測結果的段落、以及『固定』模式使用這個刷法」。

### 1.3 格線：8 分／16 分／三連音

格線計算必須與 `autostrum/grid.py` 一致（`bar_slot_count`、`bar_slots`、`pattern_at`）：每拍格數 `ppb = grid/4`（2／4／3）；小節格數 `ppb × max(拍數 + beat_offset, 拍號)`；弱起小節第一格是 `beat_offset × ppb`，前面的格子是 `.ghost`；不規則短小節保留完整格線；刷法比小節短時循環。swing 只影響 8 分與 16 分的格子時間，不影響排版。**JS 的 `barSlots()` 以 `grid.py` 為準**，由 E2E 逐格比對時間（第 6 節 P-07）。

`#lane` 改成「一列或多列」的容器；每一列是 `.laneRow`（`display:grid; position:relative`），`#cursor` 放在**目前所在的那一列**裡。8 分格只有一列，產生的 `.slot` 數量、順序、class 與現在相同。

格子標籤（`.bn`）：

| grid | 每拍的標籤 |
|---|---|
| 8 | `1 &` |
| 16 | `1 e & a` |
| 12 | `1 & a` |

拍首格保留現有的 `.beat`（上緣 3px 粗線）。16 分與三連音另外加拍間距：每拍第一格（列首除外）`margin-left:6px`，拍內格距 `3px`，讓眼睛先看到「四組」再看組內。

桌面，16 分（單列，每格約 39px 寬）：

```
┌──┐┌──┐┌──┐┌──┐  ┌──┐┌──┐┌──┐┌──┐  ┌──┐┌──┐┌──┐┌──┐  ┌──┐┌──┐┌──┐┌──┐
│↓ ││· ││↓ ││↑ │  │✕ ││· ││↓ ││↑ │  │↓ ││· ││↓ ││↑ │  │✕ ││· ││↓ ││↑ │
│1 ││e ││& ││a │  │2 ││e ││& ││a │  │3 ││e ││& ││a │  │4 ││e ││& ││a │
└──┘└──┘└──┘└──┘  └──┘└──┘└──┘└──┘  └──┘└──┘└──┘└──┘  └──┘└──┘└──┘└──┘
```

桌面，三連音（單列）：

```
┌───┐┌───┐┌───┐  ┌───┐┌───┐┌───┐  ┌───┐┌───┐┌───┐  ┌───┐┌───┐┌───┐
│ ↓ ││ · ││ ↑ │  │ ↓ ││ · ││ ↑ │  │ ↓ ││ · ││ ↑ │  │ ↓ ││ · ││ ↑ │
│ 1 ││ & ││ a │  │ 2 ││ & ││ a │  │ 3 ││ & ││ a │  │ 4 ││ & ││ a │
└───┘└───┘└───┘  └───┘└───┘└───┘  └───┘└───┘└───┘  └───┘└───┘└───┘
```

**折行規則**（決定 `.laneRow` 的數量）：量 `#lane` 的可用寬度，算出單列時每格的寬度；**小於 24px 就折行**，一律在拍的邊界折，各列拍數盡量相等（4 拍 → 2+2；3 拍 → 2+1；6 拍 → 3+3，再不夠 → 2+2+2）。視窗 `resize` 時重算。

手機直式 390×844（`#lane` 可用寬約 354px）：

| 情況 | 單列每格 | 結果 |
|---|---|---|
| 8 分 4/4（8 格） | 約 39px | 單列（與現在相同） |
| 三連音 4/4（12 格） | 約 26px | 單列 |
| 16 分 4/4（16 格） | 約 20px | **兩列，每列 2 拍** |
| 16 分 3/4（12 格） | 約 26px | 單列 |
| 16 分 6 拍不規則（24 格） | 約 13px | 兩列，每列 3 拍 |

```
手機，16 分 4/4：
┌─ #strum ───────────────────────────────┐
│ [▓段落▓][實際刷點 實驗][固定]            │
│                    第 14 小節 · 96 BPM  │
│ 刷法 D-DUX-DUD-DUX-DU ·16分             │
│ [◐ 推測 ▮▮▯] Pre-Chorus      [✎ 改這段] │
│ ┌───┐┌───┐┌───┐┌───┐ ┌───┐┌───┐┌───┐┌───┐│ ← .laneRow 1（第 1–2 拍）
│ │ ↓ ││ · ││ ↓ ││ ↑ │ │ ✕ ││ · ││ ↓ ││ ↑ ││
│ │ 1 ││ e ││ & ││ a │ │ 2 ││ e ││ & ││ a ││
│ └───┘└───┘└───┘└───┘ └───┘└───┘└───┘└───┘│
│ ┌───┐┌───┐┌───┐┌───┐ ┌───┐┌───┐┌───┐┌───┐│ ← .laneRow 2（第 3–4 拍）
│ │ ↓ ││ · ││ ↓ ││ ↑ │ │ ✕ ││ · ││ ↓ ││ ↑ ││
│ │ 3 ││ e ││ & ││ a │ │ 4 ││ e ││ & ││ a ││
│ └───┘└───┘└───┘└───┘ └───┘└───┘└───┘└───┘│
│ 推測的刷法，僅供參考。                    │
└────────────────────────────────────────┘
```

格子尺寸：

| 每列格數 | `.slot` |
|---|---|
| ≤ 8（現況） | 不變：`aspect-ratio:1/1.25`、字級 `clamp(22px,4.4vw,40px)`、圓角 10px |
| 9–12 | `aspect-ratio:1/1.5`、字級 `clamp(18px,3.2vw,30px)`、圓角 8px |
| 13 以上 | `aspect-ratio:auto; height:clamp(48px,6.5vw,64px)`、字級 `clamp(16px,2.4vw,24px)`、圓角 6px、`.bn` 9px |

以 `#lane` 上的 class（`g8`／`g12`／`g16`、`dense`）切換，不用行內樣式。多列時列距 6px；游標所在列以外的列 `opacity:.7`，讓視線跟著列走。`#cursor` 的位置算法不變（拍點間分段線性），只是換算到所在列的寬度。

不規則小節的虛線外框與 `title` 維持現狀，套在 `#lane`（包住所有列）。`#bpmLabel` 的「不規則：本小節 N 拍」文字不變。

長刷法字串：`#patLabel` 超過 16 個字元時，每 `ppb × 拍號` 個字元（一小節）之內不折，允許在拍的邊界折行（每拍包一個 `<span style="white-space:nowrap">`，拍與拍之間放 `<wbr>`）。

### 1.4 刷點圖示

| 符號／事件 | 字形 | class（**舊的 class 都保留**，只多加） | 顏色 | 讀屏文字（`aria-label`） |
|---|---|---|---|---|
| `D` 下刷 | `↓` | `down` | `#c9cdd3`（現況） | 下刷 |
| `U` 上刷 | `↑` | `up` | `#9fb6c9`（現況） | 上刷 |
| `X` 悶音／切音 | `✕` | `down mute` | `var(--hl2)` | 悶音 |
| `B` 低音 | `●` | `down bass` | `var(--cool)` | 低音 |
| `-` 不刷 | `·` | `rest` | `#3a3f47`（現況） | 休止 |
| `kind:"pluck"`（只在實際刷點模式） | `◦` | `pluck` | `var(--cool)`，字級為該格的 70% | 分解音 |
| 不存在的格子（弱起前） | — | `ghost` | 隱藏（現況） | — |

- 亮起時一律是現有的 `.hit`（`--hl` 底、深色字、放大 1.06），所以亮起時靠字形分辨種類。
- 字形只能從固定的對照表取（`Map` 或 `Object.create(null)`），**查不到就用 `·`**；移除現有 `SYM[sym] || sym` 把原字元寫進 DOM 的退路。
- 每個 `.slot` 加 `aria-label="第 2 拍 & 上刷"`；`#lane` 加 `role="img"` 與整小節的 `aria-label`（例：「刷法 D-DU-UDU，8 分音符」）。

**實際刷點模式的格子**（`bars[i].strum`）：

- 格線用該小節的 `grid`；每個事件畫在 `slot` 那一格：`kind=="mute"` → `✕`；`kind=="pluck"` → `◦`；其他（含不認得的 `kind`）→ 依 `dir` 畫 `↓`／`↑`，`dir` 不是 `D`/`U` → `•`。
- 同一格有多個事件：畫 `conf` 最高的那一個，其餘只參與亮起與合成。
- 事件 `conf < 0.5`：該格 `border-style:dashed; opacity:.6`（class `weak`）。
- `vel`（有的話）：字形 `opacity` 0.55–1 線性對應；沒有就 1。
- 這個小節沒有 `strum`、`style=="none"`、或 `events` 是空的：`#lane` 照格線畫全空格（`rest`），`#strumNote` 顯示「這一小節沒有偵測到刷點。」**不**自動換成段落刷法（實驗模式就是照實顯示；想看建議刷法就切回「段落」）。
- `#patLabel`：`刷法 <bars[i].strum.pattern>`；`#srcChip` 換成小節信心（1.5）。

### 1.5 來源與信心

`#srcChip`：`display:inline-flex; gap:5px; align-items:center; padding:1px 8px; border-radius:999px; border:1px solid currentColor; font-size:12px`。內容＝圖示＋文字＋三格信心條（只有自動／推測有）。

| 情況（段落模式） | 標籤 | 顏色 | `title` |
|---|---|---|---|
| 有 `strum_user` | `✎ 你改的` | `--cool` | 你為這一段選的刷法（會隨 timeline 匯出） |
| `source=="auto"` 且 `level=="high"` | `● 自動 ▮▮▮` | `--ok` | 自動偵測，信心 86% |
| `source=="auto"` 且 `level=="medium"` | `◐ 推測 ▮▮▯` | `--warn` | 自動偵測，信心 55%，僅供參考 |
| 其他（preset／沒有 `strum`） | `○ 預設` | `--dim` | 使用歌曲預設刷法 |

| 情況（實際刷點模式，看 `bars[i].strum.conf`） | 標籤 | 顏色 |
|---|---|---|
| ≥ 0.70 | `● 實際刷點 ▮▮▮` | `--ok` |
| ≥ 0.40 | `◐ 實際刷點 ▮▮▯` | `--warn` |
| 其他 | `○ 實際刷點 ▮▯▯` | `--dim` |
| 沒有資料 | `○ 沒有刷點` | `--dim` |

固定模式：`○ 固定` `--dim`。

- 信心條是三個 `<i>`（`width:4px; height:10px; border-radius:1px`），亮的用 `currentColor`、暗的 `opacity:.25`。百分比只放在 `title`（`Math.round(conf*100)`），畫面上不印數字——使用者要的是「能不能照著刷」，不是小數。
- 門檻用契約的常數：high ≥ 0.70、medium ≥ 0.40。`level` 欄位不在白名單時由 `confidence` 重新推得。
- `#srcChip` 是 `<span>`，不是按鈕（避免誤以為可按）；要改就按旁邊的「✎ 改這段」。

**和弦譜**（`#bars` 的小節格）：每段第一個小節右上角現有的段名 `.s` 後面，段落有 `strum_user` 時加 `✎`、`level=="medium"` 的 auto 加 `◐`。只加一個字元，不加刷法字串（小節格太小）。

### 1.6 提示文案

`#strumNote` 一次只顯示一句，依下表由上而下取第一個符合的。文案是固定字串，以白名單過的 `reason` 當鍵查表；`detected` 以 `textContent` 放進等寬的 `<b>`。

| 條件 | 文案 | 附加 |
|---|---|---|
| `strum_analysis.reason=="no_guitar"`（全曲） | 這首歌偵測不到明顯的吉他，全曲使用預設刷法。 | — |
| `strum_analysis.reason=="error"`（全曲） | 刷法分析沒有完成，全曲使用預設刷法。重新分析可再試一次。 | 不顯示 `error` 欄位的內容 |
| 段落 `reason=="low_confidence"` 且有 `detected` | 偵測到 **D---D---** 但信心不足，先用預設刷法。 | 按鈕 `[用偵測到的]`（見下） |
| 段落 `reason=="low_confidence"`、沒有 `detected` | 這一段的刷法信心不足，使用預設刷法。 | — |
| 段落 `reason=="arpeggio"` | 這一段聽起來是分解和弦，沒有固定刷法；先顯示預設刷法。 | — |
| 段落 `reason=="no_strokes"` | 這一段聽不到刷弦，使用預設刷法。 | — |
| 段落 `reason=="no_bars"` | 這一段沒有可以分析的完整小節，使用預設刷法。 | — |
| 段落 `reason=="no_guitar"` 或 `"error"`（全曲那句已顯示） | （不重複） | — |
| auto 且 `level=="medium"` | 推測的刷法，僅供參考。 | — |
| 有 `strum_user` | 你改過這一段的刷法。 | 按鈕 `[還原自動]` |
| 實際刷點模式、該小節沒有刷點 | 這一小節沒有偵測到刷點。 | — |
| 其他 | （隱藏 `#strumNote`） | — |

- `[用偵測到的]`：把 `detected`（格線用 `detected_grid`，沒有就用 `strum.grid`）寫成這一段的 `strum_user`，等同使用者手動覆寫（可還原）。只套用到這一段。
- 全曲層級的兩句在整首歌期間都顯示；另外在載入後 toast 一次同樣的句子（1.8 秒）。
- 行內按鈕樣式：`padding:1px 8px; font-size:12px`。

### 1.7 段落交界預告（小功能，可排在最後做）

段落模式下，目前小節是該段**最後一個小節**、而且下一段解析出的刷法或格線不同時，`#strumNote` 改顯示：`下一段 Chorus：D-UD-UD-UD-U ·三連音`（優先於 1.6 的句子）。換段後恢復。

### 1.8 合成吉他

`D.strums` 每筆變成 `{t, sym, bar, slot, kind?, vel?}`，三種模式都由 `rebuildStrums()` 產生，`scheduleSynth()` 的排程邏輯不變。

| 來源 | 發聲 |
|---|---|
| `D`／`U`／`B`／`X`（段落、固定模式） | 與現在相同 |
| 事件 `kind=="mute"` | `noiseChuck` |
| 事件 `kind=="pluck"` | 單音：依該小節內的出現順序在和弦音裡輪流（低音弦 → 高音弦 → 回頭），增益 0.3、時值 0.9 拍 |
| 事件有 `vel` | 增益 × `(0.5 + 0.5 × vel)` |

16 分下刷的掃弦間隔照現有常數即可（已除以播放速率）；16 分格的單次時值縮短為 `0.5 拍`，避免糊成一片。

---

## 2. 段落覆寫

### 2.1 入口

1. `#strumInfo` 右側的 `[✎ 改這段]`：開啟對話框，預選**目前播放位置所在的段落**。
2. `#strumNote` 的 `[還原自動]`／`[用偵測到的]`：不開對話框，直接作用在目前段落。
3. 鍵盤 `S`：等同按 `[✎ 改這段]`（焦點在輸入框時不觸發）。

不在和弦譜上加第二個入口；和弦譜的「✎ 編輯和弦」模式維持只改和弦。

### 2.2 對話框（`<dialog id="strumDlg">`，沿用現有 `dialog` 樣式）

```
┌─ 這一段的刷法 ─────────────────────────────────┐
│ 段落   [ Chorus (0:27)                    ▾]   │ ← #sdSec
│                                                │
│ 格線   (●) 8 分   ( ) 16 分   ( ) 三連音        │ ← name="sdGrid"
│                                                │
│ 樣式   [ D-DU-UDU　民謠標準               ▾]   │ ← #sdLib（依格線與拍號過濾）
│ 自訂   [ D-DU-UDU                          ]   │ ← #sdPat（等寬字）
│        D 下刷　U 上刷　X 悶音　B 低音　- 不刷    │
│                                                │
│ 預覽                                           │
│  ┌──┐┌──┐ ┌──┐┌──┐ ┌──┐┌──┐ ┌──┐┌──┐          │ ← #sdPrev（縮小版的格子，不亮起）
│  │↓ ││· │ │↓ ││↑ │ │· ││↑ │ │↓ ││↑ │          │
│  └──┘└──┘ └──┘└──┘ └──┘└──┘ └──┘└──┘          │
│                                                │
│ 自動偵測：D-UD-UD-UD-U ·三連音（● 自動 78%）    │ ← #sdAuto（唯讀；preset 時寫「沒有採用的偵測結果」）
│                                                │
│ [✓] 同時套用到其他 2 個「Chorus」                │ ← #sdSame（沒有同名段落時整列隱藏）
│                                                │
│ [還原自動]                    [取消]  [套用]    │
└────────────────────────────────────────────────┘
```

- **段落**下拉：全部段落，文字 `label || name`＋開始時間（同 `fillLoopSelects()` 的格式）；已覆寫的後面加 `✎`。用 `new Option(text, i)` 建立（文字走 `textContent`）。換段落時，下面的欄位改成該段目前顯示的刷法。
- **格線**：三選一。預設值＝該段目前顯示的格線。切換格線時：樣式下拉重新過濾並選第一個；自訂欄若還是上一個樣式庫的值就跟著換，若使用者手打過則保留字串、只重畫預覽。
- **樣式庫**（`#sdLib`）：JS 常數 `STRUM_LIB`，每筆 `{pattern, grid, beats, name}`，**內容與 `autostrum/strum_presets.py` 完全一致**（由 E2E 比對，P-20）。下拉只列出 `grid` 相符且 `beats` 等於拍號的項目，最後一項是「自訂…」。現有 8 個 `PRESETS` 必須是 `STRUM_LIB` 中 `grid==8` 的子集（控制列的 `#patSel` 繼續只列這 8 個，順序與文字不變）。
- **自訂**（`#sdPat`）：`maxlength="32"`，輸入時自動轉大寫、去空白。驗證規則 `^[DUXB-]{2,32}$`。
  - 不合規：輸入框邊框改 `var(--hl2)`，下方顯示「刷法只能用 D U X B -，2–32 格」，`[套用]` `disabled`。
  - 長度不等於一小節的格數（`ppb × 拍號`）：下方顯示提醒「4/4 的 16 分格一小節是 16 格，目前 8 格會循環套用」（`var(--warn)`），仍可套用。
  - 選了樣式庫的項目 → 自訂欄填入該字串；手改自訂欄後若剛好等於某個樣式 → 下拉跳到那一項，否則跳到「自訂…」。
- **預覽**：用與 `#lane` 相同的排格函式畫一個完整小節（一般 4/4，不含弱起），格子高度固定 34px，不折行（對話框寬 440px，16 格每格約 22px）。
- **同名段落**：比對 `sections[i].name`（不是 `label`；`Chorus`、`Chorus 2`、`Chorus 3` 的 `name` 都是 `Chorus`）。有其他同名段落時顯示核取方塊，**預設勾選**，文字帶數量。
- **按鈕**
  - `[套用]`：對目標段落（勾選時含同名段落）寫入 `strum_user = {pattern, grid}`（一律寫物件形式）；`TL.edited = true`；`rebuildStrums()`；關閉；toast「已套用到 3 個段落」或「已套用」。
  - `[還原自動]`：刪除目標段落（勾選時含同名段落）的 `strum_user`；其餘同上；toast「已還原為自動」。目標都沒有 `strum_user` 時 `disabled`。
  - `[取消]`／`Esc`／點背景：不改任何東西。
- 開著對話框時播放不中斷；空白鍵等全域快捷鍵在對話框開啟時不觸發（與現有改和弦的對話框相同處理）。
- 焦點：開啟時在 `#sdLib`；關閉後回到 `#strumEdit`。

### 2.3 套用後的畫面

- 段落模式：立刻以新刷法重畫 `#lane`；`#srcChip` 變 `✎ 你改的`；和弦譜該段第一小節的段名後出現 `✎`。
- 固定／實際刷點模式下也可以改（資料照寫），toast 補一句「切到『段落』模式才會顯示」。
- 覆寫**不影響** `S.pattern`、`autostrum.settings`、`sections[i].strum`。

### 2.4 匯出與保留

- `匯出 timeline.json`：現有做法是整份 `TL` 序列化，所以 `strum_user` 自然保留；**不得**在匯出時濾掉 `strum`、`strum_user`、`bars[i].strum`、`strum_analysis`。匯出的 `strum_user` 一律是物件 `{pattern, grid}`。
- 重新載入匯出的檔案：`checkTL()` 驗證後顯示規則照常運作，覆寫仍在。
- 純字串形式的 `strum_user`（契約允許）：載入時轉成物件；格線由長度推得（等同 `grid.grid_of_pattern`），推不出來當 8 分。
- `匯出 .mst`：**不變**，標頭仍只寫 `strum: <S.pattern>`（段落刷法進不進 `.mst` 由匯出軌道決定，見 `docs/strum.md` 最後一節）。
- 離開頁面的提醒：沿用 `TL.edited` 的 `beforeunload`。
- 「歌譜／放映」連結只帶網址參數，**未匯出的覆寫不會帶到 `show.html`**。有未匯出的覆寫時按這個連結，先 toast「刷法的修改要先匯出 timeline.json，歌譜頁才看得到」（不擋跳轉）。把修改即時帶過去屬於 `feat/export-entry`，本軌不做。
- 重新分析會蓋掉覆寫：對話框不重複警告；在 `docs/strum.md` 已有說明。

---

## 3. show.html

### 3.1 歌譜總覽：顯示，放在段名同一行

有偵測結果或覆寫的段落，在段名 `<h3>` 內、段名之後加一個 `<span class="sst">`：

```
VERSE   D-DU-UDU
[C]第一句歌詞[G]在這裡
[Am]第二句歌詞[F]在這裡

PRE-CHORUS   D-DUX-DUD-DUX-DU ·16分 ·推測
[F]……

CHORUS   D-D-DUDU ·你改的
[C]……

BRIDGE
[Am]……                                  ← preset 段落：不顯示（用頁首的預設刷法）
```

- 規則（與播放器同一個 `resolveSectionStrum()`，兩頁各一份、內容相同）：
  - 來源「你改的」或「自動」→ 顯示刷法字串；格線不是 8 分時加 `·16分`／`·三連音`；`level=="medium"` 加 `·推測`；覆寫加 `·你改的`。
  - 來源「預設」→ **不顯示**。頁首已經有全曲的刷法，逐段重複只是雜訊。
- 用**字母**（`D-DU-UDU`）不用箭頭：與頁首、`.mst`、播放器的 `#patLabel` 一致，等寬字對齊好讀，列印不依賴字型有沒有箭頭字元。16 分與三連音每拍之間插一個窄空白（`D-DU X-DU D-DU X-DU`、`D-U D-U D-U D-U`），8 分不插。
- 樣式：`.sst{margin-left:.9em; font-family:ui-monospace,monospace; font-size:.95em; font-weight:500; letter-spacing:0; text-transform:none; color:var(--dim)}`；標記（`·16分` 等）`font-family:var(--font); font-size:.85em`。`.sst` 在 `<h3>` 內，所以繼承 `break-after:avoid`、跟著段名走。
- 段落對應：歌譜的群組（`SHEET.groups`）是從歌詞建的，不是 `TL.sections`。以群組第一行的開始時間 `t`（純和弦群組用第一個和弦的時間）找 `start <= t < end` 的段落；找到的段落 `name` 與群組的 `name` 不同、而相鄰段落的 `name` 相同且距離在一個小節內，就改用相鄰的那個。找不到就不顯示。
- 沒有段名的群組（`g.label` 為空）不顯示刷法。
- 頁首（`renderHead()`）：有 `strum_analysis` 時把「刷法」改成「預設刷法」，其餘不變。
- 工具列：在「和弦圖」之後加 `<button id="strumBtn" class="on">刷法</button>`，切換 `#sheet.nostrum`（`.nostrum .sst{display:none}`），狀態存 `autostrum.show.strum`。**timeline 沒有任何可顯示的段落刷法時，這個按鈕 `hidden`**（舊 timeline 的工具列與現在相同）。
- 關掉「和弦」（`#sheet.nochords`，給只看歌詞的人）時 `.sst` 也隱藏。
- 段落行為不變：點歌詞行跳轉、目前行標示、`declash()` 都不受影響（`.sst` 不在 `.row` 裡）。
- 手機（≤ 720px）：`.sst` 與段名同一行放不下時自然折到下一行（`<h3>` 內允許折行；`.sst` 本身 `white-space:nowrap` 以拍為單位，同 1.3 的長字串處理）。

### 3.2 列印

```
Verse   D-DU-UDU
 C          G
第一句歌詞在這裡

Pre-Chorus   D-DU X-DU D-DU X-DU ·16分 ·推測
```

- `@media print`：`.sst{color:#333!important}`、標記 `color:#666`；不印框、不印色塊。
- 遵守螢幕上的開關：關掉「刷法」就不印。
- 頁首的「預設刷法」照現有 `.meta` 的列印樣式。
- 兩欄列印時 `.sst` 過長會折行，不得撐破欄寬（`overflow-wrap:anywhere` 加在 `.sst` 上當保險）。

### 3.3 放映模式：不變

`#proj` 內（含觀眾視窗、`BroadcastChannel`／`postMessage` 的訊息格式）**不加任何刷法內容**；產生投影片的函式不得讀 `strum` 相關欄位。E2E 要有一項確認 `#proj` 裡沒有 `.sst`（S-07）。

---

## 4. 安全：驗證與跳脫

timeline 是不可信的輸入（檔案、`?timeline=`、`show.html` 的訊息）。原則與現況相同：**先在 `checkTL()` 把欄位洗成已知的型別與值域，之後才進入任何顯示或計算；寫入 DOM 一律 `textContent`／`dataset`／`classList`，要拼 HTML 字串就每個值過 `esc()`。**

### 4.1 `checkTL()` 新增 `checkStrum(tl)`（`player.html` 與 `show.html` 各一份，內容相同）

常數：`PAT = /^[DUXB-]{2,32}$/`、`BARPAT = /^[DUXB-]{1,64}$/`、`GRIDS = [8, 12, 16]`。字串先 `String(v).toUpperCase()` 再比對。

| 欄位 | 驗證 | 不合格時 |
|---|---|---|
| `strum_analysis` | 必須是一般物件（非陣列） | 刪除整個欄位（→ 當舊 timeline） |
| `.source` | `"guitar_stem"`｜`"none"` | 當 `"none"` |
| `.reason` | `"no_guitar"`｜`"error"` | 刪除 |
| `.grid` | 在 `GRIDS` 內 | 刪除 |
| `.swing` | 有限數字，夾在 0.5–0.75 | 0.5 |
| `.guitar_presence` | 有限數字 0–1 | 刪除 |
| `.error`、`.backend`、`.separation`、`.stem_shares`… | **不顯示、不讀取**（原樣留在物件裡供匯出） | — |
| `sections` | 陣列；每筆是物件、`start`／`end` 是有限數字 | 不是陣列 → 刪除（播放器會重算）；單筆不合格 → 那一筆不參與刷法 |
| `sections[i].strum` | 一般物件 | 刪除 |
| `.pattern` | `PAT` | 刪除整個 `strum` |
| `.grid` | 在 `GRIDS` 內 | 由長度推得，推不出來 8 |
| `.source` | `"auto"`｜`"preset"` | 當 `"preset"` |
| `.confidence` | 有限數字，夾在 0–1 | 0，且 `source` 當 `"preset"` |
| `.level` | `"high"`｜`"medium"`｜`"low"` | 由 `confidence` 推得 |
| `.style` | `"strum"`｜`"arpeggio"`｜`"mixed"`｜`"none"` | `"strum"` |
| `.detected` | `null` 或 `PAT` | `null` |
| `.detected_grid` | 在 `GRIDS` 內 | 刪除 |
| `.swing` | 同上 | 0.5 |
| `.reason` | 六個已知值之一 | 刪除（顯示時不附原因） |
| `.bars_used` | 非負整數 | 刪除 |
| `sections[i].strum_user` | 字串（`PAT`）或物件（`pattern` 符合 `PAT`、`grid` 在 `GRIDS` 內或可推得） | 刪除；合格者一律正規化成 `{pattern, grid}` |
| `bars[i].strum` | 一般物件；`grid` 在 `GRIDS` 內 | 刪除 |
| `.conf` | 有限數字，夾在 0–1 | 0 |
| `.style` | 同段落 | `"strum"` |
| `.pattern` | `BARPAT` | 設為空字串（`#patLabel` 改由 events 重排） |
| `.events` | 陣列，最多取前 96 筆 | 當空陣列 |
| `.events[j].t` | 有限數字，且在 `[bar.start − 0.1, bar.end + 0.1]` | 丟掉這筆 |
| `.events[j].slot` | 整數，`0 ≤ slot <` 該小節的格數 | 丟掉這筆 |
| `.events[j].dir` | `"D"`｜`"U"`｜`null` | `null` |
| `.events[j].kind` | 字串；不是 `"strum"`／`"mute"`／`"pluck"` 的 → `"strum"`（契約：不認得的值不可壞掉） | `"strum"` |
| `.events[j].conf`、`.vel` | 有限數字，夾在 0–1 | `conf` 0.5；`vel` 刪除 |

驗證後 `events` 依 `t` 排序。頂層 `strum` 的現有檢查（`^[DUBX-]{2,16}$`）不動；**`show.html` 的 `checkTL()` 目前沒有檢查頂層 `strum`，補上同一行**（它現在靠 `esc()` 擋，補上後兩頁一致）。

注意：`checkTL()` 是就地修改，所以不合格的值也不會出現在之後匯出的檔案裡——這是預期行為。

### 4.2 寫入 DOM 的每個位置

| 位置 | 來源 | 做法 |
|---|---|---|
| `.slot` 的字形 | 刷法字元／事件 | 只從固定對照表取；查不到用 `·`。**不得**把原字元寫入 |
| `.slot` 的 class | 字元／`kind` | 固定對照表；不拼字串 |
| `.slot .bn` | 程式產生的拍號標籤 | 固定字串 |
| `#patLabel`、`.sst`、`#sdAuto`、`#strumNote` 裡的刷法字串 | `pattern`／`detected` | 已過 `PAT`；仍以 `textContent` 或 `esc()` 寫入 |
| `#srcChip`、`#gridTag` | `source`／`level`／`grid` | 白名單值 → 查固定文案表 |
| 信心百分比（`title`） | `confidence` | `Math.round(Number × 100)` 後才組字串 |
| `#strumNote` 的句子 | `reason` | 白名單值 → 查固定文案表；`strum_analysis.error` 永不顯示 |
| `#secName`、`#sdSec` 的選項、和弦譜的 `.s` | `sections[i].label`／`name` | `textContent`／`new Option()`；現有拼 HTML 的地方維持 `esc()` |
| `#sdSame` 的文字 | 段名＋數量 | `textContent` |
| toast | 固定字串＋數字 | 現有 `toast()` 用 `textContent`，不變 |
| 格子的寬度、游標位置 | 計算值 | `style.setProperty()`／`style.left`，值是數字組成 |
| `lane.style.gridTemplateColumns` | 格數 | 整數，上限 64（超過就不畫，顯示「這一小節的格線資料不正確」） |
| `show.html` 的 `<h3>` | `g.label`＋刷法 | 目前是拼字串：`esc(g.label)` 保留，新增的 `.sst` 內容每一段都過 `esc()` |

### 4.3 其他

- 使用者輸入（`#sdPat`、`#patCustom`）：存進 `TL` 前過同一個 `PAT`（`#patCustom` 維持現有的 2–16）。
- `localStorage`：`S.strumMode` 讀回時過白名單；`autostrum.show.strum` 只當布林。
- 以外來字串當鍵查表時，一律用 `Map` 或 `Object.create(null)`，避免 `constructor`、`__proto__` 之類的鍵查到東西。
- 迴圈上限：每小節最多 64 格、96 個事件；避免惡意 timeline 讓頁面卡死。
- `tests/security_e2e.py` 補一組（不在本軌的兩支 E2E，但請實作者一併加）：把 `<img src=x onerror=…>` 放進 `sections[i].strum.pattern`／`detected`／`reason`／`source`／`level`／`style`、`strum_user`、`strum_user.pattern`、`bars[i].strum.pattern`、`events[j].dir`／`kind`、`strum_analysis.reason`／`error`／`source`，在 `player.html` 與 `show.html` 載入後確認沒有產生 `<img>`、沒有執行腳本，且這些欄位已被清掉或改成預設值。

---

## 5. 實作備註（不是畫面，但會影響驗收）

- **共用的解析函式** `resolveSectionStrum(section, defaultPattern, ts)` → `{pattern, grid, swing, source: "user"|"auto"|"preset", level, reason, detected, detectedGrid}`，行為與 `strum_pattern.resolve_section_strum` 一致；第 3 條退路用的是**播放器目前的 `S.pattern`**（`show.html` 用 `TL.strum ?? "D-DU-UDU"`），不是 `strum.pattern` 的舊值。
- **小節 → 段落**：`start <= bar.start < end`（`grid.section_bars`）。不屬於任何段落的小節用歌曲預設。載入時建一次 `D.barSec[bi]`。
- **亮起的判定**：沿用現有做法（最後一個 `t` 已到的非休止事件，且距離不超過 0.6 格）；「一格」的長度改用該小節該格線的格長。實際刷點模式用事件的 `t`，格長用該小節的格線。
- `D.strums` 必須維持依 `t` 排序（實際刷點模式跨小節時，事件的 `t` 容許超出小節 ±0.1 秒，合併後要重新排序）。
- 換段時格線可能改變：`buildLane()` 本來就是每小節重建，只要用該小節的格線即可。
- 新程式碼集中放在 `/* ==== strum ui ==== */` 標記的區塊內，CSS 也集中一段，降低之後 `feat/transpose-capo` 合併時的衝突。

---

## 6. E2E 驗收清單

執行方式照 CP3：
`python tests/player_e2e.py tests/data/test_song.wav tests/data/strum_fixture.timeline.json`、`python tests/show_e2e.py …`。
原有項目（player 23 項、show 全部）不得修改斷言；用舊 timeline（`tests/out/…`）跑的那一輪要維持全過。下列為**新增**項目。

### 6.1 `tests/player_e2e.py`

| 編號 | 項目 | 通過條件 |
|---|---|---|
| P-01 | 載入 fixture 後的預設狀態 | `#strumMode` 可見，三個按鈕，「段落」有 `.on` 且 `aria-checked="true"`；`S.strumMode == "section"` |
| P-02 | 段落模式・8 分・高信心（跳到 Verse 內的小節） | `#lane .slot` 共 8 個；`#patLabel` 是 `刷法 D-DU-UDU`；`#srcChip` 含「自動」；`#strumNote` 隱藏 |
| P-03 | 段落模式・16 分・中信心（Pre-Chorus） | `.slot` 共 16 個；第 5 格（slot 4）有 class `mute`、字形 `✕`；`.bn` 依序為 `1 e & a 2 e & a…`；`#gridTag` 含「16分」；`#srcChip` 含「推測」；`#strumNote` 是「推測的刷法，僅供參考。」 |
| P-04 | 16 分格的刷點 ±5 ms 亮起 | 取 Pre-Chorus 某小節第 2 拍的 `a`（slot 7，符號 `U`）的格線時間 `ts`（由測試用 `autostrum.grid.bar_slots` 算）：`t = ts − 0.005` 時該格沒有 `.hit`；`t = ts + 0.005` 時**只有**該格有 `.hit` |
| P-05 | 使用者覆寫優先（Chorus 有 `strum_user`） | Chorus 內：`.slot` 共 8 個、`#patLabel` 是 `刷法 D-DU-UDU`、`#srcChip` 含「你改的」、`#strumNote` 有 `[還原自動]` |
| P-06 | 還原自動 → 三連音 | 按 `[還原自動]`：`TL.sections[3].strum_user === undefined`；`.slot` 共 12 個；`.bn` 為 `1 & a 2 & a…`；`#gridTag` 含「三連音」；`#srcChip` 含「自動」；`TL.edited === true` |
| P-07 | 三連音格的刷點 ±5 ms 亮起；JS 與 Python 格線一致 | 同 P-04 的方法，取 Chorus 某小節 slot 5（第 2 拍的 `a`）；另外對 fixture 的每個小節、三種格線，比對 JS `barSlots()` 與 `grid.bar_slots()` 的每格時間，差 < 0.5 ms |
| P-08 | 分解段的退路（Bridge，preset／arpeggio） | 顯示的是歌曲預設刷法（8 格、`刷法 <S.pattern>`）；`#srcChip` 含「預設」；`#strumNote` 含「分解和弦」 |
| P-09 | 低信心段的退路（Outro，有 `detected`） | 顯示歌曲預設；`#strumNote` 含 `D---D---` 與「信心不足」，有 `[用偵測到的]`；按下後 `strum_user` 為 `{pattern:"D---D---", grid:8}`、`#srcChip` 變「你改的」 |
| P-10 | 沒有可分析小節的段（Intro，preset／no_bars） | 顯示歌曲預設；`#strumNote` 含「沒有可以分析的完整小節」 |
| P-11 | 退路用的是**目前的**歌曲預設 | 把 `#patSel` 改成 `DUDUDUDU`：Bridge 的 `#patLabel` 變 `刷法 DUDUDUDU`；Verse（auto）仍是 `D-DU-UDU` |
| P-12 | 切到「實際刷點」 | 按第二個按鈕：`S.strumMode == "bars"`；Verse 某小節的格子字形與 `bars[i].strum.events` 的 `slot`／`dir` 相符；`#srcChip` 含「實際刷點」 |
| P-13 | 實際刷點在事件的 `t` ±5 ms 亮起 | 取一個 `t` 與格線時間差 > 10 ms 的事件（fixture 沒有就由測試在載入前把某事件的 `t` 挪 +20 ms）：`t − 0.005` 不亮、`t + 0.005` 亮，且格線時間 +0.005 時**不**亮 |
| P-14 | 實際刷點的悶音與分解音 | Pre-Chorus 的 `mute` 事件那一格有 class `mute`；Bridge 的 `pluck` 事件那一格有 class `pluck`、字形 `◦` |
| P-15 | 切到「固定」 | `S.strumMode == "fixed"`；Pre-Chorus、Chorus 內都是 8 個格子、`#patLabel` 是 `刷法 <S.pattern>`；`#strumEdit` 仍可見 |
| P-16 | 模式會記住 | 重新整理後仍是上次的模式；`autostrum.settings` 內 `strumMode` 的值正確；塞入不合法的值 → 當「段落」 |
| P-17 | 覆寫對話框：樣式庫＋套用到同名段落 | 測試在載入前把 fixture 複製一份、加一個同名的第二段 `Verse`。按 `[✎ 改這段]`：`#strumDlg` 開啟、`#sdSec` 預選目前段落、`#sdSame` 可見且已勾選。選 16 分＋樣式庫第一項 → `[套用]`：兩個 `Verse` 的 `strum_user` 都是該樣式；`#lane` 立即變 16 格；toast 含「2 個段落」 |
| P-18 | 覆寫對話框：自訂與驗證 | `#sdPat` 輸入 `d-du xudu`：自動變 `D-DUXUDU`、預覽 8 格；輸入 `D-Q`：`[套用]` `disabled` 且有錯誤訊息；長度與小節格數不合時出現「循環套用」提醒但可套用；`[取消]` 後 `TL` 沒變 |
| P-19 | 覆寫 → 匯出 → 重新載入後保留 | 攔下 `download()` 的內容：`sections[i].strum_user` 是 `{pattern, grid}`；`sections[i].strum`、`bars[i].strum`、`strum_analysis` 與載入時逐欄相同；把匯出的 JSON 再載入：`#srcChip` 含「你改的」、格數與刷法相符 |
| P-20 | 樣式庫 JS 與 Python 一致 | `STRUM_LIB` 序列化後與 `autostrum.strum_presets` 的內容（`pattern`、`grid`、`beats`、`name`，含順序）完全相同；現有 `PRESETS` 的 8 項都在其中 |
| P-21 | 還原自動（對話框） | 覆寫後開對話框按 `[還原自動]`：目標（含同名）段落的 `strum_user` 都不存在；畫面回到自動結果；沒有覆寫時該按鈕 `disabled` |
| P-22 | `.mst` 匯出不變 | 有覆寫時 `buildMst()` 的輸出與沒有覆寫時逐位元組相同（標頭仍是 `strum: <S.pattern>`） |
| P-23 | 沒有吉他的 timeline（測試把 fixture 改成 `source:"none", reason:"no_guitar"`、拿掉所有 `bars[i].strum`、段落全設 preset） | 「實際刷點」按鈕 `disabled`；全曲顯示歌曲預設；`#strumNote` 是「這首歌偵測不到明顯的吉他，全曲使用預設刷法。」；`S.strumMode` 存的是 `bars` 時也以段落顯示 |
| P-24 | **舊 timeline 行為不變**（用 `tests/out/` 的 timeline，沒有 `strum_analysis`） | `#strumMode`、`#srcChip`、`#gridTag`、`#strumEdit`、`#strumNote` 都不可見；`#lane .slot` 共 8 個；`#patLabel` 是 `刷法 <S.pattern>`；各拍亮起的格子與時間與改版前相同（沿用既有「strum slot lights exactly at beat time」的斷言）；匯出的 JSON 沒有多出 `strum_user`／`strum_analysis` |
| P-25 | 不規則小節＋新格線 | 把 fixture 某個 16 分段落裡的小節改成 2 拍（`irregular:true`）：仍是 16 格的完整格線、後 8 格是空格；外框虛線與 `#bpmLabel` 的「不規則」文字都在 |
| P-26 | 弱起小節＋新格線 | `beat_offset:3` 的 16 分小節：前 12 格是 `.ghost`，第 13 格在第一個拍點 ±5 ms 亮起 |
| P-27 | 手機直式不溢出（390×844） | 三個段落（8 分／三連音／16 分）各檢查：`document.documentElement.scrollWidth <= innerWidth`；每個 `.slot` 的寬度 ≥ 24px；16 分時 `.laneRow` 有 2 個、每個 8 格；三連音時 1 個；`#strumMode` 三個按鈕都在可視範圍內；`#cursor` 在目前拍所在的 `.laneRow` 裡 |
| P-28 | 手機上的對話框 | 390×844 開 `#strumDlg`：寬度不超過視窗、`[套用]` 可見可按、16 分預覽不溢出對話框 |
| P-29 | 合成吉他照實際刷點 | 實際刷點模式開合成吉他：攔 `playStrum`／`pluck`／`noiseChuck`，確認排程的時間等於事件的 `t`（換算後 ±5 ms）、`mute` 走 `noiseChuck`、`pluck` 只發一個音；段落模式 16 分時一小節排出的非休止刷點數等於刷法中非 `-` 的格數 |
| P-30 | 快捷鍵 | `M` 依序切換可用模式（no_guitar 時跳過「實際刷點」）；`S` 開對話框；焦點在輸入框時兩者都不觸發 |
| P-31 | 不合格欄位不會壞掉 | 載入含不合法 `pattern`（`"D<U"`）、`grid: 7`、不認得的 `kind:"slap"`、`slot: 999`、`t: "x"` 的 timeline：沒有 JS 錯誤；不合法的段落當 preset；`slap` 當一般刷點；越界事件被丟掉 |
| P-32 | 段落交界預告（若有做 1.7） | Verse 最後一小節時 `#strumNote` 含下一段的段名與刷法；進入下一段後消失 |

### 6.2 `tests/show_e2e.py`

| 編號 | 項目 | 通過條件 |
|---|---|---|
| S-01 | 段落刷法顯示 | 載入 fixture：`Verse` 的 `<h3>` 內有 `.sst`，文字含 `D-DU-UDU`；`Pre-Chorus` 的含「16分」與「推測」；`Chorus` 的含 `D-DU-UDU` 與「你改的」（覆寫優先於三連音的自動結果） |
| S-02 | preset 段落不顯示 | `Bridge`、`Outro`（以及對應到 Intro 的群組）的 `<h3>` 內沒有 `.sst` |
| S-03 | 頁首 | `#sMeta` 含「預設刷法」與頂層 `strum` 的值 |
| S-04 | 「刷法」開關 | `#strumBtn` 可見且 `.on`；按一下：所有 `.sst` 不可見、`#sheet` 有 `nostrum`；重新整理後維持；再按恢復 |
| S-05 | 關掉「和弦」時一併隱藏 | `#chordsBtn` 關閉後 `.sst` 不可見 |
| S-06 | 舊 timeline 不變 | 沒有 `strum_analysis` 的 timeline：沒有任何 `.sst`；`#strumBtn` 不可見；`#sMeta` 仍是「刷法」；`sheetMst()` 的輸出與 `build_mst` 相同（沿用既有斷言） |
| S-07 | 放映模式不變 | 進入放映、翻過每一頁：`#proj` 內沒有 `.sst`、沒有任何刷法字串；既有的放映斷言全部照舊通過；傳給觀眾視窗的訊息欄位集合與改版前相同 |
| S-08 | 列印樣式 | 以列印媒體模擬（CDP `Emulation.setEmulatedMedia`）：`.sst` 可見、計算後的顏色是深灰（不是 `--dim` 的螢幕色）；`.sst` 的右邊界不超過所在欄；關掉「刷法」後列印也不顯示 |
| S-09 | 手機直式不溢出（390×844） | `scrollWidth <= innerWidth`；最長的 16 分刷法折行後仍在 `main` 內 |
| S-10 | 兩欄 | 1280 寬開兩欄：`.sst` 不超出欄寬、`<h3>` 與下一行歌詞不被分到不同欄 |
| S-11 | 不合格欄位 | `sections[i].strum.pattern` 是 `<img src=x onerror=…>` 的 timeline：頁面沒有產生 `<img>`、該段不顯示 `.sst`、沒有 JS 錯誤 |
| S-12 | 點歌詞跳轉與目前行標示不受影響 | 既有斷言照舊通過（`.sst` 不在 `.row` 內、不攔點擊） |

---

## 7. 為 `feat/transpose-capo` 保留的位置（本軌不設計、不動）

- `player.html` 控制列第三列（`移調 − 0 ＋｜Capo｜和弦提前`）整列不動；`#tDown`、`#tVal`、`#tUp`、`#capo`、`#chordSub`、`updateTransposeUI()`、`curKey()`／`shapeKey()` 系列都不碰。
- 刷法的新控制只放在 `#strum` 面板內與對話框；**不往控制列加新的一列**，控制列留給之後的「音檔 Key／指型 Key／Capo（自動）」。
- `buildMst()`／`sheetMst()` 的標頭不改（之後 Capo 軌道會改 `capo:` 與和弦的寫法）。
- `show.html`：`renderHead()` 只改「刷法」那一個 `parts.push`；工具列的新按鈕放在「和弦圖」之後、「兩欄」之前，Capo 相關的控制維持原位。
- 刷法與調性無關：`strum_user`、樣式庫、格線都不讀 `S.transpose`／`S.capo`。合成吉他照現況用實際音高（concert pitch）發聲，之後音檔變調時由那一軌調整。
- E2E：新項目各自放在檔案最後獨立的一段（`# ---- strum ui`），不穿插在移調／Capo 的既有斷言之間。

---

## 8. 需要規劃者／使用者確認的事

1. **舊 timeline 能不能覆寫段落刷法？** 本規格為了「行為完全不變」選擇不提供（沒有 `strum_analysis` 就沒有「改這段」）。要開放的話只需放寬 1.2 的顯示條件，但舊 timeline 的畫面就會多出按鈕。
2. **樣式庫的來源**：`autostrum/strum_presets.py` 目前不在 main（由 `feat/strum-pattern` 產出）。P-20 需要它；若合併順序上 strum-ui 先到，先以現有 8 個 `PRESETS` 加上 16 分／三連音各 3–4 個常見樣式暫代，等該檔案進來再對齊。
3. **自訂刷法長度上限**取 32 格（4/4 的 16 分兩小節）；契約文件的示例規則是 `{1,64}`。若要支援兩小節以上的長樣式再放寬。
4. **未匯出的覆寫不會帶到歌譜頁**（2.4）：目前只提示。要即時帶過去需要兩頁之間傳資料，建議留給 `feat/export-entry`。
5. `tests/security_e2e.py` 不在本軌列出的可改檔案裡，但 4.3 的 XSS 案例應該加在那裡；請確認可以一併修改。
