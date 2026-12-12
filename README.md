# Audio → LRC (light edition for low-end PCs)

Turn a song into a timestamped `.lrc` lyrics file. Everything runs on your PC with [Whisper](https://github.com/SYSTRAN/faster-whisper), and your audio is never uploaded anywhere. It is packaged as a Windows app (`AudioToLRC.exe`) that opens in its own window.

## Made for weak PCs

- **Small models only**, all under 500 MB (75 MB, 145 MB, 480 MB).
- **Gentle mode** (on by default): uses half your CPU cores, simpler decoding, and short rests between chunks so the processor and fan don't run flat out. It takes longer but keeps the PC cooler and usable.
- Runs at low priority, so other programs stay responsive.
- Nothing runs until you press **Generate**, and it uses no CPU while idle.

## Using it

1. Open **AudioToLRC.exe**.
2. **Choose a model** and click **Download** (one time, saved in the `models` folder next to the exe).
3. **Choose a song**, leave Gentle mode on, and click **Generate LRC**.
4. Watch the progress bar. When it finishes, your file is saved in the **`output`** folder (button: *Open output folder*). You can preview it, fix lyrics, and click *Save edits*.

## Which model?

| Model | Download | Speed | Quality | Notes |
|-------|---------:|:-----:|:-------:|-------|
| tiny | ~75 MB | ●●●●● | ●○○○○ | Quick test only |
| **base** | ~145 MB | ●●●●○ | ●●○○○ | **Start here on a weak PC** (multi-language) |
| base.en | ~145 MB | ●●●●○ | ●●●○○ | Same size, better for **English** songs |
| small | ~480 MB | ●●●○○ | ●●●○○ | Best quality; warmer and slower (multi-language) |
| small.en | ~480 MB | ●●●○○ | ●●●●○ | Best for **English** songs if your PC copes |

Rough expectation on a modest CPU: a few times the length of the song, longer in Gentle mode, and longer again with *Word by word* timing. Start with a short clip to see how your PC handles it.

## Getting the .exe (built for free on GitHub)

You don't need to install Python. GitHub builds the exe for you:

1. Create a new repository on github.com and upload everything in this folder (including the hidden `.github` folder; easiest with `git`, see below).
2. Open the repo's **Actions** tab → **Build Windows app** → **Run workflow**.
3. After a few minutes, open the finished run and download **AudioToLRC-windows** (a zip).
4. Unzip it anywhere (not inside a protected folder like Program Files), open the `AudioToLRC` folder and run **AudioToLRC.exe**.

```bash
git init
git add .
git commit -m "Audio to LRC"
git branch -M main
git remote add origin https://github.com/YOUR-USERNAME/audio-to-lrc.git
git push -u origin main
```

Tip: pushing a tag such as `v1.0` (`git tag v1.0 && git push --tags`) also publishes the zip under your repo's **Releases** page for easy downloading.

Prefer building on your own PC? Install Python 3.11, then double-click `build_exe.bat`. The app appears in `dist\AudioToLRC`.

**Windows warnings you may see**
- *SmartScreen "unknown publisher"*: the app isn't code-signed. Click **More info → Run anyway**.
- *Blank window*: the app uses Microsoft Edge WebView2, which is built into Windows 11 and most updated Windows 10. If it's missing, install the "WebView2 Runtime" from Microsoft.

## Run from source (optional)

```bash
pip install -r requirements.txt
python app.py
```

## Tips for better lyrics

- Music drowns out vocals. Isolating vocals first (e.g. with [Demucs](https://github.com/facebookresearch/demucs)) improves results a lot, though that tool is heavy for a weak PC.
- Pick the `.en` models for English songs; set the **Language** manually if auto-detect guesses wrong.
- Always skim the result in the preview and fix mistakes.

## Troubleshooting

- Something doesn't start? Check `app.log` next to the exe.
- Model download stuck? Check your connection and click Download again.
- PC still too hot or slow? Use `tiny` or `base`, keep Gentle mode on, and use *Line by line* timing.
