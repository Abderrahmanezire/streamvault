#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "=== StreamVault Android (Termux) Installer ==="
echo "App directory: ${APP_DIR}"

if command -v pkg >/dev/null 2>&1; then
  echo "[1/5] Updating Termux packages..."
  pkg update -y
  echo "[2/5] Installing Python, FFmpeg, aria2, and optional Deno..."
  pkg install -y python ffmpeg aria2 curl
  if pkg install -y deno >/dev/null 2>&1; then
    echo "  -> Deno installed (full YouTube JS runtime support)."
  elif pkg install -y nodejs-lts >/dev/null 2>&1; then
    echo "  -> Node.js LTS installed (YouTube JS runtime fallback)."
  else
    echo "  -> Note: Deno/Node not found in Termux repo; yt-dlp will still work with available extractors."
  fi
else
  echo "Warning: 'pkg' not found. Assuming non-Termux Linux environment; install python3, ffmpeg, and aria2 manually."
fi

echo "[3/5] Installing Python dependencies & media engines..."
PYTHON_BIN="$(command -v python3 || command -v python)"
"${PYTHON_BIN}" -m pip install --upgrade pip
"${PYTHON_BIN}" -m pip install -r "${APP_DIR}/requirements.txt" yt-dlp yt-dlp-ejs streamlink gallery-dl

if command -v termux-setup-storage >/dev/null 2>&1 && [ ! -d "${HOME}/storage/downloads" ]; then
  echo "[4/5] Requesting Android shared storage permission (tap Allow if prompted)..."
  termux-setup-storage || true
else
  echo "[4/5] Shared storage already configured."
fi

mkdir -p "${HOME}/bin"
OPENER_PATH="${HOME}/bin/termux-url-opener"
cat > "${OPENER_PATH}" <<EOF
#!/usr/bin/env bash
set -euo pipefail
SHARED_URL="\${1:-}"
exec bash "${APP_DIR}/start_android.sh" "\${SHARED_URL}"
EOF
chmod +x "${OPENER_PATH}"
chmod +x "${APP_DIR}/start_android.sh"

echo "[5/5] Android Share Sheet hook installed at ${OPENER_PATH}."
echo ""
echo "Setup complete!"
echo "  • Run StreamVault now:   bash ${APP_DIR}/start_android.sh"
echo "  • Downloads save to:     /sdcard/Download/StreamVault (via ~/storage/downloads/StreamVault)"
echo "  • Share any link from YouTube / Chrome / X -> Share -> Termux to auto-analyze it."
