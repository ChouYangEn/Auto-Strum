# AutoStrum 規劃：三刷 bug 修正 + 刷法自動分析

> 規劃／調查文件（2026-12-02），保留決策脈絡用；實際狀態以 [PROGRESS.md](../../PROGRESS.md) 為準。

日期：2026-12-02　規劃者產出（Step 1）。本文件只是規劃，repo 內沒有任何修改。
實驗用腳本與中間檔都在 repo 外：規劃當時的本機暫存資料夾（未進版控）
（`repair.py` 小節修復原型、`sep6.py` htdemucs_6s 分離、`strum.py` 刷點可行性量測、`stems/` 分離出的 guitar/piano wav）。
副作用：為了實測，htdemucs_6s 權重已下載到 `~/.cache/torch/hub`（repo 外）。

---

## 0. 一頁結論

1. **三刷 bug 的根因已確認，在分析端（`karastrum/beats.py`），不是播放器的 pattern 套用。** beat_this 用 `dbn=False` 的「minimal」後處理（只做峰值挑選，沒有速度連續性），會漏拍、重複拍、在某些段落跳到兩倍速、把半小節當成 downbeat；`build_bars()` 只修兩種情況，其餘原樣輸出。播放器的刷法列格數 = `2 × bar.beats.length`，所以 3 拍的小節就只畫 6 格、`D-DU-UDU` 被截成 `D-DU-U`。三首真歌有 12%／14%／20% 的小節拍數 ≠ 4。原型修復後降到 1／2／1 個小節。可獨立成 hotfix。
2. **「從音樂還原實際刷法」做得到，但要誠實設定期望。** 目前公開的最佳結果（ISMIR 2025，Klangio）是在**獨奏木吉他**上：刷點 F1 約 93%、下刷 86%、上刷 79%。完整混音經過分離後一定更差，且沒有公開基準。可行的產品路線是：**先判斷哪些格子有刷、格線是 8 分／16 分／三連音，方向主要靠「手的鐘擺規則」推定，聲音證據只用來抓例外**，再把逐小節結果歸納成每段的代表刷法並附信心值，信心低就退回預設並讓使用者覆寫。
3. **實測發現兩個會影響規劃的事實：**
   - htdemucs_6s 的 guitar stem 在真歌上有的有（《hr9ZyP1SElE》12.9%、《dh_JyCY6-60》6.3% 能量）、有的幾乎沒有（《skfvueij950》0.6%）。必須有「這首歌沒有可用的吉他」的判斷與退路。
   - **現有合成測試歌的 Karplus-Strong 吉他，htdemucs_6s 完全不認為是吉他（guitar stem 只有 0.1% 能量，跑去 drums／piano）。** 所以合成測試一定要換成更像真吉他的音色，否則無法驗證「分離 → 刷法」整條路。
4. 在真歌的 guitar stem 上跑最單純的 onset → 16 分格量化，得到的是雜亂的結果（每拍 2.6–2.8 個 onset、16 個格子佔用率都在 0.4–0.7、沒有重複的小節樣式）。單靠 onset 偵測不夠，需要樣式先驗與段落層級的歸納。這三首是敬拜歌，吉他多為分解／鋪底，本來就不是好的刷奏樣本，**真歌驗收需要使用者提供幾首明確刷奏的歌**。

---

## 1. 研究結論

### 1.1 吉他聲部分離

| 項目 | 結論 |
|---|---|
| 推薦 | **demucs `htdemucs_6s`**（drums/bass/other/vocals/guitar/piano）。已在本機驗證：現有 `demucs 4.1.0` 直接可用，不需新依賴；RTX 4070 上 4–5 分鐘的歌約 5–10 秒。 |
| 品質 | 官方 README 自述是實驗性：guitar「okay」，piano 有大量串音與雜訊。沒有公開的 guitar SDR 基準。木吉他與電吉他都歸在同一個 guitar stem，無法分開；鋼琴、合成器 pad、鈸會串進來，吉他悶音（chuck）容易被分到 drums。 |
| 授權 | demucs 程式碼 MIT。**預訓練權重沒有明確的授權聲明**（訓練資料含 MusDB 與內部 800 首），這點與專案現在已經在用的 `htdemucs` 完全相同，沒有新增風險；專案不轉散布權重（使用者端自動下載），維持現狀即可。demucs 原 repo 已於 2025-01-01 封存，改由 adefossez/demucs 維護。 |
| 做法 | **A1 的 `htdemucs`（vocals / no_vocals）不動**，另外加跑一次 `htdemucs_6s` 只取 guitar（選做：piano、bass、other 給和弦用）。理由：6s 的人聲品質未驗證，換掉會冒歌詞對齊退步的風險。代價是多一個模型下載與 GPU 約 +5–10 秒、CPU 約 +45 秒。 |
| 備選 | `audio-separator`（MIT，pip，Python ≥3.10）可載入 BS-Roformer-SW 六軌模型，MVSEP 報告 guitar SDR 9.05，品質應優於 6s；但該權重被二手來源標為 **CC-BY-NC-SA-4.0**、原始 Hugging Face 來源已下架只剩鏡像，來源與授權都要先確認。列為第二階段的可選 backend，不放進第一版。 |
| 必備退路 | 計算 `guitar_presence`（guitar stem 能量佔比 + 在有和弦的小節裡的活動比例）。低於門檻時：不輸出自動刷法，退回使用者預設，UI 顯示「這首歌偵測不到明顯的吉他」。 |

來源：
- https://github.com/facebookresearch/demucs （6s 說明、MIT、已封存）
- https://pypi.org/project/audio-separator/ （MIT、支援 htdemucs_6s）
- https://mvsep.com/algorithms/17 、https://huggingface.co/Ryan5453/unblend （BS-Roformer-SW 的 SDR 與授權標示，皆為二手資訊，未逐一核實）

### 1.2 刷奏偵測

**關鍵文獻**

