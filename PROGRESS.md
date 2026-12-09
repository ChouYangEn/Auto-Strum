# 開發進度

協調流程：parallel-dev-orchestrator（規劃 → 核准 → core → 平行軌道 → 檢查節點）。合併一律 `git merge --no-ff`。
2026-12-02 使用者指示「全部先 auto approve，直接開發完再一起看」：以下待決事項一律採規劃者推薦方案。

交接單：[docs/handoff.md](docs/handoff.md)（下次從這裡接）。

規劃書：[刷法分析](docs/plans/2026-12-strum-analysis.md)、[打包與匯出](docs/plans/2026-12-packaging-export.md)；調查：[教會放映](docs/research/worship-presentation.md)。

## 軌道

第三輪（分析開關、不確定顯示、主旋律與鋼琴譜）：規劃書 [docs/plans/2026-12-round3.md](docs/plans/2026-12-round3.md) 完成、待決已定案，**程式未開始**。開工前要先對照 12/03–12/06 的 main 變更校正（`chords.py` 已重構並加 `--chord-complexity`、`analyze.py` 多 `--arrange`、`server.py` 大改）。

實作與檢查一律 Opus 5.5 extra-high（xhigh）；規劃 Fable（medium）。

| 軌道 | 分支 | worktree 路徑 | 負責 agent | 狀態 | 最後更新 | 阻塞原因 |
|---|---|---|---|---|---|---|
| 4/4 三刷 bug：拍點整理＋小節相位 | `hotfix/bar-regularize` | （已移除） | Opus xhigh | 已合併（bd26b2e） | 2026-12-02 | |
| 安全性必修（XSS、靜態白名單、請求限制、yt-dlp 加固） | `hotfix/security` | （已移除） | Opus xhigh | 已合併（7cdc627） | 2026-12-02 | |
| 依賴：釘 beat-this 版本、wav2vec2 只下載一份權重 | `hotfix/deps` | （已移除） | Opus xhigh | 已合併（0f56b42） | 2026-12-02 | |
| 刷法核心：timeline 欄位、6s 分離、A5 步驟 | `core/strum-analysis` | （已移除） | Opus xhigh | 已合併 | 2026-12-02 | |
| 刷法測試平台 | `feat/strum-testbed` | （已移除） | Opus xhigh | 已合併 | 2026-12-02 | |
| 刷法偵測 | `feat/strum-detect` | （已移除） | Opus xhigh | 已合併 | 2026-12-02 | |
| 刷法第二輪：依歌詞段落切格線、補足 CP2 段落指標、分離可重現 | `feat/strum-sections` | （已移除） | Opus xhigh | 已合併 | 2026-12-02 | |
| 匯出入口、存回曲庫、匯出頁 PDF 優先；併入：刷法 UI 對分析產生的 timeline（如 Pre-Chorus）的 E2E 修正 | `feat/export-entry` | （已移除） | Opus xhigh | 已合併 | 2026-12-02 | |
| 段落代表刷法 | `feat/strum-pattern` | （已移除） | Opus xhigh | 已合併 | 2026-12-02 | |
| 刷法 UI | `feat/strum-ui` | （已移除） | Fable（low）設計 → Opus xhigh 實作 | 已合併 | 2026-12-02 | |
| 和弦改用分離音軌（選做，不擋發版） | `feat/chords-stems` | （已移除） | Opus xhigh | 已合併（預設 stems） | 2026-12-02 | |
| 匯出核心（export.html、API、docs/scope.md、首頁四步驟文案） | `feat/export-core` | （已移除） | Opus xhigh | 已合併（e3ef4b6） | 2026-12-02 | |
| 匯出：樂譜（html/pdf/png/chordpro） | `feat/export-sheet` | （已移除） | Opus xhigh | 已合併 | 2026-12-02 | |
| 匯出：歌詞（openlyrics/pptx/srt） | `feat/export-lyrics` | （已移除） | Opus xhigh | 已合併 | 2026-12-02 | |
| 匯出：影音（mp3 分軌、mp4） | `feat/export-media` | （已移除） | Opus xhigh | 已合併 | 2026-12-02 | |
| 安裝包（Inno Setup＋內嵌 Python、設定頁、自我檢查、關於頁） | `feat/packaging` | （已移除） | Opus xhigh | 已合併（a3e2ffb）；GPU／CPU 安裝環境逐一 import、分析實跑、解除安裝都通過 | 2026-12-07 | |
| 安裝包文件（packaging.md、api.md setup 端點、security.md 頁面數、licensing.md）＋ `prepare_lyrics.py --asr-model` | `docs/packaging` | （已移除） | Opus high | 已合併（5841af4） | 2026-12-07 | |
| 曲庫卡片 YouTube 縮圖（本機存 thumb.jpg、舊歌 ?fetch=1 補抓） | `feat/thumbnails` | （已移除） | Opus xhigh | 已合併 | 2026-12-07 | |
| 第三輪：分析開關後端＋和弦信心值 | `core/round3-analysis` | （已移除） | Opus xhigh | 已合併（9cff961）；CP-A 六項通過，信心 AUC 0.81、錯誤率比 6.0、標示 6% | 2026-12-07 | |
| 第三輪：分析開關 UI（首頁步驟 3、download.html） | `feat/analysis-toggle` | （已移除） | Opus xhigh | 已合併（e091145）；逐像素比對：隱藏開關後與 main 相同 | 2026-12-07 | |
| 第三輪：不確定顏色 UI（播放器、歌譜頁、樂譜匯出 `mark_unsure`） | `feat/unsure-ui` | （已移除） | Opus xhigh | 已合併（1cb61cb）；舊 timeline 逐像素／逐位元組不變 | 2026-12-07 | |
| 第三輪：主旋律核心（M0 合成歌與追蹤器實測、M1 音符化／MusicXML／MIDI） | `core/melody` | （已移除） | Opus xhigh | 已合併（c8adf28）；M-L1、M-L2 乾聲過門檻，殘響版未達（限制） | 2026-12-07 | |
| 第三輪：FCPE 追蹤器比較（殘響退路） | `core/melody-fcpe` | （已移除） | Opus xhigh | 已合併（6b6065f）；不換：殘響 RPA 87.9→84.1、和聲 74.9→64.5，只留 `--tracker fcpe` 選用 | 2026-12-07 | |
| 第三輪：主旋律／鋼琴譜匯出（左手三難度、OSMD vendor、exporters/score.py） | `feat/melody-export` | （已移除） | Opus xhigh | 已合併（ff92125）；樂譜分頁主列表只多兩列 PDF | 2026-12-07 | |
| 第三輪：安裝包補依賴（swift-f0／OSMD 授權、htdemucs_6s 改選用下載、自檢加旋律模組、重建冒煙） | `hotfix/packaging-round3` | （已移除） | Opus xhigh | 已合併（e5304a5）；CPU 117／GPU 126 PASS，安裝檔 16.0 MB | 2026-12-07 | |
| 第三輪小尾巴：ChordPro 跳脫、離線只試一次下載、demucs Meta 位置、export_sheet_test 既有失敗 | `hotfix/round3-tails` | （已移除） | Opus high | 已合併 | 2026-12-07 | |
| 離線分析：模型都已下載時不讓 huggingface_hub 逐檔重試（安裝版離線多等好幾分鐘） | `hotfix/offline-analysis` | （已移除） | Opus high | 已合併（4f45163）；離線 396.7 s → 27.0 s | 2026-12-07 | |
| 本機 mp3／mp4 匯入＋找 YouTube 原曲；多國語言歌詞（授權把關） | `claude/keen-clarke-h6gxu3` | （雲端工作階段） | Claude Code | 已合併 | 2026-12-03 | |
| 移調／Capo 重設計 | `feat/transpose-capo` | （已移除） | Fable（low）設計 → Opus xhigh 實作 | 已合併 | 2026-12-02 | |
| 歌譜頁練習改版：和弦圖側欄、跟著播放捲動、變速、放映「練習」視圖、簡化和弦 | （直接在 main） | — | Fable 5.1 high | 已合併（95549bb） | 2026-12-05 | |
| 播放器簡化和弦（與歌譜頁同規則） | `feat/player-practice` | （已移除） | Opus 5.5 high | 已合併（f777089） | 2026-12-05 | |
| 歌詞管線：ASR 改 faster-whisper、原始歌詞自動整理成演唱順序、五首真歌重跑 | `core/lyrics-pipeline` | （已移除） | Fable 5.1 high | 已合併（3dc5e31） | 2026-12-06 | |
| 歌詞整理單元測試（五首真歌說明＋合成逐字稿） | `test/lyrics-prep` | （已移除） | Opus 5.5 high | 已合併 | 2026-12-06 | |
| 工作區：分析後顯示整理結果與略過的行 | `feat/workspace-lyrics` | （已移除） | Opus 5.5 high | 已合併（229056b） | 2026-12-06 | |
| 和弦過碎：減少無謂換和弦與 slash／七和弦 | `hotfix/chord-churn` | （已移除） | Opus 5.5 high | 已合併（e9165cf） | 2026-12-06 | |
| 拍點折半／雙速度：sEqW0BXLX9A 2/4 → 4/4 | `hotfix/bars-double-tempo` | （已移除） | Opus 5.5 high | 已合併（c8e68f4） | 2026-12-06 | |
| .mst 與 MuSheefect 雙向交換：匯出改 v2（小節線、`[(X)]`、段落屬性、capo-mode）、`karastrum/mst_import.py` 匯入、`tests/mst_unit.py` | `feature/mst-exchange` | （主工作目錄） | Opus 5.5 | 完成，待合併（e2e 需 selenium，本機未跑） | 2026-12-09 | |

