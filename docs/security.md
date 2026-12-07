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
| 讀取不該公開的檔案 | 靜態檔白名單：只有五個頁面、曲庫的 mp3／timeline／歌詞、每首歌固定檔名的縮圖 `library/<slug>/thumb.jpg`（同資料夾的其他圖片與別的拼法一律 404），以及 `vendor/signalsmith-stretch/` 的兩個檔（完全比對，資料夾與 `VERSION.txt` 一律 404） |
| 縮圖（曲庫卡片） | 只從 yt-dlp 回報的 `https://i*.ytimg.com/` 網址下載（轉址也只能留在同一主機）、上限 4 MB；用 Pillow 只解 JPEG／WebP／PNG、限制尺寸後重新編碼成 JPEG，存到該歌資料夾的固定檔名；曲庫卡片與工作區只顯示同源的 `thumb.jpg`（離線也能看），不用 `meta.json` 的外部網址；舊歌要使用者在工作區按一下才補抓，不會自己連網（`tests/thumb_test.py` 驗證） |
| 第三方程式碼（音檔變調的 WASM，[transpose-capo.md](transpose-capo.md)） | 固定版本放在 repo 內（MIT，sha256 記在 `VERSION.txt`，測試會核對）、同源載入、不用 CDN；CSP 的 `script-src` 只在播放器與歌譜頁多一個 `'wasm-unsafe-eval'`（允許編譯 WebAssembly，不允許 `eval()`），沒有 `'unsafe-eval'`、`'unsafe-inline'`、`blob:`；worklet 模組指向同源檔案（套件預設的 `blob:` 網址會被 CSP 擋下） |
| 路徑穿越、命令注入 | slug 白名單；子行程以參數列表呼叫、不經 shell |
| 資源耗盡 | 請求大小、連線逾時、連線數、工作佇列、影片長度與大小、上傳大小都有上限 |
| 錯誤訊息洩漏本機路徑 | 前端只看到一般性訊息，細節只寫伺服器 log |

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
