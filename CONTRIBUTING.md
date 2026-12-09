# 參與貢獻 / Contributing

歡迎一起改！開 Issue 討論想法，或直接送 Pull Request。

開發流程（分支、版本號、測試）見 [docs/development.md](docs/development.md) 與 [docs/testing.md](docs/testing.md)。

## 新增資料遷移

改了任何會存到使用者電腦上的 JSON 格式（`settings.json`、`meta.json`、`timeline.json`、`update.json`；清單見 [docs/migrations.md](docs/migrations.md)），
舊檔案必須能自動升級，而且**不能讓分析快取失效**。做法（`karastrum/migrate.py`）：

1. **先想能不能不改格式**：新增一個選填欄位、讀的時候給預設值，通常就夠了（舊檔照讀、舊版程式忽略新欄位），不需要遷移。
2. **要改**：把 `KINDS["<種類>"].current` 加 1（例如 `meta` 2 → 3），並寫一個從舊版本出發的函式：

   ```python
   @register("meta", 2, same_data=False)
   def _meta_split_artist(d: dict) -> dict:
       """v2 -> v3: "uploader" 拆成 "artist"／"channel"（舊欄位保留）。"""
       if "artist" not in d:
           d["artist"] = d.get("uploader") or ""
       return d
   ```

   - 一步只升一版（v → v+1），版本欄位由框架寫，函式只改內容；不能跳號（`check_registry()` 與測試會擋）。
   - **冪等**：對自己的輸出再跑一次結果不變（上例的 `if "artist" not in d`）。
   - **不刪使用者資料**：改名就新舊並存或搬過去，不要把讀不懂的欄位丟掉。
   - `same_data=True` 只用在「意思完全不變」的遷移（例如只補版本欄位）：框架會保留檔案修改時間，匯出等快取不重做。資料真的變了就用 `False`。
   - 絕對不要碰分析快取依賴的檔案（`<slug>.lyrics.txt`、音檔、`<slug>_work/` 裡的分軌與快取）：它們以修改時間與 `_key` 判斷新鮮度，一動就要重新分析（GPU 幾分鐘）。
   - `timeline.json` 的版本欄位是 `"version"`；改它會讓匯出指紋改變（匯出重做，可以接受），但不得讓 `_work/` 的快取失效。
3. **寫檔的程式**都經 `migrate.write_json()`（`server.py` 的 `write_meta()`、`setup_api.save_settings()`），新寫的檔自動帶目前版本；讀檔的地方用 `migrate.upgrade()` 在記憶體升級。
4. **測試**（`tests/migrate_unit.py`）：加一個 v(舊) 的範例檔，確認升級後的內容、第二次執行不變、注入失敗會還原；跑整支 `tests/migrate_unit.py`（含「遷移前後快取鍵不變」與真曲庫副本）。
   再用真曲庫的**副本**跑 `python tools/migrate.py --check --library <副本>`／`--apply`，看 `server.log` 沒有 `[migrate] ... failed`。
5. **文件**：更新 [docs/migrations.md](docs/migrations.md) 的清單（目前版本、欄位）與 CHANGELOG（寫明舊資料會自動升級、是否要重新分析——答案應該永遠是「不用」）。

降版保護是自動的：舊版程式遇到你的新版檔案會唯讀、提示更新，不會改寫。

## 發版檢查清單

完整步驟見 [docs/release.md](docs/release.md)。

- [ ] [testing.md](docs/testing.md) 的測試全過，含 `tests/migrate_unit.py`、`tests/update_unit.py`
- [ ] 這一版改了存檔格式嗎？有 → 照上一節加遷移與測試、更新 [docs/migrations.md](docs/migrations.md)
- [ ] 真曲庫的副本 `python tools/migrate.py --check` 沒有 FAILED／UNREADABLE
- [ ] `karastrum/__init__.py` 的 `__version__`、CHANGELOG `[X.Y.Z] - 日期`
- [ ] `packaging\build.ps1` 建置、`smoke_test.ps1` 通過、在裝著上一版的電腦就地升級成功
- [ ] tag `vX.Y.Z`、GitHub release（不是草稿／預發行）附 `KaraStrum-Setup-X.Y.Z.exe` 與 `.sha256`
- [ ] 舊版的設定頁按「檢查更新」看得到新版本

## 貢獻授權條款（送 PR 前請讀）

本專案以 [PolyForm Noncommercial 1.0.0](LICENSE.md) 授權大眾非商業使用；商業授權由作者另外洽談（見 [docs/licensing.md](docs/licensing.md)）。
為了讓作者日後能談商業授權，又不必逐一詢問每位貢獻者，**送出 Pull Request 或以其他方式提交貢獻，即表示你同意以下條款**：

1. 你提交的程式碼、文件或其他內容（「貢獻」）是你的原創，或你有權提交。
2. **你保留貢獻的著作權。**
3. 你授權 ChouYangEn0401（本專案作者）永久、全球、非專屬、免權利金、不可撤回地使用、重製、修改、散布、再授權你的貢獻，
   **包含以商業條款再授權**。
4. 你的貢獻會和本專案一起以 PolyForm Noncommercial 1.0.0 對大眾公開。
5. 貢獻依現況提供，不附任何擔保。

你的名字會保留在 git 歷史（commit 作者）中。

---

**English summary.** By submitting a contribution (e.g. a pull request), you confirm you have the right to submit it, you keep your copyright,
and you grant ChouYangEn0401 a perpetual, worldwide, non-exclusive, royalty-free, irrevocable license to use, reproduce, modify, distribute
and sublicense your contribution, **including under commercial terms**. Your contribution is published to everyone under
PolyForm Noncommercial 1.0.0 together with the rest of the project, and is provided as is, without warranty.
