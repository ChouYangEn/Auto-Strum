# 刷法分析（A5）：資料格式與流程

> 回到 [README](../README.md#技術文件)

`analyze.py` 的 A5 步驟從音檔裡找吉他的刷法：每個小節的實際刷點（實驗模式），以及每個段落的代表刷法（預設顯示）。
本文件是 **timeline 欄位的契約**：分析端（`karastrum/strum.py`、`strum_pattern.py`）、播放器、測試都照這裡寫。改欄位要先改這份文件。
規劃與研究結論見 [plans/2026-12-strum-analysis.md](plans/2026-12-strum-analysis.md)。

## 流程

```
song.mp3 ─► A5 htdemucs_6s（第二次分離，只取需要的軌）─► guitar.wav（＋ piano／bass／other 給和弦用）
                                                   └► 吉他存在度 guitar_presence（能量佔比 × 活動比例）
              存在度 < 0.25 ─► 不偵測，所有段落退回歌曲預設刷法（reason: no_guitar）
guitar.wav + 小節（A2 整理過的拍點）─► strum.detect_strums()  ─► 每小節：刷點 events ＋ 每格機率 hit/down/mute
每格機率 + 段落（sections）        ─► strum_pattern.summarize_sections() ─► 每段：代表刷法、格線、信心、來源
```

- 人聲仍由 A1 的 `htdemucs` 負責（歌詞對齊不受影響），A5 另外跑一次 `htdemucs_6s`。
- A5 失敗不會讓整個分析失敗：例外會被記在 `strum_analysis.error`，段落全部退回預設刷法。
- `--strum-analysis on|off`，**預設 `off`**（與首頁步驟 3 的「吉他刷法分析」開關一致；伺服器一律明確帶這個旗標，見 [api.md](api.md) 的 `/api/analyze` `strum`）。
  `off` 完全不跑 A5（也不做 htdemucs_6s 分離，和弦改讀 no_vocals）：timeline **沒有任何刷法欄位**（`strum_analysis`、`sections[i].strum`、`bars[i].strum`），`.lrc`／`.ass`／`.mst` 與加入 A5 前**逐位元組相同**。
  timeline 本身不再承諾逐位元組相同：和弦信心（`analysis.chord_confidence`、`chord_changes[j].conf`／`alt`，見 [architecture.md](architecture.md)）是之後新增的欄位，與開關無關。
  之後才打開開關只補跑需要的步驟：A1／A2／A4 命中快取（伺服器在歌詞沒變時不重寫 `lyrics.txt`），A3 改讀分軌（`chords.stems.json`），6s 分離與 A5 第一次要跑；再關掉時 A3 讀回 `chords.json`，不重算。
- **分離可重現**：demucs 的 `shifts` 會把整首歌隨機平移 0–0.5 秒再分離（亂數取自 Python 的 `random`），以前同一首歌分兩次結果不同，連帶拍點、和弦、歌詞與刷點都會浮動（`evaluate.py` 的合成歌和弦 78–87%）。`separate.py` 的兩次分離（A1 `htdemucs`、A5 `htdemucs_6s`）都用固定種子 `SEED = 0`（`_seeded()`，結束後還原呼叫端的亂數狀態）：同一首歌重分離，六軌 wav 在 GPU 上**逐位元組相同**；`evaluate.py` 中英文連跑兩次（各自全新的工作資料夾）timeline／.lrc／.ass／.mst 除計時外完全相同（中文和弦 78%／83%、英文 87%／87%）。種子 0 與 `strum_bench.py` 一直以來用的種子相同，所以 L2 的 stem 不變。
- 段落（`sections`，歌詞段落）也傳給偵測：格線以段落為單位選（見下方「目前的實作」）。

### 快取（`<out-dir>/<stem>_work/`）

| 檔案 | 內容 | 失效條件 |
|---|---|---|
| `guitar.wav`、`piano.wav`、`bass.wav`、`other.wav` | htdemucs_6s 的分離結果，**單聲道** 44.1 kHz 16-bit（分析只需要單聲道，省一半空間；4 分鐘的歌每軌約 21 MB） | 比原曲舊，或 `stems6.json` 的模型／shifts／軌道清單不同；`--force` |
| `stems6.json` | 分離資訊與吉他存在度（`guitar_presence()` 的結果） | 同上 |
| `strums.json` | `detect_strums()` 的完整結果（含每格機率） | `strum.py`、`grid.py` 原始碼變了、小節的拍點或段落邊界變了、`guitar.wav` 比它新；`--force` |

段落歸納（`summarize_sections`）很快，每次分析都重算，所以改 `strum_pattern.py` 或 `--strum` 都不需要清快取（段落邊界改了會重算 `strums.json`，因為格線以段落為單位）。

固定種子**不讓舊的分離快取失效**（`vocals.wav`／`no_vocals.wav`／`stems6.json` 的鍵不變）：舊快取是某一次隨機平移的結果，品質與固定種子的結果同級，重分離只會花時間、並讓使用者已分析過的歌換一組拍點與和弦。快取本身就讓同一份工作資料夾每次結果相同；要換成固定種子的版本，刪掉工作資料夾或加 `--force`。

## timeline 欄位

### 相容性規則

- `version` 維持 `1`。所有刷法資訊都是**新增欄位**，舊 timeline 沒有它們、舊播放器忽略它們。
- 頂層的 `strum`（字串）**意義不變**：全曲預設刷法／退路，仍須符合播放器的檢查 `^[DUBX-]{2,16}$`。
- 沒有 `strum_analysis` 的 timeline（舊檔、或 `--strum-analysis off`）：行為與現在完全相同，全曲用 `strum`。
- 有 `strum_analysis` 時：每個 `sections[i]` 都有 `strum`；`strum_analysis.source == "guitar_stem"` 時每個 `bars[i]` 也都有 `strum`，`"none"` 時沒有任何 `bars[i].strum`。
- 讀取端遇到不認得的值（例如未來新增的 `kind`）要當成一般刷點或忽略，不可壞掉。

### 刷法字串、格線、格子編號

| 符號 | 意義 |
|---|---|
| `D` | 下刷 |
| `U` | 上刷 |
| `X` | 悶音／切音（chuck） |
| `B` | 單音低音（沿用播放器既有符號） |
| `-` | 不刷 |

`grid` 用音符時值命名，與拍號無關，每拍（四分音符）的格數 = `grid / 4`：

| `grid` | 意義 | 每拍格數 | 4/4 一小節 | 例 |
|---|---|---|---|---|
| `8` | 8 分音符 | 2 | 8 格 | `D-DU-UDU` |
| `16` | 16 分音符 | 4 | 16 格 | `D-DUX-DUD-DUX-DU` |
| `12` | 8 分三連音（shuffle、12/8 感） | 3 | 12 格 | `D-UD-UD-UD-U` |

- 格子時間在該小節**實際的拍點之間線性內插**（最後一拍到 `bar.end`），不用平均 BPM。`swing`（0.5 = 平均）把每拍的反拍移到該比例，16 分格線同理；三連音不套 swing。
- **格子編號以「完整小節」計**（與播放器一致）：弱起小節第一拍是第 `beat_offset` 拍，所以它的第一格是 `beat_offset × 每拍格數`，前面的格子不存在。小節格數 = `每拍格數 × max(拍數 + beat_offset, 拍號)`：不規則的短小節保留完整格線、缺的拍是空格；長小節（4/4 裡的 5 拍）多出格子。
- 刷法比小節短時循環套用：第 k 格的符號 = `pattern[k % len(pattern)]`。

Python 端唯一的格線實作是 `karastrum/grid.py`（`bar_slots`、`bar_slot_count`、`pattern_at`…），播放器的 JS 版要與它一致。

### `strum_analysis`（頂層，放在 `analysis` 之後）

```json
"strum_analysis": {
  "version": 1,
  "source": "guitar_stem",          // "guitar_stem"：有偵測；"none"：沒有（看 reason）
  "backend": "dsp",                 // 刷點偵測的實作
  "pattern_backend": "library",       // 段落歸納的實作
  "separation": "htdemucs_6s",
  "guitar_presence": 0.84,          // 0–1，< 0.25 視為沒有可用的吉他
  "guitar_share": 0.114,            // 吉他軌能量佔六軌總能量的比例
  "guitar_activity": 0.843,         // 非安靜的時間裡，吉他軌在混音 20 dB 以內的比例
  "stem_shares": {"drums": 0.275, "bass": 0.266, "other": 0.006, "vocals": 0.282, "guitar": 0.114, "piano": 0.058},
  "grid": 16, "swing": 0.5,         // 全曲主要格線（source 為 guitar_stem 時）
  "reason": "no_guitar",            // 只在 source 為 none 時："no_guitar" | "error"
  "error": "RuntimeError",          // 只在 reason 為 error 時：例外類別（訊息只印在 log，避免把本機路徑寫進 timeline）
  "seconds": {"separation": 6.8, "detection": 0.4, "patterns": 0.0}   // 和弦用分軌（預設）時 6s 分離已在 A3 做完，這裡的 separation 接近 0
}
```

### `sections[i].strum`（段落代表刷法，分析端寫入）

```json
"strum": {
  "pattern": "D-DU-UDU",   // 這段要彈的刷法：source 為 auto 時是偵測結果，preset 時是分析當下的歌曲預設
  "grid": 8,               // pattern 的格線
  "source": "auto",        // "auto"：採用偵測結果；"preset"：退回預設（看 reason）
  "confidence": 0.86,      // 0–1，對 detected 的信心
  "level": "high",         // "high"（≥ 0.70，直接採用）| "medium"（≥ 0.40，採用但標示「推測」）| "low"（退回預設）
  "style": "strum",        // "strum" | "arpeggio"（分解）| "mixed" | "none"（沒有吉他）
  "detected": "D-DU-UDU",  // 分析端的猜測（即使沒採用也保留，給 UI 顯示「偵測到…但信心低」）；沒有猜測時為 null
  "detected_grid": 16,     // 只在 detected 的格線與 grid 不同時出現（preset 段落）
  "swing": 0.5,
  "bars_used": 4,          // 用來歸納的小節數（弱起、不規則、沒有吉他的小節不算）
  "reason": "low_confidence"  // 只在 preset 時："no_guitar" | "no_bars" | "no_strokes" | "low_confidence" | "arpeggio" | "error"
}
```

### `sections[i].strum_user`（使用者覆寫，播放器寫入）

```json
"strum_user": {"pattern": "D-D-DUDU", "grid": 8}
```

- 播放器在使用者改某段刷法時寫入，並隨匯出的 timeline 保存；「還原自動」就是刪掉這個欄位。分析端**不寫**這個欄位，也**不改** `strum`，所以自動結果永遠留著。
- 也接受純字串（`"strum_user": "D-D-DUDU"`），此時格線由長度推得（`grid.grid_of_pattern`）；推不出來時當 8 分格循環套用。
- 注意：重新分析會重寫整份 timeline，覆寫會遺失（與手改和弦相同）。

### 播放器顯示規則（`strum_pattern.resolve_section_strum`，JS 版要一致）

1. 有 `strum_user` → 用它，來源「使用者」。
2. `strum.source == "auto"` → 用 `strum.pattern`／`strum.grid`；`level == "medium"` 時標示「推測」。
3. 其他（`preset`、沒有 `strum`、舊 timeline）→ 用**播放器目前的歌曲預設刷法**（使用者可能在分析後改過，所以不用 `strum.pattern` 的舊值）；可用 `reason` 說明原因（「這首歌偵測不到明顯的吉他」「分解和弦」「信心不足」…），有 `detected` 時可顯示「偵測到 … 但信心低」。

### `bars[i].strum`（逐小節實際刷點，實驗模式）

```json
"strum": {
  "grid": 8,
  "conf": 0.85,             // 0–1，這小節的格子判斷有多明確
  "style": "strum",         // "strum" | "arpeggio" | "mixed" | "none"
  "pattern": "D-DU-UDU",    // 由 events 排出的刷法（長度 = 這小節的格數；pluck 不寫入，留 "-"）
  "events": [
    {"t": 6.172, "slot": 0, "dir": "D", "kind": "strum", "conf": 0.9, "vel": 0.8},
    {"t": 7.452, "slot": 2, "dir": "D", "kind": "mute",  "conf": 0.7},
    {"t": 9.001, "slot": 5, "dir": null, "kind": "pluck", "conf": 0.6}
  ]
}
```

| 欄位 | 說明 |
|---|---|
| `t` | 刷點時間（秒，第一條弦起音）。依時間排序，落在該小節內（容許 ±0.1 秒） |
| `slot` | 最接近的格子（完整小節編號，見上） |
| `dir` | `"D"` 或 `"U"`；只有 `kind == "pluck"` 可以是 `null` |
| `kind` | `"strum"` 刷奏、`"mute"` 悶音／切音、`"pluck"` 分解和弦的單音 |
| `conf` | 0–1 |
| `vel` | 選填，0–1 相對力度 |

## 模組介面（後續軌道只改實作、不改介面）

| 模組 | 介面 | 負責軌道 |
|---|---|---|
| `karastrum/separate.py` | `separate_stems(audio, out_dir, device, model_name="htdemucs_6s", stems=("guitar","piano","bass","other"), shifts, force, log) -> ({stem: Path}, info)`；`guitar_presence(sources, sr) -> {"share","activity","presence","present","shares"}`。門檻常數 `FULL_SHARE`、`ACTIVE_DB`、`PRESENT_MIN`；分離的亂數種子 `SEED` | core（之後的調整走 core 或整合者） |
| `karastrum/grid.py` | `GRIDS`、`per_beat`、`slots_per_bar`、`grid_of_pattern`、`bar_slot_count`、`bar_slots`、`slot_widths`、`quantize`、`pendulum`（鐘擺先驗）、`pattern_at`、`expand_pattern`、`regrid`、`section_bars`、`grid_fit` | core |
| `karastrum/strum.py` | `detect_strums(audio, bars, ts, *, sr=None, presence=None, sections=None, log=print) -> StrumResult`（`sections` 選填：timeline 的段落，格線以段落為單位；不傳時整首一次 Viterbi）；資料類別 `StrumEvent`（→ `events[j]`）、`BarStrums`（→ `bars[i].strum`，另含每格機率 `hit`/`down`/`mute`，長度 = `bar_slot_count`）、`StrumResult(backend, grid, swing, bars, meta)`，皆有 `to_json`/`to_cache`/`from_cache` | `feat/strum-detect` |
| `karastrum/strum_pattern.py` | `summarize_sections(sections, bars, result, ts, default, *, presence=None) -> [SectionStrum]`（`result` 可為 `None`）；`SectionStrum`（→ `sections[i].strum`）；`resolve_section_strum(section, default, ts)`；`confidence_level`、`fallback`；常數 `HIGH`、`MEDIUM`、`REASONS` | `feat/strum-pattern` |
| `analyze.py` | `strum_analysis()`（A5）、`attach_strum()`（寫入 timeline） | core |

契約：`detect_strums` 回傳的 `bars` 與輸入的小節一一對應（同順序、同長度）；每格機率陣列的長度等於該小節在其格線上的格數；`summarize_sections` 回傳的串列與 `sections` 一一對應。輸出 JSON 一律經過 `to_json()`，欄位以本文件為準，`tests/strum_eval.py` 的 `validate_timeline()` 會檢查。

**目前的實作**：

- `strum.py`（backend `dsp`，**逐格打分**，不輸出自由時間的 onset；細節與常數在模組說明）：
  - **起音**：log-mel（96 帶、60 Hz–8 kHz、hop 11.6 ms）SuperFlux（頻率方向 max filter 3、lag 2）。強度以「附近 ±4 小節」的完整刷強度與雜訊底為兩端換成 0–1，主歌小聲、副歌大聲都用同一把尺。刷點時間取 1–8 kHz 細包絡（1.45 ms）開始上升處，也就是第一條弦（合成歌平均誤差 7–10 ms）。
  - **格線（以段落為單位）**：每小節的起音依拍內相位對 5 種格線（8、8 swing、16、16 swing、12）算概似（各格點等權重的窄峰 + 均勻背景，細格線只有在多出來的格點真的有起音時才會贏），再對小節做 Viterbi 切成同格線的段；swing 由該段的反拍起音量出，≥ 0.62 視為 12 格。有傳 `sections`（`analyze.py` 的 A5 傳歌詞段落）時，換格線在**段落邊界只扣 2 nats**（`SWITCH_SECTION`）、段落內仍扣 8 nats（`SWITCH`），而且一段不會跨兩個段落：短的 16 分前導（4 小節）不會因為換進換出要扣 16 nats 而被併進前後的 8 分段，段落內的格線變化 Viterbi 仍照常處理。沒傳時與以前相同（整首一次 Viterbi、每次換格線 8 nats）。`StrumResult.grid` 是最多小節的格線，`meta.segments` 列出每段。
  - **每格機率**：每格取 ±40 ms（最多 0.4 格寬）內開始的最強起音，`hit` = 強度的 logistic（0.5 在 0.30；第二輪從 0.35 調低：16 分刷法裡緊接在下刷後的上刷打在還在響的弦上，強度只有 0.25–0.35，乾吉他的空格在 0.15 以下）。
  - **方向**：事件的 `dir` = 鐘擺先驗 ×（聲音證據）。聲音證據是「這刷有沒有重打低音弦」：起音後變大聲的音數、新增能量在 190 Hz 以下的比例、135 Hz 以下的上升。每格的 `down` **只放聲音證據**，而且**只有用歌裡明確交替的段落校準過時才放**（其餘 0.5）：拿段落自己的鐘擺分組來校準，證據只會附和鐘擺（全下刷段的反拍、緊接在下刷後的第二個下刷都會「聽起來像上刷」），而樣式庫本來就有鐘擺先驗。方向不明時交給樣式庫。**全下刷**：先找歌裡明確上下交替的 8 分段落，用它校準上／下刷的聲音模型；交替證據弱、反拍又密的 8 分小節，若反拍聽起來偏向下刷，就連續 ≥ 4 小節改成全下刷。整首都不交替（例如偵測不到差別的分離 stem）時，維持鐘擺。
  - **悶音**（實驗性）：刷完 70–150 ms 的能量明顯低於刷前與起音峰值（把響著的弦壓掉）→ `kind: "mute"`；每格 `mute` = 這個機率。
  - **分解 vs 刷奏**：每個起音新增的音數（線性上升頻譜、由低到高的泛音篩），±1 小節平均 < 2.1 為分解區（連續 ≥ 2 小節）、≥ 2.25 為刷奏、中間為 mixed（仍當刷奏）；±1 小節的起音有 ≥ 20% 是悶音（chuck）時一律算刷奏（分解和弦不會切音；boom-chuck 的刷點打在剛被悶掉或還在響的弦上，新增音數可能跟分解一樣少）。分解區的起音輸出 `kind: "pluck"`、`dir: null`。
  - **信心**：小節 `conf` = 格子明確度 × 起音清晰度（完整刷 ÷ 雜訊底，2 倍以下 0、10 倍以上 1；鋪底、pad 會很低）× 小節音量 × 吉他存在度係數 √min(1, presence / 0.5)。吉他安靜的小節（中位數音量比大聲小節低 30 dB）不出刷點、`conf` 0。
- `strum_pattern.py`（backend `library`）：樣式庫先驗 + 段落內穩健投票 + 同名段落互相佐證，見下一節。

### 段落歸納（`strum_pattern.py`，backend `library`）

1. **取小節**：段落內一般小節（弱起、不規則、`style == "none"` 的安靜小節不算 → `bars_used`）。`style` 由小節投票（分解 ≥ 60% → `arpeggio`，刷奏 ≥ 75% → `strum`，其餘 `mixed`）；格線取多數小節的格線（8 ↔ 16 可互轉，12 與 8／16 不相容的小節不用）。
2. **每格證據**：每格的 `-`／D／U／X 對數概似比。只有 `hit` 決定有沒有刷（門檻同偵測端的 0.5）；`down`、`mute` 只在刷點之間選（偵測端在空格也會給方向，例如鐘擺先驗，不能拿來證明「有刷」）。`B` 聽起來就是下刷，比對時當 D。
3. **穩健投票**：樣式的分數 = 各小節「彈這個樣式，或（先驗 25%）彈別的東西」的對數概似總和，所以前奏、過門、最後一小節這類少數小節只扣有限的分數，不會把結果帶偏。同名段落（`Chorus`、`Chorus 2`…；名稱去掉尾端編號比對）的小節以 0.5 權重加入。偵測誤差在小節之間相關，所以證據換算成有效小節數（相關係數 0.15），二十小節不等於二十個獨立證人。
4. **樣式庫先驗**（`karastrum/strum_presets.py`，55 個常見敬拜／民謠刷法：4/4 八分、十六分、三連音／12/8、3/4、2/4、6/8，含切音 `X`、低音 `B`，與播放器的 8 個預設同名同序）：庫內樣式每個違反鐘擺的刷點只扣 0.05（`LIB_PENDULUM`：聽不出上下時，`DUDUDUDU` 與 `DDDDDDDD` 這類同分的樣式由鐘擺決定，以前是由符號排序決定、會選到全下刷）；庫外樣式扣 1.5，加上與最近樣式每差一格扣 1（最多 3 格）、每個違反鐘擺的刷點扣 0.5。所以和樣式庫只差一點的猜測會靠攏到樣式庫，除非小節一致地彈別的。
5. **搜尋**：樣式庫、每個小節自己的最佳讀法、段落平均當起點，逐格爬山；勝出者就是 `detected`。只用到八分位置的 16 分格結果、只在拍點上刷的三連音格結果改寫成 8 分格（播放器好讀，刷點相同）。
6. **信心值** = 勝出者的後驗機率（候選含領先者的所有一格變體）^0.75 × 小節一致度 × 吉他存在度係數 min(1, 0.5 + presence)（`mixed` 再 × 0.8）。小節一致度 = 段落自己的小節裡，「小節或樣式有刷的格子」上兩者符號相同的比例（沒有方向證據的刷點與樣式的 D 或 U 都算相同），去掉最差的 1/4 小節後平均，0.3 以下為 0、0.6 以上為 1。後驗表示「比其他樣式好」，一致度表示「多數小節真的這樣彈」：很多不一致的小節合併起來可能讓前者很高，但後者不會。

**合成機率的驗收**（`python tests/pattern_unit.py --curve 60`；不經偵測器：把每段的標準答案刷法當成刷點，加上漏刷、方向錯誤、抖動超出偵測窗、假刷點、不確定的機率，再換成每格機率；歌曲含前奏／主歌／副歌×3／橋段／尾奏、段落最後一小節過門、小節變化、安靜小節、同名段落多半同樣式、庫內與庫外樣式、4/4 與 3/4、8／16／12 格；每個雜訊程度 480 段）：

| 雜訊 | 漏刷 | 方向錯 | 抖動 | 假刷點 | 段落逐格（detected） | 完全正確 | 採用（auto） | 顯示（含退回預設） |
|---|---|---|---|---|---|---|---|---|
| clean | 0 | 0 | 0 | 0 | 99.7% | 98.6% | 99.0% | 99.4% |
| low | 10% | 5% | ±15 ms | 5% | 97.6% | 89.4% | 92.5% | 96.1% |
| **medium（CP2）** | **20%** | **10%** | **±30 ms** | 10% | **95.3%** | 76.7% | 70.2% | 84.8% |
| high | 30% | 20% | ±40 ms | 20% | 80.1% | 41.4% | 14.6% | 60.0% |
| very_high | 40% | 30% | ±50 ms | 30% | 56.4% | 11.5% | 1.5% | 51.9% |
| chaos | 50% | 45% | ±60 ms | 45% | 50.7% | 9.5% | 0.4% | 56.8% |
| medium，方向只有鐘擺先驗 | 20% | — | ±30 ms | 10% | 92.3% | 72.9% | 77.1% | 86.7% |

校準（上表除最後一列合計 2880 段）：高信心 1023 段逐格 99.8%（完全正確 98.9%）、中信心 312 段 93.4%（66.7%）、低信心 1523 段 63.5%（20.7%）。信心刻意偏保守：中等雜訊下退回預設的段落，猜測其實有 88.6% 正確。

用 main 的 `dsp` 偵測直接跑合成歌的乾吉他軌（L1，暫存腳本）：全曲 `D-DU-UDU` 時段落逐格 92.4%（`naive` 84.9%），每段不同刷法時 90.1%（`naive` 87.5%）；剩下的錯誤是偵測端系統性漏掉某些上刷（例如副歌每小節最後一個 U），每個小節都一樣漏，歸納端無從分辨。

## 標準答案格式與評估

`tests/strum_eval.py PRED TRUTH [-v] [--json OUT]`：`PRED` 是 timeline（或另一份標準答案，用來自我檢查），`TRUTH` 格式如下：

```json
{
  "version": 1,
  "time_signature": 4,
  "strums": [{"time": 1.0, "dir": "D", "kind": "strum", "bar": 0, "slot": 0, "grid": 8}],
  "sections": [{"name": "Verse", "start": 3.609, "end": 16.243, "pattern": "D-DU-UDU", "grid": 8, "style": "strum"},
               {"name": "Bridge", "start": 16.243, "end": 26.1, "style": "arpeggio", "grid": 8}],
  "regions": [[3.6, 16.2]]
}
```

- `strums[].time` 是第一條弦起音的時間；`kind`：`strum`／`mute`／`pluck`（舊寫法 `"mute": true` 也接受），`pluck` 的 `dir` 為 `null`；`bar`／`slot`／`grid` 只是註記，評估只看 `time`、`dir`、`kind`。
- `sections[].style` 選填（`strum`／`arpeggio`／`mixed`／`none`）；沒有 `pattern` 的段落（分解、沒有吉他）只計入樣式分數。
- `regions` 選填：只標了部分小節時（真歌抽樣標註）列出標過的時間範圍，範圍外的預測不計。
- 指標：刷點 P／R／F1（一對一配對，容許 50 ms）與各 `kind` 的召回率、方向正確率（含下刷／上刷分開）、悶音 P／R（只報告）、段落樣式逐格正確率（分析端的猜測 `detected`，與播放器實際顯示的 `strum_user > auto > 預設`；依重疊時間加權，邊界 10 ms 以內的重疊不算）、格線正確率、段落樣式（style）正確率、依信心等級分開的正確率（校準）、欄位檢查（不合格時結束碼 1）。
- 多首彙總：`strum_eval.pool()` 把刷點與方向跨歌曲合計、段落分數依時間加權；`table()` 印成表格；命令列 `python tests/strum_eval.py --pool A.json B.json ...` 彙總 `--json` 存下的結果。

### 測試資料（`tests/data/`，不含音檔）

| 檔案 | 內容 |
|---|---|
| `test_song.truth.json`、`test_song_en.truth.json` | 歌詞／和弦驗收用的合成歌；另有 `strums`（每小節 `D-DU-UDU`）與 `sections`。音訊與以前**逐位元組相同**（`evaluate.py` 的數字不變） |
| `strum_pop`／`strum_shuffle`／`strum_folk`（`.truth.json`、`.lyrics.txt`） | 刷法合成歌的標準答案（見下），由 `make_test_song.py --song strum --truth-only` 產生；`strum_bench.py` 會檢查產生器仍做出同一份 |
| `test_song.strum_truth.json` | `make_strum_fixture.py` 產生的最小標準答案，與 `test_song.truth.json` 的刷點相同（保留給既有指令） |
| `strum_fixture.timeline.json` | 用到本文件**所有欄位**的手寫 timeline，小節與歌詞對齊 `test_song.wav`（給 UI 開發與 E2E）：Intro 無吉他（preset／no_bars）、Verse 8 分高信心（auto）、Pre-Chorus 16 分含悶音、中信心（auto、推測）、Chorus 三連音高信心＋`strum_user` 覆寫、Bridge 分解（pluck 事件，preset／arpeggio）、Outro 低信心（preset／low_confidence，保留 detected）。它**不描述音檔**，所以對標準答案的分數是固定的已知值 |

固定的已知值（`python tests/strum_eval.py <PRED> tests/data/test_song.truth.json`，用 `test_song.strum_truth.json` 時除了樣式之外相同）：標準答案本身全部 100%；`strum_fixture.timeline.json` 刷點 F1 65.6%、方向 57.6%、段落逐格 54.7%（detected）／85.8%（顯示）、樣式 70.6%。

### 刷法合成歌（`python tests/make_test_song.py OUT --song strum [zh|en] [--no-vocals]`）

每首約 1 分鐘、4/4、速度逐小節漂移、TTS 人聲（除 Intro 外每段都有歌詞，analyze.py 的段落會對得上），每段不同刷法；輸出 `<歌>.wav`（混音）、`<歌>.guitar.wav`（吉他在混音裡的原樣，給 L1）、歌詞、標準答案。

| 歌 | 速度 | 段落（格線：刷法） |
|---|---|---|
| `strum_pop` | 88–96 | Intro 無吉他 → Verse 8：`D-DU-UDU` → Pre-Chorus 16：`D-DUX-DUD-DUX-DU`（悶音）→ Chorus 8：`DDDDDDDD`（全下刷，鐘擺先驗的反例）→ Outro 8：`D-------` |
| `strum_shuffle` | 73–79 | Intro 分解（三連音）→ Verse 12：`D-UD-UD-UD-U` → Chorus 12：`D--D-UD-UD-U` → Bridge 分解 → Outro 12：`D-----------` |
| `strum_folk` | 103–113 | Intro 8：`D---D-DU` → Verse 8：`D-XU-UXU`（boom-chuck）→ Chorus 16：`D-D-DUDU-UDUD-DU` → Bridge 分解（8 分）→ Outro 8：`D-DU-UDU` |

- **吉他音色**：開放和弦指型、每條弦一個聲部（同弦再撥就停掉前一個音，悶音停掉全部）、兩個偏振的弦模型、撥弦位置、起音時音高偏高 35 cent 後回落（大力撥弦的張力調變）與緩慢的音高晃動、撥片雜音、琴身響應與小房間殘響。實驗發現**音高回落是關鍵**：同一模型沒有它時 htdemucs_6s 會把吉他分到 piano。
- **演奏**：下刷掃 4–6 弦、每弦間隔 4–9 ms（整刷 20–45 ms），上刷掃高音 3–5 弦、間隔 3–7 ms，力度有輕重，時間偏離格線 ±12 ms（σ 5 ms）；標準答案的時間就是實際第一條弦的取樣位置，產生時自我檢查（誤差 < 2 ms，實際 0.06 ms，來自四捨五入）。
- **分離結果**（htdemucs_6s，有人聲的混音）：guitar stem 拿到真實吉他訊號的 66–79%（`<stem, 真吉他> / <真吉他, 真吉他>`，六軌合計約 1；其餘主要到 other），guitar 能量佔比 15–19%、存在度 0.85–0.88、SDR 5.9–7.9 dB。舊的 Karplus-Strong 吉他（`test_song`）是 0%、佔比 0.1%、存在度 0.002。demucs 的 shift 是隨機的；`separate.py` 現在自己固定種子（與 `strum_bench.py` 以前用的種子相同），並快取分離結果，同一首歌每次都用同一份 stem。

### 兩層評估（`tests/strum_bench.py`）

```bash
python tests/strum_bench.py                                   # 三首刷法歌，L1 + L2，印表格與 CP2 門檻
python tests/strum_bench.py --code ../chord_catcher-strum-detect   # 用另一個 worktree 的 karastrum/ 與 analyze.py 跑分
python tests/strum_bench.py --songs strum_pop --levels L1,L2,full -v   # 逐段落明細；full = analyze.py 整條流程
python tests/strum_bench.py --holdout                         # 留出集：6 首從未拿來調參的合成歌（見下）
```

- **留出集**（`make_test_song.HOLDOUT_SONGS`，`make_test_song.py OUT --song holdout`）：第二輪調參前先寫好、只在定版後跑分。`holdout_ballad`（70 BPM：分解前奏 → 16 分慢歌主歌 → 2 小節四分前導 → 8 分副歌 → 二分尾奏）、`holdout_rock`（120 BPM：無吉他前奏 → 八分交替 → 16 分前導 → 全下刷副歌 → 切音 → 一刷尾奏）、`holdout_shuffle`（84 BPM：三連音二分前奏 → 三連音主歌 → **8 分直拍副歌** → 三連音分解 → 三連音尾奏），以及三首開發用歌換種子重新演奏與合成（`*_v2`：時間、弦數、激發都不同，樣式相同）。

- **L1**：`<歌>.guitar.wav` → `detect_strums` → `summarize_sections`（真實小節與段落）。演算法的上限。
- **L2**：完整混音 → `analyze.strum_analysis()`（就是 A5 本身：htdemucs_6s、存在度門檻、偵測、段落），仍用真實小節與段落，排除拍點追蹤的誤差；另報 guitar stem 拿到多少吉他。
- **full**：`analyze.py --no-asr --no-chords` 整條流程（拍點、歌詞段落、A5），再用 `strum_eval` 對標準答案（每首約 15 秒）。
- 歌曲不存在或產生器變了才重新產生（`--regen` 強制）；結果寫到 `<work>/bench.json`（預設 `tests/out_strum/`，已在 .gitignore）。CUDA 記憶體不足時 A5 會自動改用 CPU 重跑。

基準（main 上的最簡 `dsp`／`naive`，2026-12-02）：

| 歌 | 層 | 存在度 | 刷點 F1 | P | R | 方向（D／U） | 悶音 R | 分解 R | 段落逐格 detected／顯示 | 格線 | 樣式 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| strum_pop | L1 | 1.00 | 77.3% | 100% | 63.0% | 63.7%（58.4／100） | 0% | — | 65.9%／60.3% | 81.7% | 100% |
| strum_pop | L2 | 0.85 | 51.4% | 100% | 34.6% | 66.1%（55.8／100） | 0% | — | 32.0%／45.6% | 81.7% | 100% |
| strum_shuffle | L1 | 1.00 | 91.9% | 100% | 85.1% | 100% | — | 65.3% | 74.2%／74.2% | 0% | 74.7% |
| strum_shuffle | L2 | 0.88 | 65.3% | 100% | 48.5% | 100% | — | 30.6% | 64.9%／64.9% | 0% | 74.7% |
| strum_folk | L1 | 1.00 | 53.2% | 100% | 36.2% | 98.2%（96.8／100） | 0% | 46.9% | 56.4%／63.8% | 60.3% | 82.9% |
| strum_folk | L2 | 0.85 | 36.0% | 100% | 21.9% | 97.4%（92.3／100） | 0% | 15.6% | 50.2%／57.6% | 60.3% | 82.9% |
| **合計** | **L1** | | **76.0%** | 100% | 61.2% | **86.2%**（79.1／100） | 0% | 59.6% | **66.2%**／66.2% | 46.5% | 85.2% |
| **合計** | **L2** | | **51.8%** | 100% | 35.0% | **88.0%**（73.3／100） | 0% | 26.0% | **48.9%**／55.9% | 46.5% | 85.2% |
| test_song（舊吉他） | L1／L2 | 1.00／0.00 | 89.4%／0% | | | 100%／— | | | 85.0%／—（L2 全部退回預設） | | |

CP2 門檻（合計）：L1 刷點 F1 ≥ 95%、方向 ≥ 90%、段落逐格（detected）≥ 98%、樣式全對；L2 刷點 F1 ≥ 85%、方向 ≥ 80%、段落逐格 ≥ 90%、無吉他段判為 `none`（基準：只有 L2 方向與無吉他段達標）。最簡版的主要問題：全曲只有一個格線（16 分與三連音段落漏掉）、門檻偏保守（R 低、P 100%）、方向只靠鐘擺（全下刷段錯一半）、沒有悶音與分解判斷、刷點時間比第一條弦晚約 20 ms。

`feat/strum-detect` 的逐格打分 `dsp`（樣式庫歸納不變，2026-12-02）：

| 歌 | 層 | 刷點 F1 | P | R | 方向（D／U） | 悶音 R | 分解 R | 段落逐格 detected／顯示 | 格線 | 樣式 |
|---|---|---|---|---|---|---|---|---|---|---|
| strum_pop | L1 | 95.8% | 100% | 92.0% | 100% | 87.5% | — | 90.8%／87.4% | 81.7% | 100% |
| strum_pop | L2 | 80.4% | 90.7% | 72.2% | 71.8%（65.3／100） | 0% | — | 82.7%／81.6% | 81.7% | 100% |
| strum_shuffle | L1 | 100% | 100% | 100% | 93.4% | — | 100% | 100%／100% | 88.5% | 100% |
| strum_shuffle | L2 | 92.0% | 95.6% | 88.7% | 95.1% | — | 69.4% | 95.7%／96.4% | 88.5% | 82.9% |
| strum_folk | L1 | 98.2% | 100% | 96.4% | 92.4% | 100% | 100% | 97.5%／77.7% | 100% | 66.8% |
| strum_folk | L2 | 86.9% | 95.7% | 79.6% | 95.6% | 6.2% | 62.5% | 81.0%／56.2% | 100% | 82.9% |
| **合計** | **L1** | **98.2%** | 100% | 96.4% | **95.3%**（97.5／91.3） | 95.8% | 100% | **96.0%**／89.2% | 89.2% | 90.8% |
| **合計** | **L2** | **86.9%** | 94.3% | 80.6% | **88.0%**（84.6／93.6） | 4.2% | 67.3% | **86.9%**／79.8% | 89.2% | 88.5% |

達標：L1 刷點、方向；L2 刷點、方向、無吉他段。未達：段落逐格（L1 96.0%、L2 86.9%）、樣式（folk 的 Intro／Outro 判成 mixed、L2 的分解段被分離雜訊推成刷奏）。strum_pop 的全下刷副歌在 L1 抓到（方向 100%），L2 的 stem 上交替證據不夠，事件方向退回鐘擺（但每格 `down` 讓樣式庫仍選到 `DDDDDDDD`）。悶音在分離後幾乎都被分到別軌（L2 召回 0–6%）。

`feat/strum-sections`（第二輪：段落格線、`hit` 門檻 0.30、每格方向只用校準過的證據、悶音算刷奏、樣式庫鐘擺 tie-break，2026-12-02）：

| 歌 | 層 | 刷點 F1 | P | R | 方向（D／U） | 悶音 R | 分解 R | 段落逐格 detected／顯示 | 格線 | 樣式 |
|---|---|---|---|---|---|---|---|---|---|---|
| strum_pop | L1 | 97.1% | 100% | 94.4% | 100% | 100% | — | 100%／100% | 100% | 100% |
| strum_pop | L2 | 82.4% | 89.2% | 76.5% | 82.3%（77.3／100） | 12.5% | — | 64.6%／63.5% | 81.7% | 100% |
| strum_shuffle | L1 | 100% | 100% | 100% | 93.4% | — | 100% | 100%／100% | 88.5% | 100% |
| strum_shuffle | L2 | 92.6% | 94.6% | 90.7% | 95.1% | — | 75.0% | 95.7%／95.7% | 88.5% | 82.9% |
| strum_folk | L1 | 98.7% | 100% | 97.4% | 99.4% | 100% | 100% | 100%／77.7% | 100% | 100% |
| strum_folk | L2 | 87.7% | 94.2% | 82.1% | 94.9% | 6.2% | 71.9% | 87.5%／65.1% | 100% | 82.9% |
| **合計** | **L1** | **98.7%** | 100% | 97.5% | **97.9%**（98.6／96.8） | 100% | 100% | **100%**／93.8% | 95.9% | **100%** |
| **合計** | **L2** | **88.0%** | 92.9% | 83.5% | **90.9%**（89.0／93.9） | 8.3% | 74.0% | **82.1%**／75.5% | 89.2% | 88.5% |

留出集（`--holdout`，6 首，定版後才跑；同一份 stem）：

| 層 | 版本 | 刷點 F1 | 方向 | 段落逐格 detected／顯示 | 樣式 |
|---|---|---|---|---|---|
| L1 | strum-detect（main） | 98.7% | 94.2% | 98.3%／94.6% | 97.1% |
| L1 | strum-sections | **99.1%** | **94.9%** | 98.3%／94.6% | 97.1% |
| L2 | strum-detect（main） | 83.9% | 87.0% | 86.2%／85.2% | 83.5% |
| L2 | strum-sections | **84.7%** | 86.8% | 81.2%／81.6% | 83.5% |

- **L1 的 CP2 四項全部達標**（開發集）。留出集 L1 段落 98.3%（未退步）、樣式 97.1%：`strum_folk_v2` 的 Intro（`D---D-DU`，2 小節）被判成分解、`strum_shuffle_v2` 的分解段混到刷奏，兩版都一樣；`strum_pop_v2` 的 Pre-Chorus 在換了種子的演奏裡上刷更弱（hit < 0.5），仍讀成 `DUXUDUXU`。
- **L2 段落逐格 82.1%（低於門檻 90%，也低於 strum-detect 的 86.9%）**，原因與剩餘差距：
  1. **全下刷副歌在 stem 上沒有方向證據**（約 6.6 個百分點；strum_pop、strum_pop_v2、holdout_rock；L2 的 stem 上主歌的上下刷聲音幾乎分不開，沒有可校準的交替段）。strum-detect 選到 `DDDDDDDD` 不是偵測到全下刷：一是每格 `down` 由段落自己的鐘擺分組校準，而 Pre-Chorus 沒被切出 16 分格時主歌與副歌在同一段，副歌反拍相對「上刷組」偏下；二是同分時 `D` 排在 `U` 前面。第二輪把格線切對以後前者消失，後者改成鐘擺 tie-break（真歌《hr9ZyP1SElE》的副歌在 strum-detect 正是因為這個排序被猜成 `DDDDDDDD`）。若把 `LIB_PENDULUM` 設 0，開發集 L2 段落會回到 88.7%，但沒有方向證據的八分交替刷會顯示成全下刷。
  2. **分離把吉他的一部分分到別軌**：strum_pop 的 Pre-Chorus 悶音與 16 分上刷（L2 讀成 8 分）、strum_folk 主歌的悶音（`D-XU-UXU` → `D--U-U-U`，L2 悶音召回 8%）、三首尾奏（2 小節、一刷延音）的那一刷進了 bass／other／piano，guitar stem 只剩其他樂器漏進來的起音（stem 的起音包絡在拍點上與 bass／piano 同步）。合計約 11 個百分點；另有 strum_folk 前奏 0.3 個百分點是門檻調低後多出的假刷點。
- GuitarSet comp（L1，真木吉他）：刷點 F1 79.0% → 79.6%、刷奏 F1 78.6% → 78.1%、方向 75.5% → 76.1%（刷奏風格 79.3% → 80.3%、79.6% → 79.8%、79.5% → 80.1%）。`hit` 門檻調低多抓到弱的刷點，手指彈的 BN／Jazz 多出一些不是刷奏的起音。
- 真歌（現有 timeline 的小節與段落，同一份 stem）：《dh_JyCY6-60》格線段數 2 → 10（每段自己的格線），採用 1／9 不變（Verse 2 2 `D-D-D-D-`，中信心 0.64）；《hr9ZyP1SElE》1 → 10 段，採用 0／9 不變，副歌的猜測 `DDDDDDDD`（信心 0.19）→ `D-D-DUDUD-D-DUDU`（16 分，0.30，仍退回預設）；《skfvueij950》沒有吉他。三首仍以分解／鋪底為主，需要 CP4 的明確刷奏歌。

### 外部資料集（`tests/strum_datasets.py`，資料只放本機、不進 repo）

```bash
python tests/strum_datasets.py guitarset DIR --download     # 下載 annotation.zip（39 MB）+ audio_mono-mic.zip（657 MB）到 DIR/zip，MD5 檢查；直接讀 zip 不解壓
python tests/strum_datasets.py guitarset DIR [--styles Rock,SS] [--code ...] [--convert OUT] [-v]
```

**GuitarSet**（Xi et al., ISMIR 2018，CC BY 4.0，<https://zenodo.org/records/3371780>）的 comp（伴奏）180 段，麥克風錄音、用標註的拍點建小節，等於真木吉他的 L1。資料集沒有上下刷標註，方向由六弦拾音的**起音順序**推導：不同弦的音符起音相隔 ≤ 35 ms、整刷 ≤ 80 ms 歸成一刷（時間 = 第一條弦）；≥ 3 弦為 `strum`，起音時間對弦序的斜率為正（低音弦先）= 下刷，負 = 上刷，弦間總差 < 6 ms 或順序不一致（|Spearman ρ| < 0.8）時方向留空；1–2 弦為 `pluck`。另報「刷奏 F1」（只算 strum，打到 pluck 的預測不計對錯）與鐘擺規則和推導方向的一致率（檢查推導本身：Rock 83%、全部 78%）。BN（巴薩諾瓦）是手指彈，推導出的「方向」只是手指落下的先後，表格另列刷奏風格（Funk、Rock、SS）的合計。

基準（最簡 `dsp`，comp 180 段，約 17 秒）：

| 風格 | 刷點 F1 | P／R | 刷奏 F1 | 方向（D／U） | 有方向的刷數 |
|---|---|---|---|---|---|
| 全部 | 57.4% | 86.6%／42.9% | 67.4% | 73.9%（69.1／85.6） | 3174 |
| 刷奏風格（Funk+Rock+SS） | 52.5% | 88.0%／37.5% | 62.0% | 71.1%（66.2／91.9） | 2150 |

`feat/strum-detect` 的逐格打分 `dsp`（約 25 秒）：

| 風格 | 刷點 F1 | P／R | 刷奏 F1 | 方向（D／U） | 有方向的刷數 |
|---|---|---|---|---|---|
| 全部 | 79.0% | 83.4%／75.0% | 78.6% | 75.5%（78.0／70.5） | 4680 |
| 刷奏風格（Funk+Rock+SS） | 79.3% | 86.1%／73.4% | 79.6% | 79.5%（78.8／81.4） | 3493 |

刷點時間誤差 15.9 → 10.4 ms。BN（手指彈）的方向降到 46%（推導出的「方向」不是刷）。

CP2 目標：刷奏 F1 ≥ 85%、方向 ≥ 75%。klangio-gst-mm-2025 授權未確認，不支援（`klangio` 子指令只印說明）。

### 真歌標註（`tools/strum_label.py`）

```bash
python tools/strum_label.py page library/<id>/<id>.timeline.json      # 產生離線標註頁 <id>.strum_label.html
python tools/strum_label.py snap <id>.strum_truth.json <id>_work/guitar.wav   # 選用：把刷點移到附近的起音
python tools/strum_label.py check <id>.strum_truth.json
python tests/strum_eval.py library/<id>/<id>.timeline.json <id>.strum_truth.json -v
```

- 標註頁是**一個離線 HTML 檔**，直接用瀏覽器開（不經 server）；選音檔（建議 `<id>_work/guitar.wav`）後，每段抽 6 小節（`--bars`），可 0.5×／0.75×／1× 循環播放一小節，點格子或按 D／U／X／- 標註，選段落的格線與樣式、填代表刷法（可「取最常見的小節」），下載 `<id>.strum_truth.json`（`regions` = 標過的小節）。進度存在瀏覽器，也可載入已存的標註接著做。
- 安全：timeline 只取數字與段落名稱，以 JSON 資料區塊嵌入（`<`、`>`、`&` 轉義），一律用 `textContent` 顯示；CSP 只放行頁面自己的 inline script 與 style（sha256），不連任何網路。
- 刷點時間是格子時間（真實演奏常早晚幾十 ms）；`snap` 用簡單的 onset 函數把每刷移到 ±60 ms 內的起音，只在明顯偏離格子時才有幫助（合成歌偏差只有 σ 5 ms，snap 後平均誤差反而從 4 ms 變 6 ms），而且會讓 flux 類偵測器略佔便宜，建議抽聽確認。

### 已知限制

- 合成吉他仍比真吉他乾淨規律（同一把琴、沒有多軌疊錄、沒有破音電吉他），L1／L2 的數字是上限參考，真歌要靠 CP4 的人工標註。
- 刷點時間的定義是第一條弦起音；偵測器若回報整刷的中心，平均會晚 10–20 ms（50 ms 容許範圍內，但會反映在 mean |dt|）。
- `test_song` 為了讓歌詞／和弦驗收維持可比，音訊沒有換，htdemucs_6s 仍不認為它有吉他；刷法的 L2 用 `strum_*` 三首。
- GuitarSet 的方向是推導值（拾音標註的起音誤差約數 ms），刷得很快、弦間差很小的刷會被留空不計。

## 執行時間與吉他存在度（RTX 4070，模型已下載）

A5 = htdemucs_6s 分離 + 刷點偵測 + 段落歸納（`analysis.seconds.A5_strum`，細項在 `strum_analysis.seconds`）。第一次分析時才會分離，之後走快取（約 0 秒）。分離的時間含載入模型與 CUDA 初始化。

| 歌曲 | 長度 | A5 合計 | 分離 | 偵測 | 吉他能量佔比 | 活動比例 | 存在度 | 結果 |
|---|---|---|---|---|---|---|---|---|
| 《hr9ZyP1SElE》 | 4:32 | 9.9 s | 9.3 s | 0.5 s | 11.5% | 84% | 0.84 | 偵測；9 段中 0 段採用（現行 timeline 重跑，main 與第二輪相同，見上方） |
| 《skfvueij950》 | 4:28 | 8.5 s | 8.5 s | — | 0.5% | 13% | 0.01 | 沒有可用的吉他，全部退回預設 |
| 《dh_JyCY6-60》 | 7:23 | 14.4 s | 13.3 s | 1.1 s | 5.7% | 71% | 0.71 | 偵測；9 段中 1 段採用（主歌 `D-D-D-D-`，中信心 0.64；現行 timeline 重跑，main 與第二輪相同，見上方） |
| 合成歌 test_song | 0:55 | 2.4 s | 2.4 s | — | 0.1% | 8% | 0.00 | 沒有可用的吉他（見上方已知限制） |

- 開關打開的代價（12/07 以 4:32 真歌實測，和弦已改讀分軌）：GPU 約多 20 秒（6s 分離約 6 秒、和弦讀分軌 17.9 秒 vs 混音 8.4 秒、A5 1.1 秒）；CPU 上 A3＋A5 約多 60 秒（32 執行緒桌機；一般筆電約 1–3 分鐘）。
- timeline 變大：有刷點的歌約兩倍（《dh_JyCY6-60》107 KB → 209 KB，`write_timeline` 用 indent=1）。
- 工作資料夾多四個單聲道 wav（4–7 分鐘的歌共約 95–160 MB）。

## 給讀取端（播放器、歌譜頁、匯出）

- timeline 是不可信的輸入（可能是使用者從別處載入的檔案）：刷法字串顯示前要先用 `^[DUXB-]{1,64}$` 之類的規則檢查、數值欄位檢查型別與範圍，與 `checkTL()` 處理頂層 `strum` 的方式相同，避免 XSS（見 [security.md](security.md)）。
- 段落刷法要和 `sections[]` 的時間範圍對應：小節屬於 `start <= bar.start < end` 的段落（`grid.section_bars`）。
- `.mst` 目前仍只寫頂層 `strum:`；要不要把段落刷法寫進 `.mst`（例如註解行）由匯出軌道決定，格式定案後補在本文件。

### 播放器與歌譜頁的呈現（`feat/strum-ui`，設計見 [plans/2026-12-strum-ui-design.md](plans/2026-12-strum-ui-design.md)）

- **驗證**：`player.html` 與 `show.html` 各有一份相同的 `checkStrum()`（由 `checkTL()` 呼叫），先把上面所有欄位洗成已知的型別與值域（刷法 `^[DUXB-]{2,32}$`、小節刷法 `{1,64}`、`grid` ∈ 8/12/16、列舉值白名單、數值夾範圍、越界或格子編號不對的刷點丟掉、每小節最多 96 個刷點），之後才顯示或計算；不合格的值就地刪除或改成預設值，所以也不會出現在匯出的檔案裡。`strum_analysis.error` 與其他沒列出的欄位只保留、不讀取。
- **顯示規則**：兩頁的 `resolveSectionStrum()` 與 `strum_pattern.resolve_section_strum` 一致；退路用的是播放器**目前的**歌曲預設刷法（`show.html` 用頂層 `strum`）。
- **播放器**：沒有 `strum_analysis`、也沒有任何 `strum_user` 的 timeline 畫面與行為完全不變。有的話刷法面板多出三種模式（段落（預設）／實際刷點（實驗，只在 `source == "guitar_stem"` 時可用）／固定＝舊行為），記在 `autostrum.settings` 的 `strumMode`；格線照該段的 `grid` 排（JS 的 `barSlots()` 與 `grid.bar_slots()` 由 E2E 逐格比對），16 分在手機上折成兩列。「✎ 改這段」寫入 `sections[i].strum_user`（一律物件形式，可同時套用到同名段落、可還原），隨「匯出 timeline.json」保存；`.mst` 不受影響。
- **樣式庫**：播放器的 `STRUM_LIB` 是 `karastrum/strum_presets.py` 的 `PRESETS` 的 JS 複本（同序，`ts` 在 JS 叫 `beats`），`tests/player_e2e.py` 的 P-20 逐項比對；改樣式庫要兩邊一起改。
- **歌譜頁**：段名旁小字顯示「你改的」或「自動」採用的刷法（16 分／三連音、推測、你改的會加標記；退回預設的段落不顯示），工具列「刷法」可關（列印照開關）；放映模式與觀眾視窗不顯示任何刷法。