| 文獻 | 內容 | 對我們的意義 |
|---|---|---|
| Murgul, Schimper, Heizmann, *Joint Transcription of Acoustic Guitar Strumming Directions and Chords*, ISMIR 2025（https://arxiv.org/abs/2508.07973 ，程式 https://github.com/Klangio/guitar-strumming-transcription ） | CRNN（改自 Kong 的鋼琴採譜模型），輸入 16 kHz log-Mel（229 bins、hop 10 ms），輸出上刷／下刷的 onset 回歸 + 24 類和弦。資料：90 分鐘真實錄音（手錶動作感測器標方向）+ 4 小時合成。容許誤差 50 ms。 | **目前最直接相關的工作，也是準確度的天花板參考。** 手機麥克風：任意方向 F1 92.75、下刷 85.51、上刷 79.02。拾音器：任意方向 97.60、下 87.87、上 84.90。只用合成資料訓練時上刷只有 52.64，真實資料很重要。傳統 spectral flux 基準：任意 79.49、下 85.40、上 68.60。**不處理悶音、不處理混音、只有 3 位吉他手。** |
| Barbancho 等, *Estimation of the Direction of Strokes and Arpeggios*, ISMIR 2014（https://archives.ismir.net/ismir2014/paper/000130.pdf ） | 純訊號處理：依音符出現的先後順序（低音弦先 → 下刷，高音弦先 → 上刷）判斷方向。 | 提供方向判斷的物理依據。只讀到摘要層級，數字未取得。 |
| *A Multimodal Approach to Acoustic Guitar Strumming Action Transcription*, ISMIR 2022 LBD（https://archives.ismir.net/ismir2022/latebreaking_poster/000032.pdf ） | spectral flux 找刷點 + 手上的加速度計判方向：上刷 F1 85%、下刷 92%。 | 佐證「只靠聲音判方向比找刷點難得多」。 |

**推薦方法（兩階段，先 DSP、後 ML）**

1. **刷點（onset）**：在 guitar stem 上算多頻帶 spectral flux（SuperFlux 式的頻率方向最大值濾波以抑制顫音），自適應門檻挑峰。**不直接輸出自由時間的 onset，而是對每個小節的格線逐格打分**（見第 2 點），避免真歌上過多的假 onset。
2. **量化到拍格**：用已修復的 `bar.beats` 建立每小節的候選格線：8 分（每拍 2 格）、16 分（每拍 4 格）、三連音／shuffle（每拍 3 格，或 8 分 swing 比例 0.5–0.67）。每個候選格線計算「格點上的 onset 能量 ÷ 總 onset 能量」與殘差，**以段落為單位**選格線（不要逐小節切換）。另外估計整體 swing 比例。
3. **方向**（由強到弱疊加證據，最後做 Viterbi／樣式比對）：
   - **鐘擺先驗（最重要）**：手維持固定的上下擺動，8 分格線上正拍 = 下、反拍 = 上；16 分格線上 1、& = 下，e、a = 上。大多數民謠／流行刷法都符合，方向幾乎由格子位置決定。
   - **聲音證據**（用來抓例外，例如全下刷的 8 分搖滾、連續兩個下刷）：
     (a) 上刷通常只掃到高音 3–4 條弦 → 低頻（80–250 Hz）起音能量比例低、頻譜重心高、整體較弱；
     (b) 起音在低頻帶與高頻帶的時間先後（下刷低頻先到，整個掃弦約 10–40 ms）。(b) 需要 ≤ 3 ms 的 hop，且分離後的殘響與雜訊會破壞它，可靠度低於 (a)。
   - 每個刷點輸出 `p(down)`，與鐘擺先驗相乘後，在小節內做動態規劃。
4. **悶音／切音（X）**：起音寬頻、衰減極短（< 60–80 ms）、諧波性低（spectral flatness 高、HPSS 的打擊成分比例高）。風險：demucs 常把 chuck 分到 drums stem，所以要同時看 `guitar + other` 的殘餘。**標為實驗性**，預期 F1 0.5–0.7；信心不夠就當一般刷點。
5. **分解和弦 vs 刷奏**：每個 onset 同時起音的音高數（CQT／chroma 上同時上升的 bin 數）、起音頻寬、onset 密度與規律性。一次只有 1–2 個音且連續 → 分解；多音同時 → 刷奏。以段落為單位分類成 `strum / arpeggio / mixed / none`。分解的段落不輸出 D/U，UI 顯示「分解和弦」，並可用 `B` 與 `·` 表示低音與撥弦位置（第二階段）。
6. **第二階段 ML backend（選做）**：Klangio 的 CRNN。程式碼 Apache-2.0（與專案相容，但若把模型定義放進 repo 需附授權與出處）；checkpoint 放在 Git LFS；**資料集與權重沒有另外寫授權**（放在 Apache-2.0 repo 內，但 README 的授權段只寫「This software」），使用前要向作者確認。依賴 `torchlibrosa`（MIT，pip 可裝）。它是在獨奏木吉他上訓練的，套在分離後的 stem 上屬於分佈外，必須先用我們的測試集量過才決定要不要採用。自己訓練也可行：用下面 1.4 的合成管線產生資料，Klangio 論文的訓練只要 V100 約 2 小時，RTX 4070 可負擔。

**預期準確度（沒有公開基準，以下是規劃者的估計，須以檢查節點的實測為準）**

| 條件 | 刷點 F1（50 ms） | 逐刷方向正確率 | 段落代表刷法（逐格正確率） |
|---|---|---|---|
| 乾淨的獨奏吉他（合成、GuitarSet） | 0.90–0.97 | 0.85–0.92 | 0.95+ |
| 明確刷奏的木吉他流行歌（經分離） | 0.70–0.85 | 0.70–0.85（含鐘擺先驗） | 0.75–0.90 |
| 吉他是鋪底／電吉他破音／很多樂器 | 0.4–0.7 | 不可靠 | 應判為低信心並退回預設 |

