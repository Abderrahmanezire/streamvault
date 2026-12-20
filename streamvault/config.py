"""Local configuration and download history persistence."""

from __future__ import annotations

import json
import os
import sys
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .models import (
    CONTAINER_PREFERENCES,
    DOWNLOADER_OVERRIDES,
    ENGINE_OVERRIDES,
    MAX_HISTORY_ITEMS,
    SUPPORTED_COOKIE_BROWSERS,
    ValidationError,
)
from .security import resolve_safe_download_dir, validate_cookies_file, validate_tool_path

CONFIGURABLE_TOOLS = ("yt-dlp", "ffmpeg", "streamlink", "gallery-dl", "aria2c", "deno")


@dataclass
class AppConfig:
    download_dir: str
    concurrent_fragments: int = 4
    max_concurrent_jobs: int = 2
    container_preference: str = "auto"
    preferred_engine: str = "auto"
    preferred_downloader: str = "auto"
    aria2_connections: int = 4
    aria2_split: int = 4
    allow_playlists: bool = False
    download_subtitles: bool = False
    cookies_from_browser: str = "none"
    cookies_file: str = ""
    tool_paths: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def get_app_data_dir() -> Path:
    """Return an OS-appropriate directory for config and history persistence."""
    override = os.environ.get("STREAMVAULT_DATA_DIR")
    if override:
        path = Path(override).expanduser().resolve()
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        path = base / "StreamVault"
    elif sys.platform == "darwin":
        path = Path.home() / "Library" / "Application Support" / "StreamVault"
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        base = Path(xdg) if xdg else Path.home() / ".config"
        path = base / "streamvault"
    path.mkdir(parents=True, exist_ok=True)
    return path


def is_android_termux() -> bool:
    """Return True when running inside Android (Termux, Pydroid, or native Android Python)."""
    prefix = os.environ.get("PREFIX", "")
    if "com.termux" in prefix or os.environ.get("TERMUX_VERSION"):
        return True
    if os.environ.get("ANDROID_ROOT") or os.environ.get("ANDROID_DATA"):
        return True
    return False


def get_default_download_dir() -> Path:
    """Return the user's default Downloads folder, preferring shared Android storage on Termux."""
    candidates: list[Path] = []
    if is_android_termux():
        # Prefer Termux's termux-setup-storage symlink, then direct shared storage
        candidates.append(Path.home() / "storage" / "downloads" / "StreamVault")
        candidates.append(Path("/sdcard/Download/StreamVault"))
        candidates.append(Path("/storage/emulated/0/Download/StreamVault"))
    candidates.append(Path.home() / "Downloads")

    for candidate in candidates:
        try:
            # Skip uninitialized /sdcard or ~/storage roots that aren't writable
            if is_android_termux() and candidate != candidates[-1]:
                parent = candidate.parent
                if not parent.exists():
                    continue
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate.resolve()
        except OSError:
            continue

    fallback = get_app_data_dir() / "downloads"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback.resolve()


def _atomic_write_json(file_path: Path, payload: Any) -> None:
    file_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = file_path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
    with tmp_path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, ensure_ascii=False)
    os.replace(tmp_path, file_path)


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, parsed))


def _parse_bounded_int(value: Any, low: int, high: int, field_name: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field_name} must be an integer.") from exc
    if parsed < low or parsed > high:
        raise ValidationError(f"{field_name} must be between {low} and {high}.")
    return parsed


