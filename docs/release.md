# 發佈新版本（讓「檢查更新」看得到）

> 回到 [README](../README.md#技術文件)

安裝版的檢查更新（`karastrum/update.py`）只看 GitHub Releases：`https://api.github.com/repos/ChouYangEn/KaraStrum/releases/latest`。
所以一個版本要「被使用者看到」，必須在 GitHub 上有一個**已發佈、不是草稿、不是預發行**的 release，tag 是 `vX.Y.Z`，並附上安裝檔與它的 `.sha256`。
分支、版本號與測試的規則見 [development.md](development.md)；資料格式有變時另見 [migrations.md](migrations.md)。

## 步驟

1. **在 `main` 上確認可以發版**：[development.md](development.md) 的「打 tag 前的檢查」與 [testing.md](testing.md) 列出的測試全過（含 `tests/migrate_unit.py`、`tests/update_unit.py`）；
   用一份真曲庫的**副本**跑 `python tools/migrate.py --check --library <副本>`，確認沒有 `FAILED`／`UNREADABLE`。
2. **資料格式**：這一版有改任何存檔的格式嗎？有的話照 [CONTRIBUTING.md](../CONTRIBUTING.md#新增資料遷移) 調版本、登記遷移、加測試，並在 [migrations.md](migrations.md) 的清單更新目前版本。
3. **版本號**：改 `karastrum/__init__.py` 的 `__version__`（唯一來源，語意化版本 `X.Y.Z`；預發行用 `X.Y.Z-beta.N`）。
4. **CHANGELOG**：把 `[Unreleased]` 改成 `[X.Y.Z] - YYYY-MM-DD`，上面留一個新的空 `[Unreleased]`。release 頁的說明直接貼這一段。
5. **commit**：`git commit -m "release: vX.Y.Z"`（只含版本號與 CHANGELOG）。
6. **建置安裝檔**（Windows PowerShell 5.1，[packaging.md](packaging.md#建置安裝檔)）：

   ```powershell
   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
   ```

   產物在 `packaging\dist\`：`KaraStrum-Setup-X.Y.Z.exe` 與 `KaraStrum-Setup-X.Y.Z.exe.sha256`（內容 `<sha256> *KaraStrum-Setup-X.Y.Z.exe`）。
   版本號來自 `__version__`；工作目錄有未提交的修改時建置只警告，發版時必須是乾淨的。
7. **冒煙測試**：`powershell -ExecutionPolicy Bypass -File packaging\smoke_test.ps1`（靜默安裝 → 首次設定 → 解除安裝，見 [packaging.md](packaging.md#冒煙測試packagingsmoke_testps1)）；
   另外在一台裝著上一版的電腦上直接執行新安裝檔，確認是**就地升級**（同一個 AppId、曲庫與元件都在、啟動時資料遷移沒有錯誤：`logs\server.log` 沒有 `[migrate] ... failed`）。
8. **tag**：`git tag -a vX.Y.Z -m "KaraStrum vX.Y.Z"`，`git push origin main vX.Y.Z`。
9. **GitHub release**：在 <https://github.com/ChouYangEn/KaraStrum/releases/new> 選 tag `vX.Y.Z`，標題 `KaraStrum X.Y.Z`，說明貼 CHANGELOG 那一段，
   上傳兩個檔案 **`KaraStrum-Setup-X.Y.Z.exe`** 與 **`KaraStrum-Setup-X.Y.Z.exe.sha256`**（檔名要完全一樣：更新提示只認 `KaraStrum-Setup-*.exe` 與同名加 `.sha256` 的附件，
   下載網址必須在 `https://github.com/ChouYangEn/KaraStrum/releases/download/` 底下），按 **Publish release**（不要勾 pre-release；草稿不會被看到）。
   用 `gh` 也可以：`gh release create vX.Y.Z packaging/dist/KaraStrum-Setup-X.Y.Z.exe packaging/dist/KaraStrum-Setup-X.Y.Z.exe.sha256 --title "KaraStrum X.Y.Z" --notes-file <說明>`。
10. **確認**：在舊版的設定頁按「檢查更新」，應該出現新版本、下載頁連結與安裝檔／SHA-256 連結；首頁出現可關閉的橫幅。

## 檢查更新怎麼判斷

- 比的是語意化版本：`0.1.0 < 0.1.1 < 0.2.0 < 0.10.0`，tag 前面的 `v` 不算，`+build` 不算；`1.0.0-rc.1 < 1.0.0`。
- 草稿永遠不看；預發行（勾了 pre-release，或 tag 帶 `-beta` 之類）只有使用者自己跑的就是預發行版時才看（那時改查 `/releases?per_page=20`）。
- 還沒有任何 release（404）時顯示「已經是最新版：GitHub 上還沒有發佈任何版本」。
- 安裝版每天最多自動查一次（啟動時、背景執行、5 秒逾時），使用者可在設定頁關掉；離線時什麼都不顯示，程式照常使用。細節見 [security.md](security.md#檢查更新)。
- 程式**不會**自動下載或安裝：使用者自己下載安裝檔執行，安裝檔用同一個 AppId 就地升級，曲庫、元件與模型都保留，下次啟動時資料遷移自動完成。

## 預發行

想先給少數人測：`__version__ = "X.Y.Z-beta.1"`，上傳時勾 **pre-release**。一般使用者（正式版）看不到；裝了 beta 的人會看到更新的 beta 與正式版。
**注意（尚未做過）**：`packaging/karastrum.iss` 把版本直接放進 `VersionInfoVersion`，Inno Setup 那裡只接受數字（`X.Y.Z.W`），所以 `-beta.1` 目前會讓建置失敗；
第一次發預發行前要先讓 `build.ps1` 另外傳一個只有數字的版本給 `VersionInfoVersion`。