**風險**：分離品質是上限；電吉他破音的起音很糊；多把吉他疊錄；悶音被分到鼓；鐘擺先驗在 funk、雷鬼、全下刷的曲風會錯（靠聲音證據與使用者覆寫補救）。

### 1.3 資料集

| 資料集 | 內容 | 授權 | 用途 |
|---|---|---|---|
| **GuitarSet**（https://zenodo.org/records/3371780 ） | 360 段各約 30 秒木吉他，一半是伴奏（comp）；六弦獨立拾音（hexaphonic），JAMS 標註每條弦的音符、和弦、拍點。8.2 GB。 | CC BY 4.0 | **沒有直接的上下刷標註，但可由六條弦的起音先後順序推導出方向**，當成真實木吉他的方向標準答案。只在本機下載驗證，不進 repo。 |
| **klangio-gst-mm-2025**（上面的 GitHub repo） | 90 分鐘真實刷奏，手機麥克風 + 拾音器 + 動作感測器，`.strums` 標註方向 | 未另外聲明（repo 為 Apache-2.0），需確認 | 最對題的驗證集；確認授權前只做本機評估，不進 repo、不拿來訓練後散布。 |
| IDMT-SMT-Guitar（https://zenodo.org/records/7544110 ） | 單音／和弦／技巧，含 onset 標註 | Zenodo 頁面未取得授權內容，需確認 | 優先度低。 |
| EGDB、GOAT、Guitar-TECHS | 電吉他採譜資料 | 未確認 | 之後做電吉他時再評估。 |

### 1.4 量化驗證

**合成（有精確標準答案）**：擴充 `tests/make_test_song.py`。它本來就依 `pattern` 逐格合成吉他，只是沒有把刷點寫進 `truth.json`。要做的事：
- `truth.json` 新增 `strums: [{time, bar, slot, grid, dir: "D"|"U", mute: bool, style}]` 與 `sections[].pattern`。
- 每段可指定不同刷法與格線：8 分（`D-DU-UDU`）、16 分、三連音 shuffle、全下刷 8 分（鐘擺先驗的反例）、含悶音 `X`、分解和弦段、無吉他段。
- **更像真吉他的音色**（必要，見 0.3）：兩個候選，由測試軌實測後擇一。
  (1) 改良物理模型：撥弦位置梳狀濾波、琴身共鳴、每條弦獨立衰減、上刷只掃高音弦且力度較弱、每弦延遲 8–25 ms 隨機化、撥片雜訊；
  (2) SoundFont 取樣：`tinysoundfont`（MIT，有 Windows wheel，Python 3.7–3.12，本機是 3.11.9）+ 寬鬆授權的 SoundFont（由測試程式下載到 `tests/data/`，不進 repo）。只當測試用依賴，不進 `requirements.txt` 主清單。
  驗收條件是「合成吉他經 htdemucs_6s 後，guitar stem 拿到 ≥ 50% 的吉他能量」。
- **兩層評估**：L1 直接餵乾的吉他軌（演算法上限，不受分離影響）；L2 完整混音走整條流程。兩層分開報數字，才知道誤差來自分離還是偵測。
- DAWDreamer（Klangio 用的渲染器）是 GPLv3，不採用。

**真實吉他（獨奏）**：GuitarSet comp 子集（方向由六弦起音順序推導）與 klangio 資料集，量 L1 的刷點 F1 與方向正確率，並和論文數字對照。

**真歌（完整混音）**：沒有現成答案，採抽樣人工標註。
- 提供 `tools/strum_label.py`（或播放器內的標註模式）：對每個段落抽 4–8 個小節，0.5× 循環播放 guitar stem，使用者在 16 格上點選 D／U／X／空白。存成 `<id>.strum_truth.json`（在 `library/` 內，不進版控）。
- 指標：格子佔用 F1、有刷的格子裡方向正確率、段落代表刷法的逐格正確率、信心值的校準（高信心段落的正確率應明顯高於低信心）。
- 至少 6 首：現有 3 首 + 使用者挑 3 首明確刷奏的歌（木吉他民謠、流行、一首 16 分刷法）。

### 1.5 段落代表刷法、信心值、覆寫

- **歸納**：把同一段（`sections[]`，同名的 Verse 1／Verse 2 可合併統計）所有小節的逐格機率（有刷、下、上、悶）取平均，得到 16 格的機率向量；與樣式庫（現有 8 個預設 + 擴充到約 40 個常見刷法，含 16 分與 3/4）做比對，同時允許「自由樣式」（逐格取門檻）。挑後驗最高者；樣式庫只是先驗，不強迫落入。
- **信心值** = 樣式分數的領先幅度 × 小節之間的一致性 × `guitar_presence` × 格線配適度。分三級顯示：高（直接採用）、中（採用但標示「推測」）、低（不採用，用使用者預設）。
- **資料結構（timeline.json，version 維持 1，全部是新增欄位，舊播放器忽略即可）**：
  ```
  "strum": "D-DU-UDU"                       // 保留：全曲預設／退路
  "strum_analysis": { "source": "guitar_stem" | "none", "backend": "dsp",
                      "guitar_presence": 0.0-1.0, "generator": "..." }
  sections[i].strum = { "pattern": "D-DU-UDU", "grid": 8|16|12, "swing": 0.5,
                        "style": "strum"|"arpeggio"|"mixed"|"none",
                        "confidence": 0.0-1.0, "bars_used": 12 }
  sections[i].strum_user = "D-D-DUDU"       // 使用者覆寫（播放器匯出時寫入），優先於自動
  bars[i].strum = { "grid": 16, "conf": 0.0-1.0,
                    "events": [ {"t": 12.345, "slot": 0, "dir": "D", "mute": false, "vel": 0.8, "conf": 0.9} ] }
  ```
