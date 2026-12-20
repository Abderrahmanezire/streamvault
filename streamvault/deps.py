"""Dependency detection, capability reporting, OS instructions, and consented pip upgrades."""

from __future__ import annotations

import importlib.metadata
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .models import ValidationError

try:
    import yt_dlp

    YTDLP_AVAILABLE = True
except ImportError:
    yt_dlp = None  # type: ignore[assignment]
    YTDLP_AVAILABLE = False

try:
    import streamlink

    STREAMLINK_AVAILABLE = True
except ImportError:
    streamlink = None  # type: ignore[assignment]
    STREAMLINK_AVAILABLE = False

try:
    import gallery_dl

    GALLERYDL_AVAILABLE = True
except ImportError:
    gallery_dl = None  # type: ignore[assignment]
    GALLERYDL_AVAILABLE = False

PIP_WHITELIST: dict[str, str] = {
    "yt-dlp": "yt-dlp",
    "yt-dlp-ejs": "yt-dlp-ejs",
    "streamlink": "streamlink",
    "gallery-dl": "gallery-dl",
}


def _resolve_binary(name: str, custom_path: str | None = None) -> str | None:
    if custom_path:
        p = Path(custom_path).expanduser()
        if p.exists() and p.is_file():
            return str(p.resolve())
    return shutil.which(name)


def _run_version_cmd(binary_path: str, args: list[str], pattern: str) -> tuple[bool, str | None]:
    try:
        result = subprocess.run(
            [binary_path, *args],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
            check=False,
        )
        if result.returncode != 0:
            return False, None
        output = (result.stdout or result.stderr or "").strip()
        first_line = output.splitlines()[0] if output else ""
        match = re.search(pattern, first_line, flags=re.IGNORECASE)
        version = match.group(1) if match else (first_line[:40] or "installed")
        return True, version
    except (OSError, subprocess.SubprocessError):
        return False, None


def detect_ffmpeg(custom_path: str | None = None) -> tuple[bool, str | None, str | None]:
    binary = _resolve_binary("ffmpeg", custom_path)
    if not binary:
        return False, None, None
    ok, version = _run_version_cmd(binary, ["-version"], r"ffmpeg version\s+([^\s]+)")
    return ok, version, binary if ok else None


def detect_aria2(custom_path: str | None = None) -> tuple[bool, str | None, str | None]:
    binary = _resolve_binary("aria2c", custom_path)
    if not binary:
        return False, None, None
    ok, version = _run_version_cmd(binary, ["--version"], r"aria2 version\s+([^\s]+)")
    return ok, version, binary if ok else None


def detect_deno(custom_path: str | None = None) -> tuple[bool, str | None, str | None]:
    binary = _resolve_binary("deno", custom_path)
    if not binary:
        return False, None, None
    ok, version = _run_version_cmd(binary, ["--version"], r"deno\s+([^\s]+)")
    return ok, version, binary if ok else None


def detect_node(custom_path: str | None = None) -> tuple[bool, str | None, str | None]:
    binary = _resolve_binary("node", custom_path)
    if not binary:
        return False, None, None
    ok, version = _run_version_cmd(binary, ["--version"], r"v?([0-9]+\.[0-9]+\.[0-9]+[^\s]*)")
    return ok, version, binary if ok else None


def detect_ytdlp_cli(custom_path: str | None = None) -> str | None:
    """Resolve an external yt-dlp executable binary regardless of Python package availability."""
    return _resolve_binary("yt-dlp", custom_path)


def detect_ytdlp_version(custom_path: str | None = None) -> tuple[bool, str | None, str | None]:
    if custom_path:
        custom_bin = _resolve_binary("yt-dlp", custom_path)
        if custom_bin:
            ok, ver = _run_version_cmd(custom_bin, ["--version"], r"([0-9]+\.[0-9]+\.[0-9]+[^\s]*)")
            if ok:
                return True, ver, custom_bin
    if YTDLP_AVAILABLE and yt_dlp is not None:
        try:
            ver = str(yt_dlp.version.__version__)
        except AttributeError:
            ver = "installed"
        return True, ver, sys.executable
    binary = _resolve_binary("yt-dlp", None)
    if binary:
        ok, ver = _run_version_cmd(binary, ["--version"], r"([0-9]+\.[0-9]+\.[0-9]+[^\s]*)")
        return ok, ver, binary if ok else None
    return False, None, None


def detect_ytdlp_ejs() -> tuple[bool, str | None]:
    try:
        ver = importlib.metadata.version("yt-dlp-ejs")
        return True, ver
    except importlib.metadata.PackageNotFoundError:
        return False, None


