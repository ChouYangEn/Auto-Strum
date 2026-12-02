# 移調／Capo 重設計：前端設計規格（feat/transpose-capo）

> 設計規格（2026-12-02，Fable 設計者）。待決問題 Q1–Q8 由協調者依推薦定案：Q1 指型預設跟著音檔 Key；Q2 file:// 下音檔變調不可用、顯示說明（指型／Capo 照常）；Q3 歌譜頁無法變調時照樣換調並警告、播放器停用；Q4 每首歌記住 Key；Q5 增四度預設 −6；Q6 和弦譜與修改和弦在有 Capo 時改用指型、存檔仍原調；Q7 Capo 上限放寬到 11、≥8 標「太高」；Q8 合成吉他以指型＋Capo 發聲。

> 對象：實作者。範圍：`player.html`、`show.html`、`export.html`（帶入）、`server.py`（CSP 與靜態白名單）、`vendor/signalsmith-stretch/`、測試。
> 已定案的部分（兩個獨立控制、Capo 自動、Signalsmith Stretch、有 Capo 時 `.mst` 寫指型）不再討論。
> 標 **[實作者]** 的是技術注意事項；標 **[待決 Qn]** 的在文末有推薦。

---

## 0. 名詞與資料模型

| 名詞 | 變數 | 值域 | 說明 |
|---|---|---|---|
| 原調 | `TL.key` | — | timeline 永遠存原調，不變 |
| 音檔 Key 位移 | `S.transpose`（沿用名稱） | −6 … +6 | 相對原調的半音數；同時是音檔變調量 |
| 指型模式 | `S.shapeMode` | `"follow"` / `"fixed"` | follow＝指型跟著音檔 Key（Capo 永遠 0） |
| 指型 Key | `S.shapePc` | 0 … 11（音級） | 只在 fixed 時有意義 |
| Capo | `S.capo`（**導出值**） | 0 … 11 | `(音檔 Key 音級 − 指型 Key 音級) mod 12`；follow 時 0 |

沿用現有公式，不需改 `transposeKey`／`transposeChord`：

```js
curKey()      = transposeKey(原調, S.transpose)            // 音檔 Key（聽到的調）
shapeKey()    = transposeKey(curKey(), -S.capo)            // 指型 Key
dispChord(c)  = transposeChord(c, S.transpose, curKey())   // 實際音
shapeChord(c) = transposeChord(c, S.transpose - S.capo, shapeKey())
```

唯一入口函式 `setKeys({transpose?, shapePc?, capo?, follow?})`，內部重算 `S.capo` 後呼叫一次重繪；兩頁各一份、內容相同（沿用現行「兩邊各一份相同函式」的慣例）。

互動規則（雙向）：

| 使用者動作 | 結果 |
|---|---|
| 改音檔 Key | fixed：指型 Key 不動，Capo 重算。follow：指型跟著變，Capo 仍 0 |
| 選指型 Key（具名的調） | `shapeMode = fixed`，Capo 重算（即使算出來是 0 也維持 fixed） |
| 選指型「跟著音檔 Key」 | `shapeMode = follow`，Capo = 0 |
| 直接選 Capo n（1…11） | `shapeMode = fixed`，指型 Key = 音檔 Key − n |
| 直接選 Capo「無」 | `shapeMode = follow` |

為什麼要有 follow：只想「降 Key 練唱」的人從沒碰過指型，若指型固定在原調，F 降到 D 會變成「指型 F、Capo 9」，是錯的預期。預設 follow 就等於舊版「只移調」的行為。**[待決 Q1]**

音檔 Key 範圍：−6 … +6。下拉選調時取較近方向（F→C 是 −5）；增四度（±6）預設取 **−6**，用 ＋ 鈕可以走到 +6。小調歌曲（`TL.key` 以 m 結尾）全部選項都是小調。

推薦指型：大調 C、G、D、A、E；小調 Am、Em、Dm。

---

## 1. 播放器（player.html）

### 1.1 控制列版面

現況第三列是「移調 − 0 ＋｜Capo｜和弦提前」。改為**獨立一列「調」**（`#keyRow`），「和弦提前」移到第五列（合成吉他／畫面延遲那列的最後）。

桌機（≥ 821px）：

```
┌─ #controls ───────────────────────────────────────────────────────────────┐
│ [▶] ━━━━━━━━━━━●━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━  1:23 / 4:05   │
│ 速度 ━━━●━━ 1.00×   循環 [主歌1 ▾] → [副歌 ▾] [循環]                       │
│ 音檔 Key [−] [ D（−3）      ▾] [＋]   指型 [ C（Capo 2）     ▾]   Capo [2 ▾] │
│          原調 F · 變調中 ●            ← #keyNote（小字，dim 色，一行）       │
│ 刷法 [民謠 D-DU-UDU ▾] [自訂…        ]                                      │
│ [🎸 合成吉他：關] ━━●━━  畫面延遲 [0] ms   和弦提前 [250] ms                │
└───────────────────────────────────────────────────────────────────────────┘
```