- **播放器的三種模式**：「依段落（自動）」「實際刷點（逐小節）」「手動」。段落刷法旁顯示信心；點一下可改成預設或自訂，改動存在 `strum_user` 並隨 `timeline.json` 匯出；「還原自動」可清除覆寫。信心低或 `style` 不是 `strum` 時自動顯示手動預設並說明原因。

### 1.6 選做：guitar stem 改善和弦辨識

現在和弦跑在 `no_vocals.wav`（含鼓）。有了 6s 之後可以改成：和聲來源 = guitar + piano + other（去掉鼓），低音 chroma 另外取 bass stem（對 slash 和弦與根音有幫助）。預期 majmin 提升 2–5 個百分點，風險是分離雜訊造成新的錯誤。用現有工具就能量：合成歌（目前 78%／83%）與《dh_JyCY6-60》的參考解答（majmin 87%）。列為選做軌道，不擋主線。

---

## 2. Bug 根因分析：4/4 的歌一小節只出現三個刷法

### 2.1 現象與資料

`library/` 三首真歌的 `timeline.json`（都是 `time_signature: 4`、`beat_backend: beat_this`）：

| 歌曲 | 小節數 | 拍數分佈 | 拍數 ≠ 4 |
|---|---|---|---|
| dh_JyCY6-60（67 BPM） | 131 | 4 拍 ×115、3 拍 ×3、5 拍 ×3、2 拍 ×10 | 16（12%） |
| hr9ZyP1SElE（73 BPM） | 81 | 4 拍 ×70、3 拍 ×7、2 拍 ×3、1 拍 ×1 | 11（14%） |
| skfvueij950（85 BPM） | 93 | 4 拍 ×74、3 拍 ×7、5 拍 ×4、2 拍 ×6、1 拍 ×2 | 19（20%） |
| test_song（合成） | 22 | 4 拍 ×20、弱起 1 拍、結尾 2 拍 | 0（合成歌測不到這個 bug） |

實例（《dh_JyCY6-60》）：
- 第 24 小節：`beats = [86.38, 87.22, 88.96]`，小節長 3.50 秒（等於正常 4 拍），第 2、3 拍之間隔了 1.74 秒 = **漏了一拍** → 刷法列只有 6 格。
- 第 26 小節：`beats = [93.56, 94.42, 95.26, 95.36, 96.14]`，95.26 與 95.36 只差 0.10 秒 = **重複拍** → 10 格。
- 第 47 小節：`beats = [158.06, 158.50, 158.94]`，拍距 0.44 秒 = **該段被追成兩倍速**。
- 第 41–46、48、51、52 小節：連續的 2 拍小節 = **半小節被當成 downbeat**。

原始 `beats.json` 的統計（拍距 ÷ 中位拍距）：

| 歌曲 | 重複拍（<0.25） | 半拍（0.35–0.65） | 漏一拍（1.7–2.3） | 更長的空白 | downbeat 間隔（拍） |
|---|---|---|---|---|---|
| dh_JyCY6-60 | 2 | 68 | 3 | 6 | 4 拍 ×108、**2 拍 ×26**、8 拍 ×1 |
| hr9ZyP1SElE | 1 | 1 | 7 | 4 | 4 拍 ×78、其餘 7 |
| skfvueij950 | 1 | 11 | 6 | 5 | 4 拍 ×80、**2 拍 ×15**、其餘 4 |

《dh_JyCY6-60》還有一個**表面上看不出來的問題**：兩倍速段落裡有些小節剛好有 4 個（半）拍，拍數統計是「正常」的，但實際只有半小節長，刷法列會跑兩倍快。所以驗收不能只看拍數，也要看小節長度。

### 2.2 根因（依責任大小）

1. **`karastrum/beats.py:35`** `Audio2Beats(checkpoint_path="final0", device=device, dbn=False)`
   beat_this 的 minimal 後處理（`beat_this/model/postprocessor.py` 的 `postp_minimal`）只做「±3 個 frame 內取最大、logit > 0」的峰值挑選，beat 與 downbeat 各自獨立，再把 downbeat 吸附到最近的 beat。**沒有任何速度連續性或拍號模型**，所以慢歌、安靜的前奏、只有鋼琴或 pad 的段落會漏拍、重複拍、倍速，downbeat 會落在半小節。`dbn=True` 需要 madmom（要 C 編譯器），這台機器用不了。
2. **`karastrum/beats.py:84–118` `build_bars()`**：完全信任偵測到的 downbeat 來切小節，修復只涵蓋兩種情況：
   - `:114` `len(g) == 2 * ts`（漏一個 downbeat）
   - `:116` `len(g) == 1`（多一個 downbeat）且前一小節不足
   漏拍（3 拍）、重複拍（5 拍）、半小節 downbeat（2 拍）、倍速段落都不處理。docstring 明寫「Bars are ALWAYS built from detected downbeat times」，這個原則對真正的速度變化是對的，但缺少對追蹤器錯誤的整理。
3. **`analyze.py:124`** `track_beats(rest, ...)`：節拍追蹤跑在 `no_vocals.wav`。人聲被拿掉後，安靜段落的節奏線索更少，是漏拍的促成因素（未量化，列為 hotfix 內的 A/B 實驗）。
4. **`player.html:404–413` `rebuildStrums()` 與 `:474–489` `buildLane()`**：刷法列的格數 = `2 * b.beats.length`（非弱起小節），pattern 以 `pat[k % pat.length]` 從頭套用。這段程式忠實呈現資料，**不是根因**；pattern 的套用方式本身沒有錯（每小節從第 0 格開始）。但它對不正常的小節沒有任何提示，使用者只會看到「少一格」。
5. **測試盲點**：`tests/evaluate.py` 只檢查「每個真實 downbeat 附近有沒有偵測到的小節線」，不檢查每小節的拍數；合成歌有鼓、節奏穩定，beat_this 不會出錯。

### 2.3 修法方向

**A. 分析端（主要）— 在 `build_bars()` 之前加一層拍點整理，並用動態規劃決定小節相位**