## 已決定

- 2026-12-05 五首真歌全部失敗的根因：whisperx 的 Silero VAD 每次向 GitHub 下載，卡住約 5 分鐘後例外，對齊「沒有時間窗」照跑，加上貼進來的是原始影片說明（製作名單、翻譯、只列一次的段落），結果全是硬配。
  決定：ASR 直接用 faster-whisper（內建 VAD、離線）；分析時沒有 `[Section]` 的歌詞一律先用 ASR 排成演唱順序並寫回；沒聽到的行一律略過並回報，不硬配。
- 2026-12-05 使用者要求：UI 最優先（先推 main 讓他能練習）；獨立問題拆給多個 agent 平行做（簡單的交 Opus 5.5 high，演算法交 Fable 5.1 high），worktree 做完 `--no-ff` 合併並清掉。

- 2026-12-03 本機檔案與歌曲辨識：Shazam 沒有給桌面 Python 用的公開 API，非官方 shazamio 有服務條款風險且依賴含 GPL 的 shazamio-core 2.0.0 → 不用；
  預設用檔案標籤／檔名做 YouTube 搜尋、由使用者挑選（不自動換音檔）；AcoustID 做成選用（環境變數＋使用者自裝 fpcalc，服務只限非商業）。UI 只在步驟 1 加一個按鈕與候選清單、步驟 2 加語言選單。
