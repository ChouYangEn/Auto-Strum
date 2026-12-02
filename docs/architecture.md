# 架構與運作方式

> 回到 [README](../README.md#技術文件)

## 有沒有用到雲端 AI／token？

**沒有。** 整條分析流程都在本機執行，不呼叫任何雲端 AI API（Claude、OpenAI、Gemini 等），不需要 API key，也不會產生用量費用。

| 步驟 | 用的東西 | 在哪裡跑 |
|---|---|---|
| A1 人聲分離 | Demucs htdemucs（PyTorch 模型） | 本機 GPU / CPU |
| A2 節拍 | beat_this（PyTorch 模型）；選用 madmom | 本機 |
| A3 和弦 | 內建 `builtin`（純 numpy 訊號處理 + Viterbi，不是神經網路）；選用 Chordino / madmom / autochord | 本機 |
| A4 歌詞對齊 | WhisperX（faster-whisper ASR）+ wav2vec2 CTC 對齊模型 | 本機 |
| 播放器／歌譜 | 純前端 JavaScript | 瀏覽器內，不上傳 |

會連網的只有：

- **第一次執行**從 Hugging Face / torch hub / JKU 伺服器下載模型權重（見下方「模型下載」），之後可離線。
- **YouTube 下載**（`server.py` 透過 yt-dlp）。
- `pip install` 安裝套件時。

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

- A5 刷法分析（`--strum-analysis`）：htdemucs_6s 分出吉他軌 → 吉他存在度 → 逐小節刷點 → 段落代表刷法，詳見 [strum.md](strum.md)。
- 拍點整理（`beats.py` `fit_beats`）：beat_this 的原始拍點常漏拍、重複、跳兩倍速；以動態規劃同時決定保留哪些偵測、兩點間補幾拍、每拍在小節中的位置。
  仍無法歸入拍號的小節標 `irregular: true`，補出的拍列在 `beats_est`。
- 中文一字一 token、英文一詞一 token。標點、空白黏在相鄰 token 上，**輸出文字 100% 等於輸入**（測試會逐行比對）。
- 對齊模型字典是簡體：繁體字逐字轉簡體後對齊，輸出仍是原文；字典裡沒有的字用萬用字元對齊並標 uncertain。
- 信心值不用絕對機率（唱歌時普遍很低），而是「歌詞字在它的 CTC 尖峰附近，於所有字中的排名」：正確文字中位排名約 0–30，錯誤文字 100+。`confidence = 1/(1+rank/20)`。
- 另外修兩種 CTC 典型錯誤：疊字（輕輕、啦啦）擠在同一尖峰、句首/句尾單字被甩到很遠。

---

### 依賴一覽

| 套件 | 用途 |
|---|---|
| `whisperx==3.8.6`（含 faster-whisper、transformers） | ASR 找句子大致位置 + wav2vec2 對齊模型 |
| `demucs` | htdemucs 人聲分離 |
| `beat-this==1.1.0`（PyPI） | beat / downbeat 偵測 |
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

要完全重現的安裝（例如打包）請用 `requirements.lock.txt`：記錄實際驗證過的每個套件版本（Windows 11 + Python 3.11）。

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

中文／日文對齊模型只會下載一份權重（`pytorch_model.bin`）。舊版會在背景另外抓一份從不使用的 `model.safetensors`（中文多 1.2 GB）；已經下載過的人可以刪掉 `~/.cache/huggingface/hub/models--jonatasgrosman--wav2vec2-large-xlsr-53-chinese-zh-cn/` 底下 `snapshots/*/model.safetensors` 與 `refs/refs/pr/5` 省空間。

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
