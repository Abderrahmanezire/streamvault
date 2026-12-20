#!/usr/bin/env python3
"""StreamVault — Multi-Engine Local Media Downloader Launcher.

Single executable entry point that starts the localhost-only Flask workbench,
auto-opens your default browser, inspects local tools (yt-dlp, Streamlink,
gallery-dl, aria2c, FFmpeg, Deno), and manages multi-engine downloads.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import sys
import threading
import time
import webbrowser
from typing import Any

if sys.version_info < (3, 11):
    sys.stderr.write(
        f"Error: Python 3.11 or newer is required (detected {sys.version.split()[0]}).\n"
    )
    sys.exit(1)

import streamvault.deps as _deps_mod
from streamvault import (
    APP_NAME,
    APP_VERSION,
    DEFAULT_PORT,
    AppConfig,
    DependencyManager,
    DownloadCancelledError,
    DownloadManager,
    DownloadPausedError,
    EngineManager,
    ExtractorUnsupportedError,
    HttpDownloader,
    StateStore,
    TransientNetworkError,
    ValidationError,
    build_quality_options,
    classify_error,
    create_app,
    detect_ffmpeg,
    detect_site_and_route,
    detect_ytdlp_version,
    ensure_path_within_dir,
    extract_video_info,
    parse_formats,
    probe_direct_url,
    resolve_safe_download_dir,
    resolve_unique_stem,
    sanitize_filename,
    validate_url,
)
from streamvault.server import FLASK_AVAILABLE

YTDLP_AVAILABLE = _deps_mod.YTDLP_AVAILABLE
yt_dlp = _deps_mod.yt_dlp

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("streamvault")


def find_available_port(preferred_port: int = DEFAULT_PORT, host: str = "127.0.0.1") -> int:
    """Bind ephemeral test socket to locate an available localhost port."""
    for port in range(preferred_port, preferred_port + 25):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _open_url_on_platform(url: str) -> None:
    """Open URL via termux-open-url on Android/Termux, falling back to webbrowser."""
    import shutil
    import subprocess

    termux_open = shutil.which("termux-open-url")
    if termux_open and ("com.termux" in os.environ.get("PREFIX", "") or os.environ.get("TERMUX_VERSION")):
        try:
            subprocess.Popen(
                [termux_open, url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        except OSError:
            pass
    webbrowser.open(url, new=2)


def open_browser_when_ready(url: str, port: int, host: str = "127.0.0.1") -> None:
    """Wait briefly until the Flask TCP socket is listening, then open the browser."""
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.25):
                _open_url_on_platform(url)
                return
        except OSError:
            time.sleep(0.1)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="StreamVault multi-engine local media downloader web server."
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT", DEFAULT_PORT)),
        help=f"Localhost port to bind (default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not automatically open the browser on startup.",
    )
    parser.add_argument(
        "--url",
        "--share-url",
        dest="share_url",
        default="",
        help="Optional media URL to pre-fill and auto-analyze when the workbench opens (used by Android Share Sheet).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    from urllib.parse import quote

    args = parse_args(argv)

    if not FLASK_AVAILABLE:
        sys.stderr.write(
            "Error: Flask is not installed. Run: pip install -r requirements.txt\n"
        )
        return 1

    store = StateStore()
    cfg = store.get_config()
    deps = DependencyManager(cfg.tool_paths).inspect_all()

    logger.info(
        "Engines ready: yt-dlp=%s · streamlink=%s · gallery-dl=%s · aria2c=%s · ffmpeg=%s · native-http=ready",
        deps["ytdlp_version"] or "missing",
        deps["streamlink_version"] or "missing",
        deps["gallerydl_version"] or "missing",
        deps["aria2_version"] or "missing",
        deps["ffmpeg_version"] or "missing",
    )
    if not deps["ffmpeg_available"]:
        logger.warning(
            "FFmpeg not found on PATH. Separate video+audio merging and MP3 conversion will be disabled."
        )

    host = "127.0.0.1"
    port = find_available_port(args.port, host=host)
    url = f"http://{host}:{port}"
    launch_url = f"{url}/?url={quote(args.share_url.strip(), safe='')}" if args.share_url.strip() else url

    app = create_app(store=store, allow_private_hosts=True)
    manager: DownloadManager = app.extensions["download_manager"]

    def handle_sigterm(_signum: int, _frame: Any) -> None:
        manager.shutdown()
        sys.exit(0)

    signal.signal(signal.SIGTERM, handle_sigterm)

    if not args.no_browser:
        threading.Thread(
            target=open_browser_when_ready, args=(launch_url, port, host), daemon=True
        ).start()

    logger.info("Starting %s v%s at %s", APP_NAME, APP_VERSION, url)
    logger.info("Downloads folder: %s", cfg.download_dir)
    try:
        app.run(host=host, port=port, debug=False, threaded=True, use_reloader=False)
    except KeyboardInterrupt:
        logger.info("Shutting down %s...", APP_NAME)
    finally:
        manager.shutdown()

    return 0


__all__ = [
    "APP_NAME",
    "APP_VERSION",
    "DEFAULT_PORT",
    "FLASK_AVAILABLE",
    "YTDLP_AVAILABLE",
    "yt_dlp",
    "AppConfig",
    "StateStore",
    "DependencyManager",
    "EngineManager",
    "HttpDownloader",
    "DownloadManager",
    "ValidationError",
    "DownloadCancelledError",
    "DownloadPausedError",
    "ExtractorUnsupportedError",
    "TransientNetworkError",
    "validate_url",
    "sanitize_filename",
    "resolve_safe_download_dir",
    "ensure_path_within_dir",
    "resolve_unique_stem",
    "classify_error",
    "detect_ffmpeg",
    "detect_ytdlp_version",
    "detect_site_and_route",
    "probe_direct_url",
    "parse_formats",
    "build_quality_options",
    "extract_video_info",
    "create_app",
    "find_available_port",
    "open_browser_when_ready",
    "parse_args",
    "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
