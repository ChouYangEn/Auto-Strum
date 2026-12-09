# 匯出架構（export.html + autostrum/exporters/）

> 回到 [README](../README.md#技術文件)　產品邊界見 [scope.md](scope.md)

匯出頁 `export.html` 是**通用渲染器**：它把 `GET /api/export/<slug>` 回傳的格式描述畫成分頁、格式清單與選項，
自己不知道有哪些格式。每種格式是 `autostrum/exporters/` 裡的一個 `Exporter`；**新增格式＝新增一個模組**，
`server.py` 與 `export.html` 都不用改。所有檔案都依目前的 `timeline.json` 與選項**即時產生**（分析時寫在歌曲資料夾的
`.lrc`／`.ass`／`.mst` 不再拿來下載）。

```
export.html ──GET /api/export/<slug>──────────────► describe(song)：歌曲、分頁、格式、選項 schema、常用組合
            ──GET /api/export/<slug>/<fmt>/preview──► make_preview()：text / iframe / audio / image / slides / none
            ──GET /api/export/<slug>/<fmt>?選項────► produce()：直接下載（direct 格式）
            ──POST /api/export/<slug>/<fmt>─────────► job → export_to_file()：背景產生（job 格式，依選項快取）
            ──POST /api/export/<slug>/zip───────────► job → export_zip()：打包清單
            ──GET /api/jobs/<id>[/file]、POST /api/jobs/<id>/cancel
server.py：只做 HTTP 分派、安全檢查與 job；其餘都在 autostrum/exporters/
```

| 檔案 | 內容 |
|---|---|
| `autostrum/paths.py` | 資料夾：曲庫（開發 `./library`；安裝版 `文件\AutoStrum\library`）、`%LOCALAPPDATA%\AutoStrum`（env、models、logs、settings.json）、每首歌的 `<slug>_work/`、`<slug>_export/` |
| `autostrum/sheet.py` | 和弦名稱解析與移調（`player.html`／`show.html` 的 JS 逐行移植）、`Voicing`（移調＋Capo＋指型／實際音）、`place_chords`（和弦放在哪個字，`build_mst` 的規則）、歌詞行與段落 `lyric_blocks` |
| `autostrum/export.py` | `build_mst`／`build_lrc`／`build_ass`（字串）與 `write_*`（analyze.py 用）；`build_mst` 用 `place_chords` 放和弦、`sheet.mst_header`／`mst_body` 寫成 MuSheefect `.mst` v2（見下方「.mst 格式」） |
| `autostrum/mst_import.py` | `.mst` 匯入：`parse_mst(text)` → 與 `reference.clean_reference` 相同的逐拍和弦＋歌詞、段落順序、速度、Capo；`clean_reference` 認得 `.mst` 就轉給它 |
| `autostrum/exporters/__init__.py` | 對外介面（下面的名稱都從這裡 import） |
| `autostrum/exporters/_base.py` | `Option`、`Exporter`、`Song`、`ExportContext`、錯誤類別、登錄與自動掃描 |
| `autostrum/exporters/_service.py` | `describe`、選項驗證、檔名、`produce`／`make_preview`、job 快取、ZIP、常用組合、上傳 timeline 驗證 |
| `autostrum/exporters/basic.py` | 核心格式：`.mst`、MP3 原曲、純文字 TXT、LRC、ASS、`timeline.json` |
| `autostrum/exporters/sheet.py`、`_sheet_html.py` | 樂譜 `html`（自含單檔）／`pdf`／`png`（一張長圖）／`chordpro`；選項：調、Capo、指型／實際音（預設指型）、字級、欄數、紙張、和弦、和弦圖、段落名、頁尾文字 |
| `autostrum/headless.py` | 找系統 Edge／Chrome、headless 列印 PDF 與擷取 PNG（暫存 profile；取消與逾時以 PID 結束行程樹）。`AUTOSTRUM_BROWSER` 可指定瀏覽器（`none`＝當作沒有，測試用）；沒有瀏覽器時 PDF／PNG 仍可預覽，`fallback` 指向可直接 Ctrl+P 的 HTML |
| `autostrum/exporters/lyrics.py` | `openlyrics`（`with_chords=none\|openlp\|standard`：openlp＝`<chord name/>` 標 0.8，OpenLP 只讀這種；standard＝0.9 的 root/structure/bass；預設不含和弦，FreeShow 不解析和弦）、`srt`（`split=line\|phrase`、`hold`） |
| `autostrum/exporters/pptx.py` | PowerPoint：16:9、`per_page` 1–4（預設 2）、`font_size`（0＝自動）、`theme=black\|white`、`title_slide`、`labels=none\|corner\|slide`、`blank`、`footer`；微軟正黑體、純靜態 |
| `autostrum/exporters/_ffmpeg.py` | ffmpeg 執行檔（imageio-ffmpeg）、編碼器偵測（沒有 libx264 改用 h264_mf）、`probe`、`run_ffmpeg`（-progress 進度） |
| `autostrum/exporters/media.py` | `mp3_stems`（伴奏／人聲，選項 `content=instrumental\|vocals`，缺哪一軌就停用那個值）、`mp4` 字幕影片（`size=1080\|720`、`bg=dark\|black\|light`、`audio=original\|instrumental`；預覽圖在 `<slug>_export/preview/`，保留最新 12 張） |
| `autostrum/exporters/youtube_video.py` | `mp4_video` 原影片（`quality=720\|1080`，不放進 ZIP）；沿用 server 的 yt-dlp 安全設定與 LIMITS，只下載 meta.json 記錄的影片 id |

## 新增一種格式

在 `autostrum/exporters/` 新增模組（檔名不以 `_` 開頭），定義 `EXPORTERS`：

```python
from autostrum.exporters import Exporter, Option, chord_timeline, key_options, place_chords

def _build(song, opts, ctx):              # -> str（以 UTF-8 寫出）| bytes | Path
    tl = chord_timeline(song, opts)       # 使用者改過的歌名 + 移調／Capo 已套用
    sheet = place_chords(tl)              # 和弦位置與 .mst 相同
    ...
    return text

EXPORTERS = [
    Exporter(id="chordpro", group="sheet", label="ChordPro", ext="cho", kind="歌譜",
             desc="給 OpenLP／FreeShow", needs=("timeline",), options=key_options(), build=_build),
]
```

- 模組在第一次用到時自動載入；載入失敗只會停用那個模組（伺服器記錄有 traceback，`describe()` 的 `broken` 列出模組名）。
- 重的套件（python-pptx、Pillow…）**在 build 函式裡才 import**，並在 `requires=("pptx",)` 宣告：沒裝時格式顯示「需要安裝元件」與安裝指令，不會讓伺服器啟動失敗。
- 共用檔（`server.py`、`export.html`、`_base.py`、`_service.py`）不需要改；測試請在 `tests/export_test.py`、`tests/export_e2e.py` 檔尾各加一個函式與一行註冊（`SECTIONS`／`TRACKS`）。

### `Exporter` 欄位

| 欄位 | 說明 |
|---|---|
| `id` | `[a-z0-9][a-z0-9_-]{0,31}`，全域唯一；`zip`、`preview`、`file`、`result` 保留 |
| `group` | `sheet`（樂譜）／`media`（音樂／影片）／`lyrics`（歌詞） |
| `label`、`desc` | 清單上的名稱與一句「給哪個軟體用」 |
| `ext`、`kind`、`mime` | 副檔名、檔名裡的類型字（`<歌名> - <kind>.<ext>`）、MIME（預設依副檔名） |
| `build(song, opts, ctx)` | 產生檔案：`str`／`bytes`／`Path`（`ctx.temp()` 產生的暫存檔，或既有檔案如曲庫 mp3） |
| `mode` | `direct`：請求當下產生（1 秒內）；`job`：背景工作、有進度、可取消，結果依選項快取在 `<slug>_export/` |
| `preview`、`make_preview` | 預覽型別；`make_preview(song, opts, ctx)` 回傳下表的 dict（沒給時 `text` 型別直接用 build 的結果） |
| `options` | `Option` 清單，或 `options(song)` 依歌曲產生（例如某個選項值沒有分軌時停用） |
| `needs` | `timeline`（已分析）、`lyrics`（有歌詞：timeline 或 lyrics.txt）、`audio` |
| `requires`、`install` | 需要的模組與自訂安裝提示 |
| `check(song)` | 其他可用性檢查；回傳原因字串（或 `{"kind","reason","install"}`）表示不可用 |
| `info(song, opts)` | 預覽標題列的一句話（例如「共 2 頁」）；預設：有調／Capo 選項時顯示「Key G · Capo 2（指型 F）」 |
| `filename(song, opts)` | 自訂檔名（不含副檔名）；預設 `<歌名> - <kind>[ (<調>[, Capo n])]`，有 `transpose` 選項才加調 |
| `fallback(song, opts)` | 下載鈕下方的替代連結 `{"label","url","note"}`（同源路徑），例如 PDF 失敗時「改用瀏覽器列印」 |
| `order`、`advanced`、`zip` | 清單順序；收在「進階」；能否放進 ZIP |
| `version` | 同樣選項的輸出改變時加一（讓舊快取失效） |

### `Option`（選項 schema）

| `type` | 值 | 頁面上 |
|---|---|---|
| `bool` | `true`／`false`（查詢字串 `1`／`0`） | 勾選框 |
| `choice` | `choices=[(值, 標籤), …]` 或 `{"value","label","disabled": 原因}` | ≤ 4 個：分段按鈕；更多：下拉 |
| `int` | `min`／`max`（可配 `choices` 當標籤） | 數字框 |
| `text` | 字串，`maxlen`，控制字元會被移除 | 文字框 |
| `transpose` | −11…11 半音 | 下拉，標出移調後的調（「G（原調）」） |
| `capo` | 0…11 | 下拉，標出指型（「2 → 指型 F」）；上限 11 是因為頁面算出的 Capo（音檔 Key − 指型）可到 11 |

其他欄位：`section`（頁面上的小標題，如「調與 Capo」「版面」）、`help`、`when`（`{"id":"capo","ne":0}`／`"eq"`／`"in"`：條件成立才顯示）、`persist`（瀏覽器記住上次的值；調與 Capo 為 `False`，每首歌重設）。

從播放器／歌譜頁帶設定過來：`export.html?slug=…&transpose=-3&capo=2&chords=shape`（兩頁的 `exportQuery()` 產生；預設值時省略）。匯出頁把這三個值套到每個有該選項的格式，先經 `validVal()` 檢查，不合格就忽略；只用於這次開啟，不寫入 localStorage。匯出的 MP3／MP4 音軌不會變調（見 [transpose-capo.md](transpose-capo.md)）。

### 入口與「存回曲庫」

- `player.html`、`show.html` 的標題列有「匯出」：只在從曲庫開啟的歌（`?timeline=/library/<slug>/<slug>.timeline.json`，由伺服器提供）出現，連到 `export.html?slug=<slug>` 並帶上 `exportQuery()`；拖檔或 file:// 開啟時隱藏。匯出頁的樂譜分頁預設是 **PDF**（`.mst` 排在最後）。
- 播放器的「存回曲庫」（和弦譜標題列，同樣只在曲庫的歌出現）：改過和弦、原調或段落刷法（`sections[i].strum_user`）後可按，送 `POST /api/song/<slug>/timeline`（與匯出頁上傳同一個端點與驗證）。第一次存時原分析結果備份成 `<slug>.timeline.orig.json`，之後再存只換 `timeline.json`；匯出頁顯示「修正過的版本」並可「還原分析結果」；重新分析會刪掉備份。存回後匯出頁、歌譜頁（重新整理或從播放器前往）讀到的都是修正版，所以刷法覆寫也會出現在歌譜頁。
- 有沒存回的修改時離開：標題列的連結先問「存回並前往／不存，直接前往／取消」；其他離開方式（關分頁、重新整理）由瀏覽器的離開提示攔下。存回失敗（例如伺服器拒絕）會說明原因，修改保留在頁面上。
- file:// 或拖檔開啟時維持原本的流程：「匯出 timeline.json」下載後，再到匯出頁「改用修正過的 timeline.json…」上傳。

共用選項：`key_options()` → `transpose`、`capo`、`chords`（`shape` 指型／`actual` 實際音，預設指型），所有和弦格式一律用這三個參數名稱；`footer_option()` → 頁尾版權文字（預設空白）。`chord_timeline(song, opts)` 依這三個選項回傳已轉好的 timeline：沒有移調也沒有 Capo 時就是原本的 timeline（所以預設輸出與分析結果完全相同）；有 Capo 且寫指型時，`key` 改成指型的調、`capo` 寫入格數。和弦名稱與頁面顯示一致（`transpose_chord` 是 JS 的移植，e2e 對 12 個調逐一比對）。

### 預覽（`make_preview` 回傳）

| `type` | 其他欄位 | 頁面 |
|---|---|---|
| `text` | `text` | 等寬文字框（超過 20 萬字截斷） |
| `iframe` | `html`：**靜態**頁面 | `<iframe sandbox srcdoc>`（不能執行 script） |
| `audio`／`image` | `path`（持久的檔案，例如快取裡的，**不是** `ctx.temp()`）、`mime` | 伺服器轉成 `…/preview/file?<同樣選項>` 網址（支援 Range） |
| `slides` | `slides=[{"label","lines":[…]}]`、`theme`（`black`／`white`）、`total` | 16:9 縮圖格（示意） |
| `none` | `text`（可選的說明） | 說明文字 |

### `ExportContext`（job 格式用）

`ctx.progress(0.4, "產生 PDF …")`、`ctx.log(line)`、`ctx.check()`（使用者按了取消就丟 `ExportCancelled`）、
`ctx.temp(".pdf")`（歌曲匯出資料夾裡的暫存路徑；成功時被搬成快取，失敗／取消時自動刪除）、
`ctx.run([exe, args…], timeout=…)`（不經 shell；取消或逾時會結束整個行程樹）。
使用者看得到的錯誤請丟 `ExportError("一句話原因")`；其他例外只顯示一般性訊息，細節寫在伺服器記錄。

### `Song`

`song.slug`、`song.title`（使用者改過的歌名，否則影片標題）、`song.timeline()`（未分析為 `None`）、`song.export_timeline()`
（標題已換成使用者的歌名）、`song.lyric_lines()`（演唱順序的歌詞行；未分析時讀 lyrics.txt）、`song.key`、`song.audio_path`、
`song.stem("vocals"／"no_vocals")`（分析留下的分軌，沒有時 `None`）、`song.work_dir`、`song.cache_dir`、`song.meta`。

## HTTP API

| 端點 | 說明 |
|---|---|
| `GET /api/export/<slug>` | `{"song","groups","formats","presets","broken","zip_max"}`；`formats[]`：`id, group, group_label, label, desc, kind, ext, mode, preview, advanced, zip, available, reason, reason_kind (analysis/lyrics/audio/component/other), install, options[], filename` |
| `GET /api/export/<slug>/<fmt>?<選項>` | direct 格式：檔案（`Content-Disposition: attachment`，RFC 5987 中文檔名）；job 格式回 400 |
| `GET /api/export/<slug>/<fmt>/preview?<選項>` | 預覽 JSON：`format, type, filename, info` + 上表欄位（+ `fallback`） |
| `GET /api/export/<slug>/<fmt>/preview/file?<選項>` | 音訊／圖片預覽檔（inline，支援 Range） |
| `POST /api/export/<slug>/<fmt>` `{"options":{…}}` | job 格式 → `{"job"}`；同一首歌、同格式、同選項正在跑時回同一個 job |
| `POST /api/export/<slug>/zip` `{"items":[{"format","options"}…]}` | ZIP（最多 20 個，重複的只放一次）→ `{"job"}` |
| `GET /api/jobs/<id>` | `status`：queued／running／done／error／cancelled；完成時 `result = {"url","filename","size"}` |
| `GET /api/jobs/<id>/file` | 完成的檔案（job 保留時間內；快取被清掉時 404，重新產生即可） |
| `POST /api/jobs/<id>/cancel` | 取消匯出工作（只限匯出） |
| `POST /api/song/<slug>/timeline` `{"timeline":{…}}` | 換上修正過的 timeline.json（播放器的「存回曲庫」或匯出頁上傳播放器匯出的檔）：缺欄位回 400 且曲庫不變；長度和這首歌差太多也拒絕；刷法與段落欄位不符合 [strum.md](strum.md) 的契約（例如 `strum_user` 不是 `D U X B -` 組成的刷法、`source` 不是已知值、數值欄位是字串）也拒絕（`server.strum_problems()`）；第一次換時原分析結果備份為 `<slug>.timeline.orig.json`；之後重新分析會刪掉備份 |
| `POST /api/song/<slug>/timeline` `{"restore":true}` | 改回分析結果 |
| `POST /api/song/<slug>/title` `{"title"}` | 匯出用歌名，存在 `meta.json` 的 `display_title`（不覆蓋原始 `title`）；空字串＝改回影片標題 |

錯誤：slug 不合法、未知格式、未知參數、值不在 schema 內、參數重複 → **400**；歌曲不存在 → 404；格式目前不能用（未分析、缺元件…）→ **409** 附原因；產生失敗 → 500（`ExportError` 的訊息，否則一般性訊息）。
安全：匯出的 GET 也要求 Host 為本機、Origin（若有）等於本伺服器、`Sec-Fetch-Site` 為 same-origin／none（別的網站不能嵌入或觸發）→ 否則 **403**；POST 規則同其他 API（`application/json`、≤ 1 MB，上傳 timeline ≤ 8 MB）。下載與預覽都帶 `nosniff` 與鎖死的 CSP（`default-src 'none'`），HTML 預覽在頁面裡以 sandbox iframe 顯示。快取（`<slug>_export/`）與備份（`.timeline.orig.json`）不在靜態檔白名單內。

## 快取與檔案位置

- job 格式的結果放在 `<library>/<slug>/<slug>_export/`，檔名含「格式＋選項＋音檔／timeline／歌詞的修改時間＋歌名」的雜湊：任何輸入改變就會重新產生；每首歌保留最新 24 個檔，可整個資料夾刪除。
- 曲庫位置見 `autostrum/paths.py` 開頭的說明（`AUTOSTRUM_MODE=installed`、`AUTOSTRUM_LIBRARY`、`AUTOSTRUM_DATA`、`AUTOSTRUM_LOCAL`、`server.py --library`）。

## .mst 格式（與 MuSheefect 雙向交換）

`.mst` 是姊妹專案 MuSheefect 的譜面格式（規格在該專案的 `docs/MST-SPEC.md`）。AutoStrum 寫 **v2**，讀 v1 與 v2。

### 匯出（`build_mst`；`player.html` 的 `buildMst`、`show.html` 的 `sheetMst`／`buildMst` 是逐行移植，e2e 比對逐字相同）

```
mst: 2
title: 神的孩子啊
key: C
time: 4/4
tempo: 81
capo: 0
strum: D-DU-UDU
swing: 0.56

[Intro @strum=D-D-D-D-]
| [F] | [C/E] | [C/E] [G7] |

[Verse 1]
[C]神的孩子啊 神的[G/B]孩子啊

[Verse 2]
神[C]的孩子啊 祢不要懼怕
[(C)]人生道路 不全是憂傷
```

- **header**：`mst: 2`、`title`、`key`、`time: N/4`（`time_signature` 是四分音符拍數；缺少時 `4/4`）、`tempo`、`capo`、`strum`；
  `swing`（`strum_analysis.swing`，與頁面相同夾在 0.5–0.75，0.5 不寫）、`id`、`source`（timeline 有這兩欄才寫）。
  和弦寫成 Capo 指型（`Voicing(mode="shape")`、播放器／歌譜頁有 Capo 時）且 capo > 0 → `capo-mode: raise`（指型不變、整首升高）；
  其餘情況和弦就是實際音高，不寫 `capo-mode`（MuSheefect 預設 `shape`＝音高不變）。標題中的 ` #` 換成全形（否則是註解）。
- **段落**：每個 `place_chords` 群組一段，段名不重複（`Chorus`、`Chorus 2`；以數字結尾的 `Verse 1` → `Verse 1 (2)`；沒有段落的歌詞是 `Song`）；
  段名中的 `@`、`[ ]`、`|`、結尾的 `x2` 會被換掉，避免讀成屬性或反覆。`@strum=` 只在該段的刷法（使用者覆寫 `strum_user` 優先，其次自動分析）
  與 header 不同、且是合法的一小節樣式（格數＝拍數×2 或×4）時寫；`@tempo=` 是該段小節 bpm 的中位數（不含弱起小節），與 header 差 5% 以上才寫。
- **前奏／間奏／尾奏**（只有和弦的群組）寫成**小節線**，每行 4 小節：`| [B] | [F#m] [G#] |`。每小節依 `tl["bars"]` 的逐拍和弦，
  用最少的等分格表示（`[C]`、`[C] [G]`、`[C] [C] [C] [G]`）；第一小節前段是之前還在響的和弦，最後一小節延續到小節尾（之後的換和弦屬於下一句）。
  **不會有一行只有一個和弦**：MuSheefect 把單獨一行的 `[E]` 讀成段落標題。
- **歌詞行**：`[C]` 放在它落下的字前（`place_chords` 規則不變）；歌詞中的 `|` → `｜`、` #` → ` ＃`、`[ ]` 拿掉（否則是旋律行、註解、和弦）；
  行首的 `w:`、`tab:`、`strum:`…與 `>>` 換成全形冒號／符號；沒有換和弦的句子以**可省略和弦** `[(X)]`（當時在響的和弦，沒有則 `[(N.C.)]`）開頭，
  讓它仍是和弦歌詞行而不是說明文字。同一個和弦中間隔著無和弦（N）又出現時寫 `[N.C.][C]`，讀回來的換和弦次數才會相同。
- **整首寫出**：不使用 `>>` 段落引用或 `xN`。

### 匯入（`autostrum/mst_import.py`）

`parse_mst(text, beats_per_bar=None)` 回傳 `clean_reference` 的欄位（`source: "mst"`、`beats_per_bar`、`key`、`beats`、`bars`、`changes`），
另加 `lyrics: [{section, text, chords: [(字元位置, 和弦)]}]`（演唱順序、反覆已展開）、`section_order`、`title`、`tempo`、`capo`、`time`、`meta`（其餘 header）。
`clean_reference` 看到 `title:`／`key:`／`mst:` header、`[G]字` 或含 `[和弦]` 的小節線就交給它，所以 `POST /api/reference`、
`tools/answer_clean.py` 與 `compare_timeline` 不用改就能吃 `.mst`。

- 時間（和弦譜沒有時間戳）：和弦歌詞行**每個和弦一小節**；行內有 `|` 時一格一小節、格內多個和弦平分；小節線 `| [Bm7] | [G] [D] |`
  每小節 `beats_per_bar` 拍、和弦平分；旋律行依音符時值把和弦放在對應的拍上。
- 反覆與 MuSheefect 播放器（`mst/timeline.py`）同規則：段內 `|: :|`（可跨行，房號 `<1.>`／`<2.>`）、段落 `xN` 只在該段沒有反覆記號時展開、
  `>> 段名 xN` 重播前面的段落；不跟 D.C.／D.S. 跳。
- `[(G)]` 照彈；`N.C.` → `N`；`Em7(C)`（替代寫法）取 `Em7`。`capo-mode: raise` 時每個和弦與調號加上 capo（段落 `@capo=` 優先），
  結果一律是實際音高（和 AutoStrum timeline 一樣）。和弦用 AutoStrum 的詞彙與調號拼法（`respell`），沒有 `key:` 時用和弦估調。
- `analyze.py` 沒有 `--reference` 參數：要拿 `.mst` 當解答比對，用 `tools/answer_clean.py sheet.mst -o <slug>.reference.json` 再跑
  `tools/compare_reference.py`，或在工作區貼上 `.mst` 內容。

測試：`tests/mst_unit.py`（`parse_mst(build_mst(tl))` 的和弦 == `chord_events`，含 capo 2 指型；邊界；MuSheefect 範例與其解析器比對，
找不到 `../MuSheefect`（或 `$MUSHEEFECT_DIR`）時略過，該資料夾只讀、以 `python -B -I` 執行）。

## 常用組合（打包清單下方）

定義在 `_service.py` 的 `PRESETS`，**所有格式都已登錄**才會顯示：

| id | 名稱 | 內容（格式 id） |
|---|---|---|
| `band` | 樂手包 | `pdf` + `mp3_stems`（`content=instrumental`） |
| `projection` | 交給放映同工 | `openlyrics` + `txt` + `pptx` |
| `sing` | 練唱包 | `mp3` + `lrc` + `ass` |

後續軌道請使用這些格式 id：樂譜 `pdf`、`png`、`html`、`chordpro`；歌詞 `openlyrics`、`pptx`、`srt`；音樂 `mp3_stems`（選項 `content`：`instrumental`／`vocals`）、`mp4`。

## 測試

```bash
python tests/export_test.py [tests/out tests/out_en library]   # 單元：和弦位置不變、移調、registry、各格式、job/ZIP、paths
python tests/mst_unit.py                                        # .mst v2 匯出規則、匯入、來回一致、MuSheefect 比對（約 2 秒）
python tests/export_e2e.py library                               # 瀏覽器 + API（暫存曲庫、埠 8796/8797）
```