1. 估計區域拍距（滑動視窗中位數，只採計接近全曲中位數的拍距，容許漸快漸慢）。
2. 整理拍點：拍距 < 0.3 倍 → 刪除重複拍；≈ 0.5 倍且連續 → 兩倍速段落，隔一拍刪一個（保留落在格線上的）；≈ k 倍（k = 2…8）→ 等分內插補拍。全曲層級先決定「主要的節拍層級」（多數決），避免整首被改成半速或倍速。
3. 小節相位：對整理後的拍序列做 Viterbi，狀態 = 小節內第幾拍（0…ts−1），觀測 = 該拍是否被標為 downbeat（進階：直接用 beat_this 的 downbeat logit），轉移 = 正常前進免費、跳相位付懲罰。這樣孤立的半小節 downbeat 會被忽略，而真正的 2/4 插入小節（連續證據夠強）仍可保留。
4. 修不了的才保留為不規則小節並標記 `irregular: true`（真正的插入小節、延長記號、rubato 前奏的長空白）。
5. 弱起與結尾的不完整小節沿用現有的 `pickup` / `beat_offset`，結尾殘拍補 `beat_offset` 或標記。

**原型結果**（`scratchpad\exp\repair.py`，只用現有的 `beats.json`，沒有重跑模型）：

| 歌曲 | 修復動作 | 修復後小節拍數 | 殘留異常拍距 |
|---|---|---|---|
| dh_JyCY6-60 | 補 18、刪重複 2、刪半拍 34 | 4 拍 ×121、1 拍 ×1 | 1 |
| hr9ZyP1SElE | 補 11、刪重複 1、刪半拍 1 | 4 拍 ×77、2 拍 ×2 | 7 |
| skfvueij950 | 補 6、刪重複 1、刪半拍 6 | 4 拍 ×85、6 拍 ×1 | 12 |
| test_song | 無 | 4 拍 ×20 | 0 |

不規則小節從 16／11／19 降到 1／2／1。原型的參數是憑經驗設的，殘留的異常拍距集中在自由速度的前奏，實作時要逐一看過。

**B. 播放器端（輔助）**：`irregular` 的小節在刷法列角落顯示實際拍數（例如「2 拍」），而不是默默少格；補出來的拍可用 `beats_est` 標記。這是很小的改動，隨 hotfix 一起做，並且在其他軌道開始改 `player.html` 之前合併。

**C. 既有曲庫**：`build_bars()` 每次分析都會重跑（只有 `beats.json` 有快取，而且快取鍵含 `beats.py` 的雜湊，會自動失效）。重跑 `analyze.py` 時 A1、A4 走快取，只需幾秒到幾十秒。**注意：使用者在播放器裡手改過並匯出覆蓋的和弦會被重新分析蓋掉**，hotfix 要在文件與首頁提示，或提供只重算小節的小工具。

**D. 選做的 A/B**：節拍追蹤改跑原始混音，或兩者都跑取較規則的一個；只有在量測顯示有幫助時才採用。

### 2.4 如何驗證

- 新增 `tests/bars_unit.py`（純運算、不需模型，幾秒內跑完）：拿合成歌的真實拍點，注入漏拍、重複拍、一段兩倍速、半小節 downbeat、漸快漸慢、真正的 2/4 插入小節、弱起，檢查 `build_bars()` 輸出：每小節拍數 = ts（刻意插入的除外）、小節線誤差 < 60 ms、不會把真正的速度變化「修掉」。
- `tests/evaluate.py` 增加兩項：非弱起小節中拍數 ≠ ts 的比例、小節長度偏離區域中位數超過 35% 的比例。合成歌必須是 0。
- 三首真歌重新分析後：不規則小節比例 ≤ 3%（現在 12%／14%／20%），小節長度異常比例 ≤ 3%；人工抽聽 10 個原本出錯的小節確認小節線位置正確。
- 既有測試全數維持：`evaluate.py` 中英文 PASS（小節線最大誤差 < 60 ms）、`player_e2e.py` 23 項、`show_e2e.py`、`home_e2e.py`；《dh_JyCY6-60》的 `compare_reference` majmin 不低於 87%（小節修正後應該持平或變好）。

---

## 3. 分支規劃

命名沿用使用者指定的 `core/`、`feat/`、`hotfix/`（`docs/development.md` 目前寫的是 `feature/*`，請在核心分支順手把文件改成新的命名，或由使用者決定沿用舊名）。合併一律 `git merge --no-ff`。

**共用檔案規則（避免互踩）**
- `CHANGELOG.md`、`README.md`、`docs/*.md`、`requirements.txt`、`karastrum/__init__.py` 只由**整合者在 main 上**（每個檢查節點通過後）或核心分支修改；各軌道把要寫的變更說明放在自己的合併請求描述裡。
- `analyze.py`、`karastrum/separate.py`、`karastrum/export.py` 的改動全部集中在核心分支；平行軌道不碰。
- `player.html`、`show.html`、`tests/player_e2e.py`、`tests/show_e2e.py` 同一時間只屬於一條軌道。

### 3.1 hotfix 線：`hotfix/bar-regularize`（立刻開始，與其他全部獨立）

| 項目 | 內容 |
|---|---|
| 目標 | 修掉「一小節三個刷法」：拍點整理 + 小節相位動態規劃 + 不規則小節標記與顯示 |
| 檔案範圍 | `karastrum/beats.py`、`tests/bars_unit.py`（新）、`tests/evaluate.py`（加兩個指標）、`player.html`（只動 `buildLane()` 的不規則小節標示，約 10 行）、`tests/player_e2e.py`（加 1 項） |
| 不碰 | `analyze.py`（除非採用 D 的 A/B 結果，屆時只改 `track_beats` 的輸入那一行） |
| 驗收 | 檢查節點 CP0 |
| 順序 | **必須在 `core/strum-analysis` 開分支之前合併**（刷法量化完全依賴正確的小節與拍點；也讓 `player.html` 的小改動先落地） |

