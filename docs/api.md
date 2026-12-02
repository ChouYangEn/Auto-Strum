# 本機伺服器 API（server.py）

> 回到 [README](../README.md#技術文件)

`server.py` 只用 Python 標準庫、只綁 127.0.0.1。啟動方式與使用說明見 [README 的「YouTube 下載」](../README.md#youtube-下載)。

請求規則：Host 必須是 loopback（127.0.0.1／localhost）；Origin 必須等於本伺服器（含埠）；POST 必須是 `Content-Type: application/json`，Content-Length ≤ 1 MB。安全設計與部署建議見 [security.md](security.md)。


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

## 匯出 API

| 端點 | 說明 |
|---|---|
| `GET /api/export/<slug>` | 可用格式的描述（分類、選項、預覽方式），驅動 `export.html` |
| `GET /api/export/<slug>/<fmt>[/preview[/file]]` | 直接產生的格式：下載或預覽 |
| `POST /api/export/<slug>/<fmt\|zip>` → `{"job"}` 或檔案 | 帶選項產生；耗時的格式與 ZIP 走背景工作 |
| `GET /api/jobs/<id>/file`、`POST /api/jobs/<id>/cancel` | 取回或取消背景工作的檔案 |
| `POST /api/song/<slug>/timeline {"timeline"}` | 換上修正過的 timeline.json：播放器的「存回曲庫」與匯出頁的上傳都用這個。先驗證（結構、長度，以及刷法／段落欄位要符合 [strum.md](strum.md) 的契約，例如 `strum_user` 只能是 `D U X B -` 組成的刷法；不合格回 400、曲庫不變）；第一次換時原分析結果備份為 `<slug>.timeline.orig.json`；未分析或分析中的歌回 409 |
| `POST /api/song/<slug>/timeline {"restore":true}` | 改回分析結果（匯出頁的「還原分析結果」） |
| `POST /api/song/<slug>/title` | 修改匯出用歌名 |

匯出架構與如何新增格式見 [export.md](export.md)。匯出 API 另有 409（格式目前不能用，例如缺元件）。

## 錯誤碼

錯誤只回一般性訊息，細節（traceback、絕對路徑）只寫在伺服器的終端機 log。

| 狀態碼 | 意義 |
|---|---|
| 400 | Content-Length 為負數／非數字／重複，或參數錯誤 |
| 403 | Host 或 Origin 不符 |
| 404 | 不存在，或不在靜態檔白名單內；完成超過 TTL 的 job |
| 411 | 缺少 Content-Length |
| 413 | 請求超過 1 MB |
| 415 | Content-Type 不是 `application/json` |
| 429 | 工作佇列已滿 |
| 501 | 不支援 Transfer-Encoding |
| 502 | 下載或外部工具失敗 |

## 靜態檔

只提供五個頁面（`index.html`、`player.html`、`show.html`、`download.html`、`export.html`）、`library/<slug>/<slug>.{mp3,timeline.json,lyrics.txt}` 與音檔變調元件的兩個檔（`vendor/signalsmith-stretch/SignalsmithStretch.mjs`、`LICENSE.txt`，完全比對、帶 `CSP_OTHER` 與 `nosniff`），其他路徑一律 404（包含原始碼、`.git`、`.venv`、`_work` 中間檔、`vendor/` 資料夾與 `VERSION.txt`）。頁面的 CSP 只對 `player.html`、`show.html` 多加 `'wasm-unsafe-eval'`（見 [security.md](security.md)）。

## 限制與參數

| 參數 | 預設 | 說明 |
|---|---|---|
| `--timeout` | 30 秒 | 連線逾時 |
| `--max-duration` | 900 秒 | 可下載的影片長度上限（`/api/info` 會先回報太長或直播） |
| `--max-filesize` | 100 MB | 下載檔案大小上限 |
| `--max-queue` | 8 | 等待中的工作上限，超過回 429 |
| `--max-downloads` | 2 | 同時下載數 |
| `--job-ttl` | 3600 秒 | 完成的 job 保留時間 |

YouTube 下載只使用 youtube extractor，拒絕直播與播放清單；同一支影片重複下載會沿用同一個 job。同時連線上限 64。