- 元件 id：`#aKeyDown`、`#aKey`（select）、`#aKeyUp`、`#shapeKey`（select）、`#capo`（select，沿用 id）、`#keyNote`、`#keyReset`。
- 移除 `#tDown`／`#tVal`／`#tUp`（測試若引用需同步改）。
- 樣式沿用 `.row`、`.lab`、既有 `select`／`button`；不新增顏色。Capo ≠ 0 時 `#capo` 加 `.on`（`--hl` 邊框），與「循環」啟用時的視覺一致。
- `#keyNote` 字級 12px、`--dim`；警告用 `--warn`，錯誤用 `--hl2`。

手機直式（≤ 820px）：三個控制各佔一行，標籤固定寬度對齊，select 撐滿。

```
┌──────────────────────────────────┐
│ 音檔 Key  [−][ D（−3）     ▾][＋] │
│ 指型      [ C（Capo 2）       ▾] │
│ Capo      [ 2                 ▾] │
│ 原調 F · 變調中 ●        [還原]  │
└──────────────────────────────────┘
```

實作：`#keyRow{display:grid;grid-template-columns:auto 1fr}`（手機），桌機維持 `.row` 的 flex wrap。觸控目標高度 ≥ 36px（現有 button 一致即可）。

### 1.2 三個下拉的內容

**音檔 Key `#aKey`**（13 項，由高到低；原調標示；增四度出現兩次）：

```
 B（+6）
 A♯/B♭ …（+5）
 …
 F♯（+1）
 F（原調）          ← transpose = 0
 E（−1）
 …
 C（−5）
 B（−6）
```

- 升降記號沿用 `FLAT_KEYS` 規則。
- `[−]`／`[＋]` 一次半音，到 ±6 時 disabled。
- 文字用全形負號「−」與現有 UI 一致；`value` 是整數字串。

**指型 `#shapeKey`**（用 `<optgroup>`）：

```
 跟著音檔 Key（不夾 Capo）            ← value="follow"，預設
 ── 推薦（開放和弦）──
 D（Capo 0）                          ← 依 Capo 由小到大排
 C（Capo 2）
 A（Capo 5）
 G（Capo 7）
 E（Capo 10，太高）                   ← Capo ≥ 8 一律加「，太高」
 ── 其他 ──
 C♯（Capo 1）
 B（Capo 3）
 …
```

- 每次音檔 Key 改變就重建選項文字（Capo 數字會變），保留目前選中的指型。
- 推薦組固定是 C/G/D/A/E（小調 Am/Em/Dm），不因 Capo 高而移出推薦組，只加「，太高」。

**Capo `#capo`**：`無、1 … 11`，每項附指型：`2 → 指型 C`（與 export.html 現有寫法一致）。8 以上加「（太高）」。

### 1.3 `#keyNote` 狀態列（一行，依序組合）

| 情況 | 文字 |
|---|---|
| 預設（transpose 0、follow） | `原調 F` |
| 音檔有變調 | `原調 F · 音檔已變調 −3` |
| 有 Capo | `… · 夾第 2 格，用 C 調指法` |
| Capo ≥ 8 | （`--warn`）`Capo 9 太高，建議改用指型 G（Capo 2）` — 推薦組中 Capo 最小者；「指型 G（Capo 2）」是可點的按鈕，點了直接套用 |
| 有任何非預設值 | 右側 `[還原]`（`#keyReset`）：transpose 0、follow |

鍵盤：不新增快捷鍵（避免與現有 `[` `]` `M` `S` 衝突）。三個 select 與兩顆按鈕都有 `aria-label`；`#keyNote` 設 `aria-live="polite"`。

### 1.4 音檔變調狀態機

```
        ┌────────┐ 第一次把音檔 Key 設為非 0      ┌─────────┐  成功   ┌────────┐
        │ idle   │ ─────────────────────────────▶ │ loading │ ──────▶ │ ready  │
        │(未載入)│                                │ 載入中… │         │        │
        └────────┘                                └────┬────┘         └────────┘
   啟動時偵測不支援 ▼                                  │ 失敗（逾時 8s／例外）
        ┌─────────────┐                           ┌────▼────┐
        │ unsupported │                           │  error  │ [重試]
        └─────────────┘                           └─────────┘
```

