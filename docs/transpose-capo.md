# 移調與 Capo

> 回到 [README](../README.md#技術文件)

`player.html` 與 `show.html` 用同一套邏輯（兩邊各有一份相同的函式）。`timeline.json` 永遠存**原調**，移調／Capo 只影響顯示與匯出。

## 目前的行為

兩個獨立的控制：

| 控制 | 範圍 | 意義 |
|---|---|---|
| 移調 `S.transpose` | −11 … +11 | 把整首歌的**實際音高**升降 n 個半音（只改和弦名稱） |
| Capo `S.capo` | 0 … 9 | 夾在第幾格；和弦改顯示為**指型** |

```js
curKey()      = transposeKey(原調, transpose)              // 實際的調
dispChord(c)  = transposeChord(c, transpose, curKey())      // 實際的音
shapeKey()    = transposeKey(curKey(), -capo)               // 指型的調
shapeChord(c) = transposeChord(c, transpose - capo, ...)    // 手要按的指型
```

- 有 Capo 時，大字與和弦圖顯示指型，副標顯示「實際：<和弦>」。
- 升降記號依目標調選擇（`FLAT_KEYS` 裡的調用 ♭，其餘用 ♯）。
- 匯出 `.mst`：`key:` 寫移調後的調、`capo:` 寫目前 Capo，和弦寫**實際的音**（移調後、未扣 Capo）。
- 手動改和弦時，輸入的是「目前顯示的調（含移調、不含 Capo）」，存回時扣掉移調換回原調。
- 每次載入歌曲，移調與 Capo 都歸零（不記在 localStorage）。

## 已知問題

**移調不會改變音檔的音高。** 播放器設定 `preservesPitch = true`，只改速度不改音高，也沒有做變調處理。因此只要移調不是 0，畫面上的和弦就和聽到的原曲不同調，照著彈會跟音檔對不上。

但使用者最常見的需求其實是：**「原曲是 F，我只會 C 的指法，要夾幾格？」** 目前要自己算，再去 Capo 選單選，而且很容易誤按「移調」。

## 新設計（方向已定，實作待排）

拆成兩個**互相獨立**的控制，Capo 由兩者算出來：

| 控制 | 意義 | 影響 |
|---|---|---|
| **音檔 Key** | 把原曲真的升降調（練唱用：唱不上去就降） | 音檔音高；速度不變 |
| **指型 Key** | 我想用哪個調的指法彈（例如只會 C、G） | 畫面上的和弦與和弦圖 |
| Capo（自動） | `(音檔 Key − 指型 Key) mod 12` | 顯示「夾第幾格」 |

```
原調 F，音檔不動(F)，指型 C   → Capo 5   （聲音 F，用 C 指法彈，跟原曲合得起來）
原調 F，音檔降到 C，指型 C    → Capo 0   （直接用 C 彈，音樂也是 C）
原調 F，音檔降到 D，指型 C    → Capo 2   （唱 D 比較舒服，還是用 C 指法）
```

- 不論怎麼組合，畫面上的和弦永遠和聽到的音樂合得起來。
- 指型下拉的每一項標出需要的 Capo，並推薦格數低的開放和弦調（大調 C／G／D／A／E，小調 Am／Em／Dm）；需要 Capo ≥ 8 時提示改用別的指型。
- 音檔 Key 建議限制在原調 ±6 半音內，超過時自動走較近的方向（F→C 用 −5 而不是 +7），變調幅度越大音質越差。

**待決定：音檔變調的實作方式**

| 方式 | 優點 | 缺點 |
|---|---|---|
| A. 瀏覽器即時變調（[Signalsmith Stretch](https://www.npmjs.com/package/signalsmith-stretch)，MIT，WASM/AudioWorklet） | 按下去立刻變、不用等；可以和 0.5× 慢速一起用；file:// 也能用 | 要把函式庫放進 repo（附 MIT 授權檔）；舊手機可能吃力 |
| B. 伺服器先算好（librosa 相位聲碼器，或 Rubber Band） | 播放端單純 | 每換一個 Key 要等幾秒到幾十秒；librosa 音質較差；Rubber Band 是 GPL／要另裝執行檔 |

另一個相關的未決問題：`.mst` 匯出在有 Capo 時，和弦要寫實際的音還是指型（目前寫實際的音）。
