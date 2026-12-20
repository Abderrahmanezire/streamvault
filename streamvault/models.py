"""Core constants, exceptions, and state definitions for StreamVault."""

from __future__ import annotations

APP_NAME = "StreamVault"
APP_VERSION = "2.0.0"
DEFAULT_PORT = 5050
MAX_URL_LENGTH = 2048
MAX_HISTORY_ITEMS = 250
PROGRESS_THROTTLE_SEC = 0.15

TASK_STATUSES = (
    "queued",
    "extracting",
    "retrieving_formats",
    "downloading",
    "processing",
    "completed",
    "paused",
    "cancelled",
    "failed",
)

ACTIVE_STATUSES = {"queued", "extracting", "retrieving_formats", "downloading", "processing"}
TERMINAL_STATUSES = {"completed", "cancelled", "failed"}

ENGINE_OVERRIDES = ("auto", "yt-dlp", "streamlink", "gallery-dl", "http")
DOWNLOADER_OVERRIDES = ("auto", "native", "aria2")
CONTAINER_PREFERENCES = ("auto", "mp4", "mkv")
SUPPORTED_COOKIE_BROWSERS = (
    "none",
    "chrome",
    "edge",
    "firefox",
    "brave",
    "opera",
    "chromium",
    "vivaldi",
    "safari",
)


class ValidationError(ValueError):
    """Raised when user-supplied input or network target fails validation."""


class DownloadCancelledError(Exception):
    """Raised inside download/extractor hooks to abort an active download cleanly."""


class DownloadPausedError(Exception):
    """Raised inside download hooks when a job is paused by the user."""


class ExtractorUnsupportedError(Exception):
    """Raised when an extractor explicitly does not support the submitted URL."""


class TransientNetworkError(Exception):
    """Raised on temporary HTTP/socket failures eligible for retry or controlled fallback."""
