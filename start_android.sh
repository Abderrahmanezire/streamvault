#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="$(command -v python3 || command -v python)"
PORT="${STREAMVAULT_PORT:-5050}"
SHARE_URL="${1:-}"

cleanup() {
  if command -v termux-wake-unlock >/dev/null 2>&1; then
    termux-wake-unlock >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT INT TERM

if command -v termux-wake-lock >/dev/null 2>&1; then
  termux-wake-lock >/dev/null 2>&1 || true
fi

cd "${APP_DIR}"
if [ -n "${SHARE_URL}" ]; then
  exec "${PYTHON_BIN}" "${APP_DIR}/launcher.py" --port "${PORT}" --url "${SHARE_URL}"
else
  exec "${PYTHON_BIN}" "${APP_DIR}/launcher.py" --port "${PORT}"
fi
