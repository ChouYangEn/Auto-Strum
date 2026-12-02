# 本機伺服器 API（server.py）

> 回到 [README](../README.md#技術文件)

`server.py` 只用 Python 標準庫、只綁 127.0.0.1。啟動方式與使用說明見 [README 的「YouTube 下載」](../README.md#youtube-下載)。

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
