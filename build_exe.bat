@echo off
cd /d "%~dp0"
if not exist .venv python -m venv .venv
call .venv\Scripts\activate.bat
pip install -r requirements.txt pyinstaller
pyinstaller --noconfirm --clean --noconsole --name AudioToLRC --collect-all faster_whisper --collect-all ctranslate2 --collect-all av --collect-all onnxruntime --collect-all webview --copy-metadata huggingface_hub --copy-metadata tqdm --copy-metadata tokenizers --copy-metadata requests --copy-metadata packaging --copy-metadata filelock app.py
echo.
echo Done. Your app is in dist\AudioToLRC\AudioToLRC.exe
pause
