# AutoStrum — 卡拉OK字幕 + 吉他和弦自動偵測 + 跟著原曲刷的練習工具

給一個 mp3/wav 加上正確的歌詞文字檔，自動產出：

| 輸出 | 內容 |
|---|---|
| `song.timeline.json` | 小節（真實 downbeat 時間、每拍時間、區域 BPM）、和弦（半小節解析度）、逐字歌詞時間、段落 |
| `song.lrc` | 行級 + 增強格式逐字 `<mm:ss.xx>` |
| `song.ass` | `\kf` 卡拉OK字幕（兩行交替） |
| `song.mst` | Mustisheet 吉他譜草稿（ChordPro 寫法，和弦塞在對應字前） |
| `player.html` | 單檔播放器：逐字變色歌詞、和弦＋和弦圖、依真實拍點亮起的刷法動畫、改和弦後重新匯出 |

分析（階段 A，Python）與播放（階段 B，純前端）分離：分析一次，之後只要 `player.html` + mp3 + `timeline.json`。

---

## 安裝

需要 Python 3.10–3.13。**不需要 ffmpeg、不需要 C 編譯器。**

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate

# 1) 先裝 PyTorch（擇一）
#   NVIDIA GPU (CUDA 12.6)
pip install torch==2.8.0 torchaudio==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cu126
#   只有 CPU
pip install torch==2.8.0 torchaudio==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cpu

# 2) 其餘依賴
pip install -r requirements.txt
```

### 依賴一覽

| 套件 | 用途 |
|---|---|
| `whisperx==3.8.6`（含 faster-whisper、transformers） | ASR 找句子大致位置 + wav2vec2 對齊模型 |
| `demucs` | htdemucs 人聲分離 |
| `beat-this`（GitHub zip，pip 可裝） | beat / downbeat 偵測 |
| `librosa`, `soundfile`, `scipy`, `numpy` | 音訊、CQT、內建和弦辨識 |
| `opencc-python-reimplemented` | 繁→簡（對齊模型字典是簡體） |
| `pypinyin` | ASR 結果與歌詞的同音字比對 |

**選用 backend**（裝得起來就會自動優先使用，規格書的優先順序）：

| 步驟 | 優先順序 | 備註 |
|---|---|---|
| 節拍 | madmom → **beat_this** → librosa | madmom 只有原始碼套件，Windows 需 MSVC Build Tools：`pip install cython && pip install git+https://github.com/CPJKU/madmom` |
| 和弦 | Chordino(vamp) → madmom → autochord → **builtin** | Chordino 需 `pip install vamp` + 安裝 NNLS Chroma Vamp plugin；autochord 也依賴 vamp |

粗體是在「沒有編譯器的 Windows」上實際會跑的組合。`builtin` 是本專案內建的純 numpy 和弦辨識（Chordino 同款作法：CQT → 白化 → 諧波音符模板 NMF 近似採譜 → 低音/高音 chroma → 含 slash 和弦狀態的 Viterbi）。

---

## 使用

### 最快上手

1. 照上面「安裝」建好 `.venv`（只要一次）。
2. **雙擊 `start.bat`**：黑色視窗是伺服器記錄（別關，`Ctrl+C` 結束），瀏覽器會自動開 `http://127.0.0.1:8765/` 首頁。
3. 照首頁的「使用教學」做：**＋ 新增歌曲** → 工作區五個步驟（下載 → 歌詞〔可「從影片說明帶入」再「整理歌詞」〕→ 分析 → 選用：貼參考解答看準確率 → 開啟播放器／歌譜放映）。曲庫卡片可直接開播放器、歌譜／放映或回到工作區。

以下是命令列與各頁面的細節。

### 階段 A：分析