| 狀態 | `#aKey` 與 ± | `#keyNote` 附加文字 | 行為 |
|---|---|---|---|
| idle | 可用 | 無 | 音訊走原本的 `<audio>` 直出，零延遲、原音質 |
| loading | 可用（可繼續改） | `載入變調元件…`（dim，帶轉圈或「…」） | 畫面和弦**立即**換到目標調；音檔暫時仍是原調。載入完自動套用最新的值 |
| ready，transpose ≠ 0 | 可用 | `變調中 ●`（`--ok` 圓點） | 音檔即時變調 |
| ready，transpose = 0 | 可用 | 無 | 旁路（直出），不經變調節點 |
| error | **回到 0 並停用** | （`--hl2`）`變調元件載入失敗，音檔維持原調。[重試]` | 畫面和弦也回到原調（保持「看到＝聽到」）；指型／Capo 照常 |
| unsupported | **停用**（`disabled`，`title` 同說明） | （dim）`這個瀏覽器不支援即時變調，音檔 Key 固定為原調；指型與 Capo 仍可使用。` | 指型／Capo 照常 |
| 沒有載入音檔（只有 timeline） | 可用 | `（未載入音檔）` | 只改和弦顯示 |

loading 期間「畫面先變、聲音後到」最長容許 8 秒；逾時進 error。若 loading 時正在播放，不暫停。

不支援的判定（任一成立）：沒有 `AudioWorkletNode`、沒有 `WebAssembly`、`!isSecureContext`、`location.protocol === "file:"`（見 5.4，**[待決 Q2]**）。file:// 時說明文字改為：`直接開啟檔案（file://）時無法變調，請透過 AutoStrum 伺服器開啟。`

### 1.5 音訊接線 **[實作者]**

建議架構：**`<audio>` 仍是唯一時鐘**（`currentTime`、seek、循環、`now()` 全部不動），變調節點只當效果器。

```
<audio>  ──createMediaElementSource──▶ src ──┬──────────── 直出（transpose = 0）──────▶ destination
 playbackRate 0.5–1                          └─▶ SignalsmithStretch 節點（只設 semitones）─▶ destination
 preservesPitch = true（維持）
```

- 速度仍由 `audio.playbackRate`＋`preservesPitch` 負責；變調節點只做 pitch（`schedule({semitones})` 或等效 API），所以 0.5× 與變調可並用。
- 與合成吉他共用同一個 `AudioContext`（`ensureAudioCtx()`）；`createMediaElementSource` 只能呼叫一次，建立後直出也要自己接到 `destination`。
- `AudioContext` 需在使用者手勢內建立／`resume()`：在 `#aKey` 的 change、± 的 click、以及 `#play` 的 click 裡處理。從 localStorage 還原出非 0 值時，節點延到第一次按播放才建立（此時 `#keyNote` 顯示 `按播放後開始變調`）。
- 切換直出／變調、以及改 semitones 時用 20–30 ms 的 gain 交叉淡化，避免爆音。
- **延遲補償**：變調節點有固定延遲（取節點回報值，單位換算成 ms，記為 `D.stretchLag`；直出時為 0）。
  - 畫面：`frame()` 內 `t = raw − (S.latency + D.stretchLag)/1000`。
  - 合成吉他：`playStrum(ev, actx.currentTime + dt + (S.latency + D.stretchLag)/1000, rate)`。
  - 使用者的「畫面延遲」欄位數值不變、不顯示補償量。
- 換歌（`audio.src` 改變）時節點保留、重設內部狀態（若 API 有 reset/flush 則呼叫）。
- 曲庫音檔同源，`MediaElementSource` 不會被靜音；拖入的檔案是 `blob:`，同樣可用。
- 套件 API 名稱請以實際安裝版本為準；本規格只規定行為（只變音高、不變速、可即時改半音數、可查延遲）。若該版本作為「即時輸入效果器」的行為不符合，退而採「解碼整首成 AudioBuffer 交給節點播放」會動到時鐘，請先回報再做。

### 1.6 與其他面板的關係

| 區塊 | 規則 |
|---|---|
| 大和弦 `#chordName`、和弦圖、下一個 | Capo > 0 顯示指型，副標 `Capo 2 指型`＋換行 `實際：<和弦>`（現行不變）；Capo = 0 顯示實際音 |
| 和弦譜 `#bars`、`#barInfo` | **改為與大和弦一致**：Capo > 0 顯示指型（現況顯示實際音，會與大字不一致）。`#chartHead` 的 `.lab` 後面加 `· 指型 C（Capo 2）` |
| 修改和弦對話框 `#editDlg` | 輸入的調＝畫面上看到的調（Capo > 0 時是指型 Key）。說明文字改為：`以目前畫面的調輸入（指型 C，Capo 2）。` 存回時用 `−(S.transpose − S.capo)` 換回原調 |
| 刷法面板、段落覆寫對話框 | **不受影響**（刷法與調無關）；不改版面 |
| 合成吉他 | 以**音檔 Key** 發聲：用 `shapeFor(shapeChord(c))` 的按法，每條弦 `OPEN_MIDI[s] + fret + S.capo`（＝使用者夾了 Capo 實際彈出的聲音）；查不到指型時退回 `shapeFor(c)` 的音高整體 `+ S.transpose`。音檔變調在 loading／error／unsupported 時 transpose 的實效值是 0，合成吉他跟著用 0 |
| 頁首 `#keyLab`（點擊改原調） | 顯示原調；改原調後呼叫 `setKeys({})` 重算並重建下拉 |
| 「歌譜／放映」連結 | 帶著歌曲過去即可；Key 設定靠第 4 節的每首歌記憶帶過去，不放進 URL |

