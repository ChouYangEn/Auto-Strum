# 教會敬拜放映領域調查（供 AutoStrum 決策）

> 規劃／調查文件（2026-12-02），保留決策脈絡用；實際狀態以 [PROGRESS.md](../../PROGRESS.md) 為準。

標記：[V]=本次查到來源佐證；[V?]=來源為第三方/互相矛盾；[推]=推測。調查日 2026-12-02。搜尋工具為美國區，中文/台灣資料幾乎查不到。

## 1. 軟體
| 軟體 | 價格/授權 | 平台 | 重點功能 | 備註 |
|---|---|---|---|---|
| ProPresenter (Renewed Vision) | 商業；$399 買斷含1年更新，或 ~$249-289/年、$29/月 [V?]（各聚合站數字不一） | Win/Mac；iOS/Android 遙控 | 歌詞庫、聖經、動態背景、多輸出、舞台螢幕、NDI、Timeline、timecode、MIDI；原生介面含中文 [V?] | 最主流、活躍。Windows 版匯入 PPT 只能轉圖片 [V?] |
| EasyWorship | 商業 ~$180/年 [V?] | Win/Mac | 觀眾+舞台螢幕、SongSelect 匯入、歌曲音檔自動換頁（見 4） | 介面僅英文 [V?] |
| MediaShout 7 | 商業；$399-599 [V?] | 僅 Windows | 歌詞、背景、聖經 | 較沒落 [推] |
| Proclaim (Logos) | 訂閱 ~$25-27/月，有免費版 [V?] | Win/Mac/Web | 雲端協作、遠端 | 社群回報歌曲 cue 缺音檔/時間軸 [V?] |
| OpenLP | 免費開源 | Win/Mac/Linux | 歌曲、聖經、PPT(LibreOffice)、VLC 影片背景；歌曲可連音檔但無自動換頁 | 活躍；3.1.x [V] |
| FreeShow | 免費開源 | Win/Mac/Linux | 匯入最廣、NDI、舞台螢幕、API.Bible 200+ 版本、遠端 | 新興活躍 [V] |
| Quelea | 免費開源 | 跨平台(Java) | 多聖經、舞台、影片背景、手機歌詞 | [V?] |
| Holyrics | 免費(巴西) | Win；手機遙控 | 歌詞、聖經、影片做動態背景主題 | 華文支援未確認 [V?] |
| PPT/Keynote/Slides + 影片背景 | Office 授權 | 全 | 手排每頁；可嵌循環影片 | 華人教會極常見 [推]，未查得台灣統計 |

台灣/華人教會實際常用：未查到資料 [未知]。僅推測 PPT/Keynote 與 ProPresenter/EasyWorship/免費工具並存；需另用中文社群（如教會媒體群組）驗證。

## 2. 動態背景
- 來源：Motion Worship(1,900+ 素材)、ProContent(免費帳號 1,000+)、Church Media Drop、Storyblocks、Igniter Media 免費包；Hillsong London 65 款免費，授權 CC BY-NC-SA 4.0 [V]。多數付費素材為「教會內使用」授權，需看條款 [推]。
- 技術：絕大多數是預先渲染的循環影片(mp4/mov，常 1080p)，軟體以視訊層播放 [V?/推]；Holyrics 以影片做主題背景 [V?]；即時著色器/粒子在主流軟體不常見 [推]。
- 效能：循環 1080p H.264 一般筆電可負荷；4K/ProRes/多輸出才需獨顯 [推]。
- 對 AutoStrum：不需自製背景引擎，輸出「無背景文字層」讓軟體疊影片即可 [推]。

## 3. 匯入格式（軟體 × 格式）
| 格式 | OpenLP | FreeShow | ProPresenter | EasyWorship | Proclaim |
|---|---|---|---|---|---|
| OpenLyrics XML | 匯入+匯出 [V] | 匯入(經OpenLP) [V] | 未見 | 未見 | 未見 |
| ChordPro | 匯入(3.1.1) [V?] | 匯入 [V] | 未見 | 未見 | 未見 |
| 純文字 txt | 經文件匯入(LibreOffice)；無明載 [V] | 匯入 txt/csv/剪貼簿 [V] | 匯入 txt/rtf/docx，段落空行分頁 [V] | 未查 | 未查 |
| pptx | 經 LibreOffice [V] | 僅抽文字 [V] | Win 只能轉圖 [V?] | 未查 | 未查 |
| CCLI SongSelect | 匯入 [V] | 未列 | 未查到直接支援 | 連 SongSelect [V?] | 有 [V?] |
| ProPresenter 檔 | v4(手冊)、5/6 [V?] | 4-7 [V] | .pro6/.pro [V] | - | - |
| EasyWorship | 2009、6 [V?] | 6-7 [V] | 未見 | 原生 | - |
| 其他 | Songbeamer、VideoPsalm 等20+ | OpenSong、Quelea、MediaShout等 | - | - | - |