```bash
python analyze.py song.mp3 lyrics.txt
# 常用選項
#   --out-dir DIR          輸出位置（預設與音檔同資料夾）
#   --device cuda|cpu      預設自動
#   --title "歌名"
#   --strum D-DU-UDU --capo 0     寫進 .mst header 與 timeline
#   --no-chords            先不做和弦（最小可用版：A1→A2→A4）
#   --lang zh|en|ja        預設依歌詞自動判斷
#   --asr-model large-v3   用來找句子位置的 Whisper 模型（可改 medium 省時間）
#   --no-asr               不跑 ASR，直接整首 forced alignment
#   --min-confidence 0.25  行信心（0–1）低於此值 → 內插並標 uncertain
#   --beat-backend / --chord-backend   強制指定 backend
#   --force                忽略快取全部重算
```

中間產物在 `<out-dir>/<歌名>_work/`（`vocals.wav`、`no_vocals.wav`、各步驟 JSON 快取）。改了歌詞只會重跑對齊；改了程式碼，對應步驟的快取會自動失效。

`lyrics.txt`：每行一句（照實際演唱順序，重複的副歌要重複寫），可加段名行：

```
[Verse]
清晨的風吹過山岡
陽光灑在小路上
[Chorus]
一起唱這首歌
```

### 階段 B：播放器

直接用瀏覽器開 `player.html`（file:// 即可，不需伺服器），把 **mp3 + timeline.json 一起拖進去**（或用按鈕選）。所有處理都在瀏覽器內，不上傳。

- **歌詞**：當前行放大、逐字依時間做卡拉OK刷色、下一行預告；推估時間的字有虛線底線
- **和弦**：當前和弦（大字，可點擊修改）+ 和弦圖 + 下一個和弦與「N 拍後」倒數
- **刷法列**：一小節的 ↓↑ 箭頭（預設 `D-DU-UDU`，可選預設或自訂 `D U B X -`，一拍兩格）。
  正拍格用偵測到的 beat 時間，反拍格在兩個 beat 之間線性內插，游標也依真實拍點分段移動 —— 不是固定 BPM
- **控制**：播放/暫停、速度 0.5–1.0×（preservesPitch 不變調）、依段名的 A→B 循環、移調、Capo（只改顯示的和弦名與指型）、和弦提前提示 ms、畫面延遲補償（藍牙耳機用）
- **合成吉他**（預設關）：Web Audio Karplus-Strong，在每個刷點用原調和弦發聲
- **改和弦**：點大字和弦，或開「✎ 編輯和弦」後點小節。輸入 `G`（整小節）、`G D`（前後半小節）、`G . D .`（每拍）
- **匯出**：修正後的 `timeline.json`（永遠存原調）與 `.mst`（套用目前移調與 Capo）
- 快捷鍵：空白 播放/暫停、←/→ 5 秒、`[` `]` 上/下一小節；手機直式版面可用

---

## YouTube 下載

本機小工具：貼 YouTube 網址 → 下載成 mp3 → 貼歌詞按「分析」→ 直接在播放器開啟。

```bash
python server.py               # 只綁 127.0.0.1，預設埠 8765；--port 9000 可改
#   --open             自動開瀏覽器；埠上已經有 AutoStrum 在跑就只開瀏覽器（start.bat 用這個）
#   --library DIR      曲庫資料夾（預設 ./library）
# 瀏覽器開 http://127.0.0.1:8765/   （首頁：教學 + 曲庫 + 工作區；download.html 是舊的單頁版本）
```

1. 貼上單一影片網址（youtube.com / youtu.be / music.youtube.com；不下載播放清單），可先「預覽」標題、縮圖、長度，再按「下載 mp3」（有進度條）。
2. 下載完成後貼歌詞（格式同上面的 `lyrics.txt`），按「分析」：伺服器在背景執行 `analyze.py`，即時顯示 log。
3. 完成後按「在播放器開啟」→ `player.html?audio=…&timeline=…`，不用再拖檔案。