- 2026-12-03 多國語言：對齊模型只用寬鬆授權；WhisperX 預設的法德西義（VoxPopuli，CC BY-NC）改用 Apache-2.0 模型，越南（NC）、丹麥（限制授權）、希伯來與克羅埃西亞（無授權）、印地（矛盾）不提供。清單在 `karastrum/languages.py`。

- 2026-12-02 使用者回饋（第三輪需求）：(1) 分析分「簡單」與「吉他刷法」，以一個開關切換，預設簡單；(2) 不確定的刷法與和弦用顏色區分；(3) 研究依人聲抓主旋律、產生簡易鋼琴譜（MusicXML／MIDI／PDF）；(4) **UI 維持簡潔乾淨**是所有新功能的設計原則。

- 2026-12-02 刷法方向沒有聲音證據時的預設：採「鐘擺（下上交替）」而非偏向全下刷（`strum_pattern.py` 的 `LIB_PENDULUM=0.05`）。代價：合成 L2 段落逐格 86.9% → 82.1%（測試歌有一段全下刷副歌）；理由：一小節 8 個刷點全刷時，敬拜木吉他幾乎都是 DUDU 交替，舊版的高分來自同分時 D 排前面的偏差。設 0 可回到偏向全下刷（L2 88.7%）——使用者回來可改。