def detect_streamlink(custom_path: str | None = None) -> tuple[bool, str | None, str | None, str]:
    if STREAMLINK_AVAILABLE and streamlink is not None:
        ver = str(getattr(streamlink, "__version__", "installed"))
        return True, ver, sys.executable, "python_api"
    binary = _resolve_binary("streamlink", custom_path)
    if binary:
        ok, ver = _run_version_cmd(binary, ["--version"], r"streamlink\s+([^\s]+)")
        if ok:
            return True, ver, binary, "cli"
    return False, None, None, "missing"


def detect_gallery_dl(custom_path: str | None = None) -> tuple[bool, str | None, str | None, str]:
    if GALLERYDL_AVAILABLE and gallery_dl is not None:
        ver_mod = getattr(gallery_dl, "version", None)
        ver = str(getattr(ver_mod, "__version__", getattr(gallery_dl, "__version__", "installed")))
        return True, ver, sys.executable, "python_api"
    binary = _resolve_binary("gallery-dl", custom_path)
    if binary:
        ok, ver = _run_version_cmd(binary, ["--version"], r"([0-9]+\.[0-9]+\.[0-9]+[^\s]*)")
        if ok:
            return True, ver, binary, "cli"
    return False, None, None, "missing"


class DependencyManager:
    """Inspects local runtime engines/tools and runs consented whitelisted pip updates."""

    def __init__(self, tool_paths: dict[str, str] | None = None) -> None:
        self._tool_paths = dict(tool_paths or {})

    def set_tool_paths(self, tool_paths: dict[str, str] | None) -> None:
        self._tool_paths = dict(tool_paths or {})

    def inspect_all(self, tool_paths: dict[str, str] | None = None) -> dict[str, Any]:
        paths = dict(tool_paths) if tool_paths is not None else dict(self._tool_paths)

        py_ver = sys.version.split()[0]
        yt_ok, yt_ver, yt_path = detect_ytdlp_version(paths.get("yt-dlp"))
        ejs_ok, ejs_ver = detect_ytdlp_ejs()
        deno_ok, deno_ver, deno_path = detect_deno(paths.get("deno"))
        ff_ok, ff_ver, ff_path = detect_ffmpeg(paths.get("ffmpeg"))
        sl_ok, sl_ver, sl_path, sl_mode = detect_streamlink(paths.get("streamlink"))
        gd_ok, gd_ver, gd_path, gd_mode = detect_gallery_dl(paths.get("gallery-dl"))
        ar_ok, ar_ver, ar_path = detect_aria2(paths.get("aria2c"))

        tools = [
            {
                "id": "python",
                "name": "Python",
                "category": "runtime",
                "installed": True,
                "status": "ready",
                "version": py_ver,
                "path": sys.executable,
                "mode": "runtime",
                "pip_installable": False,
                "required_for": "Application runtime and Native HTTP downloader",
                "install_hint": {
                    "windows": "winget install Python.Python.3.12",
                    "macos": "brew install python@3.12",
                    "linux": "sudo apt install python3 python3-pip",
                    "windows_path": "Enable 'Add python.exe to PATH' during installation.",
                },
            },
            {
                "id": "yt-dlp",
                "name": "yt-dlp",
                "category": "extractor",
                "installed": yt_ok,
                "status": "ready" if yt_ok else "missing",
                "version": yt_ver,
                "path": yt_path,
                "mode": "python_api" if (yt_ok and yt_path == sys.executable) else ("cli" if yt_ok else "missing"),
                "pip_installable": True,
                "required_for": "Primary video, audio, subtitle, and playlist extraction",
                "install_hint": {
                    "windows": "pip install -U yt-dlp",
                    "macos": "pip3 install -U yt-dlp",
                    "linux": "pip3 install -U yt-dlp",
                    "windows_path": "Prefer installing inside the same Python environment running launcher.py.",
                },
            },
            {
                "id": "yt-dlp-ejs",
                "name": "yt-dlp-ejs",
                "category": "runtime",
                "installed": ejs_ok,
                "status": "ready" if ejs_ok else "missing",
                "version": ejs_ver,
                "path": sys.executable if ejs_ok else None,
                "mode": "python_pkg" if ejs_ok else "missing",
                "pip_installable": True,
                "required_for": "Optional JS signature helper module used by modern yt-dlp YouTube builds",
                "install_hint": {
                    "windows": "pip install -U yt-dlp-ejs",
                    "macos": "pip3 install -U yt-dlp-ejs",
                    "linux": "pip3 install -U yt-dlp-ejs",
                    "windows_path": "Optional companion package when your yt-dlp version requests external JS challenges.",
                },
            },
            {
                "id": "deno",
                "name": "Deno",
                "category": "runtime",
                "installed": deno_ok,
                "status": "ready" if deno_ok else "missing",
                "version": deno_ver,
                "path": deno_path,
                "mode": "cli" if deno_ok else "missing",
                "pip_installable": False,
                "required_for": "Optional JavaScript runtime for YouTube player challenge solving",
                "install_hint": {
                    "windows": "winget install DenoLand.Deno",
                    "macos": "brew install deno",
                    "linux": "curl -fsSL https://deno.land/install.sh | sh",
                    "windows_path": "Add %USERPROFILE%\\.deno\\bin to User PATH or paste deno.exe path in Settings.",
                },
            },
            {
                "id": "ffmpeg",
                "name": "FFmpeg",
                "category": "postprocessor",
                "installed": ff_ok,
                "status": "ready" if ff_ok else "missing",
                "version": ff_ver,
                "path": ff_path,
                "mode": "cli" if ff_ok else "missing",
                "pip_installable": False,
                "required_for": "Lossless stream merging (-c copy) and MP3/audio extraction",
                "install_hint": {
                    "windows": "winget install Gyan.FFmpeg",
                    "macos": "brew install ffmpeg",
                    "linux": "sudo apt update && sudo apt install -y ffmpeg",
                    "windows_path": "Add C:\\ffmpeg\\bin to System Path or configure the portable ffmpeg.exe path.",
                },
            },
            {
                "id": "streamlink",
                "name": "Streamlink",
                "category": "extractor",
                "installed": sl_ok,
                "status": "ready" if sl_ok else "missing",
                "version": sl_ver,
                "path": sl_path,
                "mode": sl_mode,
                "pip_installable": True,
                "required_for": "Live-stream detection, quality selection, and reconnect handling",
                "install_hint": {
                    "windows": "pip install -U streamlink",
                    "macos": "pip3 install -U streamlink",
                    "linux": "pip3 install -U streamlink",
                    "windows_path": "Install in Python or point Settings -> Streamlink path to streamlink.exe.",
                },
            },
            {
                "id": "gallery-dl",
                "name": "gallery-dl",
                "category": "extractor",
                "installed": gd_ok,
                "status": "ready" if gd_ok else "missing",
                "version": gd_ver,
                "path": gd_path,
                "mode": gd_mode,
                "pip_installable": True,
                "required_for": "Image galleries, collections, and original-resolution albums",
                "install_hint": {
                    "windows": "pip install -U gallery-dl",
                    "macos": "pip3 install -U gallery-dl",
                    "linux": "pip3 install -U gallery-dl",
                    "windows_path": "Install in Python or point Settings -> gallery-dl path to gallery-dl.exe.",
                },
            },
            {
                "id": "aria2c",
                "name": "aria2 (aria2c)",
                "category": "downloader",
                "installed": ar_ok,
                "status": "ready" if ar_ok else "missing",
                "version": ar_ver,
                "path": ar_path,
                "mode": "cli" if ar_ok else "missing",
                "pip_installable": False,
                "required_for": "Multi-connection segmented acceleration for compatible HTTP downloads",
                "install_hint": {
                    "windows": "winget install aria2.aria2",
                    "macos": "brew install aria2",
                    "linux": "sudo apt install -y aria2",
                    "windows_path": "Place aria2c.exe on PATH or set its portable executable path in Settings.",
                },
            },
        ]

        return {
            "python_version": py_ver,
            "ytdlp_available": yt_ok,
            "ytdlp_version": yt_ver,
            "ytdlp_ejs_available": ejs_ok,
            "deno_available": deno_ok,
            "deno_version": deno_ver,
            "ffmpeg_available": ff_ok,
            "ffmpeg_version": ff_ver,
            "ffmpeg_path": ff_path,
            "streamlink_available": sl_ok,
            "streamlink_version": sl_ver,
            "streamlink_path": sl_path,
            "gallerydl_available": gd_ok,
            "gallerydl_version": gd_ver,
            "gallerydl_path": gd_path,
            "aria2_available": ar_ok,
            "aria2_version": ar_ver,
            "aria2_path": ar_path,
            "native_http_available": True,
            "tools": tools,
        }

    def install_or_upgrade_package(
        self, package_key: str, *, user_consented: bool = False
    ) -> dict[str, Any]:
        """Run a user-consented pip install/upgrade strictly for whitelisted Python tools."""
        if not user_consented:
            raise ValidationError("Explicit user confirmation is required before installing packages.")

        pkg = PIP_WHITELIST.get(str(package_key or "").strip().lower())
        if not pkg:
            raise ValidationError(
                f"Package '{package_key}' is not eligible for in-app pip installation."
            )

        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pip", "install", "--upgrade", pkg],
                capture_output=True,
                text=True,
                timeout=180,
                shell=False,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return {
                "ok": False,
                "package": pkg,
                "error": f"Failed to run pip: {exc}",
                "output": "",
            }

        combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part).strip()
        if proc.returncode != 0:
            return {
                "ok": False,
                "package": pkg,
                "error": "Package installation failed. Check Python pip availability and network access.",
                "output": combined[-1200:],
            }

        # Refresh dynamic module references if already imported
        return {
            "ok": True,
            "package": pkg,
            "error": None,
            "output": combined[-1200:],
        }