---

## 2. 歌譜頁（show.html）

### 2.1 工具列

```
┌─ #toolbar ────────────────────────────────────────────────────────────────────────────┐
│ [▶] ━━━━●━━━━━━━ 1:23 / 4:05                                                            │
│ 音檔 Key [−][ D（−3） ▾][＋]  指型 [ C（Capo 2） ▾]  Capo [2 ▾]                         │
│ 字級 [A−][A＋]   [和弦] [和弦圖] [刷法] [兩欄] [列印]                    [▶ 放映模式]    │
└─────────────────────────────────────────────────────────────────────────────────────────┘
```

- 取代現有兩個 `.grp-c`（移調、Capo），改成三個 `.grp-c`：`音檔 Key`、`指型`、`Capo`。下拉內容、互動規則、`setKeys()` 與播放器完全相同。
- 沒載入音檔時標籤顯示 **`歌曲 Key`**（沒有音檔可變調，語意是「這份歌譜用哪個調」），永不停用。
- 有音檔時標籤 `音檔 Key`，接線同 1.5（歌譜頁沒有速度控制，`playbackRate` 固定 1）。逐字變色／自動換頁要加上 `stretchLag` 補償。
- 狀態提示不另開一行：用現有 `toast()`＋`#aKey` 的 `title`。loading 顯示 toast `載入變調元件…`；error toast `變調元件載入失敗，音檔維持原調`。
- 有音檔但不支援／失敗時：**控制不停用**，歌譜照樣換調（這頁的主要用途是看譜與列印），在 `#sMeta` 尾端加（`--warn`）`音檔未變調，與歌譜不同調`。**[待決 Q3]**
- 手機：三個 `.grp-c` 各自換行，select `flex:1`。

### 2.2 標頭 `#sMeta`

```
調 D（原調 F，−3）  ·  Capo 2（指型 C）  ·  拍號 4/4  ·  速度 ♩=92  ·  預設刷法 D-DU-UDU
```

- 沒變調：`調 F`。Capo 0 且 `TL.capo` 有值時維持現行顯示 `Capo n`（timeline 自帶的資訊，不參與計算）。
- 文字格式與 `autostrum/sheet.py` 的 `Voicing.describe()` 對齊（「原調 X，±n」「Capo n（指型 Y）」）。

### 2.3 列印標頭（`.pmeta`）

```
┌──────────────────────────────────────────────────────────────┐
│ 奇異恩典                                                      │
│ 調 D（原調 F，−3）　Capo 2（指型 C）　4/4　♩=92               │
│ ───────────────────────────────────────────────────────────  │
│ [主歌]  D-DU-UDU                                              │
│  C        F      C                                            │
│ 奇異恩典 何等甘甜 …                                            │
```

- 有 Capo 時歌譜內文是指型，所以標頭一定要印 `Capo n（指型 Y）`；沒 Capo 不印這段。
- 和弦關閉（只印歌詞）時整行 `.pmeta` 不印（現行行為）。
- 「音檔未變調」警告不列印。

### 2.4 放映模式與觀眾視窗

- 不加任何新控制；`#pCtl` 不變。樂團模式的和弦顯示指型（Capo > 0）或實際音（現行 `lab()`）。
- `pushState()` 的訊息欄位**維持 `transpose`、`capo` 兩個數字**（送導出後的 Capo，觀眾端不需要知道 follow/fixed）。
- 觀眾端驗證改為 `transpose ∈ [−6, 6]`、`capo ∈ [0, 11]`（現況 −11…11、0…9）。**[實作者]** 兩端要一起改，否則 Capo 10、11 會被夾成 0。
- 觀眾視窗沒有音檔，**不得載入變調元件**（不發出 `vendor/` 請求）。

---

## 3. 匯出帶入與 `.mst`

### 3.1 到匯出頁的網址約定

```
export.html?slug=<slug>&fmt=<格式>&transpose=<−6…6>&capo=<0…11>&chords=shape
```

| 頁面狀態 | 匯出選項 | 值 |
|---|---|---|
| `S.transpose` | `transpose` | 整數 |
| `S.capo`（導出值） | `capo` | 整數 |
| — | `chords` | 固定帶 `shape`（頁面上看到的就是指型）；Capo 0 時省略 |

