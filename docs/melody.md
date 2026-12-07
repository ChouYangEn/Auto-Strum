# 主旋律（實驗）：從人聲到主旋律譜與 MIDI

> 回到 [README](../README.md#技術文件)　規劃見 [plans/2026-12-round3.md](plans/2026-12-round3.md) 第 3 節

從分析時已分離的人聲（`<slug>_work/vocals.wav`）與 timeline 的逐字時間、真實拍點、調、和弦，推出**主旋律**：
每個字唱哪個音、從哪一格開始、多長。結果是側車檔 `<slug>.melody.json`（**不寫進 timeline**），再由
`autostrum/score.py` 寫成 MusicXML 主旋律譜（MuseScore 可開、可修改）與 MIDI（tempo map 照真實拍點，可與原曲同步播放）。

定位是**草稿**：聽得出是這首歌、在 MuseScore 裡花十幾分鐘就能修成可用的譜；不是可直接印發的譜。
目前是第三輪 M0＋M1（`core/melody`）：追蹤器實測、音符化、寫譜器、命令列。匯出頁的格式、PDF／PNG 渲染（OSMD）、
鋼琴譜左手是 M2（`feat/melody-export`，見[給 R5 的介面](#給-r5匯出器osmd-渲染的介面)）。分析流程與 timeline **完全不變**。

```
<slug>_work/vocals.wav ─► f0（SwiftF0；沒有就 pYIN）─► _work/f0.npz（快取）
<slug>.timeline.json ─┬─ 逐字起訖、uncertain ────┐
                      ├─ 小節拍點、拍號 ─────────┼─► melody.transcribe() ─► <slug>.melody.json
                      └─ 調、和弦、刷法格線 ─────┘                          │
                                                       score.lead_sheet() ◄──┤──► .musicxml
                                                       score.midi_file()  ◄──┘──► .mid
```

## 使用方式

```bash
python -m autostrum.melody library/<slug>                 # 寫 <slug>.melody.json、<slug>.melody.musicxml、<slug>.melody.mid
python -m autostrum.melody library/<slug> --no-score      # 只寫 melody.json
python -m autostrum.melody library/<slug> --out-dir DIR   # .musicxml／.mid 放別處（melody.json 一律在歌曲資料夾）
python -m autostrum.melody library/<slug> --tracker pyin  # 強制用 pYIN（慢，約每分鐘音訊 10 秒）
python -m autostrum.melody library/<slug> --tracker fcpe  # 用 FCPE（選用：要另外 pip install torchfcpe，不在 requirements）
python -m autostrum.melody library/<slug> --cross-check   # 另跑 pYIN，兩者不一致的音降低信心（慢）
python -m autostrum.melody library/<slug> --force         # 不用 f0 與 melody 快取
```

結束碼：0 成功；2 無法產生（訊息含原因代碼，見下）。

## 流程（`autostrum/melody.py`）

| 步驟 | 作法 | 參數（模組常數） |
|---|---|---|
| 1 f0 | 人聲轉 16 kHz 單聲道 → SwiftF0（範圍 60–1200 Hz，16 ms 一格）。轉 MIDI 浮點數；信心 < 0.5 或比全曲人聲響度（有聲格的第 95 百分位）低 40 dB 以上的格當無聲（擋掉伴奏殘留）。全曲音準偏移＝字內有聲格對最近半音偏差的**圓形平均**，扣掉後再判音 | `FMIN` `FMAX` `VOICED_CONF` `QUIET_DB` |
| 2a 字的起點 | 先找「音節起點候選」：無聲 → 有聲（前面 ≥ 3 格無聲、後面 ≥ 5 格有聲為強候選）、≥ 0.8 半音的音高跳變。**一句一次的單調 DP** 把對齊的字頭配到候選：代價＝距離 / 0.25 s（`uncertain` 的字 / 0.4 s，最遠 1 s），不配候選的字 0.8（相當於移 200 ms），**沒有字用到的強候選 2.5**（中文幾乎每個音節前都有子音或換氣；強制擠在一起的字回到各自的起點）、弱候選 0.4、音高跳變 0.1（轉音也會產生）。沒配到的字在對齊時間 ±100 ms 內找有聲起點／音高跳變／響度谷，都沒有就用對齊時間 | `ONSET_*` `SKIP_*` |
| 2b 字的窗 | 本字起點到下一字起點（最長 6 s）；有聲結束＝窗內最後一段有聲（中間無聲 > 0.25 s 就停）。判音時去掉起點後 48 ms（滑入）與結束前 32 ms（收尾下滑），有聲格 5 點中值濾波（顫音在中位數裡抵消） | `SCOOP_S` `RELEASE_S` |
| 3 字內分段 | 先把離本字中位數 > 6 半音的格以整八度折回（殘響人聲上整段的八度跳點）。半音狀態的 Viterbi：誤差平方（上限 2，八度跳點不會拉走整段）＋換音代價 2.5。短於 max(90 ms, 0.75 格) 的段併入音高較近的鄰段，同音相鄰合併，最多 3 個音（再併最短的） | `SWITCH_COST` `EMIT_CLIP` `MIN_NOTE_*` `MAX_NOTES_PER_WORD` |
| 4 調性（軟） | 調外半音每格加 0.3（四捨五入的界線移 0.15 半音，證據強時仍保留調外音）；強拍（4/4 的第 1、3 拍）上的和弦內音 −0.1。調用 timeline 的 `key`，小調含升高的導音 | `OUT_OF_KEY` `CHORD_TONE` |
| 5 八度 | 一句一次的 Viterbi，每個音可 ±12（代價 3.0）；超過五度的跳進每半音 0.4；離歌手中位音高（以時值加權）超過 9 半音每半音 0.5。孤立的八度錯會被拉回，真的八度大跳（之後停在新音域）保留；修正後同一字裡相鄰的同音合併成一個音 | `OCT_*` `RANGE_*` |
| 6 節奏 | 格線依句子：`strum_analysis.grid` 或該段 `strum.grid` 是 12 → 三連音；速度 < 100 BPM → 16 分；否則 8 分，除非該句有 ≥ 2 個（或 ≥ 20%）明顯的 16 分起點。格子在該小節**真實拍點之間線性內插**（與 `grid.py` 相同）。全句一起做 DP：順序不變、兩音不同格、總偏移（以格寬計）最小，16 分的「e／a」位置加 0.12（模稜兩可時偏向 8 分），**搶拍不會被拉回正拍** | `OFFBEAT16` |
| 7 時值 | 字內的音延伸到下一個音；字的最後一音到有聲結束（就近對格），與下一個起點的空隙不到 8 分音符就併入前一音，否則是休止符。跨小節由寫譜器用連結線 | — |
| 8 信心 | 平均發聲信心 × 穩定度（字內標準差 > 0.3 半音開始扣）× 置中（中位數離半音超過 0.25 開始扣）× 0.5（字或整行 `uncertain`）× 0.6（`--cross-check` 時 pYIN 不同意）；沒有有聲格的字用鄰音猜、信心 0.1。< 0.45 的音在譜上畫灰色 | `LOW_CONF` |

第 9 步（重複段落多數決）還沒做。英文等以空格分詞的語言：一個詞一個窗，多音節靠步驟 3 變成多個音，歌詞掛在第一個音（不切音節）；
強候選沒被用到的代價降為 0.5（詞內的音節也會有子音）。

## `<slug>.melody.json`

與 timeline 同一資料夾的側車檔；**timeline 不變**。欄位：

| 欄位 | 內容 |
|---|---|
| `version` | 1 |
| `generator` | `AutoStrum <版本>` |
| `tracker` | `{"name": "swiftf0"\|"pyin", "version", "fallback": 沒用 SwiftF0 時 true, "cross_check": "pyin"\|null}` |
| `input` | `{"key": 快取鍵（sha1）, "vocals": "大小:mtime_ns"}` |
| `params` | `{"tracker", "cross_check"}`（呼叫時的選項） |
| `time_signature`、`key` | 抄自 timeline |
| `ticks_per_beat` | 12（位置單位：一拍 12 tick，8 分＝6、16 分＝3、三連音 8 分＝4） |
| `tuning_cents` | 全曲音準偏移（音分，已扣除） |
| `range` | `{"median", "low", "high"}`（MIDI） |
| `lines` | `[{"li", "grid"}]`：每句用的格線（8／16／12） |
| `raw` | 未量化的音：`{"li", "wi", "text"(只有字的第一音), "start", "end"(秒), "midi"(浮點中位數), "pitch"(整數), "conf"}`，另有 `guess`（沒有有聲格、用鄰音猜）、`octave_fixed`、`agree`（`--cross-check`） |
| `notes` | 量化的音（依時間）：`{"li", "wi", "text", "first", "pitch", "bar", "at", "end_bar", "end_at", "tick", "len", "t0", "t1", "conf", "low"}`。`li`／`wi`＝timeline `lyrics[li].words[wi]`；`bar`＋`at`＝起點的小節與小節內 tick（**整小節編號**，弱起小節從 `beat_offset × 12` 起算，與 `grid.py` 相同）；`tick`／`len`＝全曲 tick 與長度（全曲 tick 只數真的拍，弱起小節缺的拍不算）；`t0`／`t1`＝量化後的秒數（真實拍點內插） |
| `stats` | `words`、`words_with_notes`、`notes`、`low`、`guessed`、`octave_fixed`、`onsets`（起點來源計數：`voicing`／`pitch`／`loudness`／`aligned`）、`seconds` |

**快取鍵**（`input.key`）＝ melody.py 與 grid.py 的程式碼雜湊＋timeline 裡旋律會讀的部分（每小節的拍點、`end`、`beat_offset`、和弦；
`key`；拍號；每行的 `uncertain` 與每字的文字、起訖、`uncertain`；刷法格線）＋ f0 快取鍵＋選項。改標題、刷法 pattern、
段落名稱不會重算；改和弦、改歌詞時間、重新分析會重算。f0 快取 `_work/f0.npz` 的鍵＝追蹤器與版本、範圍、hop、`vocals.wav` 的大小與 mtime。

## 輸出（`autostrum/score.py`，自己寫、無依賴）

**MusicXML 4.0 partwise**（`lead_sheet()`）：一個高音譜表（中位音高低於 C4 時用低八度高音譜號 G8vb）、`divisions` = 12。
一個 timeline 小節一個 measure：弱起小節是 `number="0" implicit="yes"`，不規則小節（例如 2 拍）前後各寫一次拍號；
時值切成可記的音符（整拍從拍點起：全／附點二分／二分／四分，正好 1.5 拍用附點四分；其餘補到下一拍：附點 8 分／8 分／16 分、
三連音四分／8 分，混格線的殘餘用三連音 16 分／32 分），同一音跨拍或跨小節用 `tie`＋`tied`。歌詞每字一個（`syllabic single`），
轉音用圓滑線＋歌詞延長線（`extend start/continue/stop`）。和弦記號是 `<harmony>`（根音、`kind`、slash 低音；音符中間換和弦用 `<offset>`，
休止符在換和弦處切開），段落名稱是 `<rehearsal>`，第一小節有速度記號。低信心的音 `color`＝`#6B6B6B`（與列印的不確定和弦同色）。
`check_measures(xml, tl)` 逐小節驗時值（不需 music21）。

**MIDI**（`midi_file()`）：SMF format 1、PPQ 480。第 0 軌是 tempo map：**每個真實拍一個 tempo 事件**，第一拍之前補整小節
（弱起小節補缺的拍）的預備拍，所以 0 秒＝錄音的 0 秒、小節線落在歌的小節上；不規則小節有拍號事件。第 1 軌是旋律
（channel 1、`program` 預設 0、低信心力度 60、其餘 90），每字第一音前有歌詞 meta 事件（UTF-8）。音符位置是 tick 的整數倍，
播放時間與 melody.json 的 `t0`／`t1` 誤差 < 1 ms（單元測試）。`extra_tracks` 留給 M2 的左手。`read_midi()` 是測試用的小讀取器。

## 實測

### 合成測試歌（`python tests/make_test_song.py OUT --song melody`）

規劃書 3.6 的 M-L1／M-L2。同一段 D 大調旋律（8 句、53 字、59 音，D4–D5）：8 分、四分、附點、16 分、跨小節連結線、
句首弱起、2 音與 3 音的轉音；人類節奏（標準差 15 ms）。字的起點＝母音開始（子音在前，和歌手一樣）。

| 歌 | 人聲 | 速度 | 用途 |
|---|---|---|---|
| `melody_l1` | 合成歌聲：諧波聲門源＋四個共振峰＋子音噪音、每字滑入、長音顫音、慢漂移；**不混伴奏** | 84 ±3 BPM | M-L1：音符化與量化本身（用 truth 的小節與逐字時間，不分離、不對齊） |
| `melody_l1_low` | 同上，低八度（男聲音域） | 108 ±4 BPM | M-L1：低音域、≥ 100 BPM 的格線選擇 |
| `melody_l2` | 測試歌的 TTS 逐字 → **TD-PSOLA**（numpy 自製：音高標記、按目標 f0 重排顆粒、母音拉長）唱到旋律上；鼓、貝斯、吉他刷 D-DU-UDU | 84 ±3 BPM | M-L2：`analyze.py` 全流程（demucs → 拍點 → 對齊 → 和弦）後做旋律 |
| `melody_l2_rev` | 同上＋人聲殘響（T60 1.8 s） | 同上 | M-L2：殘響 |
| `melody_l2_harm` | 同上＋副歌下三度和聲＋殘響 | 同上 | M-L2：和聲＋殘響（只記錄） |

`truth.json` 多了 `melody`（每字的音：MIDI、小節、16 分格、16 分長度、時間）與 `melody_grid`；有音檔時另有 `<歌>.f0.npz`
（主唱每 5 ms 的 f0，0＝無聲）與 M-L2 的 `<歌>.vocals.wav`（混音裡的人聲本身）。三首 M-L2 同一個種子＝同一個演唱，只差渲染。
**既有的合成歌不受影響**：`test_song`（中／英）的 wav 與 truth、刷法歌的 truth 與 `strum_pop` 的 wav 與 `main` 逐位元組相同。

### CP-M0：追蹤器（`python tests/melody_bench.py --levels f0 --trackers swiftf0,pyin,fcpe`）

| 歌 | 輸入 | 追蹤器 | RPA | RPA（兩者皆有聲） | 八度錯誤 | 發聲召回 | 誤報* | 時間（每首 48–60 s） |
|---|---|---|---|---|---|---|---|---|
| `melody_l1` | 合成歌聲本身 | SwiftF0 | 100.0% | 100.0% | 0.0% | 100.0% | 0.1% | 0.3 s |
| `melody_l1` | 合成歌聲本身 | pYIN | 100.0% | 100.0% | 0.0% | 100.0% | 3.5% | 12.8 s |
| `melody_l1` | 合成歌聲本身 | FCPE | 100.0% | 100.0% | 0.0% | 100.0% | 0.6% | 0.4 s |
| `melody_l1_low` | 合成歌聲本身 | SwiftF0 | 100.0% | 100.0% | 0.0% | 100.0% | 0.0% | 0.2 s |
| `melody_l1_low` | 合成歌聲本身 | pYIN | 99.8% | 99.9% | 0.0% | 99.9% | 3.2% | 9.2 s |
| `melody_l1_low` | 合成歌聲本身 | FCPE | 100.0% | 100.0% | 0.0% | 100.0% | 0.8% | 0.3 s |
| `melody_l2` | demucs 分出的人聲 | SwiftF0 | 91.9% | 98.9% | 0.8% | 92.9% | 0.6% | 0.2 s |
| `melody_l2` | demucs 分出的人聲 | pYIN | 97.6% | 98.5% | 0.0% | 99.1% | 4.2% | 11.4 s |
| `melody_l2` | demucs 分出的人聲 | FCPE | 92.3% | 99.4% | 0.0% | 92.8% | 0.2% | 0.3 s |
| `melody_l2` | 混音前的人聲 | SwiftF0 | 98.6% | 100.0% | 0.0% | 98.6% | 0.5% | 0.2 s |
| `melody_l2` | 混音前的人聲 | pYIN | 99.1% | 99.5% | 0.0% | 99.6% | 0.8% | 11.3 s |
| `melody_l2` | 混音前的人聲 | FCPE | 99.3% | 100.0% | 0.0% | 99.3% | 0.3% | 0.3 s |
| `melody_l2_rev` | demucs 分出的人聲 | SwiftF0 | 87.9% | 94.0% | 0.3% | 93.5% | 11.6% | 0.8 s |
| `melody_l2_rev` | demucs 分出的人聲 | pYIN | 89.8% | 91.8% | 0.6% | 97.8% | 29.7% | 11.6 s |
| `melody_l2_rev` | demucs 分出的人聲 | FCPE | 84.1% | 93.6% | 0.0% | 89.8% | 8.5% | 0.3 s |
| `melody_l2_rev` | 混音前的人聲 | SwiftF0 | 95.1% | 97.3% | 0.0% | 97.7% | 16.4% | 0.2 s |
| `melody_l2_rev` | 混音前的人聲 | pYIN | 95.0% | 95.9% | 0.0% | 99.1% | 23.4% | 10.9 s |
| `melody_l2_rev` | 混音前的人聲 | FCPE | 88.1% | 97.3% | 0.0% | 90.6% | 16.0% | 0.3 s |
| `melody_l2_harm` | demucs 分出的人聲 | SwiftF0 | 74.9% | 85.9% | 2.8% | 87.2% | 8.3% | 0.2 s |
| `melody_l2_harm` | demucs 分出的人聲 | pYIN | 64.7% | 68.2% | 9.0% | 94.9% | 24.7% | 11.6 s |
| `melody_l2_harm` | demucs 分出的人聲 | FCPE | 64.5% | 76.1% | 0.1% | 84.8% | 6.9% | 0.3 s |
| `melody_l2_harm` | 混音前的人聲 | SwiftF0 | 88.0% | 93.8% | 0.0% | 93.8% | 17.3% | 0.2 s |
| `melody_l2_harm` | 混音前的人聲 | pYIN | 62.6% | 66.6% | 12.1% | 94.0% | 23.4% | 11.4 s |
| `melody_l2_harm` | 混音前的人聲 | FCPE | 62.7% | 81.6% | 0.0% | 76.8% | 12.1% | 0.3 s |

\* 誤報＝真值無聲的格被判有聲。M-L2 的真值只算主唱的直達聲，殘響尾巴、和聲都算「無聲」，所以 `_rev`／`_harm` 的誤報偏高是預期的。
時間是 CPU 上、不含讀檔（FCPE 第一次另需約 1.5 秒載入模型）；pYIN 每分鐘音訊約 11 秒，真歌 6–7 分鐘約 70 秒。
FCPE（`torchfcpe` 0.0.4，MIT，權重 `fcpe_c_v001.pt` 43 MB 在 wheel 裡、不需下載）在 CPU 上跑：10 ms 的輸出取到 16 ms 格，
360 格音高活化的峰值當發聲信心，門檻 `FCPE_VOICED = 0.05`（**只用乾淨來源定**：M-L1 兩首與 M-L2 混音前的人聲，發聲召回 99.3–100%、誤報 0.3–0.8%；
官方預設 0.006 召回只多 0.4 個百分點、誤報較高）。

**定案：主追蹤器仍是 SwiftF0，退路 pYIN；FCPE 不加進依賴。**
- 乾聲（demucs 分出）：FCPE 與 SwiftF0 相當或略好（兩者皆有聲 99.4% 對 98.9%、八度錯誤 0.0% 對 0.8%、召回 92.8% 對 92.9%），音符層 FCPE 起點 100% 對 96.2%。
- 殘響：FCPE **較差**（RPA 84.1% 對 87.9%、召回 89.8% 對 93.5%；八度 0.0% 對 0.3%）；音符層 75.5／66.0／75.5% 對 SwiftF0 81.1／71.7／77.4%（逐字音高／起點／±1）。
- 和聲＋殘響：FCPE 幾乎沒有八度錯誤（0.1% 對 2.8%），但 RPA 64.5% 對 74.9%、兩者皆有聲 76.1% 對 85.9%（較常跟到和聲聲部）；音符層逐字音高 66.0% 對 71.7%。
- 換軌條件（殘響／和聲資料上 RPA 或八度錯誤「明顯較好且乾聲不退步」）沒有成立：八度錯誤雖少，但 RPA 與音符都退步，多一個依賴不划算。
  `--tracker fcpe` 留著（有裝 torchfcpe 才能用，像 madmom 一樣是選用），方便之後再比。
- pYIN：發聲召回最高，但慢約 40 倍、和聲時八度錯誤 9–12%，維持退路（`swift-f0` 不能 import 時自動改用，`tracker.fallback = true`）與 `--cross-check`。

### CP-M1：音符、譜、MIDI（`python tests/melody_bench.py --levels notes`）

音符層（每字以掛歌詞的第一個音計；起點以量化後的時間對到真實拍點上的 16 分格）：

| 歌 | 追蹤器 | 逐字音高 | 八度錯 | 起點正確 | ±1 格 | 音數正確 | 轉音全對 | 時值全對 | 低信心音 | 音數（預測／真值） |
|---|---|---|---|---|---|---|---|---|---|---|
| `melody_l1` | SwiftF0 | 100.0% | 0.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 0 | 59／59 |
| `melody_l1`（字頭 ±50 ms 抖動） | SwiftF0 | 100.0% | 0.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 0 | 59／59 |
| `melody_l1` | pYIN | 100.0% | 0.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 0 | 59／59 |
| `melody_l1` | FCPE | 100.0% | 0.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 0 | 59／59 |
| `melody_l1_low` | SwiftF0 | 100.0% | 0.0% | 98.1% | 100.0% | 100.0% | 100.0% | 96.2% | 0 | 59／59 |
| `melody_l1_low`（字頭 ±50 ms 抖動） | SwiftF0 | 100.0% | 0.0% | 98.1% | 100.0% | 100.0% | 100.0% | 96.2% | 0 | 59／59 |
| `melody_l1_low` | pYIN | 100.0% | 0.0% | 98.1% | 100.0% | 100.0% | 100.0% | 96.2% | 0 | 59／59 |
| `melody_l1_low` | FCPE | 100.0% | 0.0% | 98.1% | 100.0% | 100.0% | 100.0% | 96.2% | 0 | 59／59 |
| `melody_l2` | SwiftF0 | 100.0% | 0.0% | 96.2% | 100.0% | 100.0% | 100.0% | 88.7% | 3 | 59／59 |
| `melody_l2` | pYIN | 96.2% | 0.0% | 90.6% | 94.3% | 96.2% | 92.5% | 84.9% | 11 | 61／59 |
| `melody_l2` | FCPE | 100.0% | 0.0% | 100.0% | 100.0% | 100.0% | 100.0% | 92.5% | 0 | 59／59 |
| `melody_l2_rev` | SwiftF0 | 81.1% | 0.0% | 71.7% | 77.4% | 98.1% | 81.1% | 60.4% | 9 | 60／59 |
| `melody_l2_rev` | pYIN | 75.5% | 0.0% | 69.8% | 71.7% | 86.8% | 71.7% | 60.4% | 15 | 64／59 |
| `melody_l2_rev` | FCPE | 75.5% | 0.0% | 66.0% | 75.5% | 94.3% | 73.6% | 60.4% | 6 | 60／59 |
| `melody_l2_harm` | SwiftF0 | 71.7% | 1.9% | 71.7% | 84.9% | 96.2% | 69.8% | 54.7% | 16 | 62／59 |
| `melody_l2_harm` | pYIN | 71.7% | 1.9% | 69.8% | 77.4% | 86.8% | 67.9% | 60.4% | 27 | 69／59 |
| `melody_l2_harm` | FCPE | 66.0% | 0.0% | 75.5% | 81.1% | 90.6% | 62.3% | 66.0% | 12 | 62／59 |

門檻（規劃書第 5 節）與結果，主追蹤器 SwiftF0：

| 項目 | 門檻 | 結果 | |
|---|---|---|---|
| M-L1 逐字音高（`melody_l1`＋`_low`，106 字） | ≥ 97% | 100.0% | ✅ |
| M-L1 起點格子完全正確 | ≥ 95% | 99.1% | ✅ |
| M-L2 無和聲、無殘響（`melody_l2`，53 字）逐字音高 | ≥ 90% | 100.0% | ✅ |
| 同上 八度錯誤 | ≤ 2% | 0.0% | ✅ |
| 同上 起點完全正確 | ≥ 80% | 96.2% | ✅ |
| 同上 ±1 格 | ≥ 95% | 100.0% | ✅ |
| M-L2 無和聲、**有殘響**（`melody_l2_rev`）逐字音高／八度／起點／±1 | 同上 | 81.1%／0.0%／71.7%／77.4% | ❌（音高、起點、±1 未達） |
| 兩首合計（106 字） | 同上 | 90.6%／0.0%／84.0%／88.7% | ±1 格未達 |
| M-L2 和聲＋殘響（`melody_l2_harm`） | 只記錄 | 71.7%／1.9%／71.7%／84.9% | — |
| MusicXML 每小節時值 | 100% | 全部 15 份（5 首 × 3 個追蹤器）＋2 首真歌：自己的檢查與 music21 解析都全對 | ✅ |
| MIDI 與原曲同步（首末音符 < 50 ms） | < 50 ms | MIDI 對 melody.json 0.0–0.1 ms；對真實起點：M-L1 −10～+14 ms、M-L2 乾聲 −7／−30 ms | ✅ |

| 歌 | 追蹤器 | 小節 | 自己的時值檢查 | music21 解析 | MIDI 對 melody.json（首／末音，ms） | MIDI 對真實起點（首字／末字，ms） |
|---|---|---|---|---|---|---|
| `melody_l1` | SwiftF0 | 20 | 全對 | 每小節正確 | 0.0／0.0 | -9／-10 |
| `melody_l1` | pYIN | 20 | 全對 | 每小節正確 | 0.0／0.0 | -9／-10 |
| `melody_l1` | FCPE | 20 | 全對 | 每小節正確 | 0.0／0.0 | -9／-10 |
| `melody_l1_low` | SwiftF0 | 20 | 全對 | 每小節正確 | 0.1／0.0 | +14／+12 |
| `melody_l1_low` | pYIN | 20 | 全對 | 每小節正確 | 0.1／0.0 | +14／+12 |
| `melody_l1_low` | FCPE | 20 | 全對 | 每小節正確 | 0.1／0.0 | +14／+12 |
| `melody_l2` | SwiftF0 | 22 | 全對 | 每小節正確 | 0.0／0.0 | -7／-30 |
| `melody_l2` | pYIN | 22 | 全對 | 每小節正確 | 0.0／0.0 | -7／-30 |
| `melody_l2` | FCPE | 22 | 全對 | 每小節正確 | 0.0／0.0 | -7／-30 |
| `melody_l2_rev` | SwiftF0 | 22 | 全對 | 每小節正確 | 0.0／0.0 | -7／-370 |
| `melody_l2_rev` | pYIN | 22 | 全對 | 每小節正確 | 0.0／0.0 | -7／-370 |
| `melody_l2_rev` | FCPE | 22 | 全對 | 每小節正確 | 0.0／0.0 | -7／+145 |
| `melody_l2_harm` | SwiftF0 | 22 | 全對 | 每小節正確 | 0.0／0.0 | -7／-30 |
| `melody_l2_harm` | pYIN | 22 | 全對 | 每小節正確 | 0.0／0.0 | -7／-30 |
| `melody_l2_harm` | FCPE | 22 | 全對 | 每小節正確 | 0.0／0.0 | -7／+320 |

「MIDI 對真實起點」在殘響／和聲版的末字是 −370／+145／+320 ms：那是末字「怕」被聽錯（多一個音或起點錯格，音符化的錯），不是 tempo map 的問題
（MIDI 與 melody.json 的時間差一律 < 0.1 ms）。

**殘響版沒過的原因**（逐字看過）：一是 A4 歌詞對齊在殘響裡錯得更多（53 字中 13 字差 > 200 ms，乾聲版 4 字；最大 −881 ms，整句的頭兩字被放進上一句的殘響尾巴，
那裡不是靜音，旋律模組無從分辨）；二是被前一音殘響蓋住、在分離人聲裡只剩 −41 dB 的短音節：「不」三個追蹤器都聽成前一個音；「一」SwiftF0 判成無聲（信心 0）、pYIN 低八度，只有 FCPE 聽對——但 FCPE 在別處錯得更多（見 CP-M0）。
旋律模組已做的對策：一句一次的字頭重新配對（把被擠壓 300–700 ms 的字放回各自的起音）、句首在靜音裡必須找起音、保留對齊時間的字不得早於上一個起音、
字內整段八度跳點折回、整八度的音高跳變不當作字頭；後三項讓乾聲版從 94.3%／90.6%／96.2% 提升到 100%／96.2%／100%，殘響版只從 81.1%／69.8%／75.5% 到 81.1%／71.7%／77.4%。

**退路**（依成本排序）：(1) FCPE 已比較，殘響上沒有比較好（見 CP-M0），下一個候選是 RMVPE（專為有伴奏的人聲訓練；取得管道與相依風險見規劃書 3.1）；(2) 對齊端：殘響重的歌讓 A4 用旋律的起音當錨點重新對齊（動 `align.py`，屬 R1／之後的軌道）；
(3) 重複段落多數決（3.2 第 9 步）：副歌唱三次，可互相補足被蓋住的音；(4) 定位上維持「草稿＋灰色低信心」，在匯出說明提醒現場錄音較不準。

**資料版本說明**：M-L2 的第一版音檔沿用 TTS 原本的音量（字與字差到 15 dB，輕聲字很弱），殘響時整個字被前一字的尾巴蓋掉，比真人演唱更嚴苛；
第二版（`truth.render = 2`）讓每個字的母音以均勻音量演唱（標準差 1.5 dB），表中數字都是第二版、`analyze.py` 在 CPU 上跑（GPU 上的 faster-whisper 在共用 GPU 時當掉一次、卡住一次）。
第一版在當時的程式下：乾聲 100／98.1／100%、殘響 92.5／81.1／88.7%（逐字音高／起點／±1），對齊誤差的型態不同，兩版不能直接比。

### 真歌

| 歌 | 長度 | 字 | 音 | 低信心 | 猜的字 | 音域（MIDI 中位／低／高） | 格線 | 起點來源（有聲／音高／響度／對齊） | 旋律耗時 | 寫譜＋MIDI | 小節 | 每小節時值 | music21 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `XSAaHiiiizw` | 6.5 分 | 107 | 126 | 53 | 7 | 57／47／67 | 16 分 | 79／13／1／14 | 3.59 s | 0.53 s | 119 | 全對 | 可解析、全對 |
| `dh_JyCY6-60` | 7.4 分 | 510 | 581 | 263 | 4 | 65／56／74 | 16 分 | 396／90／5／19 | 3.13 s | 0.36 s | 124 | 全對 | 可解析、全對 |

兩首都在「依歌聲自動推測的草稿」的範圍內：每個字都有音、每小節時值正確、MIDI 與原曲同步（tempo map）。約四成五的音是灰色（低信心），
信心門檻是依合成歌定的，真歌要等使用者抽聽校正（CP-人工）。《醫治者》的歌詞時間軸只有 107 字（這首的 timeline 只對到部分段落），所以音少。


## 限制

- 一首歌只追一條旋律：和聲、會眾合唱留在人聲軌時，追蹤器可能跳到和聲聲部（`melody_l2_harm` 的數字）；男女對唱只取當下較強的聲音。
- 起點靠歌詞對齊加聲學證據；同音高、連音、沒有子音也沒有響度起伏的字（例如 `melody_l2` 的「管」）只能信對齊，對齊錯 200 ms 就差一格。
- 只有 8／16 分與三連音（照刷法分析的格線）；swing、自由速度、說唱段落沒有意義；拍點倍速／半速會讓時值整體錯一倍。
- 調偵測錯時音高仍對，只是升降記號多；和弦記號的品質等於和弦偵測的品質。
- 重複段落多數決（3.2 第 9 步）、英文音節切分、播放器內的旋律引導音與編輯都還沒做。
- 合成歌的人聲（合成歌聲、PSOLA 的 TTS）比真人規律；真歌的準確度要等使用者抽聽（規劃書 CP-人工）。

## 給 R5（匯出器＋OSMD 渲染）的介面

```python
from autostrum import melody, score
from autostrum.exporters import chord_timeline

mel = melody.ensure_melody(song.dir, log=ctx.log)    # dict（＝melody.json）；第一次跑追蹤，之後讀快取
tl = chord_timeline(song, opts)                      # 匯出頁的移調套在和弦與 key 上（capo 要關：鋼琴／旋律與 capo 無關）
xml = score.lead_sheet(tl, mel, transpose=n, lyrics=True, chords=True)   # str（UTF-8 MusicXML）
mid = score.midi_file(tl, mel, transpose=n)          # bytes
assert not score.check_measures(xml, tl)             # 自我檢查（可選）
```

- **一定用原調算旋律**：`ensure_melody(song.dir)` 自己讀磁碟上的 timeline（原調）；移調只在寫譜時以 `transpose=n`（半音）＋已移調的 `tl` 帶入。
  把移調後的 timeline 拿去算旋律會讓快取鍵（含和弦）每個調都不同。
- **產生的檔案**：`<slug>/<slug>.melody.json`（側車檔、快取）、`<slug>_work/f0.npz`（f0 快取；`--cross-check` 另有 `f0_pyin.npz`）。
  `.musicxml`／`.mid` 由匯出器自己寫進 `<slug>_export/`（`mode="job"`，與現有格式相同）；命令列才會寫 `<slug>.melody.musicxml`／`.mid`。
  兩個檔案都以「暫存檔＋改名」寫入，兩個 job 同時跑不會讀到半個檔。
- **快取鍵**：`melody.json` 的 `input.key`（見上）。匯出快取用既有的 `song.fingerprint()`（音檔、timeline、歌詞的 mtime）＋格式版本即可：
  `vocals.wav` 只會因重新分析而變，而重新分析一定改寫 timeline。
- **失敗條件**（`melody.MelodyUnavailable`，`.reason`）：`no_timeline`（沒分析過）、`no_vocals`（`_work/vocals.wav` 不在 → 「需要重新分析」）、
  `no_lyrics`（timeline 沒有逐字時間，例如純音樂）、`no_bars`、`no_tracker`（swift-f0 與 librosa 都不能用）。建議 `check(song)` 只查前兩項的檔案是否存在
  （便宜），其餘在 build 時轉成 `ExportUnavailable`。其他例外是程式錯誤。
- **上傳的 timeline**（`song.source == "uploaded"`）：旋律照上傳的逐字時間在分析時的人聲上找；時間對不上時結果不可信，建議比照「需要重新分析」或在說明裡提醒。
- **耗時**（CPU，見「真歌」）：6–7 分鐘的歌第一次約 3–4 秒（讀檔＋重取樣＋SwiftF0 約 3 秒，音符化 < 1 秒），之後讀 f0 快取不到 1 秒；寫譜＋MIDI 約 0.5 秒。只有 pYIN 時每分鐘音訊約 10 秒（`--cross-check` 同）。
- **OSMD 注意**：和弦在音符中間換時用 `<harmony><offset>`；低信心音符的顏色在 `<note color>` 與 `<notehead color>`；段落名是 `<rehearsal>`；
  整小節休止 `measure="yes"` 只出現在拍數等於拍號的小節；DOCTYPE 指向 W3C 的 DTD 網址（解析器不會去下載）。
- **鋼琴譜（M2）**：`score.left_hand(tl, difficulty)`、`score.piano_score(tl, mel, difficulty=...)`（`DIFFICULTIES = ("easy", "standard", "broken")`）
  已在 M2 實作，見下一節；MIDI 的左手軌用 `midi_file(..., extra_tracks=[("Piano LH", 0, [(tick, len, pitch, vel), ...])])`（tick 與 melody.json 同單位）。

## 匯出（M2，`feat/melody-export`）

匯出頁「樂譜」分頁的實驗格式（`autostrum/exporters/score.py`，細節、排版流程與限制見 [export.md](export.md)「五線譜」）：主旋律譜與鋼琴譜的
PDF（主列表）與 PNG／HTML（進階；OpenSheetMusicDisplay 在系統 Edge／Chrome 排成 SVG，再組成沒有 script 的靜態頁），進階另有 MusicXML、MIDI。
選項：難度（鋼琴）、調（`transpose`，旋律與和弦一起移；沒有 Capo）、歌詞、和弦記號、頁尾版權文字。沒有 `_work/vocals.wav` → 「需要重新分析」。

**鋼琴譜**（`score.piano_score`）：一個 part 兩行譜（高音／低音譜號），右手＝主旋律（中位音高低於 C4 時整體高八度，`rh_octave_shift`，目標 C4–E5），
和弦記號、段落、速度在右手上方，歌詞在右手下方。左手（`score.left_hand`，依匯出用的 timeline 和弦，已移調）：

| 難度 | 左手 | C → G/B（4/4）的例子 |
|---|---|---|
| 簡易 `easy` | 每小節、每個和弦彈根音（slash 和弦彈低音），音域 A1–G#2；整小節全音符、半小節二分音符 | C2 ｜ B1 |
| 標準 `standard` | 第一拍根音＋五度（slash 和弦：低音八度），再接柱式和弦（最近轉位、C3–C4；七和弦保留七音、sus 照寫）；一拍的和弦只彈低音 | C2–G2、C3-E3-G3 ｜ B1–B2、B2-D3-G3（轉位依前一個和弦） |
| 分解 `broken` | 8 分音符 1-5-8-5，每半小節重起一組（半小節換和弦時各彈一組）；七和弦 1-5-8-♭7（maj7 用大七度）、sus 和弦第四個音用八度上的 sus 音；每半小節一組連桿 | C2 G2 C3 G2 … ｜ B1 D2 G2 D2 … |

`N` 段左手休止（整小節時寫整小節休止）。音名依和弦名稱拼寫（Bb 和弦寫 B♭、D、F；D/F# 的低音 F#），不是依調號推。
MIDI（`score.piano_midi`）＝旋律軌（照右手的八度）＋「Piano LH」軌（channel 2）。

**CP-M2**（兩首真歌的複本，本機 Edge；第一次＝刪掉 melody.json 與 f0.npz 後）：

| 歌 | 長度 | 小節 | 主旋律譜 PDF | 鋼琴譜 PDF 簡易／標準／分解 | 主旋律譜 PNG | 耗時 |
|---|---|---|---|---|---|---|
| `XSAaHiiiizw` | 6.5 分 | 119 | 3 頁 | 5／5／6 頁 | 1588×5805 px | 第一次 7.3 s（含旋律推測）；之後 PDF 1.8–2.2 s、PNG 2.8 s |
| `dh_JyCY6-60` | 7.4 分 | 124 | 6 頁 | 9／9／10 頁 | 1588×11330 px | 第一次 10.4 s；之後 PDF 2.3–2.8 s、PNG 4.5 s |

兩首的 MusicXML（主旋律譜＋三種鋼琴譜，共 8 份）自己的時值檢查與 music21 解析都全對（鋼琴譜 2 個 PartStaff，每小節時值等於該小節拍數）。
頁數裡的空間多半是器樂段（只有和弦記號的休止小節；主旋律譜裡沒有換和弦的連續休止會被 OSMD 合併成多小節休止）。

## 測試

```bash
python tests/melody_unit.py             # 音符化純函式、合成 f0 端到端、MusicXML（每小節時值、music21 解析）、MIDI tempo map、快取（幾秒，不需模型；SwiftF0 只跑一段幾秒的合成音）
python tests/make_test_song.py tests/out_melody --song melody   # 五首旋律合成歌（M-L2 要 Windows TTS）
python tests/melody_bench.py            # CP-M0＋CP-M1：追蹤器表、逐字音高／起點、譜、MIDI（M-L2 會跑 analyze.py：GPU 約 30 秒、CPU 約 60 秒一首）
python tests/melody_bench.py --analyze-device cpu   # GPU 被別的程式佔滿時（faster-whisper 曾當掉／卡住）；analyze.py 超過 30 分鐘會被結束
python tests/melody_bench.py --real library/<slug>   # 真歌：只讀 library，複製 timeline 與 vocals.wav 到 --work 再跑
```
沒有 music21 時，測試只做自己的 divisions 檢查並印出 `SKIP music21 ...`；music21（BSD-3）只是測試依賴，不進 requirements。
