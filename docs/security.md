# 安全設計與部署建議

> 回到 [README](../README.md#技術文件)

`server.py` 是為「自己電腦上用」設計的，只綁 127.0.0.1。這份文件說明目前有哪些防護、能不能架成網站給別人用，以及各種部署方式要先補什麼。
請求規則、錯誤碼與限制參數見 [api.md](api.md)。

## 目前的防護（2026-12，`tests/security_e2e.py` 驗證）

| 威脅 | 防護 |
|---|---|
| 別的網站在背景呼叫本機 API（CSRF、DNS rebinding） | Host 必須是 loopback、Origin 必須等於本伺服器（含埠）、POST 只收 `application/json`；本機檔案上傳只收 `application/octet-stream`（兩者都不是表單能送出的類型，跨站要先過預檢，伺服器不回應預檢） |
| 本機檔案上傳（`/api/upload`） | 大小上限 `--max-upload`（超過時不讀內容就回 413）、同時一個、副檔名白名單；串流寫到 `library/.uploads/`（不在白名單、不會被列出），存檔名用內容雜湊、不用使用者給的檔名；轉檔用內建 ffmpeg 子行程（參數列表、不經 shell），只取第一條音軌、移除檔案標籤；長度受 `--max-duration` 限制；原始檔轉完即刪（`tests/import_test.py` 驗證） |
| 惡意 timeline／曲庫資料注入網頁（XSS） | 所有欄位插入 DOM 前跳脫、數值欄位先驗證；`?timeline=`／`?audio=` 只接受同源；CSP 只放行已知的 inline script |
| 觀眾視窗被別的網站操控 | 只接受同源、且來自配對視窗的訊息；頁面不可被跨站 iframe 嵌入 |
| 讀取不該公開的檔案 | 靜態檔白名單：只有七個頁面（含安裝版的 `setup.html`、`about.html`）、曲庫的 mp3／timeline／歌詞、每首歌固定檔名的縮圖 `library/<slug>/thumb.jpg`（同資料夾的其他圖片與別的拼法一律 404），以及 `vendor/signalsmith-stretch/` 的兩個檔（完全比對，資料夾與 `VERSION.txt` 一律 404） |
| 縮圖（曲庫卡片） | 只從 yt-dlp 回報的 `https://i*.ytimg.com/` 網址下載（轉址也只能留在同一主機）、上限 4 MB；用 Pillow 只解 JPEG／WebP／PNG、限制尺寸後重新編碼成 JPEG，存到該歌資料夾的固定檔名；曲庫卡片與工作區只顯示同源的 `thumb.jpg`（離線也能看），不用 `meta.json` 的外部網址；舊歌要使用者在工作區按一下才補抓，不會自己連網（`tests/thumb_test.py` 驗證） |
| 第三方程式碼（音檔變調的 WASM，[transpose-capo.md](transpose-capo.md)） | 固定版本放在 repo 內（MIT，sha256 記在 `VERSION.txt`，測試會核對）、同源載入、不用 CDN；CSP 的 `script-src` 只在播放器與歌譜頁多一個 `'wasm-unsafe-eval'`（允許編譯 WebAssembly，不允許 `eval()`），沒有 `'unsafe-eval'`、`'unsafe-inline'`、`blob:`；worklet 模組指向同源檔案（套件預設的 `blob:` 網址會被 CSP 擋下） |
| 路徑穿越、命令注入 | slug 白名單；子行程以參數列表呼叫、不經 shell |
| 資源耗盡 | 請求大小、連線逾時、連線數、工作佇列、影片長度與大小、上傳大小都有上限 |
| 錯誤訊息洩漏本機路徑 | 前端只看到一般性訊息，細節只寫伺服器 log |

## 安裝版多出來的部分（`tests/setup_e2e.py`、`tests/packaging_test.py`、`packaging/smoke_test.ps1` 驗證）

Windows 安裝包（[packaging.md](packaging.md)）多了啟動器、首次設定與關於頁，防護如下：

| 項目 | 防護 |
|---|---|
| 結束伺服器（`POST /api/quit`） | 需要 `X-KaraStrum-Control` 標頭帶啟動器給的隨機 token（每次啟動不同、以常數時間比對；伺服器讀完就從環境變數移除）；沒有 token 的伺服器（開發版）這個端點不存在。`launcher.pyw --stop` 以 PID 結束行程前，先確認執行檔是 KaraStrum 自己的 Python，避免 PID 被重用時誤殺別的程式 |
| 開資料夾（`POST /api/setup/open`） | 只接受 `library`／`logs`／`models`／`data` 四個名稱，對應固定的資料夾；不接受路徑 |
| 設定／關於的讀取（`GET /api/setup/*`、`/api/about*`） | 只回應同站請求（同匯出 API），不含絕對路徑；授權全文是純文字 |
| 首次設定下載的套件 | 每個指令都是固定的參數列表（不含使用者輸入、不經 shell）；pip 以 `--isolated --require-hashes --only-binary :all:` 只裝建置時鎖定、SHA-256 相符的 wheel（PyPI，PyTorch 只從 download.pytorch.org）。例外是使用者按「更新 YouTube 下載元件」時取 PyPI 上最新的 yt-dlp |
| 模型 | 只從固定來源（Hugging Face 的固定 repo、JKU、download.pytorch.org）下載，大檔核對 `tools/fetch_models.py` 裡記錄的 SHA-256；不符就刪掉並失敗、不重試 |
| 權限 | 安裝與執行都不需要系統管理員：程式在 `%LOCALAPPDATA%\Programs`，資料在 `%LOCALAPPDATA%\KaraStrum` 與「文件」，除了 Windows 一般的解除安裝登錄（HKCU）不改任何登錄。缺 VC++ 執行階段時只提供微軟官方連結，由使用者自己安裝 |
| 解除安裝 | 只刪 KaraStrum 自己建立的檔案與資料夾（`KARASTRUM_LOCAL` 指到名稱不是 `KaraStrum` 的資料夾就不動）；曲庫預設保留 |

## 檢查更新

KaraStrum 的處理全部在本機；**唯一一個不是使用者按下去才發生的連線**是安裝版的檢查更新（`karastrum/update.py`，`tests/update_unit.py` 驗證）。它送出的就是這一個請求，沒有別的：

```
GET https://api.github.com/repos/ChouYangEn/KaraStrum/releases/latest
User-Agent: KaraStrum-update-check
Accept: application/vnd.github+json
```

- 不帶版本號、電腦或使用者的任何識別、曲庫內容、cookie，也沒有任何統計或遙測；GitHub 看得到的只有一般 HTTPS 連線都有的 IP 位址。
  （使用者自己跑的是預發行版時，路徑改成 `…/releases?per_page=20`，其他相同。）
- 什麼時候：安裝版啟動伺服器後在背景執行，**每 24 小時最多一次**，5 秒逾時，不擋啟動；離線、逾時、GitHub 限流（403／429）、還沒有 release（404）或回應格式不對都只記在 `update.json`，不顯示錯誤、不重試。
  開發版（`start.bat`）從不自動檢查。設定頁「檢查更新」按鈕是使用者主動要求，按了才查（關掉自動檢查時也可以用）。
- 關掉：設定頁的「啟動時自動檢查新版本」（存在 `settings.json` 的 `"update_check": false`），或環境變數 `KARASTRUM_UPDATE_CHECK=0`。關掉後 KaraStrum 不會自己連到任何地方；所有功能離線照常可用。
- 回應只取 tag、release 名稱與說明、release 頁網址，以及名為 `KaraStrum-Setup-*.exe` 與同名加 `.sha256` 的附件網址；網址必須在 `https://github.com/ChouYangEn/KaraStrum/` 底下（頁面與啟動器顯示前再檢查一次），說明以純文字顯示。
- **不會自動下載、不會自動安裝**：首頁橫幅、設定頁與啟動器只提供連結，使用者自己下載安裝檔（可用 `.sha256` 核對）並執行；安裝檔用同一個 AppId 就地升級。
- 結果與「這個版本不再提醒」存在 `%LOCALAPPDATA%\KaraStrum\update.json`（只有上述的版本資訊與時間）。
- 相關 API（`GET /api/update`、`POST /api/update/check|dismiss|settings`）照設定／關於的規則：只回應同站請求、POST 要同源與 `application/json`。

## 能不能架成網站？

可以，但要看給誰用：

| 部署方式 | 建議 | 還要補的 |
|---|---|---|
| **自己電腦上用**（現在的用法） | ✅ 目前就是為此設計 | 無 |
| **教會內網單機／VPN**，給同工使用 | ✅ 推薦 | `server.py` 目前只接受 loopback 的 Host：需要新增可設定的綁定位址與 Host 白名單，並在前面放反向代理加一組共用密碼。非 HTTPS 的內網部署（`http://192.168.x.x`）瀏覽器沒有 AudioWorklet，音檔變調不可用（指型與 Capo 照常）；要變調請用 HTTPS |
| **公開網站，只開放上傳音檔分析** | ⚠️ 可行但工作量大 | 帳號與資料隔離、配額與速率限制、持久化工作佇列、分析完刪除音檔、HTTPS、正式等級的 HTTP 伺服器、使用條款與下架流程、`pip-audit` |
| **公開網站並提供 YouTube 下載** | ❌ 不建議 | 違反 YouTube 服務條款，伺服器保存並播放 mp3 涉及重製與公開傳輸；這些是法律風險，改程式解決不了。資料中心 IP 也常被 YouTube 擋 |

## 授權面

[PolyForm Noncommercial](licensing.md) 允許教會、慈善團體免費架給成員使用；收費、放廣告或當成商業服務需要另外取得授權。

## 已知未處理

- 沒有帳號與多使用者隔離：任何能連到伺服器的人都能讀寫所有歌曲（目前只有本機連得到，所以不構成問題）。
- 分析中間檔（`<slug>_work/`）不會自動清理；它是重新分析用的快取，已不對外提供。
- 依賴套件的已知漏洞沒有自動掃描（建議發版前跑 `pip-audit`）。