- 值都是預設（0、0）時整段省略，網址維持現在的樣子。
- 入口按鈕本身屬於 `feat/export-entry`；本分支只需：(a) 在兩頁提供 `exportQuery()` 回傳上面的查詢字串，(b) export.html 讀取。
- **export.html**：`boot()` 讀 `transpose`／`capo`／`chords`，在 `loadSong()` 之後寫入**每一個有該選項的格式**的 `ST.vals`；必須經 `validVal()`，不合格就忽略（不報錯）；**不寫入 localStorage**（這三個選項本來就 `persist=False`）。使用者之後在匯出頁改動照常生效。
- **[實作者]** `autostrum/exporters/_base.py` 的 capo 預設上限是 9、`sheet.py` 文件字串寫 0..9：上限改 11，否則指型 E（Capo 10）帶不過去。`transpose` 維持 −11…11 不必縮（舊網址相容）。
- 已知限制（寫進文件，不在本分支處理）：匯出的 MP3／MP4 音軌**不會**變調，只有歌譜類格式會跟著 `transpose`。

### 3.2 `buildMst()`（player.html 與 show.html 各一份）

有 Capo 時寫指型，與 `Voicing(mode="shape")`／`transform_timeline` 一致：

```
title: 奇異恩典
key: C            ← Capo > 0：指型 Key（shapeKey()）；Capo = 0：音檔 Key（curKey()）
time: 4/4
tempo: 92
capo: 2           ← S.capo（導出值）
strum: D-DU-UDU
```

- 和弦事件改用 `S.transpose − S.capo` 與 `shapeKey()` 產生：`chordEventsForMst(TL.bars, S.transpose − S.capo, shapeKey())`（函式多收一個 key 參數，不再自己用 `transposeKey(TL.key, n)` 推）。
- 不新增標頭欄位（`.mst` 解析端不認得的行有風險）。「實際調」可由 `key + capo` 推回。
- show.html 目前寫 `capo: ${TL.capo ?? 0}`，改成與播放器相同的規則。
- 「匯出 timeline.json」不變：永遠原調，不寫入 Key 設定。

---

## 4. 狀態保存

| 項目 | 存哪裡 | 說明 |
|---|---|---|
| 音檔 Key 位移、指型模式、指型 Key | `localStorage["autostrum.keys"]`，**每首歌一筆** | 兩頁共用同一個 key，所以播放器設好、切到歌譜頁會一致 |
| Capo | 不存 | 導出值 |
| 變調元件狀態（loading/ready…） | 不存 | 每次進頁面重新判定 |
| `lead`、`pattern`、`vol`、`latency`、`strumMode` | `autostrum.settings`（現行不變） | 全域 |
| 匯出頁的 `transpose`／`capo`／`chords` | 不存（現行不變） | 只靠網址帶入 |

`autostrum.keys` 格式：

```json
{ "v": 1, "songs": { "<songId>": { "t": -3, "s": 0, "at": 1764633600 } } }
```

- `t`：−6…6。`s`：0…11 或 `null`（follow）。`at`：最後使用時間（秒）。
- `songId`：從曲庫開啟用 slug；拖檔案開啟用 `"f:" + 標題 + "|" + Math.round(duration)`（截到 80 字元）。
- 最多 200 筆，超過刪 `at` 最舊的。讀取時逐欄驗證（整數、範圍），不合格當作沒有；整包 JSON 壞掉就丟棄。`try/catch` 包住（無痕模式）。
- 載入歌曲：有記錄就還原，沒有就是 `t=0, follow`（＝現行「歸零」行為）。`[還原]` 會刪掉該首的記錄。
- 觀眾視窗不讀不寫這個 key（只吃操作端訊息）。
- 改原調（`#keyLab`）不清記錄；`t` 是相對位移，仍然有效。

**[待決 Q4]**：每首歌記住（推薦）或維持每次歸零。

---

## 5. 安全與技術注意 **[實作者]**

### 5.1 第三方檔案

```
vendor/signalsmith-stretch/
  SignalsmithStretch.mjs     ← 以 npm 套件實際發佈的檔名為準，不改內容
  LICENSE.txt                ← MIT 全文（含著作權人）
  VERSION.txt                ← 套件版本、來源網址、每個檔案的 sha256
```

- 版本固定、檔案進 repo；不從 CDN 載入、不在執行期 `npm install`。
- `README`／`docs/licensing.md` 的第三方授權清單加一列；安裝包要帶這個目錄。

### 5.2 CSP（`server.py` 的 `page_csp()`）

