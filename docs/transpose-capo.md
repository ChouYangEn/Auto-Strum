# 移調與 Capo

> 回到 [README](../README.md#技術文件)

`player.html` 與 `show.html` 用同一套邏輯（兩邊各有一份相同的程式碼，標記 `==== keys ====`）。`timeline.json` 永遠存**原調**，調的設定只影響播放、顯示與匯出。設計規格見 [plans/2026-12-transpose-capo-design.md](plans/2026-12-transpose-capo-design.md)。

## 三個控制

| 控制 | 變數 | 範圍 | 意義 |
|---|---|---|---|
| **音檔 Key** | `S.transpose` | −6 … +6 | 把原曲**真的**升降調（練唱用：唱不上去就降）；速度不變 |
| **指型** | `S.shapeMode`／`S.shapePc` | 跟著音檔 Key，或 12 個調之一 | 用哪個調的指法彈（例如只會 C、G） |
| **Capo** | `S.capo`（算出來的） | 0 … 11 | `(音檔 Key − 指型) mod 12`；指型「跟著音檔 Key」時是 0 |

```
原調 F，音檔不動(F)，指型 C   → Capo 5   （聲音 F，用 C 指法彈，跟原曲合得起來）
原調 F，音檔降到 C，指型 C    → Capo 0   （直接用 C 彈，音樂也是 C）
原調 F，音檔降到 D，指型 C    → Capo 2   （唱 D 比較舒服，還是用 C 指法）
```

```js
curKey()      = transposeKey(原調, S.transpose)              // 音檔 Key（聽到的調）
shapeKey()    = transposeKey(curKey(), -S.capo)               // 指型的調
dispChord(c)  = transposeChord(c, S.transpose, curKey())      // 實際的音
shapeChord(c) = transposeChord(c, S.transpose - S.capo, shapeKey())  // 手要按的指型
```

- 所有變更都經過 `setKeys({transpose, shapePc, capo, follow})`：先算出 Capo，再重畫一次。
  - 改音檔 Key：指型固定時指型不動、Capo 重算；跟著音檔 Key 時 Capo 仍是 0。
  - 選一個具名的指型：固定（即使 Capo 算出來是 0）。直接選 Capo n：指型＝音檔 Key − n；選「無」：回到跟著音檔 Key。
- 音檔 Key 下拉 13 項（+6 … −6，原調標「原調」）；F 降到 C 是 −5，不會出現 +7。拼法用 `transposeKey()`（`MAJ_KEYS`／`MIN_KEYS`），小調歌曲全部是小調。原調讀不懂時當作 C。
- 指型下拉分「推薦（開放和弦）」（大調 C／G／D／A／E，小調 Am／Em／Dm）與「其他」，各依 Capo 由小到大；Capo ≥ 8 標「太高」，播放器狀態列再建議推薦組中 Capo 最小的指型（點一下套用）。
- 有 Capo 時，大字、和弦圖、和弦譜、`#barInfo` 都顯示**指型**（副標「實際：<和弦>」）；沒 Capo 時顯示實際音。升降記號依目標調（`FLAT_KEYS`）。
- 修改和弦：以**目前畫面的調**輸入（有 Capo 時是指型），存回時用 `−(S.transpose − S.capo)` 換回原調。
- 合成吉他以**指型＋Capo**發聲（＝夾 Capo 實際彈出的聲音，也就是音檔 Key）；音檔還沒變調時（載入中、失敗、不支援）跟著原曲的調。
- `[還原]`：音檔 Key 回原調、指型跟著音檔 Key。

## 音檔變調（播放器、歌譜頁）

用 [Signalsmith Stretch](https://github.com/Signalsmith-Audio/signalsmith-stretch) 1.3.2（MIT，WASM／AudioWorklet），檔案放在 `vendor/signalsmith-stretch/`（版本與 sha256 見其中的 `VERSION.txt`，內容未修改）。

```
<audio> ──createMediaElementSource──▶ src ──┬─ dry（音檔 Key = 原調）──────────────┬─▶ bus ─▶ __keyTap ─▶ 喇叭
 playbackRate 0.5–1 + preservesPitch        └─▶ Stretch 節點（只設 semitones）─▶ wet ─┘
```

- `<audio>` 仍是唯一的時鐘（`currentTime`、拖曳、循環、0.5× 慢速都不變）；節點只當即時效果器、只改音高，所以 0.5× 與變調可以並用。
- 延後載入：只有把音檔 Key 設成非 0 時才動態 `import()` 模組並 `audioWorklet.addModule()`（同一個同源檔案；套件預設會用 `blob:` 網址註冊 worklet，被我們的 CSP 擋住，所以一律設定 `moduleUrl`）。音檔 Key 一直是原調的話完全不會下載。
- 狀態：`idle` → `loading`（畫面先換調，聲音等元件，最長 8 秒）→ `ready`；失敗進 `error`（播放器回到原調並停用音檔 Key，顯示「重試」）。從 localStorage 還原出非 0 的設定時，等第一次按播放才載入（瀏覽器要求使用者手勢）。
- 音檔 Key 回到 0 時走 dry（不經節點、零延遲）；切換與改半音數有 25 ms 淡入淡出。
- 延遲補償：節點回報的延遲實測 **120 ms**（`latency()`）。走 wet 時，畫面（和弦、逐字、刷法格、自動換頁、送給觀眾視窗的時間）往後推這個量（乘上播放速度換成音檔時間），合成吉他也延後這麼多；使用者的「畫面延遲」欄位不變。
- 實測（`tests/player_e2e.py` K-13～K-15）：440 Hz 正弦，+2 → 494.5 Hz（目標 493.9），−5 → 330.3 Hz（329.6），回 0 → 440.0 Hz；0.5× 時速度正好一半且音高不變；離線算 +6／−6 誤差 < 0.2%。

### 什麼情況不能變調

| 環境 | 結果 |
|---|---|
| `http://127.0.0.1`／`localhost`（`start.bat`） | 可以 |
| 內網 `http://192.168.x.x` 等**非 HTTPS** 網址 | 瀏覽器在非安全來源不提供 AudioWorklet → 不能變調（要 HTTPS） |
| 直接開啟檔案（`file://`） | 動態 `import` 與 `addModule` 都載不到本機檔 → 不能變調，提示改用伺服器開啟 |
| 沒有 AudioWorklet／WebAssembly 的舊瀏覽器（iOS Safari < 14.5 等） | 不能變調 |
| 低階手機 | 可能斷音；沒有自動偵測，按「還原」就回到不經節點的原音 |

不能變調時，**指型與 Capo 照常可用**。播放器把音檔 Key 停用並固定在原調（畫面永遠＝聽到的）；歌譜頁仍可換調（主要用來看譜、列印），有音檔時標題列加上「音檔未變調，與歌譜不同調」（不列印）。

## 播放器與歌譜頁的差異

| | 播放器 | 歌譜頁 |
|---|---|---|
| 版面 | 控制區獨立一列「音檔 Key／指型／Capo」＋狀態列（`#keyNote`）；手機每個控制一行 | 工具列三組；沒有音檔時標籤是「歌曲 Key」；狀態用 toast 與 `#aKey` 的 title |
| 無法變調 | 音檔 Key 停用、固定原調 | 照樣換調並警告 |
| 標題 | 頁首顯示原調（點一下可改） | `調 D（原調 F，−3）· Capo 2（指型 C）`，與 `Voicing.describe()` 同一種寫法；列印與放映標題頁同樣印出 |

觀眾視窗沒有音檔、不載入變調元件；操作端的訊息只帶 `transpose`（−6…6）與算好的 `capo`（0…11），觀眾端驗證範圍外的值一律當 0。

## 記憶、匯出

- **每首歌記住**：`localStorage["autostrum.keys"] = {"v":1, "songs":{"<id>":{"t":-3, "s":0 或 null, "at":秒}}}`，兩頁共用（播放器設好、切到歌譜頁一樣）。曲庫歌曲的 id 是 slug，拖入檔案是 `f:標題|秒數`；最多 200 首，讀取時逐欄驗證，壞掉就當沒有。`[還原]` 刪掉該首的記錄。Capo 是算出來的，不存。
- **`.mst`**（播放器「匯出 .mst」、兩頁的 `buildMst()`）：有 Capo 時 `key:` 寫**指型的調**、`capo:` 寫 Capo、和弦寫指型（與 `Voicing(mode="shape")`／`transform_timeline` 一致）；沒 Capo 時 `key:` 是音檔 Key、和弦是實際音。實際的調＝`key + capo`。
- **匯出頁**：兩頁的 `exportQuery()` 回傳 `transpose=-3&capo=2&chords=shape`（預設值時是空字串），`export.html?slug=…&transpose=&capo=&chords=` 會帶入每個有這些選項的格式（經過驗證、不寫入 localStorage）。匯出選項的 Capo 上限是 11（`karastrum/exporters/_base.py`）。入口按鈕見 `feat/export-entry`。
- 「匯出 timeline.json」永遠是原調，不含調的設定。

## 已知限制

- 匯出的 MP3／MP4 音軌**不會**變調，只有歌譜類格式跟著 `transpose`。
- 變調幅度越大音質越差（所以限制在 ±6 半音）；人聲的共振峰沒有補償。
- 變調元件即使音檔 Key 回到原調仍在背景運算（輸出被靜音、不在聲音路徑上）。
- 換歌時節點沿用（套件沒有清空內部緩衝的 API），前一首最後約 0.1 秒可能殘留。