### 3.2 核心：`core/strum-analysis`

| 項目 | 內容 |
|---|---|
| 目標 | 定好資料格式與所有共用檔案的接線，讓後面的軌道各自只改自己的檔案 |
| 內容 | (1) `docs/timeline-schema.md`（新）：寫明 1.5 的欄位與相容性規則。(2) `karastrum/separate.py`：新增 `separate_stems(audio, out_dir, model="htdemucs_6s", stems=("guitar","piano","bass","other"))`，輸出 `guitar.wav` 等並沿用現有的 mtime 快取；現有 `separate()` 行為不變。(3) `karastrum/grid.py`（新）：由 `bars` 產生 8／16／三連音格線時間的共用函式（Python 端唯一來源）。(4) `karastrum/strum.py`、`karastrum/strum_pattern.py`（新，只有函式簽章、資料類別與「回傳空結果」的 stub）。(5) `analyze.py`：新步驟 A5（`--strum-analysis auto|off`、`--strum-backend dsp`、`--guitar-model htdemucs_6s`），快取 `strums.json`，把結果寫進 timeline；stub 階段輸出 `strum_analysis.source = "none"`。(6) `karastrum/export.py`：`.mst` 的 `strum:` 維持寫全曲預設，段落刷法寫成註解行（格式在 schema 文件定義）。(7) `tests/make_test_song.py`：把既有的 `D-DU-UDU` 刷點寫進 `truth.json` 的 `strums`（最小版本，音色不動）。(8) `tests/strum_eval.py`（新）：讀 timeline + truth，輸出刷點 F1、方向正確率、段落樣式逐格正確率；stub 階段只要能跑。(9) `tests/data/strum_fixture.timeline.json`（新，手寫）：含高／中／低信心段落、分解段、無吉他段、`strum_user` 覆寫，給 UI 軌道開發與 E2E 用。(10) 文件：`docs/architecture.md` 的流程圖與模型表、`docs/development.md` 的分支命名。 |
| 檔案範圍 | 上列檔案 |
| 驗收 | 檢查節點 CP1 |

### 3.3 平行軌道（核心合併後同時開始）

| 軌道 | 目標 | 依賴 | 檔案範圍（獨占） | 驗收 |
|---|---|---|---|---|
| `feat/strum-testbed` | 可量化的標準答案：多種刷法／格線／悶音／分解／無吉他段的合成歌；像真吉他的音色；L1／L2 兩層評估；GuitarSet 與 klangio 的本機評估腳本；真歌標註工具 | core | `tests/make_test_song.py`、`tests/strum_eval.py`、`tests/strum_datasets.py`（新）、`tools/strum_label.py`（新）、`tests/data/*.truth.json`、`docs/testing.md` 的新章節草稿交給整合者 | 既有中英文合成歌的 `evaluate.py` 結果不退步（歌詞與和弦不能因為換音色而變差）；合成吉他經 6s 後 guitar stem 取得 ≥ 50% 的吉他能量；`truth.json` 的刷點時間與實際合成位置誤差 < 2 ms（腳本自我檢查）；`strum_eval.py` 對「把 truth 當成預測」回報 100% |
| `feat/strum-detect` | 逐刷點偵測：onset、格線選擇、方向、悶音、分解 vs 刷奏、`guitar_presence` | core（開發初期用核心的最小 truth 與 fixture；門檻驗收需要 testbed 合併） | `karastrum/strum.py`、`tests/strum_unit.py`（新） | CP2 的 L1／L2 門檻 |
| `feat/strum-pattern` | 段落代表刷法、樣式庫、信心值、同名段落合併 | core（可用人工產生的逐刷點資料開發，不必等 detect） | `karastrum/strum_pattern.py`、`karastrum/strum_presets.py`（新，樣式庫）、`tests/pattern_unit.py`（新） | 對 truth 逐刷點加上 20% 隨機漏刷、10% 方向錯誤、±30 ms 抖動後，段落樣式逐格正確率 ≥ 95%；高信心段落正確率 − 低信心段落正確率 ≥ 20 個百分點 |
| `feat/strum-ui` | 播放器三種模式、信心顯示、段落覆寫與匯出、16 分／三連音格線的刷法列、合成吉他依實際刷點發聲；`show.html` 顯示各段刷法 | core（用 fixture 開發）；**在 hotfix 之後**；先做設計稿再實作 | `player.html`、`show.html`、`tests/player_e2e.py`、`tests/show_e2e.py`、樣式庫的 JS 版（與 `strum_presets.py` 由測試比對一致） | CP3 |

`feat/strum-detect` 與 `feat/strum-pattern` 分成兩個檔案、兩條軌道，是因為兩者的輸入輸出在核心就定死了，而且 pattern 可以完全不靠音訊開發與測試。如果希望少一條軌道，可以合併成一條（同一位實作者依序做）。

### 3.4 後續軌道（依賴前面的結果或使用者的決定）

| 軌道 | 內容 | 何時開始 | 檔案範圍 |
|---|---|---|---|
| `feat/strum-ml`（選做） | CRNN backend：先用 testbed 量 Klangio checkpoint 在 L1／L2 的表現；若明顯優於 DSP 且授權確認，接成 `--strum-backend crnn`（模型在執行時下載，不放進 repo）；或用合成管線自行訓練 | CP2 之後，且待決問題 4 有答案 | `karastrum/strum_crnn.py`（新）、`tools/train_strum.py`（新） |
| `feat/chords-stems`（選做） | 和弦改用 guitar + piano + other 與 bass stem | CP1 之後任何時間（與刷法軌道檔案不重疊） | `karastrum/chords.py`；`analyze.py` 的一行輸入切換由整合者合併時處理 |
| `feat/transpose-capo`（**等使用者決定**） | 音檔 Key／指型 Key／自動 Capo；方式 A 或 B | **排在 `feat/strum-ui` 合併之後**。兩者都會改 `player.html` 的控制列、`buildMst()`、`show.html` 與兩支 E2E，平行做一定衝突。若使用者希望更早拿到，可改成先做這條、再做 strum-ui，但不要同時 | `player.html`、`show.html`、`tests/player_e2e.py`、`tests/show_e2e.py`、（方式 A）`vendor/signalsmith-stretch/` + 授權檔、（方式 B）`server.py` |