- `script-src` 加 `'wasm-unsafe-eval'`，**只加在 player.html 與 show.html**，其他三頁不加。
- 不得加入 `'unsafe-eval'`、`'unsafe-inline'`、`blob:`、`data:` 到 `script-src`。
- AudioWorklet 模組以 `script-src` 把關（部分瀏覽器另看 `worker-src`，未設定時退回 `script-src`／`default-src 'self'`，同源即可）。
- **必須先確認套件如何註冊 worklet**：若它用 `blob:`／`data:` URL 呼叫 `audioWorklet.addModule()`，在本 CSP 下會被擋。此時改用它提供的「指定模組網址」方式指向同源的 `vendor/…` 檔；若沒有這種方式，停下來回報，不要放寬 CSP。
- WASM 若是獨立的 `.wasm` 檔，以 `fetch` 同源載入（`connect-src 'self'` 已允許），回應 `Content-Type: application/wasm`。
- 頁面用動態 `import("./vendor/signalsmith-stretch/….mjs")` 延後載入（不加 `<script src>`，沒用到變調就不下載）；inline script 的雜湊機制不受影響。

### 5.3 靜態白名單（`static_file()`）

- 新增**完全比對**的常數表（不是資料夾前綴、不用正規表示式萬用字元）：

  ```python
  VENDOR = {"/vendor/signalsmith-stretch/SignalsmithStretch.mjs": "text/javascript; charset=utf-8",
            "/vendor/signalsmith-stretch/LICENSE.txt": "text/plain; charset=utf-8"}
  ```

- 沿用曲庫檔的檢查：`resolve(strict=True)` 後拼字必須完全相同（擋 symlink、大小寫別名、8.3 短檔名）。
- 這些回應用 `CSP_OTHER`，並加 `X-Content-Type-Options: nosniff`（若現行已全域加則不必重複）。
- `VERSION.txt`、目錄列表、其他 `vendor/` 路徑一律 404。

### 5.4 環境限制

| 環境 | 結果 |
|---|---|
| `http://127.0.0.1`／`localhost` | 安全內容，可用 |
| 內網 `http://192.168.x.x`（非 HTTPS） | AudioWorklet 不存在 → unsupported。`docs/security.md` 的內網部署一列要補「變調需要 HTTPS」 |
| `file://` | 動態 `import` 與 `addModule` 都載不到本機檔 → unsupported。`docs/transpose-capo.md` 寫的「file:// 也能用」與此不符，需更正 **[待決 Q2]** |
| iOS Safari < 14.5、舊 WebView | 沒有 AudioWorklet → unsupported |
| 低階手機 | 可能斷音；不做自動偵測，使用者按 `[還原]` 即回直出 |

### 5.5 其他

- 訊息、localStorage、網址參數都是輸入：整數化＋夾範圍後才用（沿用 `int(v, lo, hi, d)`）。
- 下拉文字一律經 `esc()`／`textContent`；`TL.key` 不合法時當作 `C`（現行行為）。
- 變調元件載入失敗不得讓播放器其他功能壞掉：所有 `await` 包 `try/catch`，失敗就走 error 狀態並把音訊接回直出。

---

## 6. E2E 驗收清單

測試掛鉤（只讀、不改行為）：頁面在 `window.__keys` 暴露 `{state, transpose, shapeMode, shapePc, capo, stretchLag}` 的 getter，以及 `window.__keyTap`（接在最終輸出前的 `AnalyserNode`，fftSize 16384；建立 AudioContext 時就接上）。測試瀏覽器加 `--autoplay-policy=no-user-gesture-required`。

測試素材：`tests/fixtures/sine440.wav`（440 Hz 正弦、10 秒、44.1 kHz）＋對應的最小 timeline（key: A，數個小節）。由測試腳本用 numpy 產生，不進 repo 也可。

### 6.1 player（`tests/player_e2e.py`，經伺服器開啟）

