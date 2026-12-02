# 刷法分析（A5）：資料格式與流程

> 回到 [README](../README.md#技術文件)

`analyze.py` 的 A5 步驟從音檔裡找吉他的刷法：每個小節的實際刷點（實驗模式），以及每個段落的代表刷法（預設顯示）。
本文件是 **timeline 欄位的契約**：分析端（`autostrum/strum.py`、`strum_pattern.py`）、播放器、測試都照這裡寫。改欄位要先改這份文件。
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
- `--strum-analysis off`：完全不跑 A5，輸出的 timeline／.lrc／.ass／.mst 與沒有 A5 的版本**逐位元組相同**（快取都命中時連 `analysis.seconds` 都相同；不然只差在計時數字）。預設是 `on`。

### 快取（`<out-dir>/<stem>_work/`）

| 檔案 | 內容 | 失效條件 |
|---|---|---|
| `guitar.wav`、`piano.wav`、`bass.wav`、`other.wav` | htdemucs_6s 的分離結果，**單聲道** 44.1 kHz 16-bit（分析只需要單聲道，省一半空間；4 分鐘的歌每軌約 21 MB） | 比原曲舊，或 `stems6.json` 的模型／shifts／軌道清單不同；`--force` |
| `stems6.json` | 分離資訊與吉他存在度（`guitar_presence()` 的結果） | 同上 |
| `strums.json` | `detect_strums()` 的完整結果（含每格機率） | `strum.py`、`grid.py` 原始碼變了、小節的拍點變了、`guitar.wav` 比它新；`--force` |

段落歸納（`summarize_sections`）很快，每次分析都重算，所以改 `strum_pattern.py`、改段落或 `--strum` 都不需要清快取。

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

Python 端唯一的格線實作是 `autostrum/grid.py`（`bar_slots`、`bar_slot_count`、`pattern_at`…），播放器的 JS 版要與它一致。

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
  "seconds": {"separation": 6.8, "detection": 0.4, "patterns": 0.0}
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
| `autostrum/separate.py` | `separate_stems(audio, out_dir, device, model_name="htdemucs_6s", stems=("guitar","piano","bass","other"), shifts, force, log) -> ({stem: Path}, info)`；`guitar_presence(sources, sr) -> {"share","activity","presence","present","shares"}`。門檻常數 `FULL_SHARE`、`ACTIVE_DB`、`PRESENT_MIN` | core（之後的調整走 core 或整合者） |
| `autostrum/grid.py` | `GRIDS`、`per_beat`、`slots_per_bar`、`grid_of_pattern`、`bar_slot_count`、`bar_slots`、`slot_widths`、`quantize`、`pendulum`（鐘擺先驗）、`pattern_at`、`expand_pattern`、`regrid`、`section_bars`、`grid_fit` | core |
| `autostrum/strum.py` | `detect_strums(audio, bars, ts, *, sr=None, presence=None, log=print) -> StrumResult`；資料類別 `StrumEvent`（→ `events[j]`）、`BarStrums`（→ `bars[i].strum`，另含每格機率 `hit`/`down`/`mute`，長度 = `bar_slot_count`）、`StrumResult(backend, grid, swing, bars, meta)`，皆有 `to_json`/`to_cache`/`from_cache` | `feat/strum-detect` |
| `autostrum/strum_pattern.py` | `summarize_sections(sections, bars, result, ts, default, *, presence=None) -> [SectionStrum]`（`result` 可為 `None`）；`SectionStrum`（→ `sections[i].strum`）；`resolve_section_strum(section, default, ts)`；`confidence_level`、`fallback`；常數 `HIGH`、`MEDIUM`、`REASONS` | `feat/strum-pattern` |
| `analyze.py` | `strum_analysis()`（A5）、`attach_strum()`（寫入 timeline） | core |

契約：`detect_strums` 回傳的 `bars` 與輸入的小節一一對應（同順序、同長度）；每格機率陣列的長度等於該小節在其格線上的格數；`summarize_sections` 回傳的串列與 `sections` 一一對應。輸出 JSON 一律經過 `to_json()`，欄位以本文件為準，`tests/strum_eval.py` 的 `validate_timeline()` 會檢查。

**目前的實作**：

- `strum.py`（backend `dsp`，可運作的最簡版本）：SuperFlux 式 spectral flux（librosa `onset_strength`，lag 2、max filter 3）；全曲一個格線（看 onset 落在拍內的位置投票）；每格取附近 ±35 ms 的 flux 峰值換成機率；方向**只用鐘擺先驗**；不偵測悶音與分解；吉他安靜的小節（比全曲大聲小節低 30 dB）不出刷點。
- `strum_pattern.py`（backend `library`）：樣式庫先驗 + 段落內穩健投票 + 同名段落互相佐證，見下一節。

### 段落歸納（`strum_pattern.py`，backend `library`）

1. **取小節**：段落內一般小節（弱起、不規則、`style == "none"` 的安靜小節不算 → `bars_used`）。`style` 由小節投票（分解 ≥ 60% → `arpeggio`，刷奏 ≥ 75% → `strum`，其餘 `mixed`）；格線取多數小節的格線（8 ↔ 16 可互轉，12 與 8／16 不相容的小節不用）。
2. **每格證據**：每格的 `-`／D／U／X 對數概似比。只有 `hit` 決定有沒有刷（門檻同偵測端的 0.5）；`down`、`mute` 只在刷點之間選（偵測端在空格也會給方向，例如鐘擺先驗，不能拿來證明「有刷」）。`B` 聽起來就是下刷，比對時當 D。
3. **穩健投票**：樣式的分數 = 各小節「彈這個樣式，或（先驗 25%）彈別的東西」的對數概似總和，所以前奏、過門、最後一小節這類少數小節只扣有限的分數，不會把結果帶偏。同名段落（`Chorus`、`Chorus 2`…；名稱去掉尾端編號比對）的小節以 0.5 權重加入。偵測誤差在小節之間相關，所以證據換算成有效小節數（相關係數 0.15），二十小節不等於二十個獨立證人。
4. **樣式庫先驗**（`autostrum/strum_presets.py`，55 個常見敬拜／民謠刷法：4/4 八分、十六分、三連音／12/8、3/4、2/4、6/8，含切音 `X`、低音 `B`，與播放器的 8 個預設同名同序）：庫內樣式不扣分；庫外樣式扣 1.5，加上與最近樣式每差一格扣 1（最多 3 格）、每個違反鐘擺的刷點扣 0.5。所以和樣式庫只差一點的猜測會靠攏到樣式庫，除非小節一致地彈別的。
5. **搜尋**：樣式庫、每個小節自己的最佳讀法、段落平均當起點，逐格爬山；勝出者就是 `detected`。只用到八分位置的 16 分格結果、只在拍點上刷的三連音格結果改寫成 8 分格（播放器好讀，刷點相同）。
6. **信心值** = 勝出者的後驗機率（候選含領先者的所有一格變體）^0.75 × 小節一致度 × 吉他存在度係數 min(1, 0.5 + presence)（`mixed` 再 × 0.8）。小節一致度 = 段落自己的小節裡，「小節或樣式有刷的格子」上兩者符號相同的比例，去掉最差的 1/4 小節後平均，0.3 以下為 0、0.6 以上為 1。後驗表示「比其他樣式好」，一致度表示「多數小節真的這樣彈」：很多不一致的小節合併起來可能讓前者很高，但後者不會。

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
  "sections": [{"name": "Verse", "start": 3.609, "end": 16.243, "pattern": "D-DU-UDU", "grid": 8}],
  "regions": [[3.6, 16.2]]
}
```

- `strums[].kind`：`strum`／`mute`／`pluck`（舊寫法 `"mute": true` 也接受）；`bar`／`slot`／`grid` 只是註記，評估只看 `time` 與 `dir`。
- `regions` 選填：只標了部分小節時（真歌抽樣標註）列出標過的時間範圍，範圍外的預測不計。
- 指標：刷點 P／R／F1（一對一配對，容許 50 ms）、方向正確率（含下刷／上刷分開）、悶音 P／R（只報告）、段落樣式逐格正確率（分析端的猜測 `detected`，與播放器實際顯示的 `strum_user > auto > 預設`；依重疊時間加權）、格線正確率、依信心等級分開的正確率（校準）、欄位檢查（不合格時結束碼 1）。

測試資料（`tests/data/`，由 `python tests/make_strum_fixture.py` 從 `test_song.truth.json` 產生，不含音檔）：

| 檔案 | 內容 |
|---|---|
| `test_song.strum_truth.json` | 合成歌實際彈的刷點：每小節 `D-DU-UDU`、8 分格（中英文版拍點相同，共用）。等 `feat/strum-testbed` 把刷點寫進合成歌的 `truth.json` 後取代 |
| `strum_fixture.timeline.json` | 用到本文件**所有欄位**的手寫 timeline，小節與歌詞對齊 `test_song.wav`（給 UI 開發與 E2E）：Intro 無吉他（preset／no_bars）、Verse 8 分高信心（auto）、Pre-Chorus 16 分含悶音、中信心（auto、推測）、Chorus 三連音高信心＋`strum_user` 覆寫、Bridge 分解（pluck 事件，preset／arpeggio）、Outro 低信心（preset／low_confidence，保留 detected）。它**不描述音檔**，所以對標準答案的分數是固定的已知值 |

目前的數字（`python tests/strum_eval.py <PRED> tests/data/test_song.strum_truth.json`）：

| PRED | 刷點 F1 | 方向 | 段落逐格（detected／顯示） |
|---|---|---|---|
| 標準答案本身 | 100% | 100% | 100%／100% |
| `strum_fixture.timeline.json` | 65.6% | 57.6% | 54.7%／85.8% |
| 合成歌的分析結果（完整混音） | 0%（偵測不到吉他，見下） | — | —／100%（全部退回預設 `D-DU-UDU`） |
| 最簡 `dsp` 直接跑合成歌的乾吉他軌（L1，暫存腳本） | 88.4% | 100% | 90.1%／90.1% |

**已知限制**：現有合成歌的 Karplus-Strong 吉他，htdemucs_6s 幾乎不認為是吉他（guitar 能量佔比 0.1%、存在度 0.002），所以合成歌走完整流程時 A5 一律判定「沒有吉他」。要量 L2（完整流程）必須先由 `feat/strum-testbed` 換成更像真吉他的音色。

## 執行時間與吉他存在度（RTX 4070，模型已下載）

A5 = htdemucs_6s 分離 + 刷點偵測 + 段落歸納（`analysis.seconds.A5_strum`，細項在 `strum_analysis.seconds`）。第一次分析時才會分離，之後走快取（約 0 秒）。分離的時間含載入模型與 CUDA 初始化。

| 歌曲 | 長度 | A5 合計 | 分離 | 偵測 | 吉他能量佔比 | 活動比例 | 存在度 | 結果 |
|---|---|---|---|---|---|---|---|---|
| 《hr9ZyP1SElE》 | 4:32 | 9.9 s | 9.3 s | 0.5 s | 11.5% | 84% | 0.84 | 偵測；9 段中 1 段採用（Chorus `D-D-D-D-`，中信心 0.46） |
| 《skfvueij950》 | 4:28 | 8.5 s | 8.5 s | — | 0.5% | 13% | 0.01 | 沒有可用的吉他，全部退回預設 |
| 《dh_JyCY6-60》 | 7:23 | 14.4 s | 13.3 s | 1.1 s | 5.7% | 71% | 0.71 | 偵測；9 段中 3 段採用（主歌 `D-D-D-D-`，信心 0.66–0.85） |
| 合成歌 test_song | 0:55 | 2.4 s | 2.4 s | — | 0.1% | 8% | 0.00 | 沒有可用的吉他（見上方已知限制） |

- CPU 上 htdemucs_6s 分離約多 45 秒（規劃時的量測）。
- timeline 變大：有刷點的歌約兩倍（《dh_JyCY6-60》107 KB → 209 KB，`write_timeline` 用 indent=1）。
- 工作資料夾多四個單聲道 wav（4–7 分鐘的歌共約 95–160 MB）。

## 給讀取端（播放器、歌譜頁、匯出）

- timeline 是不可信的輸入（可能是使用者從別處載入的檔案）：刷法字串顯示前要先用 `^[DUXB-]{1,64}$` 之類的規則檢查、數值欄位檢查型別與範圍，與 `checkTL()` 處理頂層 `strum` 的方式相同，避免 XSS（見 [security.md](security.md)）。
- 段落刷法要和 `sections[]` 的時間範圍對應：小節屬於 `start <= bar.start < end` 的段落（`grid.section_bars`）。
- `.mst` 目前仍只寫頂層 `strum:`；要不要把段落刷法寫進 `.mst`（例如註解行）由匯出軌道決定，格式定案後補在本文件。