- 產品邊界：AutoStrum 只做「分析＋樂手練習」；放映功能不進本專案，只輸出格式；`show.html` 放映模式維持現狀不擴充（寫成 `docs/scope.md`）。
- 授權：PolyForm Noncommercial 1.0.0；不可把 GPL 程式碼放進 repo。
- 文案：README 標題下一句話版（「0 AI token 費用」）；首頁使用教學最上方放四步驟版。
- 刷法（規劃書待決 1–10，採推薦）：預設顯示段落代表刷法、逐小節實際刷點為實驗模式；分離只用 `htdemucs_6s` 且保留 htdemucs 給人聲；先做 DSP 版，ML backend（Klangio）延後、不採用未確認授權的權重；殘留不規則小節照實顯示並標示；提供「只重算小節」不蓋掉手改和弦；分支命名改 `core/` `feat/` `hotfix/` 並更新 docs/development.md；`feat/chords-stems` 這輪做但不擋發版。
- 刷法真歌驗收（CP4）：需要使用者提供並標註 3 首以上明確刷奏的歌 → 留到使用者回來時處理；先以合成歌與現有三首驗證。
- 打包與匯出（規劃書待決 1–13，採推薦）：小安裝包（內嵌 Python）＋首次啟動下載元件＋Inno Setup；無顯卡用 Whisper medium；先不買簽章憑證；曲庫放 `文件\AutoStrum\library`；MP4 先做「音樂＋字幕影片」、原影片第二順位；PDF/PNG 用系統瀏覽器背景產生；PPTX 每頁 2 行不含和弦；播放器改的和弦先支援上傳、再加「存回曲庫」；有 Capo 時 ChordPro 預設寫指型（可選實際音）；啟動是小控制視窗＋預設瀏覽器；做 wav2vec2 單一權重修正；頁尾版權文字欄位預設空白；發成 0.2.0。
- 移調／Capo：音檔變調用方式 A（瀏覽器 Signalsmith Stretch，MIT）；有 Capo 時 `.mst` 寫指型。

## 待使用者回來時確認

- 多國語言與本機匯入（2026-12-03）：雲端環境連不到 Hugging Face 與 YouTube，**非中英文的實際對齊、真的 YouTube 搜尋都沒有實測**（只做了不需模型的單元測試與用假資料的伺服器／瀏覽器測試）。
  請用一首韓文或西班牙文歌跑一次分析、匯入一個本機 mp3 看候選清單；`python tests/import_test.py --online` 會跑一次真的搜尋。韓文模型的字彙是音節或字母未確認（兩種都已處理）。
- AcoustID 2027-01-01 起要「使用者金鑰」，程式尚未支援（只影響有自行啟用 AcoustID 的人）。

- 和弦改讀分軌後，hr9ZyP1SElE 有 34% 的拍子和弦改變（沒有參考答案，好壞未知）：請抽聽幾段；若變差可用 `--chord-source mix` 重新分析。

- 匯出人工驗收（CP3）：OpenLP 實機匯入 OpenLyrics／ChordPro、PowerPoint 開啟 PPTX、PDF 列印（自動測試已過，實機匯入需人工）。

- 小節修正的兩個人工抽聽點：hr9ZyP1SElE 89.18 秒附近的 2 拍小節是真的 2/4 還是停頓；skfvueij950 20–51 秒切分段的小節線位置（清單在 bar-regularize 回報）。

- 刷法真歌標註（CP4）。

- 安裝包（2026-12-07 第三輪後的新安裝檔）：`scratchpad\packaging\dist9\AutoStrum-Setup-0.1.0.exe`（重建用 `packaging/build.ps1`），請在你實測失敗的那台重裝一次；仍失敗請把小視窗「開啟記錄檔」的 `launcher.log`／`setup.log`／`server.log` 與設定頁自我檢查的結果給我。MuseScore 開 MusicXML 是否無警告也需人工確認。
- 離線且該語言的對齊模型還沒下載時（例如第一次分析英文歌），分析最後會以 OSError 失敗，沒有白話說明（舊行為，不是這次造成）；可比照刷法給一句「需要網路下載對齊模型」，或讓伺服器事先提醒。`packaging/smoke_test.ps1 -Full` 可加一項：分析記錄要有 `offline mode` 那一行。
- ChordPro 行首 `#` 的跳脫目前是每行歌詞第一個字一律換成全形 `＃`，即使前面已有和弦（`[F#7]＃…`）；要不要改成只在真的行首才換，看你偏好。`.mst` 遇到歌詞含 `[…]` 也有被誤讀成和弦的可能，是播放器／歌譜頁共用格式，這次沒動。
- 第三輪人工驗收（CP-人工，2026-12-07）：(1) 不確定和弦的灰藍 `#8fa3b8`＋點線觀感；**上刷箭頭原色 `#9fb6c9` 與灰藍很接近，推測段落的上刷幾乎看不出差別**，要不要換色；(2) 練習視圖目前不標示不確定和弦（屬放映模式），要標改一行；(3) 刷法開關文案；(4) 主旋律低信心門檻：真歌約 45% 的音是灰色，請抽聽 2–3 首「原曲＋MIDI」校正；(5) 和弦信心的真歌參考解答只有《主我神》一首，建議再補 2–3 首。
- 台灣教會實際常用的放映軟體、華語詩歌投影授權（調查查不到）。