---

## 4. 檢查節點

共同前置（每個節點都要先重建測試資料）：

```bash
.venv/Scripts/python tests/make_test_song.py tests/data
.venv/Scripts/python tests/make_test_song.py tests/data en
.venv/Scripts/python analyze.py tests/data/test_song.wav tests/data/test_song.lyrics.txt --out-dir tests/out
.venv/Scripts/python analyze.py tests/data/test_song_en.wav tests/data/test_song_en.lyrics.txt --out-dir tests/out_en
```

**既有測試（每個節點都必須通過，以下簡稱「回歸組」）**

```bash
.venv/Scripts/python tests/evaluate.py tests/out/test_song.timeline.json tests/data/test_song.truth.json tests/data/test_song.lyrics.txt
.venv/Scripts/python tests/evaluate.py tests/out_en/test_song_en.timeline.json tests/data/test_song_en.truth.json tests/data/test_song_en.lyrics.txt
.venv/Scripts/python tests/player_e2e.py tests/data/test_song.wav tests/out/test_song.timeline.json
.venv/Scripts/python tests/player_e2e.py tests/data/test_song_en.wav tests/out_en/test_song_en.timeline.json
.venv/Scripts/python tests/show_e2e.py tests/data/test_song.wav tests/out/test_song.timeline.json
.venv/Scripts/python tests/home_e2e.py library
```

通過條件：`evaluate.py` 印出 PASS（小節線最大誤差 < 60 ms、文字 = 輸入、抽樣 20 字全部 < 120 ms）；和弦維持 `docs/testing.md` 的水準（含品質 ≥ 75%、根音大小調 ≥ 80%）；三支 E2E 全數通過。

| 節點 | 時機 | 額外指令 | 通過條件 |
|---|---|---|---|
| **CP0 小節修正** | `hotfix/bar-regularize` 合併前 | `python tests/bars_unit.py`；三首真歌各跑一次 `python analyze.py library/<id>/<id>.mp3 library/<id>/<id>.lyrics.txt`（先備份原 timeline）；`python tools/compare_reference.py library/dh_JyCY6-60/dh_JyCY6-60.timeline.json library/dh_JyCY6-60/dh_JyCY6-60.reference.json` | 回歸組通過；`bars_unit.py` 全過；合成歌不規則小節 = 0；三首真歌不規則小節 ≤ 3%、小節長度異常 ≤ 3%；《dh_JyCY6-60》majmin ≥ 87%；人工抽聽 10 個原本出錯的小節 |
| **CP1 核心** | `core/strum-analysis` 合併前 | `python tests/strum_eval.py tests/out/test_song.timeline.json tests/data/test_song.truth.json`（stub 階段只需正常結束）；用**合併前的** `player.html` 開新格式的 timeline | 回歸組通過；新 timeline 在舊播放器正常運作（向下相容）；`--strum-analysis off` 的輸出與合併前逐位元組相同（除了版本字串）；分析時間增加 ≤ 15 秒（GPU）；`guitar.wav` 有快取 |
| **CP2 偵測與歸納** | `feat/strum-testbed`、`feat/strum-detect`、`feat/strum-pattern` 都合併後 | `python tests/strum_unit.py`；`python tests/pattern_unit.py`；`python tests/strum_eval.py ... --level dry`（L1）；`python tests/strum_eval.py ...`（L2）；`python tests/strum_datasets.py guitarset <路徑>`、`... klangio <路徑>`（本機有下載才跑） | 回歸組通過。**合成 L1（乾吉他）**：刷點 F1 ≥ 0.95、方向正確率 ≥ 0.90、段落樣式逐格 ≥ 0.98、分解／刷奏段落分類全對。**合成 L2（完整流程）**：刷點 F1 ≥ 0.85、方向 ≥ 0.80、段落樣式逐格 ≥ 0.90、無吉他段判為 `none`、全下刷段不被鐘擺先驗改成上下交替。**GuitarSet comp（L1）**：刷點 F1 ≥ 0.85、方向 ≥ 0.75（目標值；未達時記錄差距並由使用者決定是否啟動 `feat/strum-ml`）。**klangio 麥克風**：報告數字並與論文（任意 92.75／下 85.51／上 79.02）及 spectral flux 基準（79.49）對照，DSP 版任意方向 ≥ 0.80。悶音只報告數字，不設門檻 |
| **CP3 播放器** | `feat/strum-ui` 合併前 | `python tests/player_e2e.py tests/data/test_song.wav tests/data/strum_fixture.timeline.json`（新增項目）；`python tests/show_e2e.py ...` | 回歸組通過（原 23 項不變）；新增項目：三種模式切換、16 分與三連音格線的刷點在正確時間 ±5 ms 亮起、低信心與分解段的退路顯示、段落覆寫 → 匯出 → 重新載入後保留、「還原自動」、沒有 `strum_analysis` 的舊 timeline 行為與現在相同、手機直式版面不溢出、JS 與 Python 樣式庫一致 |
| **CP4 真歌驗收** | CP2、CP3 之後，發版前 | 6 首真歌重新分析；使用者用 `tools/strum_label.py` 每段標 4–8 小節；`python tests/strum_eval.py <timeline> <strum_truth>` | 回歸組通過；高信心段落的樣式逐格正確率 ≥ 0.80；低信心段落都有退回預設；使用者主觀確認「照著畫面刷，跟原曲對得起來」；在首頁工作區從下載到播放整條流程走一遍 |

