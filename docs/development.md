# 開發流程與版本控制

> 回到 [README](../README.md#技術文件)

**分支模型**

- `main`：永遠可用的版本，只透過 merge 前進，不 rebase、不改寫已發佈的歷史。
- `feature/*`：每個功能一條分支（例如 `feature/youtube-download`、`feature/show-page`），從 `main` 分出。
- 合併一律用 `git merge --no-ff feature/xxx`，保留 merge commit，讓每個功能在歷史上是一個完整的區塊。

**版本號**

- 唯一來源：`karastrum/__init__.py` 的 `__version__`（[語意化版本](https://semver.org/lang/zh-TW/)）。
- 每次變更記在 [`CHANGELOG.md`](../CHANGELOG.md) 的 `[Unreleased]`；發版時改成 `[X.Y.Z] - 日期`。
- 發版 commit 打 annotated tag：`git tag -a vX.Y.Z -m "KaraStrum vX.Y.Z"`。

**不進版控的東西**（見 `.gitignore`）：`.venv/`、分析中間檔 `*_work/`、下載的歌曲與分析結果 `library/`、
所有 mp3/m4a 等音檔、測試輸出 `tests/out*/`。測試用 wav **不提交**，一律由 `tests/make_test_song.py` 重新產生
（`tests/data/` 只提交歌詞與標準答案 `*.truth.json`）。換行由 `.gitattributes` 固定為 LF，不受各機器 `core.autocrlf` 影響。

**打 tag 前的檢查**（同 [測試與驗收](testing.md)）：

```bash
python tests/make_test_song.py tests/data
python tests/make_test_song.py tests/data en
python analyze.py tests/data/test_song.wav tests/data/test_song.lyrics.txt --out-dir tests/out
python analyze.py tests/data/test_song_en.wav tests/data/test_song_en.lyrics.txt --out-dir tests/out_en
python tests/evaluate.py tests/out/test_song.timeline.json tests/data/test_song.truth.json tests/data/test_song.lyrics.txt
python tests/evaluate.py tests/out_en/test_song_en.timeline.json tests/data/test_song_en.truth.json tests/data/test_song_en.lyrics.txt
python tests/player_e2e.py tests/data/test_song.wav tests/out/test_song.timeline.json        # 需 selenium + Chrome
python tests/player_e2e.py tests/data/test_song_en.wav tests/out_en/test_song_en.timeline.json
```

小節線誤差、歌詞起點、文字 = 輸入都要維持 [testing.md](testing.md) 結果表的水準，`player_e2e.py` 全數通過，才更新 `__version__` / CHANGELOG 並打 tag。

**存檔格式有變時**：照 [CONTRIBUTING.md](../CONTRIBUTING.md#新增資料遷移) 加遷移（`karastrum/migrate.py`）與測試，`tests/migrate_unit.py` 要過。

**發佈到 GitHub**（建置安裝檔、tag、上傳 `KaraStrum-Setup-X.Y.Z.exe` 與 `.sha256`，讓安裝版的「檢查更新」看得到）：見 [release.md](release.md)。
