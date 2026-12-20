# StreamVault

**StreamVault** is a localhost-only, multi-engine media download manager built with Python 3.11+, Flask, HTML5, CSS3, and Vanilla JavaScript. Execute `launcher.py` to launch the local web workbench, automatically route URLs across **yt-dlp**, **Streamlink**, **gallery-dl**, **aria2c**, and an independent **Native HTTP** downloader, and track concurrent, resumable downloads in real time.

## Architecture & Supported Engines

- **`yt-dlp` (Primary Video & Audio Engine)**: Integrated via the `yt_dlp` Python API. Analyzes genuine resolutions, HDR metadata, frame rates, codecs, bitrates, subtitles, and playlists (`allow_playlists`), and uses FFmpeg `-c copy` for lossless stream merging or MP3 extraction.
- **`Streamlink` (Live Streaming Engine)**: Detects and enumerates genuine live-stream quality options (`best`, `1080p60`, `720p`, `audio_only`, etc.), records live feeds via Python API or CLI fallback, and automatically reconnects across transient stream interruptions.
- **`gallery-dl` (Gallery & Album Engine)**: Inspects image galleries and collections preserving original asset URLs, resolutions, and filenames, with batch or selective item downloads written into sanitized collection folders.
- **`aria2c` (Segmented Download Acceleration)**: Optional external accelerator for compatible HTTP/HTTPS files and direct downloads with intelligently capped connections (`1–8`) and `.aria2` resume support.
- **`Native HTTP Downloader` (Direct URL Transfer)**: Independent Python downloader (`requests` with stdlib fallback) featuring `HEAD` / `Range` probing, HTML webpage rejection, validated redirects, `Content-Disposition` UTF-8 filename extraction, byte-range `.part` resume, exponential backoff retries, pause, and clean cancellation.

## Project Structure

```text
.
├── launcher.py                 # Single runnable entry point & CLI flags
├── streamvault/
│   ├── __init__.py             # Package exports
│   ├── models.py               # Statuses, constants, exception hierarchy
│   ├── security.py             # URL/SSRF guards, filename sanitization, path confinement
│   ├── config.py               # Atomic local JSON settings & history persistence
│   ├── deps.py                 # Tool detection (8 tools) + consented pip upgrade handler
│   ├── http_downloader.py      # Native streaming HTTP probe, Range resume & retries
│   ├── extractors.py           # yt-dlp, Streamlink, gallery-dl, Direct HTTP inspectors
│   ├── backends.py             # Execution backends for Native HTTP, aria2c, yt-dlp, Streamlink, gallery-dl
│   ├── engine_manager.py       # Site detection, auto-routing & controlled fallback
│   ├── queue_manager.py        # Unified thread-safe queue (pause, resume, retry, cancel, SSE)
│   └── server.py               # Localhost-only Flask REST & SSE endpoints
├── templates/
│   └── index.html              # Semantic HTML5 Broadcast Reference Room workbench
├── static/
│   ├── styles.css              # Warm-graphite CSS3 stylesheet (zero UI frameworks)
│   └── app.js                  # Vanilla JS Fetch + EventSource client
├── tests/
│   └── test_launcher.py        # Unit & local-HTTP integration test suite
├── requirements.txt            # Minimal runtime server/HTTP deps (Flask, requests)
└── README.md                   # Setup, architecture, and troubleshooting guide
```

## Dependencies & Installation

### 1. Required Runtime Dependencies

- **Python 3.11+**
- **Flask** & **requests**:

```bash
pip install -r requirements.txt
```

### 2. Optional Extraction & Acceleration Tools

StreamVault uses your existing local `yt-dlp` installation without forcibly reinstalling or replacing it.

#### Python Packages (optional or installable/upgradable inside Settings with your confirmation)

```bash
pip install yt-dlp yt-dlp-ejs streamlink gallery-dl
```

#### System Binaries (`FFmpeg`, `aria2c`, `Deno`)

**Windows (winget):**

```powershell
winget install Gyan.FFmpeg aria2.aria2 DenoLand.Deno
```

> **Windows PATH Tip:** Restart PowerShell/Command Prompt after installing binaries. If you use portable executables instead of adding folders to Windows `PATH`, open **Settings → Configure portable executable paths** inside StreamVault and paste the full `.exe` path (e.g., `C:\tools\ffmpeg\bin\ffmpeg.exe`, `C:\tools\aria2\aria2c.exe`).

**macOS (Homebrew):**

```bash
brew install ffmpeg aria2 deno
```

**Linux (Debian / Ubuntu):**

```bash
sudo apt update && sudo apt install -y ffmpeg aria2
curl -fsSL https://deno.land/install.sh | sh
```

## Launching StreamVault

Run the single launcher from the repository root:

```bash
python launcher.py
```

On Windows with the Python launcher:

```powershell
py -3 launcher.py
```

Optional CLI flags:

```bash
python launcher.py --port 5055     # Choose specific localhost port
python launcher.py --no-browser    # Start headless without opening a browser tab
```

## API Overview

