# 產品邊界：KaraStrum 做什麼、不做什麼

> 回到 [README](../README.md#技術文件)

（2026-12 決定，見 [PROGRESS.md](../PROGRESS.md)「已決定」。）

## 一句話

**KaraStrum 只做「分析」和「樂手練習」；投影放映交給教會已經在用的放映軟體，KaraStrum 只負責把分析結果輸出成它們讀得懂的檔案。**

## 做

| 範圍 | 內容 |
|---|---|
| 分析 | YouTube 下載、歌詞整理、拍點／小節、和弦、逐字歌詞時間、刷法 |
| 樂手練習 | 播放器（逐字變色歌詞、和弦圖、跟著真實拍點的刷法、A-B 循環、慢速、移調／Capo）、歌譜總覽與列印 |
| 修正 | 在播放器改和弦，改完匯出或換回曲庫 |
| 匯出（給別的軟體用） | 樂譜：PDF、PNG、HTML、ChordPro、`.mst`；歌詞：OpenLyrics XML、純文字 TXT、PowerPoint PPTX（靜態）、SRT、LRC、ASS；音樂：MP3 原曲／伴奏／人聲、練唱用的字幕影片；`timeline.json`。見 [export.md](export.md) |
| 主旋律譜與鋼琴譜（實驗） | 從分析時分離的人聲推測主旋律，在匯出頁「樂譜」分頁輸出主旋律譜與簡易鋼琴譜（左手三種難度）的 PDF，「進階」裡另有 PNG、HTML、MusicXML（MuseScore 可開、可修改）與 MIDI；定位是**草稿**，不確定的音符是灰色。播放器不顯示五線譜。見 [melody.md](melody.md)、[export.md](export.md) |

## 不做

- 放映排程：歌單、節目流程、轉場、預告下一首。
- 動態背景、背景影片庫、多螢幕／舞台螢幕輸出、NDI、遠端遙控、聖經經文。
- 直接產出放映軟體的專有格式（ProPresenter `.pro`、EasyWorship、FreeShow `.show`）：規格不公開或需要逆向，維護風險高。
- 匯出頁不含任何放映功能；PPTX 是黑底（或白底）靜態文字頁，不做動態背景，方便貼進教會自己的簡報再套佈景。

## 已有的放映模式

`show.html` 的放映模式（大字、自動跟音檔換頁、觀眾視窗）**維持現狀、不再擴充**：它是預覽與救急用（例如臨時沒有放映電腦），不是要取代放映軟體。新的需求若屬於上面「不做」的範圍，請改成「輸出一種格式」來解決。

## 理由

- 教會多半已經有放映軟體（ProPresenter、EasyWorship、OpenLP、FreeShow，或 PowerPoint／Keynote）且同工熟悉；再做一套會和它們重疊、維護成本高，也很難做得比它們完整。
- 這些軟體都有匯入格式：OpenLyrics（OpenLP 原生、FreeShow 可匯入）、ChordPro（OpenLP／FreeShow）、空行分頁的純文字（ProPresenter、FreeShow）、PPTX（PowerPoint 派）。把 KaraStrum 的歌詞順序、段落、和弦輸出成這些格式，就能接上各教會的現有流程。
- 調查時沒有找到任何工具能「從音檔＋歌詞自動產生逐字時間並匯入放映軟體」：時間軸是 KaraStrum 的強項，以 LRC／SRT／ASS／`timeline.json` 等側車檔輸出即可，不必自己變成放映軟體。

調查依據（軟體、匯入格式對照、自動換頁、版權）：[docs/research/worship-presentation.md](research/worship-presentation.md)。

## 版權

匯出的歌詞、歌譜與音檔仍屬原著作權人。KaraStrum 不散布任何歌曲；使用者自備音檔與歌詞，在聚會中投影或印製請確認教會的 CCLI 等授權（匯出頁上也有同樣的提醒）。