檔案放在 `library/<影片 id>/`（已加入 `.gitignore`）：`<id>.mp3`、`meta.json`（標題、網址、長度、上傳者、下載時間、影片說明）、`<id>.lyrics.txt`，分析輸出 `<id>.timeline.json / .lrc / .ass / .mst`，以及選用的 `<id>.reference.json`、`<id>.compare.json`。下方「曲庫」列出所有已下載的歌。

- 依賴：`yt-dlp` + `imageio-ffmpeg`（已列在 `requirements.txt`；後者內含 ffmpeg 執行檔，**不需另裝系統 ffmpeg**）。伺服器本身只用 Python 標準庫。
- 一律轉成 mp3（分析流程用 soundfile 讀 mp3，不需 ffmpeg；m4a/webm 讀不了）。
- YouTube 常改版，下載失敗時先 `pip install -U yt-dlp`。yt-dlp 建議安裝 JS runtime（deno）以取得完整格式；沒有也能下載音訊，只會顯示警告。需要登入／年齡限制／會員限定的影片無法下載。
- 請只下載你有權使用的內容。

API（只接受 127.0.0.1／localhost 的 Host 與 Origin，POST 必須是 `application/json`）：

| 端點 | 說明 |
|---|---|
| `POST /api/info {"url"}` | 影片標題、長度、縮圖、是否已在曲庫 |
| `POST /api/download {"url"}` → `{"job"}` | 下載成 mp3；`meta.json` 另存影片說明 `description` |
| `POST /api/analyze {"slug","lyrics"}` → `{"job"}` | 存 `<slug>.lyrics.txt` 並執行 `analyze.py` |
| `POST /api/lyrics/prepare {"slug","raw"}` → `{"job"}` | 從多語原文擷取中文歌詞、用語音辨識排成演唱順序（子行程執行 `tools/prepare_lyrics.py`，共用 `<slug>_work` 的人聲分離與 ASR 快取）；結果在 job 的 `result`，**不會自動存檔** |
| `POST /api/reference {"slug","raw"}` → `{"summary","chart"}` | 整理貼上的參考和弦（如 Chordify 和弦格 HTML），存 `<slug>.reference.json` |
| `GET /api/compare/<slug>` | 和參考解答比對（逐拍/根音/大小調/小節準確率、逐小節表），快取在 `<slug>.compare.json` |
| `GET /api/song/<slug>[?fetch=1]` | `meta.json` + 狀態旗標 + 歌詞；`?fetch=1` 時若舊下載沒有影片說明，會用 yt-dlp 補抓並存入 |
| `GET /api/jobs/<id>` | `{"status","progress","log","error","result"}` |
| `GET /api/library` | 曲庫清單（含 `has_lyrics`、`has_reference`、`accuracy`＝大小調層級逐拍正確率、`accuracy_exact`） |

分析與整理歌詞共用同一個 GPU 名額（一次一個，其餘排隊）。

## 歌譜檢視與放映（show.html）

同樣是單檔、離線可用（file:// 即可）。拖入 `song.timeline.json`（必要）與音檔（選用）；從 `server.py` 開啟時也可用 `show.html?timeline=<url>&audio=<url>`，並會出現 `/api/library` 曲庫清單（沒有伺服器時自動隱藏）。

- **歌譜總覽**：整首歌依段落排版，和弦標在**實際換和弦的那個字／詞上方**（與 `.mst` 匯出同一套規則：句中換和弦放在該字前、句首還在響的和弦放在第一個字、前奏／間奏／尾奏是只有和弦的行）。可移調、Capo（顯示指型）、字級、和弦開關、和弦圖、寬螢幕兩欄、列印（白底、段落不跨頁）。有音檔時點任一行即跳到該處播放。
- **放映模式**（`▶ 放映模式` 或 `P`）：16:9 大字、自動縮放填滿畫面；每頁 1 或 2 行＋下一行淡色預告、角落顯示段名；**樂團**（歌詞上方含和弦）／**會眾**（只有歌詞）；主題 黑（投影機）／深／淺；控制列閒置 2 秒自動隱藏、游標也隱藏。
  - **自動**：跟著音檔換頁（並可逐字變色）；此時 ←/→ 會跳到上一頁／下一頁的位置、空白鍵＝播放/暫停。
  - **手動**（現場沒有錄音時）：`→` `空白` `PageDown` 下一頁、`←` `PageUp` 上一頁（簡報筆送的就是 PageUp/PageDown）、`Home` `End`、`B`（或 `.`）黑幕、`1`–`9` 跳到第 N 段、`F` 全螢幕、`Esc` 離開。
  - **觀眾視窗**：開出第二個只有投影畫面的視窗（拖到投影機後按全螢幕或雙擊），由操作視窗用 BroadcastChannel／postMessage 同步頁數、主題、和弦開關、黑幕與逐字時間；操作者可在筆電上看歌譜或控制列。
