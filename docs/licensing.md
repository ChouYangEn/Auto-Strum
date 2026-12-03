# 授權

> 回到 [README](../README.md#技術文件)

AutoStrum 以 **[PolyForm Noncommercial 1.0.0](../LICENSE.md)** 授權：原始碼公開，非商業用途可以免費使用、修改、分享；商業使用需另外取得作者授權。

```
Required Notice: Copyright 2026 ChouYangEn0401 (https://github.com/ChouYangEn0401/Auto-Strum)
```

> 這是「原始碼公開（source-available）」而不是 OSI 定義的「開源」：開源授權不能限制商業用途。

## 可以／不可以

| 情境 | 可以嗎 |
|---|---|
| 個人練琴、練唱、學習 | ✅ |
| 教會、團契、詩班、敬拜團隊在聚會中使用（條文明列 *religious observance* 與慈善組織） | ✅ |
| 學校、社團課程教學 | ✅ |
| 修改程式、把修改版分享給其他人（同樣限非商業用途） | ✅ 需附上授權條文或網址，以及上面那行 `Required Notice` |
| 把本工具或修改版拿去賣、做成收費服務／App、放進商業產品 | ❌ 需另外取得商業授權 |
| 公司內部營利用途 | ❌ 需另外取得商業授權 |

不確定算不算商業用途，就開 Issue 問。

## 商業授權

著作權人保留商業使用的權利（雙授權）。想商用請到
[GitHub Issues](https://github.com/ChouYangEn0401/Auto-Strum/issues) 開一個標題含「商業授權」的 Issue，作者會再私下聯絡。

## 別人修改的程式碼怎麼算

- 修改版的使用者仍然受 PolyForm Noncommercial 約束：不論改了多少，都不能商用。
- 送回本專案的貢獻依 [CONTRIBUTING.md](../CONTRIBUTING.md) 的條款處理：**貢獻者保留著作權，並授權作者可再授權（包含商業授權）**。
  這樣作者談商業授權時，不需要逐一取得每位貢獻者同意；貢獻者的名字保留在 git 歷史。
- `Required Notice` 的年份不必每年更新；要更新可寫成 `2026–2027`。

## 第三方套件

Python 套件由使用者自己 `pip install`，模型第一次執行時自動下載（授權見下方「語音模型」），本專案不轉散布；唯一放在 repo 內的第三方程式碼是下面「放在 repo 內」那一列。
主要依賴都是寬鬆授權，與本專案的非商業授權不衝突：

| 套件 | 授權 |
|---|---|
| demucs、faster-whisper、beat_this、pypinyin、ctranslate2 | MIT |
| whisperx、imageio-ffmpeg | BSD-2-Clause |
| PyTorch、soundfile、numpy、scipy | BSD |
| librosa | ISC |
| transformers、opencc-python-reimplemented | Apache-2.0 |
| yt-dlp | Unlicense |
| madmom（選用）的預訓練模型 | CC BY-NC-SA（同樣是非商業） |
| Chromaprint `fpcalc`（選用，使用者自行安裝，只以子行程呼叫） | MIT 程式碼；官方執行檔含 FFmpeg，整體 LGPL-2.1 |

**放在 repo 內**（隨本專案散布，附授權檔；不在 PolyForm 授權範圍內，以各自的授權為準）：

| 程式碼 | 授權 | 位置 | 用途 |
|---|---|---|---|
| [Signalsmith Stretch](https://github.com/Signalsmith-Audio/signalsmith-stretch) 1.3.2（npm `signalsmith-stretch`，Web Audio／WASM 版；內含 Signalsmith Linear 與 Emscripten 產生的載入程式，皆 MIT） | MIT | `vendor/signalsmith-stretch/`（`LICENSE.txt` 全文、`VERSION.txt` 來源與 sha256，檔案未修改） | 播放器與歌譜頁的音檔即時變調（[transpose-capo.md](transpose-capo.md)） |

再放第三方程式碼進 repo 時同樣要附授權檔與來源版本，且不可放入 GPL 等會要求整個專案改授權的程式碼。安裝包要帶 `vendor/` 整個資料夾。

## 語音模型

模型權重第一次用到時從 Hugging Face／torch hub 下載，本專案不轉散布，但用了哪個模型會影響「能不能商用」。為了保留商業授權的可能，
**歌詞對齊只用寬鬆授權（Apache-2.0、MIT、CC0、CC BY）的模型**；清單寫在 `autostrum/languages.py`（程式與文件同一份來源）。2026-12 查證：

| 用途 | 模型 | 授權 |
|---|---|---|
| 語音辨識（找每句大概位置，所有語言） | OpenAI Whisper large-v3（faster-whisper 轉換版 Systran/faster-whisper-large-v3） | MIT |
| 人聲偵測 | Silero VAD | MIT |
| 英文對齊 | torchaudio `WAV2VEC2_ASR_BASE_960H`（WhisperX 預設） | MIT |
| 中、日、西、法、德、義、葡、荷、俄、波蘭、匈牙利、芬蘭、希臘、阿拉伯、波斯文對齊 | `jonatasgrosman/wav2vec2-large-xlsr-53-*` | Apache-2.0 |
| 韓文 | `kresnik/wav2vec2-large-xlsr-korean` | Apache-2.0 |
| 烏克蘭、捷克、羅馬尼亞、挪威、印尼、他加祿文 | `Yehor/wav2vec2-xls-r-300m-uk-with-small-lm`、`comodoro/wav2vec2-xls-r-300m-cs-250`、`gigant/romanian-wav2vec2`、`NbAiLab/nb-wav2vec2-1b-bokmaal-v2`、`cahya/wav2vec2-large-xlsr-indonesian`、`Khalsuu/filipino-wav2vec2-l-xls-r-300m-official` | Apache-2.0 |
| 瑞典文 | `KBLab/wav2vec2-large-voxrex-swedish` | CC0-1.0 |
| 土耳其文 | `mpoyraz/wav2vec2-xls-r-300m-cv7-turkish` | CC BY 4.0（商用可，需標示出處：本表即標示） |

**刻意不用**（WhisperX 的預設，但授權不合）：

| 語言 | WhisperX 預設模型 | 原因 | AutoStrum 的做法 |
|---|---|---|---|
| 法、德、西、義 | torchaudio `VOXPOPULI_ASR_BASE_10K_*` | CC BY-NC 4.0（只限非商業） | 改用上表的 Apache-2.0 模型 |
| 越南文 | `nguyenvulebinh/wav2vec2-base-vi-vlsp2020` | CC BY-NC 4.0 | 不提供 |
| 丹麥文 | `saattrupdan/wav2vec2-xls-r-300m-ftspeech` | FTSpeech 限制性授權 | 不提供 |
| 希伯來、克羅埃西亞文 | `imvladikon/…-hebrew`、`classla/…-parlaspeech-hr` | 模型頁沒有授權 | 不提供 |
| 印地文 | `theainerd/Wav2Vec2-large-xlsr-hindi` | 授權資訊互相矛盾 | 不提供 |

Hugging Face 模型頁的授權是透過搜尋結果與模型頁摘要查到的（當時無法直接開啟模型頁）；之後要加語言，先在模型頁確認 `license` 欄位再加進 `languages.py`。
madmom（選用）的預訓練模型是 CC BY-NC-SA，同樣只限非商業：商業版請不要安裝 madmom。

## 歌曲辨識（找 YouTube 原曲）

匯入本機 mp3／mp4 後，AutoStrum 會試著在 YouTube 找原曲，讓使用者自己決定要不要改用 YouTube 版本。

- **不使用 Shazam**：Shazam／Apple 沒有給 Windows 或 Python 桌面程式用的公開 API（ShazamKit 只有 Apple 平台與 Android SDK，需要 Apple 開發者帳號）；
  非官方的 `shazamio` 是反向工程 Shazam 的私有 API（有違反服務條款的風險），而且它目前依賴的 `shazamio-core` 2.0.0 含 GPL-3.0 的程式碼，不能放進本專案。
- **預設做法**：用檔案的歌名／歌手標籤或檔名，透過 yt-dlp（Unlicense）做一次 YouTube 搜尋。只送出搜尋文字，不送出音檔。
- **選用：AcoustID 聲紋辨識**（預設關閉，`autostrum/identify.py`）
  - 啟用條件：環境變數 `AUTOSTRUM_ACOUSTID_KEY` 設成你在 acoustid.org 註冊的應用程式金鑰，並安裝 Chromaprint 的 `fpcalc`（放在 PATH 或用 `AUTOSTRUM_FPCALC` 指定）。本專案不內附金鑰，也不內附 `fpcalc`。
  - 送出去的是聲紋（fingerprint）與長度，不是音檔；查到的歌名再拿去 YouTube 搜尋。
  - **AcoustID 服務只限非商業使用免費**；取得 AutoStrum 商業授權的使用者要另外向 AcoustID（acoustid.biz）取得商用方案，或不要啟用。
  - AcoustID 公告 2027-01-01 起查詢需要「使用者金鑰」；目前程式還沒有這個欄位，屆時要更新（未啟用 AcoustID 的人不受影響）。
  - Chromaprint 本身是 MIT，但官方執行檔含 FFmpeg（整體視為 LGPL-2.1）；AutoStrum 只以獨立程式（子行程）呼叫，不連結、不散布。若日後要隨安裝包附上 `fpcalc`，需附 LGPL-2.1 條文與原始碼位置，且不可用以 FFTW3 或 GPL FFmpeg 編譯的版本。
  - 查到的歌名來自 MusicBrainz：核心資料是 CC0；AutoStrum 不使用它的標籤、類型等 CC BY-NC-SA 補充資料。
- 付費服務（AudD、ACRCloud）與需要自建資料庫的離線比對（Panako、Olaf 是 AGPL，不能用；dejavu、audfprint 是 MIT，但無法辨識任意歌曲）都沒有採用。

## 歌曲本身不在授權範圍內

本授權只涵蓋 AutoStrum 的程式碼與文件。用它處理的**歌曲、歌詞、和弦譜**仍屬原著作權人：

- 只下載、分析你有權使用的內容。
- 教會在聚會中投影或印發歌詞，通常需要 CCLI 等版權授權，請自行確認。
- 從 Chordify 等網站貼來的參考答案（`music_answer`、`*.reference.json`）不要提交到公開 repo；`.gitignore` 已排除 `music_answer` 與 `library/`。

---

*本文件是說明，不是法律意見；條文以 [LICENSE.md](../LICENSE.md) 為準。涉及金額的商業授權建議請律師審閱合約。*