class StateStore:
    """Thread-safe local JSON persistence for configuration and download history."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = data_dir or get_app_data_dir()
        self.config_path = self.data_dir / "config.json"
        self.history_path = self.data_dir / "history.json"
        self._lock = threading.Lock()
        self._config = self._load_config_unlocked()

    def _load_config_unlocked(self) -> AppConfig:
        default_dir = str(get_default_download_dir())
        if not self.config_path.exists():
            cfg = AppConfig(download_dir=default_dir)
            _atomic_write_json(self.config_path, cfg.to_dict())
            return cfg

        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            download_dir = str(resolve_safe_download_dir(data.get("download_dir", default_dir)))
        except (OSError, json.JSONDecodeError, ValidationError):
            download_dir = default_dir
            data = {}

        fragments = _clamp_int(data.get("concurrent_fragments", 4), 1, 16, 4)
        jobs = _clamp_int(data.get("max_concurrent_jobs", 2), 1, 4, 2)
        aria2_conn = _clamp_int(data.get("aria2_connections", 4), 1, 8, 4)
        aria2_split = _clamp_int(data.get("aria2_split", 4), 1, 8, 4)

        container = str(data.get("container_preference", "auto")).lower()
        if container not in CONTAINER_PREFERENCES:
            container = "auto"

        preferred_engine = str(data.get("preferred_engine", "auto")).lower()
        if preferred_engine not in ENGINE_OVERRIDES:
            preferred_engine = "auto"

        preferred_downloader = str(data.get("preferred_downloader", "auto")).lower()
        if preferred_downloader not in DOWNLOADER_OVERRIDES:
            preferred_downloader = "auto"

        cookies_browser = str(data.get("cookies_from_browser", "none")).lower()
        if cookies_browser not in SUPPORTED_COOKIE_BROWSERS:
            cookies_browser = "none"

        cookies_file = ""
        if isinstance(data.get("cookies_file"), str) and data["cookies_file"].strip():
            try:
                cookies_file = validate_cookies_file(data["cookies_file"])
            except ValidationError:
                cookies_file = ""

        raw_tools = data.get("tool_paths") if isinstance(data.get("tool_paths"), dict) else {}
        tool_paths: dict[str, str] = {}
        for key in CONFIGURABLE_TOOLS:
            val = raw_tools.get(key)
            if isinstance(val, str) and val.strip():
                try:
                    cleaned = validate_tool_path(val)
                    if cleaned:
                        tool_paths[key] = cleaned
                except ValidationError:
                    pass

        return AppConfig(
            download_dir=download_dir,
            concurrent_fragments=fragments,
            max_concurrent_jobs=jobs,
            container_preference=container,
            preferred_engine=preferred_engine,
            preferred_downloader=preferred_downloader,
            aria2_connections=aria2_conn,
            aria2_split=aria2_split,
            allow_playlists=bool(data.get("allow_playlists", False)),
            download_subtitles=bool(data.get("download_subtitles", False)),
            cookies_from_browser=cookies_browser,
            cookies_file=cookies_file,
            tool_paths=tool_paths,
        )

    def get_config(self) -> AppConfig:
        with self._lock:
            payload = self._config.to_dict()
            payload["tool_paths"] = dict(self._config.tool_paths)
            return AppConfig(**payload)

    def update_config(self, updates: dict[str, Any]) -> AppConfig:
        with self._lock:
            current = self._config
            new_dir = current.download_dir
            if "download_dir" in updates:
                new_dir = str(resolve_safe_download_dir(str(updates["download_dir"])))

            fragments = current.concurrent_fragments
            if "concurrent_fragments" in updates:
                fragments = _parse_bounded_int(
                    updates["concurrent_fragments"], 1, 16, "concurrent_fragments"
                )

            jobs = current.max_concurrent_jobs
            if "max_concurrent_jobs" in updates:
                jobs = _parse_bounded_int(
                    updates["max_concurrent_jobs"], 1, 4, "max_concurrent_jobs"
                )

            aria2_conn = current.aria2_connections
            if "aria2_connections" in updates:
                aria2_conn = _parse_bounded_int(
                    updates["aria2_connections"], 1, 8, "aria2_connections"
                )

            aria2_split = current.aria2_split
            if "aria2_split" in updates:
                aria2_split = _parse_bounded_int(
                    updates["aria2_split"], 1, 8, "aria2_split"
                )

            container = current.container_preference
            if "container_preference" in updates:
                pref = str(updates["container_preference"]).lower().strip()
                if pref not in CONTAINER_PREFERENCES:
                    raise ValidationError("Container preference must be auto, mp4, or mkv.")
                container = pref

            preferred_engine = current.preferred_engine
            if "preferred_engine" in updates:
                eng = str(updates["preferred_engine"]).lower().strip()
                if eng not in ENGINE_OVERRIDES:
                    raise ValidationError(
                        "Preferred engine must be auto, yt-dlp, streamlink, gallery-dl, or http."
                    )
                preferred_engine = eng

            preferred_downloader = current.preferred_downloader
            if "preferred_downloader" in updates:
                dl = str(updates["preferred_downloader"]).lower().strip()
                if dl not in DOWNLOADER_OVERRIDES:
                    raise ValidationError("Preferred downloader must be auto, native, or aria2.")
                preferred_downloader = dl

            cookies_browser = current.cookies_from_browser
            if "cookies_from_browser" in updates:
                cb = str(updates["cookies_from_browser"] or "none").lower().strip()
                if cb not in SUPPORTED_COOKIE_BROWSERS:
                    raise ValidationError("Unsupported browser selection for cookies.")
                cookies_browser = cb

            cookies_file = current.cookies_file
            if "cookies_file" in updates:
                raw_cf = updates["cookies_file"]
                if raw_cf is None or str(raw_cf).strip() == "":
                    cookies_file = ""
                else:
                    cookies_file = validate_cookies_file(str(raw_cf))

            allow_playlists = current.allow_playlists
            if "allow_playlists" in updates:
                allow_playlists = bool(updates["allow_playlists"])

            download_subtitles = current.download_subtitles
            if "download_subtitles" in updates:
                download_subtitles = bool(updates["download_subtitles"])

            tool_paths = dict(current.tool_paths)
            if "tool_paths" in updates:
                if not isinstance(updates["tool_paths"], dict):
                    raise ValidationError("tool_paths must be an object mapping tool names to paths.")
                for key, raw_val in updates["tool_paths"].items():
                    if key not in CONFIGURABLE_TOOLS:
                        raise ValidationError(f"Unsupported custom tool path key: {key}")
                    if raw_val is None or str(raw_val).strip() == "":
                        tool_paths.pop(key, None)
                    else:
                        tool_paths[key] = validate_tool_path(str(raw_val))

            updated = AppConfig(
                download_dir=new_dir,
                concurrent_fragments=fragments,
                max_concurrent_jobs=jobs,
                container_preference=container,
                preferred_engine=preferred_engine,
                preferred_downloader=preferred_downloader,
                aria2_connections=aria2_conn,
                aria2_split=aria2_split,
                allow_playlists=allow_playlists,
                download_subtitles=download_subtitles,
                cookies_from_browser=cookies_browser,
                cookies_file=cookies_file,
                tool_paths=tool_paths,
            )
            _atomic_write_json(self.config_path, updated.to_dict())
            self._config = updated
            payload = updated.to_dict()
            payload["tool_paths"] = dict(updated.tool_paths)
            return AppConfig(**payload)

    def get_history(self) -> list[dict[str, Any]]:
        with self._lock:
            if not self.history_path.exists():
                return []
            try:
                data = json.loads(self.history_path.read_text(encoding="utf-8"))
                return data if isinstance(data, list) else []
            except (OSError, json.JSONDecodeError):
                return []

    def append_history(self, entry: dict[str, Any]) -> None:
        with self._lock:
            history: list[dict[str, Any]] = []
            if self.history_path.exists():
                try:
                    loaded = json.loads(self.history_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, list):
                        history = loaded
                except (OSError, json.JSONDecodeError):
                    history = []
            history.insert(0, entry)
            history = history[:MAX_HISTORY_ITEMS]
            _atomic_write_json(self.history_path, history)

    def clear_history(self) -> None:
        with self._lock:
            _atomic_write_json(self.history_path, [])