- 測試：`python tests/show_e2e.py tests/data/test_song.wav tests/out/test_song.timeline.json`（歌譜文字逐行比對、和弦位置與 Python `build_mst` 逐字相同、移調/Capo、自動換頁、手動按鍵、黑幕、觀眾視窗同步、1920×1080 版面不溢出、列印 PDF、query 參數與曲庫清單）。

---

## 命令列工具（不開網頁也能用）

```bash
# 多語影片說明 → 依演唱順序排好的歌詞（會順便做人聲分離與語音辨識，結果快取給分析用）
python tools/prepare_lyrics.py library/<id>/<id>.mp3 description.txt -o library/<id>/<id>.lyrics.txt
# 參考解答（Chordify 和弦格 HTML 或 "| Bb | Cm7 F |" 小節文字）→ 乾淨的 JSON
python tools/answer_clean.py music_answer -o library/<id>/<id>.reference.json
# 分析結果 vs 參考解答：每拍正確率 + 逐小節對照
python tools/compare_reference.py library/<id>/<id>.timeline.json library/<id>/<id>.reference.json --rows 40
```

參考解答本身也是自動產生的（Chordify 約七到九成準），而且用字較簡單（不寫 sus、slash），所以主要看 **majmin**（根音＋大小調相同）；
exact 會因為 Cm7 / E♭、B♭ / B♭sus4 這類「差一個音」的寫法而偏低。實測《主我神》：majmin 87%、exact 53%、根音 88%。

---

## 運作方式

```
song.mp3 ─► A1 demucs htdemucs ─► vocals.wav ───────────────┐
                               └► no_vocals.wav (其餘三軌)    │
no_vocals ─► A2 beat_this / madmom DBN(3,4) ─► beats+downbeats ─► 小節（只用偵測到的 downbeat）
no_vocals ─► A3 和弦 backend ─► 和弦區段 ─► 每半小節取覆蓋最長 ─► 整小節相同則合併
vocals ───► A4 ① wav2vec2 CTC emission（WhisperX 對齊模型，整首一次）
              ② WhisperX ASR → 只拿來找位置：ASR 文字與歌詞做同音字感知的 DP 比對 → 每句時間窗
              ③ 整首「歌詞文字」做一次 CTC Viterbi forced alignment，每句限制在它的時間窗內
              ④ 信心低的句子移除後重新對齊，再用前後句時間線性內插，標 uncertain
              ⑤ 字尾時間依人聲能量延伸；句內連續刷色
          ─► timeline.json / .lrc / .ass / .mst，Krumhansl key-finding 估調
```

- 中文一字一 token、英文一詞一 token。標點、空白黏在相鄰 token 上，**輸出文字 100% 等於輸入**（測試會逐行比對）。
- 對齊模型字典是簡體：繁體字逐字轉簡體後對齊，輸出仍是原文；字典裡沒有的字用萬用字元對齊並標 uncertain。
- 信心值不用絕對機率（唱歌時普遍很低），而是「歌詞字在它的 CTC 尖峰附近，於所有字中的排名」：正確文字中位排名約 0–30，錯誤文字 100+。`confidence = 1/(1+rank/20)`。
- 另外修兩種 CTC 典型錯誤：疊字（輕輕、啦啦）擠在同一尖峰、句首/句尾單字被甩到很遠。

