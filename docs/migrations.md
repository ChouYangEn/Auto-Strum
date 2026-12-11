# 資料格式版本與遷移（adjuster）

> 回到 [README](../README.md#技術文件)

目標：**之後的版本永遠不會弄壞使用者已有的資料**。每種 KaraStrum 自己寫的 JSON 檔都在檔案裡帶一個整數格式版本（schema），
程式啟動時把落後的檔案一步一步升級到目前的版本；比程式還新的檔案（使用者裝回舊版）一律不動。

相關程式：`karastrum/migrate.py`（框架與登錄的遷移）、`tools/migrate.py`（命令列）、`server.py` 的 `run_migrations()`（啟動時執行）、
`tests/migrate_unit.py`（測試）。新增遷移的步驟見 [CONTRIBUTING.md](../CONTRIBUTING.md#新增資料遷移)。

## 存檔清單（2026-12，KaraStrum 0.3.0）

**有格式版本、由遷移框架管理的檔案**

| 檔案 | 位置 | 版本欄位 | 目前版本 | 說明 |
|---|---|---|---|---|
| `settings.json` | `%LOCALAPPDATA%\KaraStrum\`（安裝版；開發版不用） | `"schema"` | **2** | `variant`、`asr_model`、`library`、`update_check`。唯一的寫入者是 `setup_api.save_settings()`（原子寫入、補版本欄位；較新版本的設定檔不改寫） |
| `meta.json` | `library/<slug>/` | `"schema"` | **2** | 下載／匯入紀錄（`slug`、`title`、`url`、`video_id`、`duration`、`uploader`、`downloaded_at`、`description`、`thumbnail`、`display_title`、`lang`；本機檔案另有 `source`、`filename`、`tag_*`、`youtube_match`）。唯一的寫入者是 `server.py` 的 `write_meta()` |
| `<slug>.timeline.json`、`<slug>.timeline.orig.json` | `library/<slug>/` | `"version"` | **1** | `analyze.py` 從第一版起就寫 `"version": 1`，這個欄位就是它的格式版本（[strum.md](strum.md) 的欄位契約）。框架只讀取與檢查（較新的版本 → 這首歌唯讀），**不改寫**，原因見下方 |
| `update.json` | `%LOCALAPPDATA%\KaraStrum\`（安裝版） | `"schema"` | **1** | 檢查更新的上次結果與略過提醒的版本（[security.md](security.md#檢查更新)）；開發版只放記憶體 |

沒有版本欄位＝第 1 版：0.1.0 以前寫的檔案全部照常使用，不需要任何處理。

**自帶版本或快取鍵、不需要遷移的檔案**（內容由程式重新產生；鍵不符就重算，不會讀錯）

| 檔案 | 判斷方式 |
|---|---|
| `selfcheck.json`（`%LOCALAPPDATA%\KaraStrum\`） | 每次自我檢查整份重寫；`signature` 與目前環境不符就是 `stale`（要重新檢查），不遷移 |
| `<slug>_work/align.json`、`chords.json`、`chords.stems.json`、`beats.json`、`strums.json`、`stems6.json` | `_key`（歌詞、參數、相關原始碼的雜湊）＋ 檔案時間比輸入（`vocals.wav`、`lyrics.txt`、分軌）新，見 `analyze.py` 的 `_cache()` |
| `<slug>_work/asr.json` | `version`（`ASR_CACHE_VERSION`，目前 3）＋模型＋語言＋提示詞 |
| `<slug>_work/*.wav`（分軌）、F0 快取 | 分析的中間檔；被刪就重算 |
| `<slug>.melody.json`（側車檔） | `version`（`melody.VERSION`）＋ `input.key`（timeline 的拍點、歌詞、調、拍號、格線與 melody.py 原始碼的雜湊；**不含** timeline 的 `version` 欄位） |
| `<slug>_export/`（匯出快取，可刪） | 檔名含 `exporter.version`、選項與 `Song.fingerprint()`（音檔、timeline、歌詞的修改時間＋大小，加歌名） |
| `<slug>.compare.json` | 比 `timeline.json` 與 `reference.json` 舊就重算 |
| `<slug>.lrc`／`.ass`／`.mst` | `analyze.py` 的輸出（使用者也可能拿去用）；文字格式，不遷移 |
| `<slug>.lyrics.txt`、`.lyrics.raw.txt`、`<slug>.reference.json`、`thumb.jpg`、`<slug>.mp3` | 使用者的資料或原始素材，不改 |
| `<slug>.strum_label.html`／`.strum_truth.json` | 開發工具 `tools/strum_label.py` 的標註，不遷移 |

**其他**

| 項目 | 說明 |
|---|---|
| 瀏覽器 localStorage | `autostrum.settings`（播放器設定）、`autostrum.keys`（每首歌的移調／指型，自帶 `{v:1, songs}`，`v` 不符就忽略）、`autostrum.show.*`（歌譜頁）、`autostrum.export.*`（匯出頁）、`autostrum.home.strum`（首頁刷法開關）。**刻意保留改名前的 `autostrum.` 鍵名**，讀不懂的值一律當沒有；不在伺服器端遷移 |
| 安裝版資料夾 | 程式 `%LOCALAPPDATA%\Programs\KaraStrum`（安裝檔整個換新）、資料 `%LOCALAPPDATA%\KaraStrum`（`env`、`models`、`cache`、`logs`、`run\launcher.json`、上表的 JSON）、曲庫 `文件\KaraStrum\library`；改名前的 `…\AutoStrum` 資料夾照舊使用、不搬移（[packaging.md](packaging.md)）。`run\launcher.json` 是執行中的暫存狀態，不遷移 |
| 匯出的側車檔 | 交給別人的檔案（OpenLyrics、ChordPro、.mst、PPTX、MIDI…）有各自的公開格式，程式不回頭改它們 |

## 規則（`karastrum/migrate.py`，每一條都有測試）

1. **先備份**：改檔前把原檔複製成同資料夾的 `<檔名>.bak-v<舊版本>`（例如 `meta.json.bak-v1`）；每個檔只留最新 3 份。備份是框架唯一會刪的東西，使用者資料永遠不刪。靜態檔白名單不提供這些檔。
2. **原子寫入**：寫到同資料夾的暫存檔（`*.migrate-tmp`），`fsync` 後 `os.replace` 換上；中途當掉只會留下舊檔或新檔，下次啟動自動清掉殘留的暫存檔再繼續。
3. **失敗就還原、略過、繼續**：某一步丟例外（或寫入失敗）就用備份還原（位元組與修改時間都相同）、記在伺服器記錄、首頁顯示「N 個檔案沒能更新到新的資料格式，已保持原樣」，其他檔案照常處理，程式照常啟動。
4. **不降版**：檔案版本比程式知道的新（使用者裝回舊版 KaraStrum）就完全不動、不重寫；這首歌在伺服器變唯讀（分析、改歌名、換 timeline、找原曲回 409「這首歌是較新版本的 KaraStrum 存的，請更新程式」），首頁與工作區顯示同樣的提示，播放與檢視照常。較新的 `settings.json` 照樣讀，但不能改設定。
5. **冪等、可中斷**：只有版本號落後才執行；每一步對自己的輸出再跑一次結果相同；中斷後重跑會接著完成。
6. **不讓快取失效**：分析快取（`_work/`）從不依賴 `meta.json`、`settings.json`；只改表示方式的遷移登記成 `same_data=True`，框架會保留檔案的修改時間，依修改時間判斷的快取（匯出、`compare.json`）也不重做。`tests/migrate_unit.py` 對分析過的歌（合成一首＋真曲庫的暫存副本）在遷移前後比對所有快取依賴檔的 sha256＋修改時間、匯出指紋與分析快取的新鮮度。

讀檔的程式（`server.py` 的 `read_meta()`、`save_settings()`）在記憶體裡把舊版升級成目前版本再用；寫檔一律經 `migrate.write_json()`（補上目前版本、拒絕覆寫較新的檔）。

## 第一個遷移（0.1.0 → 0.3.0）

- `settings.json` v1 → v2、`meta.json` v1 → v2：只把格式版本寫進檔案（`"schema": 2`），其他內容、換行符號、修改時間都不變。
- **`timeline.json` 不動**：它從第一版就有 `"version": 1`，本來就是明確的格式版本，不需要再蓋一個 `schema`。而且改寫它會改變檔案大小與修改時間 → 匯出快取的 `Song.fingerprint()` 變了（所有匯出要重做）、`compare.json` 要重算；
  `timeline.orig.json`（第一次「存回曲庫」時保留的分析結果）也不該被動。旋律快取的鍵雖然不含 `version` 欄位，但沒有必要冒這個險。之後 timeline 真的要改格式時：把 `KINDS["timeline"].current` 調成 2 並登記 `@register("timeline", 1)`；
  那時資料真的變了，匯出重做是正確的，但仍不得讓分析快取（`_work/`）失效。

## 命令列

```bash
python tools/migrate.py --check [--library DIR] [--settings|--no-settings]   # 只列出：outdated／NEWER／UNREADABLE，不寫任何東西
python tools/migrate.py --apply [--library DIR] [--settings|--no-settings]   # 升級落後的檔案（伺服器每次啟動也會做）
```

預設的曲庫與伺服器相同（`karastrum/paths.py`）；`settings.json`／`update.json` 在安裝版（`KARASTRUM_MODE=installed`）或加 `--settings` 時才包含。結束碼：0＝沒有要做的、1＝`--check` 發現落後的檔案、2＝有檔案失敗、比程式新或讀不懂（都保持原樣）。

## API

`GET /api/migrations`（同站）→ 啟動時那一次檢查的摘要 `{"checked","migrated","failed":[{"item","kind"}],"newer":[{"item","kind","version"}],"unreadable":[…],"newer_songs":[slug],"ok"}`（`item` 是 slug 或 `settings`／`update`，沒有絕對路徑）。
`GET /api/song/<slug>` 與 `GET /api/library` 每首歌多一個 `newer_schema`（較新版本存的、唯讀）。見 [api.md](api.md#更新與資料版本)。