## 備註

- 2026-12-02 協調者在共用 venv 安裝 swift-f0 0.3.0（MIT，模型 model.onnx 內含於套件、無額外下載；依賴的 onnxruntime 已存在），供主旋律音高追蹤；`requirements.txt` 由 core/melody 或 hotfix/packaging-round3 補上。


- 刷法基準（合併 strum-sections 後）：L1 F1 98.7%、方向 97.9%、段落 100%、樣式 100%（CP2 全過）；L2 F1 88.0%、方向 90.9%、段落 82.1%（門檻 90，未達，原因見「已決定」與 docs/strum.md）；留出集 L1 段落 98.3%、L2 81.2%。
- 前一版基準（合併 strum-detect 後）：L1 F1 98.2%、方向 95.3%、段落逐格 96.0%（門檻 98）、樣式 90.8%（門檻 100）；L2 F1 86.9%、方向 88.0%、段落逐格 86.9%（門檻 90）。真歌三首目前全部低信心、退回預設刷法。
- 舊基準（main 最簡偵測＋樣式庫歸納，合成歌三首）：L1 刷點 F1 76.0%、方向 86.2%、段落逐格 66.1%；L2 F1 51.8%、方向 88.0%、段落 51.2%。CP2 門檻 L1 95/90/98、L2 85/80/90，由 feat/strum-detect 追。
- 合成測試歌的和弦準確率在不同分支間落在 78–87%，疑似 demucs 分離的隨機性（測試平台也觀察到分離捕獲比例浮動）；之後考慮固定分離亂數種子，讓 evaluate.py 可重現。

- 2026-12-02 協調者在共用 venv 安裝 python-pptx 1.0.2（MIT），供 PPTX 匯出；`requirements.txt` 由 export-lyrics 軌補上。
- 2026-12-07 協調者在共用 venv 安裝 music21 10.5.2（BSD-3，**只給 core/melody 的測試解析 MusicXML**，不進 requirements.txt、不進安裝包）；它帶入 chardet 7.7.0（LGPL-2.1）、jsonpickle（BSD）、more-itertools（MIT）、webcolors（BSD），都只在開發 venv。
- 2026-12-07 協調者在共用 venv 安裝 torchfcpe 0.0.4（MIT；依賴 local-attention、hyper-connections、torch-einops-utils 皆 MIT，已核對 metadata），供 `core/melody-fcpe` 比較追蹤器；是否進 requirements 由比較結果決定。
- 2026-12-07 安裝包 agent 建置時列出待人工確認的授權：lameenc（LGPL-3.0）、soxr（LGPL-2.1）以 pip 套件動態使用、未修改；pyannote-*、sphn、torchcodec 在 PyPI 沒標授權（`packaging/licenses.json` 手填）。`docs/packaging` 軌寫進 licensing.md。
- export-core agent 曾執行範圍過廣的 `taskkill /IM python.exe`（約 12:25），可能誤關當時其他 Python 行程（含使用者的 start.bat 伺服器）。

- hotfix/deps 留下的小問題：lock 檔只在 Win11 + Python 3.11 驗證；是否加 `hf_xet` 加速 HF 下載未定（打包軌道再評估）。

- Agent 工具只能指定 `fable`，無法指定 5.1；規劃者實際使用 `fable` + `medium`。
- 安全性修正已合併，對外說明寫在 `docs/security.md`（完整審查報告留在本機暫存，不進版控）。