---

## 模型下載（第一次執行自動下載）

| 模型 | 大小 | 位置 |
|---|---|---|
| demucs htdemucs | 81 MB | `~/.cache/torch/hub` |
| beat_this final0 | ~80 MB | `~/.cache/torch/hub/checkpoints`（從 JKU 伺服器下載，可能很慢，實測首次約 8 分鐘） |
| faster-whisper large-v3 | 2.9 GB | `~/.cache/huggingface/hub` |
| wav2vec2-large-xlsr-53-chinese-zh-cn（中文對齊） | 1.2 GB | `~/.cache/huggingface/hub` |
| WAV2VEC2_ASR_BASE_960H（英文對齊） | 360 MB | `~/.cache/torch/hub` |
| silero VAD | 2 MB | `~/.cache/torch/hub` |

Windows 未開「開發人員模式」時，Hugging Face 第一次下載可能報 `WinError 1314`（無法建立 symlink）；程式會自動重試一次，檔案其實已經下載好。也可以開啟開發人員模式避免這個警告。

---

## 執行時間

實測：3 分 42 秒的歌（模型已下載、不含首次下載時間）。機器：RTX 4070 12 GB / 32 執行緒 CPU / Windows 11。

| 步驟 | GPU (CUDA) | CPU only |
|---|---|---|
| A1 人聲分離 htdemucs | 6 s | 44 s |
| A2 節拍 beat_this | 2 s | 4 s |
| A4 對齊（Whisper large-v3 ASR + wav2vec2 + CTC） | 18 s | 102 s |
| A3 和弦 builtin | 7 s | 7 s |
| **合計** | **≈ 33 s** | **≈ 2.6 分** |

- GPU 記憶體峰值約 6 GB（Whisper large-v3 float16）。顯卡較小可用 `--asr-model medium` 或 `small`；ASR 只用來找句子位置，模型小一點影響不大。
- CPU 上 Whisper 用 int8；最慢的是 A4。`--no-asr` 可省掉 ASR，但少了時間窗保護。
- 首次執行另需下載約 4.5 GB 模型。

---

## 測試與驗收

沒有附帶受版權保護的歌曲，所以 `tests/` 用合成歌曲做可量化的驗收（有精確的標準答案）：

```bash
python tests/make_test_song.py tests/data          # 中文：4/4、速度在 88–96 BPM 漂移、含半小節換和弦與 slash 和弦、TTS 逐字人聲
python tests/make_test_song.py tests/data en       # 英文版
python analyze.py tests/data/test_song.wav tests/data/test_song.lyrics.txt --out-dir tests/out
python tests/evaluate.py tests/out/test_song.timeline.json tests/data/test_song.truth.json tests/data/test_song.lyrics.txt
python tests/player_e2e.py tests/data/test_song.wav tests/out/test_song.timeline.json   # 需 pip install selenium + Chrome
python tests/home_e2e.py library        # 首頁/工作區（需要 library/test_song；在暫存副本上跑真的 server.py）
```

最近一次結果（`evaluate.py`；抽樣 = 隨機 20 字）：

| 測試 | 小節線誤差 (max) | 歌詞起點 < 120 ms | 抽 20 字 | 文字 = 輸入 | 和弦（含品質+低音 / 根音+大小調） |
|---|---|---|---|---|---|
| 中文 55 s | 23 ms ✅ | 52/53 (98%)，平均 24 ms | 20/20 ✅ | ✅ | 78% / 83% |
| 英文 55 s | 23 ms ✅ | 47/47 (100%)，平均 37 ms | 20/20 ✅ | ✅ | 78% / 87% |
| 中文 3:42 (GPU) | 28 ms ✅ | 208/212 (98%)，平均 30 ms | 19/20 | ✅ | 80% / 85% |
| 中文 3:42 (CPU) | 28 ms ✅ | 206/212 (97%)，平均 40 ms | 20/20 ✅ | ✅ | — |