格式特性：
- OpenLyrics(開放 XML，v0.9)：有段落標籤 v/c/b/p/i/e/o + verseOrder、<chord>、xml:lang 多語、tempo/key；無音檔與時間軸元素 [V]。可用 foreign 擴充 [推]。
- ChordPro：公開規格，{start_of_verse}/{start_of_chorus}、[和弦]；無標準時間軸 [V/推]。
- 專有格式(.pro/.show/EasyWorship .db)：非公開或複雜，不建議直接產出 [推]。
- 未查到：FreeShow .show 規格（僅知 JSON 類，[推]）。

## 4. 自動換頁／時間軸
- ProPresenter：Timeline 可掛音檔，錄製或手動放 slide cue；也可由 SMPTE timecode 驅動 [V]。cue 為「手動錄」，沒有從歌詞自動對齊／匯入 cue 的功能 [V，文件未提匯入]。
- EasyWorship：官方部落格有「Auto-Advance Song Lyric Slides With Audio Tracks」，使用者設定歌曲 timings [V?，細節未取到]。
- OpenLP：歌曲可連音檔，但「自訂定時換頁」仍是功能請求，社群用 PPT 變通 [V]。
- Proclaim：社群討論缺音檔/時間軸 [V?]。
- 未找到任何工具能「從音檔＋歌詞自動產生逐字/逐行時間軸並匯入」[V 在搜尋範圍內]；也未查到 LRC 被這類軟體採用。=> AutoStrum 的差異化空缺存在，但需自建橋接。

## 5. 版權
- CCLI Church Copyright License：允許教會投影/印製歌詞；另有串流、錄製等附加授權，須先有基本授權；不得改變歌詞 [V?，來源多為英美澳、含2008舊手冊]。SongSelect 另需訂閱，可取得歌詞(含中文翻譯 [V?])。
- 台灣/華語區：CCLI 區域與華語詩歌（如讚美之泉等）授權情況未查到，也可能由詞曲著作權集體管理團體（如 MÜST）或出版社各別處理 [推，需查證]。
- AutoStrum 使用者自帶歌詞/音檔；工具本身不散布版權內容，宜在說明提醒使用者自行確認授權 [推]。

## 建議
1. 不自建完整放映軟體（與 ProPresenter/FreeShow 重疊，維護成本高）；保留現有簡易放映模式作預覽/救急 [推]。
2. 輸出優先序：
   a. OpenLyrics XML（OpenLP 原生、FreeShow 可匯入；帶段落、verseOrder、和弦、語言）。
   b. ChordPro（FreeShow/OpenLP 匯入，和弦用途）。
   c. 純文字（空行分段、[Verse 1] 標籤，ProPresenter/FreeShow/一般 PPT 流程通用）。
   d. pptx（python-pptx，每段一頁、可選影片背景；給 PPT 派教會）。
   e. 時間軸以側車檔輸出：LRC/SRT（逐行）或 JSON；另可研究產生 ProPresenter .pro 的 Timeline 或 FreeShow 專案（需逆向，風險高）[推]。
3. 最有價值差異化：把時間軸做成可匯入工具——先做「可從瀏覽器全螢幕放映並隨音檔自動換頁」+ 輸出 OpenLyrics/txt/pptx；評估 FreeShow（開源、JSON、有 API/遠端）是否能做匯入 timer 或外掛 [推]。
4. 另開專案與否：若要加入舞台螢幕、聖經、NDI、多輸出，才值得另開；僅做「時間軸＋格式輸出」留在 AutoStrum 即可 [推]。
5. 待驗證：台灣教會實際軟體、EasyWorship timings 細節與是否可匯入、FreeShow .show 規格、ProPresenter 7 .pro (protobuf) 可寫性、CCLI 華語涵蓋。

## 來源
- https://manual.openlp.org/songs.html
- https://freeshow.app/docs/importing
- https://freeshow.app/features
- https://docs.openlyrics.org/en/latest/dataformat.html
- https://support.renewedvision.com/hc/en-us/articles/55087512188947-Using-Timelines-in-ProPresenter
- https://support.renewedvision.com/hc/en-us/articles/7798653564563-Timecode-in-ProPresenter
- https://support.renewedvision.com/hc/en-us/articles/360011789393-How-do-I-import-plain-text-files-into-ProPresenter
- https://discuss.openlp.org/d/2028-feature-request-custom-timed-slide-transitions-for-lyrics
- https://blog.easyworship.com/?p=1813
- https://community.logos.com/discussion/128895/song-timeline
- https://www.softpedia.com/progChangelog/OpenLP-Changelog-141525.html
- https://www.churchmotiongraphics.com/blog/65-free-hillsong-worship-motion-backgrounds/
- https://renewedvision.com/blog/?p=214726
- https://holyrics.com.br
- https://proclaim.logos.com/comparison
- https://www.capterra.com/p/170172/ProPresenter/pricing/
- https://my.salvos.org.au/worship-arts-australia/copyright-and-licensing
- https://webarchive.library.unt.edu/eot2008/20081204200426/http://www.ccli.com/LicenseHolder/LicenseManual.aspx