---

## 5. 依賴圖

```
hotfix/bar-regularize ──► CP0 ──► main
                                   │
                          core/strum-analysis ──► CP1 ──► main
                                   │
        ┌──────────────────────────┼───────────────────────────┬─────────────────────┐
        ▼                          ▼                           ▼                     ▼
 feat/strum-testbed        feat/strum-detect           feat/strum-pattern     feat/strum-ui
        │                          │                           │              （設計 → 實作）
        └────────────┬─────────────┴───────────────────────────┘                     │
                     ▼                                                               ▼
                    CP2                                                             CP3
                     └───────────────────────────────┬───────────────────────────────┘
                                                     ▼
                                                    CP4 ──► 發版
選做（CP1 之後隨時）：feat/chords-stems
選做（CP2 之後）：    feat/strum-ml
等決定（CP3 之後）：  feat/transpose-capo   ← 與 feat/strum-ui 共用 player.html / show.html，不可同時
```

可同時進行：hotfix 進行時，核心可以先寫 schema 文件與設計稿，但**核心分支要等 hotfix 合併後才從 main 分出**。核心合併後，testbed、detect、pattern、ui 四條同時做。`feat/chords-stems` 可以插在任何空檔。

---

## 6. 實作者設定

使用者指定：實作與檢查都用 **Opus 5.5、effort = xhigh**。

| 工作 | 實作者 | 檢查者 | 備註 |
|---|---|---|---|
| `hotfix/bar-regularize` | Opus 5.5 xhigh | Opus 5.5 xhigh（獨立的檢查 agent，只拿程式碼與 CP0 條件，不拿實作者的結論） | 請實作者先重現 2.1 的統計表再動手；原型 `repair.py` 只供參考，參數要重新驗證 |
| `core/strum-analysis` | Opus 5.5 xhigh | Opus 5.5 xhigh | schema 文件請先給使用者過目再寫程式，之後四條軌道都依賴它 |
| `feat/strum-testbed` | Opus 5.5 xhigh | Opus 5.5 xhigh | 音色方案要實測 6s 的分離結果後再定 |
| `feat/strum-detect` | Opus 5.5 xhigh | Opus 5.5 xhigh | 研究性質最高，容許多輪迭代；每輪都報 L1／L2 數字 |
| `feat/strum-pattern` | Opus 5.5 xhigh | Opus 5.5 xhigh | |
| `feat/strum-ui` | 設計稿：依 parallel-dev-orchestrator 流程的前端設計步驟；實作：Opus 5.5 xhigh | Opus 5.5 xhigh | 流程原本規定前端實作用 Opus 5.5 medium，這裡依使用者的指示改為 xhigh |
| 選做與後續軌道 | Opus 5.5 xhigh | Opus 5.5 xhigh | |

每條軌道用獨立的 worktree；整合者負責 `--no-ff` 合併、`CHANGELOG.md`／README／docs 的彙整，以及每個檢查節點的執行。

---

## 7. 需要使用者決定的問題

1. **「還原實際刷法」的產品定義。** 逐刷點完全還原在完整混音上做不到可靠；可靠的是「每段的代表刷法 + 信心值」，逐小節的實際刷點可以當進階檢視。
   **推薦**：預設顯示段落代表刷法，「實際刷點」做成可切換的模式並標示為實驗性。
2. **分離模型。** (a) 只用 `htdemucs_6s`（零新依賴，權重授權狀態與現在的 htdemucs 相同）；(b) 另外支援 BS-Roformer-SW（品質可能較好，但權重疑為 CC-BY-NC-SA 且來源是鏡像）。
   **推薦**：(a)。(b) 等 CP2 的數字顯示分離是瓶頸時再評估。
3. **是否保留 htdemucs 給人聲、另外加跑 6s**（多一次分離：GPU 約 +5–10 秒、CPU 約 +45 秒，多下載一個模型）。
   **推薦**：是。不要拿歌詞對齊的品質去冒險。
4. **是否投入 ML backend（`feat/strum-ml`）。** 需要向 Klangio 確認資料集與權重的授權，或自行用合成資料訓練。
   **推薦**：先做 DSP 版，CP2 的 GuitarSet／klangio 數字出來後再決定；同時現在就可以先寄信或開 issue 問授權（需要使用者出面，規劃者不會代為對外聯絡）。
5. **真歌驗收樣本。** 現有三首都是敬拜歌，吉他多半是鋪底或分解。
   **推薦**：請提供 3 首以上明確刷奏的歌（至少一首 16 分刷法、一首有切音），並願意每首花約 10 分鐘用標註工具標幾個小節。
6. **不規則小節的顯示。** 修復後仍殘留的少數不規則小節（真正的 2/4、延長記號）：(a) 照實顯示實際拍數並加標示；(b) 一律撐成 4 拍的格子。
   **推薦**：(a)。
7. **既有曲庫的處理。** 修好後要重新分析才會更新，手動改過的和弦會被蓋掉。
   **推薦**：hotfix 附一個「只重算小節、保留和弦編輯」的選項，並在首頁對舊分析結果顯示「建議重新分析」。
8. **移調／Capo 的方式 A 或 B，以及它和刷法 UI 的先後。**
   **推薦**：方式 A（Signalsmith Stretch，MIT，可與 0.5× 慢速並用、file:// 可用；需把函式庫與授權檔放進 repo）。順序上先做 `feat/strum-ui`、再做 `feat/transpose-capo`；如果移調對你更急，可以對調，但兩條不要同時做。
9. **分支命名。** `docs/development.md` 寫 `feature/*`，這次指定 `core/`、`feat/`、`hotfix/`。
   **推薦**：採用新命名並在核心分支更新文件。
10. **選做的和弦改良（`feat/chords-stems`）要不要排進這一輪。**
    **推薦**：排進去但不擋發版；它與刷法軌道檔案不重疊，成效用現有的參考解答就能量。