| # | 驗收 |
|---|---|
| K-01 | 載入原調 F 的歌：`#aKey` 選中「F（原調）」、`#shapeKey` 是「跟著音檔 Key」、`#capo` 是「無」、`#keyNote` 含「原調 F」 |
| K-02 | 指型選 C → `#capo` 值 5、`#chordName` 是指型、`#chordSub` 含「Capo 5」與「實際：」、`#shapeKey` 選中項文字「C（Capo 5）」 |
| K-03 | 接 K-02，音檔 Key 選 D → transpose −3、Capo 2、指型仍是 C |
| K-04 | 接 K-03，音檔 Key 選 C → Capo 0、指型仍是 C、模式仍是 fixed |
| K-05 | 直接選 Capo 3（音檔 F）→ 指型 D、`#shapeKey` 選中「D（Capo 3）」 |
| K-06 | 選 Capo「無」→ follow；再把音檔 Key 降 2 → Capo 仍 0、和弦是 E♭ 調 |
| K-07 | 音檔 Key 選 C（原調 F）→ transpose 是 −5 不是 +7；`[−]` 按到 −6 後 disabled、`[＋]` 到 +6 後 disabled |
| K-08 | 13 個音檔 Key 選項文字正確（原調標示、♯/♭ 依 `FLAT_KEYS`）；小調歌的指型推薦組是 Am/Em/Dm |
| K-09 | Capo ≥ 8：選項文字含「太高」、`#keyNote` 出現建議；點建議 → 指型換成建議的調 |
| K-10 | `[還原]` → transpose 0、follow、Capo 無，`autostrum.keys` 中該首被刪 |
| K-11 | 和弦譜 `#bars` 在 Capo > 0 時顯示指型；編輯和弦以指型輸入後，匯出的 timeline.json 是原調的正確和弦 |
| K-12 | `buildMst()`：Capo 2、指型 C → 標頭 `key: C`、`capo: 2`，內文和弦是指型；Capo 0、transpose −3 → `key: D`、`capo: 0` |
| K-13 | **音高真的變了（即時）**：載入 sine440，音檔 Key +2，播放 1.5 秒後讀 `__keyTap` 頻譜主峰（拋物線內插）＝ 493.9 Hz ±1.5%；改 −5 → 329.6 Hz ±1.5%；回 0 → 440 Hz ±0.5%（直出） |
| K-14 | **速度不變**：變調 +2 播放，牆上時間 3 秒內 `audio.currentTime` 增加 3.0 ±0.15 秒；速度 0.5× 時增加 1.5 ±0.1 秒且主峰仍是 493.9 Hz |
| K-15 | **音高（離線、可重現）**：在頁面內用 `OfflineAudioContext(1, 44100*3, 44100)` 載入同一個 vendor 模組，把 440 Hz 的 buffer 經節點（+2、−5、+6、−6）算出結果，取後 2 秒以過零率或 FFT 算頻率，與 `440·2^(n/12)` 誤差 < 1%。若該版本不支援 OfflineAudioContext，標記 skip 並保留 K-13 |
| K-16 | 狀態：第一次設非 0 時 `__keys.state` 經過 `loading` → `ready`；transpose 回 0 後沒有新的 `vendor/` 請求；整個測試期間預設狀態下**完全沒有** `vendor/` 請求（延後載入） |
| K-17 | 不支援退路：以 `delete window.AudioWorkletNode`（頁面載入前注入）開啟 → `#aKey`、± 都 disabled、`#keyNote` 有說明文字、指型與 Capo 仍可操作（K-02 仍通過） |
| K-18 | 載入失敗退路：伺服器對 vendor 檔回 404（測試用暫時目錄）→ state `error`、transpose 回 0、音檔可正常播放、出現 `[重試]` |
| K-19 | 合成吉他：transpose −3、指型 C（Capo 2）時，攔截 `pluck()` 的 midi 值，和弦根音音級＝音檔 Key 下該和弦的根音 |
| K-20 | 記憶：設好 K-03 後重新載入同一首 → 設定還原；載入另一首 → 預設值；`autostrum.keys` 塞入垃圾（非 JSON、`t: 99`、`s: "x"`）不報錯且當作預設 |
| K-21 | 手機直式（390×844）：`#keyRow` 三個控制各一行、沒有水平捲動、select 寬度 ≥ 180px |
| K-22 | file:// 開啟：音檔 Key 停用並顯示 file:// 專用說明；console 沒有未處理的例外 |
| K-23 | 既有測試全部仍通過（含 P-20 樣式庫比對、刷法三模式）；刷法面板 DOM 在改 Key 前後不變 |

### 6.2 show（`tests/show_e2e.py`）

| # | 驗收 |
|---|---|
| S-01 | 沒音檔：標籤是「歌曲 Key」，三個控制可用；K-02…K-07 的組合在歌譜頁結果相同（和弦文字逐一比對播放器同狀態的輸出） |
| S-02 | `#sMeta` 文字：`調 D（原調 F，−3）` 與 `Capo 2（指型 C）` |
| S-03 | 列印（`emulateMedia print` 或直接檢查列印 DOM）：`.pmeta` 含 `Capo 2（指型 C）`；Capo 0 時不含 `Capo`；不含「音檔未變調」 |
| S-04 | 有音檔：標籤變「音檔 Key」；sine440 +2 後 `__keyTap` 主峰 493.9 Hz ±1.5% |
| S-05 | 有音檔且不支援：控制仍可用、歌譜換調、`#sMeta` 出現「音檔未變調」警告 |
| S-06 | 觀眾視窗：操作端設 transpose −3、指型 C → 觀眾端樂團模式和弦是指型 C 調；Capo 10 能正確同步（不被夾成 0）；觀眾端收到 `capo: 99`、`transpose: "x"` 時忽略成 0 |
| S-07 | 觀眾視窗沒有任何 `vendor/` 請求、沒有 `#aKey` 可見控制 |
| S-08 | 播放器設好的 Key 設定，開歌譜頁同一首歌 → 相同（共用 `autostrum.keys`） |
| S-09 | 歌譜頁 `buildMst()` 與播放器同狀態的輸出逐字相同 |