超過 120 ms 的少數字集中在「有你就不害怕」句尾：合成 TTS 的「怕」在對齊模型裡完全沒有反應（該處只輸出空白），屬於測試音源的問題；真歌請另外抽樣。
`player_e2e.py` 在中英文 timeline 上 23 項全過（刷點在拍點 ±5 ms 內亮起、逐字刷色、移調/Capo、改和弦、.mst 匯出與 Python 版逐字相同、A-B 循環、0.5× 播放、合成吉他、手機版面）。

**用真歌驗收**：照 `tests/evaluate.py` 開頭說明手寫一份 `truth.json`（downbeats + 抽 20 個字的起始時間），即可用同一支程式量測。

---

## 已知限制

- 合成測試的人聲是逐字 TTS，比真人演唱「乾淨」；真實歌曲（混響、和聲、拖拍）的對齊誤差會比上表大，請以真歌再抽樣驗證。`uncertain` 標記與播放器內的虛線底線就是為此設計。
- 和弦辨識有錯是預期的（合成測試約 8 成），最常見是大小三和弦、slash 低音判斷；請在播放器內修正後匯出。
- madmom / Chordino 需要編譯器或外部 plugin，未裝時自動改用 beat_this / builtin。
- 非 4/4、3/4 的拍號（如 6/8）會依偵測結果分組，但刷法預設是為 4/4、3/4 設計。

---

## 版本控制

**分支模型**

- `main`：永遠可用的版本，只透過 merge 前進，不 rebase、不改寫已發佈的歷史。
- `feature/*`：每個功能一條分支（例如 `feature/youtube-download`、`feature/show-page`），從 `main` 分出。
- 合併一律用 `git merge --no-ff feature/xxx`，保留 merge commit，讓每個功能在歷史上是一個完整的區塊。

**版本號**

- 唯一來源：`autostrum/__init__.py` 的 `__version__`（[語意化版本](https://semver.org/lang/zh-TW/)）。
- 每次變更記在 [`CHANGELOG.md`](CHANGELOG.md) 的 `[Unreleased]`；發版時改成 `[X.Y.Z] - 日期`。
- 發版 commit 打 annotated tag：`git tag -a vX.Y.Z -m "AutoStrum vX.Y.Z"`。

**不進版控的東西**（見 `.gitignore`）：`.venv/`、分析中間檔 `*_work/`、下載的歌曲與分析結果 `library/`、
所有 mp3/m4a 等音檔、測試輸出 `tests/out*/`。測試用 wav **不提交**，一律由 `tests/make_test_song.py` 重新產生
（`tests/data/` 只提交歌詞與標準答案 `*.truth.json`）。換行由 `.gitattributes` 固定為 LF，不受各機器 `core.autocrlf` 影響。

**打 tag 前的檢查**（同「測試與驗收」一節）：

```bash
python tests/make_test_song.py tests/data
python tests/make_test_song.py tests/data en
python analyze.py tests/data/test_song.wav tests/data/test_song.lyrics.txt --out-dir tests/out
python analyze.py tests/data/test_song_en.wav tests/data/test_song_en.lyrics.txt --out-dir tests/out_en
python tests/evaluate.py tests/out/test_song.timeline.json tests/data/test_song.truth.json tests/data/test_song.lyrics.txt
python tests/evaluate.py tests/out_en/test_song_en.timeline.json tests/data/test_song_en.truth.json tests/data/test_song_en.lyrics.txt
python tests/player_e2e.py tests/data/test_song.wav tests/out/test_song.timeline.json        # 需 selenium + Chrome
python tests/player_e2e.py tests/data/test_song_en.wav tests/out_en/test_song_en.timeline.json
```

小節線誤差、歌詞起點、文字 = 輸入都要維持上表水準，`player_e2e.py` 全數通過，才更新 `__version__` / CHANGELOG 並打 tag。