- `GET /api/status` — Server readiness, active tool versions, and current configuration
- `GET /api/dependencies` — Full 8-tool dependency report with OS setup instructions
- `POST /api/dependencies/install` — User-consented pip install/upgrade for whitelisted Python tools
- `POST /api/analyze` / `POST /api/formats` — Multi-engine inspection (`auto`, `yt-dlp`, `streamlink`, `gallery-dl`, `http`)
- `GET /api/downloads` / `POST /api/downloads` — List or enqueue single, collection, or batch tasks
- `GET /api/downloads/<task_id>` — Single task snapshot
- `POST /api/downloads/<task_id>/pause|resume|retry|cancel` — Full queue lifecycle control
- `GET /api/downloads/stream` — Real-time Server-Sent Events progress feed
- `GET /api/history` / `DELETE /api/history` — Local persisted download history
- `GET /api/settings` / `PUT /api/settings` — Workbench & multi-engine configuration

## Security Guarantees

- Server binds strictly to `127.0.0.1` (never `0.0.0.0`).
- Rejects non-HTTP/HTTPS schemes, malformed/control characters, loopback/private/link-local targets, and unsafe HTTP redirects.
- Confines all output writes, temporary `.part`/`.aria2` files, and gallery folders inside the configured download directory (`Path.is_relative_to()`).
- Never uses `shell=True` when spawning `ffmpeg`, `aria2c`, `deno`, `streamlink`, `gallery-dl`, or `pip`.
- Package installations require explicit user confirmation and are restricted to a strict Python package whitelist.

## Running on Android (Full PC Functionality)

StreamVault supports two full-engine ways to run on Android (no fake client-side stubs):

### Option 1: Standalone Native Android APK (`android/`)

A complete Kotlin + Gradle project is included under `android/`. It bundles real **Python + `yt-dlp` + `FFmpeg` + `aria2c`** inside the APK via `youtubedl-android`, runs downloads in a Foreground Service with live notifications, supports **Android Share Sheet** (`ACTION_SEND`), imports `cookies.txt`, includes a webpage media sniffer fallback, updates `yt-dlp` in-app, and saves directly to `Downloads/StreamVault`.

- **Build without a PC (GitHub Actions):** Push this repository to GitHub → open **Actions** → run **Build StreamVault Android APK** → download the `StreamVault-Android-APKs` artifact and install the `.apk` on your phone.
- **Build locally:** Open the `android/` directory in Android Studio (JDK 17, SDK 34) and run **Build → Build APK(s)**.

### Option 2: Instant Termux 5-Engine Mode (All 5 Engines Including Streamlink, gallery-dl & Deno)

Install **Termux** (from F-Droid or GitHub Releases), copy this project onto your phone, and run:

```bash
bash install_android.sh
bash start_android.sh
```

- Automatically installs `python`, `ffmpeg`, `aria2`, `deno`/`nodejs-lts`, `yt-dlp`, `streamlink`, and `gallery-dl`.
- Saves finished downloads straight to `/sdcard/Download/StreamVault`.
- Installs `~/bin/termux-url-opener` so sharing any link from YouTube, Chrome, X, or TikTok to **Termux** opens StreamVault with the URL pre-filled and auto-analyzed.
- The local web workbench includes a Web App Manifest (`manifest.webmanifest`) and service worker (`sw.js`) so you can tap **Add to Home screen / Install App** in Chrome on Android.

## Running on Android (Full PC Functionality)

StreamVault supports two full-engine ways to run on Android (no fake client-side stubs):

### Option 1: Standalone Native Android APK (`android/`)

A complete Kotlin + Gradle project is included under `android/`. It bundles real **Python + `yt-dlp` + `FFmpeg` + `aria2c`** inside the APK via `youtubedl-android`, runs downloads in a Foreground Service with live notifications, supports **Android Share Sheet** (`ACTION_SEND`), imports `cookies.txt`, includes a webpage media sniffer fallback, updates `yt-dlp` in-app, and saves directly to `Downloads/StreamVault`.

- **Build without a PC (GitHub Actions):** Push this repository to GitHub → open **Actions** → run **Build StreamVault Android APK** → download the `StreamVault-Android-APKs` artifact and install the `.apk` on your phone.
- **Build locally:** Open the `android/` directory in Android Studio (JDK 17, SDK 34) and run **Build → Build APK(s)**.

### Option 2: Instant Termux 5-Engine Mode (All 5 Engines Including Streamlink, gallery-dl & Deno)

Install **Termux** (from F-Droid or GitHub Releases), copy this project onto your phone, and run:

```bash
bash install_android.sh
bash start_android.sh
```

- Automatically installs `python`, `ffmpeg`, `aria2`, `deno`/`nodejs-lts`, `yt-dlp`, `streamlink`, and `gallery-dl`.
- Saves finished downloads straight to `/sdcard/Download/StreamVault`.
- Installs `~/bin/termux-url-opener` so sharing any link from YouTube, Chrome, X, or TikTok to **Termux** opens StreamVault with the URL pre-filled and auto-analyzed.
- The local web workbench includes a Web App Manifest (`manifest.webmanifest`) and service worker (`sw.js`) so you can tap **Add to Home screen / Install App** in Chrome on Android.

## Running Tests

```bash
python -m unittest discover -s tests -v
```