### 6.3 export 帶入（`tests/export_e2e.py`）

| # | 驗收 |
|---|---|
| X-01 | `export.html?slug=…&transpose=-3&capo=2&chords=shape`：ChordPro／`.mst` 等有這些選項的格式，欄位顯示 −3／2／指型，預覽標頭與 `Voicing.describe()` 一致 |
| X-02 | 兩頁的 `exportQuery()`：預設狀態回空字串；K-03 狀態回 `transpose=-3&capo=2&chords=shape` |
| X-03 | 壞值（`transpose=99`、`capo=-1`、`chords=<script>`）被忽略、頁面無錯誤、用預設值 |
| X-04 | 帶入值不寫進 `autostrum.export.opts`；重新整理去掉參數後回到預設 |
| X-05 | `capo=10` 可帶入並成功匯出（上限已放寬到 11）；`capo=12` 被忽略 |
| X-06 | 匯出結果與播放器 `buildMst()` 在同一狀態下的 `key:`／`capo:`／和弦一致 |

### 6.4 security（`tests/security_e2e.py`）

| # | 驗收 |
|---|---|
| Z-01 | player.html、show.html 的 `script-src` 含 `'wasm-unsafe-eval'`，且**不含** `'unsafe-eval'`、`'unsafe-inline'`、`blob:`、`data:`；index／download／export 三頁不含 `'wasm-unsafe-eval'` |
| Z-02 | 既有「inline script 雜湊完全相符」測試仍通過 |
| Z-03 | 白名單內的 vendor 檔回 200、Content-Type 正確、帶 `CSP_OTHER`；`LICENSE.txt` 可讀且含「MIT」 |
| Z-04 | 以下全部 404：`/vendor/`、`/vendor/signalsmith-stretch/`、`/vendor/signalsmith-stretch/VERSION.txt`、`/vendor/signalsmith-stretch/../server.py`、`%2e%2e` 變體、大小寫別名（`/VENDOR/…`、`…/signalsmithstretch.mjs`）、8.3 短檔名、多一個結尾斜線或 `?` 以外的尾巴 |
| Z-05 | 經伺服器開啟並實際變調後，瀏覽器 console 沒有任何 CSP 違規訊息（收集 `securitypolicyviolation` 事件，數量為 0） |
| Z-06 | 惡意 timeline：`key` 為 `"<img src=x onerror=alert(1)>"` → 三個下拉與 `#keyNote` 不產生元素、不執行；`autostrum.keys` 內容被竄改成超大物件／錯型別不會當掉 |
| Z-07 | `vendor/…/VERSION.txt` 記錄的 sha256 與 repo 內檔案相符（純檔案測試，防止被偷換） |

---

## 7. 需要更新的文件（實作完成時）

- `docs/transpose-capo.md`：把「新設計」改寫成「目前的行為」，更正 file:// 的說法，補已知限制（匯出音檔不變調、內網需 HTTPS）。
- `docs/security.md`：防護表加一列（第三方 WASM：固定版本、同源、白名單、`'wasm-unsafe-eval'` 只在兩頁）。
- `docs/api.md`（若列了靜態路徑）、授權文件、`CHANGELOG`、`PROGRESS.md`。

---

## 8. 待決問題（附推薦）

| # | 問題 | 推薦 |
|---|---|---|
| Q1 | 指型預設是否「跟著音檔 Key」（follow），選了具名的調才固定？ | **是**。否則只想降 Key 練唱的人會莫名出現高把位 Capo |
| Q2 | file:// 直接開啟時，音檔變調不可用（瀏覽器限制），可接受嗎？ | **接受**，顯示說明並引導走伺服器；指型／Capo 照常。要在 file:// 也能變調必須放寬載入方式，不值得 |
| Q3 | 歌譜頁有音檔但無法變調時：停用音檔 Key，或照樣讓歌譜換調並警告？ | **照樣換調＋警告**（歌譜頁以看譜／列印為主）；播放器則停用（已定案） |
| Q4 | Key 設定每首歌記住，或維持每次載入歸零？ | **每首歌記住**（localStorage，200 首上限），兩頁共用 |
| Q5 | 增四度（±6 同一個調）下拉預設取哪個方向？ | **−6**（往下），＋ 鈕仍可走到 +6 |
| Q6 | 播放器和弦譜與「修改和弦」輸入，在有 Capo 時改成指型（現況是實際音）？ | **改成指型**，全頁一致；存檔仍是原調 |
| Q7 | Capo 上限由 9 放寬到 11（含匯出選項與觀眾視窗訊息）？ | **放寬**，否則公式算出的 10、11 無法表示；≥ 8 一律標「太高」 |
| Q8 | 合成吉他用「指型＋Capo」的按法發聲，還是原調按法整體移調？ | **指型＋Capo**（聽起來就是使用者實際會彈出的聲音） |
