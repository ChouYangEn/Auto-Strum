@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title KaraStrum server
if not exist ".venv\Scripts\python.exe" goto :noenv

set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
echo ============================================================
echo  KaraStrum 本機伺服器
echo  瀏覽器會自動開啟 http://127.0.0.1:8765/
echo  這個視窗是伺服器的記錄，使用期間請不要關閉；按 Ctrl+C 結束。
echo ============================================================
".venv\Scripts\python.exe" server.py --port 8765 --open
if errorlevel 1 (
  echo.
  echo 伺服器異常結束（見上方訊息）。
  pause
)
exit /b

:noenv
echo 找不到 Python 環境 .venv\Scripts\python.exe
echo.
echo 第一次使用請先安裝（需要 Python 3.10-3.13），在這個資料夾開命令列執行：
echo.
echo   python -m venv .venv
echo   .venv\Scripts\activate
echo   rem NVIDIA GPU (CUDA 12.6):
echo   pip install torch==2.8.0 torchaudio==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cu126
echo   rem 只有 CPU:
echo   pip install torch==2.8.0 torchaudio==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cpu
echo   pip install -r requirements.txt
echo.
echo 詳細說明見 README.md 的「安裝」。裝好後再雙擊 start.bat。
echo.
pause
exit /b 1
