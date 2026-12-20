"""StreamVault — Multi-engine local media download manager package."""

from __future__ import annotations

from .config import AppConfig, StateStore
from .deps import (
    PIP_WHITELIST,
    DependencyManager,
    detect_aria2,
    detect_deno,
    detect_ffmpeg,
    detect_gallery_dl,
    detect_streamlink,
    detect_ytdlp_version,
)
from .engine_manager import EngineManager, detect_site_and_route
from .extractors import build_quality_options, extract_video_info, parse_formats
from .http_downloader import HttpDownloader, probe_direct_url
from .models import (
    APP_NAME,
    APP_VERSION,
    DEFAULT_PORT,
    DOWNLOADER_OVERRIDES,
    ENGINE_OVERRIDES,
    TASK_STATUSES,
    DownloadCancelledError,
    DownloadPausedError,
    ExtractorUnsupportedError,
    TransientNetworkError,
    ValidationError,
)
from .queue_manager import DownloadManager
from .security import (
    classify_error,
    ensure_path_within_dir,
    resolve_safe_download_dir,
    resolve_unique_stem,
    sanitize_filename,
    validate_url,
)
from .server import create_app

__all__ = [
    "APP_NAME",
    "APP_VERSION",
    "DEFAULT_PORT",
    "ENGINE_OVERRIDES",
    "DOWNLOADER_OVERRIDES",
    "TASK_STATUSES",
    "PIP_WHITELIST",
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
    "detect_streamlink",
    "detect_gallery_dl",
    "detect_aria2",
    "detect_deno",
    "detect_site_and_route",
    "probe_direct_url",
    "parse_formats",
    "build_quality_options",
    "extract_video_info",
    "create_app",
]
