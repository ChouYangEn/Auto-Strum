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

Python 套件由使用者自己 `pip install`，模型第一次執行時自動下載，本專案不轉散布；唯一放在 repo 內的第三方程式碼是下面「放在 repo 內」那一列。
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

**放在 repo 內**（隨本專案散布，附授權檔；不在 PolyForm 授權範圍內，以各自的授權為準）：

| 程式碼 | 授權 | 位置 | 用途 |
|---|---|---|---|
| [Signalsmith Stretch](https://github.com/Signalsmith-Audio/signalsmith-stretch) 1.3.2（npm `signalsmith-stretch`，Web Audio／WASM 版；內含 Signalsmith Linear 與 Emscripten 產生的載入程式，皆 MIT） | MIT | `vendor/signalsmith-stretch/`（`LICENSE.txt` 全文、`VERSION.txt` 來源與 sha256，檔案未修改） | 播放器與歌譜頁的音檔即時變調（[transpose-capo.md](transpose-capo.md)） |

再放第三方程式碼進 repo 時同樣要附授權檔與來源版本，且不可放入 GPL 等會要求整個專案改授權的程式碼。安裝包要帶 `vendor/` 整個資料夾。

## 歌曲本身不在授權範圍內

本授權只涵蓋 AutoStrum 的程式碼與文件。用它處理的**歌曲、歌詞、和弦譜**仍屬原著作權人：

- 只下載、分析你有權使用的內容。
- 教會在聚會中投影或印發歌詞，通常需要 CCLI 等版權授權，請自行確認。
- 從 Chordify 等網站貼來的參考答案（`music_answer`、`*.reference.json`）不要提交到公開 repo；`.gitignore` 已排除 `music_answer` 與 `library/`。

---

*本文件是說明，不是法律意見；條文以 [LICENSE.md](../LICENSE.md) 為準。涉及金額的商業授權建議請律師審閱合約。*
