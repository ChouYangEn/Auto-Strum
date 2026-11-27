# Changelog

本專案所有值得記錄的變更都寫在這裡。

格式依循 [Keep a Changelog](https://keepachangelog.com/zh-TW/1.1.0/)，版本號依循 [語意化版本](https://semver.org/lang/zh-TW/)。
版本號的唯一來源是 `autostrum/__init__.py` 的 `__version__`，每次發版另打 annotated tag `vX.Y.Z`。

## [Unreleased]

### Added
- YouTube 下載頁（進行中）
- 歌譜檢視 / 放映頁（進行中）

## [0.1.0] - 2026-11-27

### Added
- `analyze.py` + `autostrum/` 分析管線（階段 A）：
  - demucs 人聲／伴奏分離
  - beat_this（可選 madmom）拍點與 downbeat 偵測，小節保留真實時間與區域 BPM
  - WhisperX 找句子位置 + CTC forced alignment 逐字對齊，低信心行內插並標 `uncertain`
  - 和弦辨識（builtin，可選 Chordino），半小節解析度，含 slash 和弦
  - 匯出 `timeline.json`、`.lrc`（含增強逐字）、`.ass`（`\kf` 卡拉OK）、`.mst`（Mustisheet / ChordPro 草稿）
- `player.html` 單檔播放器（階段 B）：逐字變色歌詞、和弦與和弦圖、依真實拍點亮起的刷法軌、
  移調 / Capo、改和弦並重新匯出 `.mst`、A-B 循環、變速播放、合成吉他、手機版面
- `tests/`：合成測試歌曲產生器（中文 / 英文，含精確標準答案）、`evaluate.py` 量化評估、
  `player_e2e.py` 無頭瀏覽器端對端測試、`chord_diff.py`
- `.gitattributes` 固定文字檔為 LF、音訊／圖片／模型為 binary；`.gitignore` 排除產物與下載歌曲

[Unreleased]: ../../compare/v0.1.0...HEAD
[0.1.0]: ../../releases/tag/v0.1.0
