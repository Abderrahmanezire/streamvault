"""Security validation, path confinement, filename sanitization, and error classification."""

from __future__ import annotations

import errno
import ipaddress
import os
import re
import socket
import sys
import urllib.parse
from pathlib import Path
from typing import Any

from .models import (
    DownloadCancelledError,
    DownloadPausedError,
    MAX_URL_LENGTH,
    ValidationError,
)

WINDOWS_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
SYSTEM_FORBIDDEN_DIRS = {
    Path("/"),
    Path("/bin"),
    Path("/sbin"),
    Path("/usr"),
    Path("/etc"),
    Path("/var"),
    Path("/lib"),
    Path("/lib64"),
    Path("/boot"),
    Path("/dev"),
    Path("/proc"),
    Path("/sys"),
    Path("/System"),
}
PRIVATE_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".arpa")


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def verify_host_public(hostname: str, port: int | None = None, *, allow_private_hosts: bool = False) -> None:
    """Reject loopback, link-local, private-network, and internal hostnames/IPs."""
    if allow_private_hosts:
        return

    lower_host = hostname.strip().lower().rstrip(".")
    if not lower_host:
        raise ValidationError("URL is missing a valid domain name.")

    if lower_host == "localhost" or any(lower_host.endswith(suffix) for suffix in PRIVATE_HOST_SUFFIXES):
        raise ValidationError("Local or internal network addresses cannot be accessed.")

    # Direct IP literal check (strip IPv6 brackets if passed directly)
    bare_host = lower_host.strip("[]")
    try:
        ip_obj = ipaddress.ip_address(bare_host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if _is_disallowed_ip(ip_obj):
            raise ValidationError("Private, loopback, or link-local IP addresses are not allowed.")
        return

    # DNS check when resolvable locally (gracefully skips if offline/unresolvable during validation;
    # HTTP downloader re-verifies DNS at connect time)
    try:
        addr_infos = socket.getaddrinfo(bare_host, port or 80, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return

    for _family, _socktype, _proto, _canonname, sockaddr in addr_infos:
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0]).split("%")[0]
        try:
            resolved_ip = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if _is_disallowed_ip(resolved_ip):
            raise ValidationError("Target host resolves to a restricted private or local address.")


def validate_url(raw_url: Any, *, allow_private_hosts: bool = False) -> str:
    """Validate that input is a safe HTTP/HTTPS URL targeting a public host."""
    if not isinstance(raw_url, str):
        raise ValidationError("Please provide a media URL.")

    url = raw_url.strip()
    if not url:
        raise ValidationError("URL cannot be empty.")
    if len(url) > MAX_URL_LENGTH:
        raise ValidationError("URL exceeds maximum allowed length.")
    if url.startswith("-"):
        raise ValidationError("Invalid URL format.")
    if any(ch in url for ch in ("\r", "\n", "\x00", "\t")):
        raise ValidationError("URL contains invalid control characters.")
    if any(ch.isspace() for ch in url):
        raise ValidationError("URL must not contain spaces.")

    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValidationError("Only http:// and https:// URLs are supported.")
    if not parsed.netloc or not parsed.hostname:
        raise ValidationError("URL is missing a valid domain name.")

    verify_host_public(parsed.hostname, parsed.port, allow_private_hosts=allow_private_hosts)
    return url


def sanitize_filename(name: str, max_length: int = 150, default: str = "media") -> str:
    """Sanitize a media title or filename stem into a safe cross-platform name."""
    if not isinstance(name, str):
        return default
    cleaned = name.replace("/", " ").replace("\\", " ")
    cleaned = WINDOWS_INVALID_CHARS.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(". ")

    if not cleaned:
        cleaned = default

    stem_upper = cleaned.split(".")[0].upper()
    if stem_upper in WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"

    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(". ")

    return cleaned or default


def sanitize_filename_with_ext(filename: str, fallback_stem: str = "download", default_ext: str = "") -> str:
    """Sanitize a filename while preserving a clean file extension."""
    raw = str(filename or "").strip()
    raw = os.path.basename(raw)
    if "/" in raw or "\\" in raw:
        raw = raw.replace("\\", "/").split("/")[-1]
    path_obj = Path(raw)
    raw_stem = path_obj.stem or fallback_stem
    raw_ext = path_obj.suffix.lstrip(".")
    safe_stem = sanitize_filename(raw_stem, max_length=130, default=fallback_stem)
    safe_ext = re.sub(r"[^a-zA-Z0-9]", "", raw_ext or default_ext)[:12].lower()
    if safe_ext:
        return f"{safe_stem}.{safe_ext}"
    return safe_stem


def resolve_safe_download_dir(raw_path: str) -> Path:
    """Validate and resolve a user-configured download directory safely."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValidationError("Download directory path cannot be empty.")
    if "\x00" in raw_path:
        raise ValidationError("Download directory path contains invalid characters.")

    try:
        resolved = Path(raw_path.strip()).expanduser().resolve()
    except (OSError, RuntimeError) as exc:
        raise ValidationError("Invalid download directory path.") from exc

    if resolved in SYSTEM_FORBIDDEN_DIRS:
        raise ValidationError("System root directories cannot be used as download targets.")

    if sys.platform == "win32":
        lower_str = str(resolved).lower()
        win_dir = os.environ.get("WINDIR", r"C:\Windows").lower()
        if lower_str == win_dir or lower_str.startswith(win_dir + "\\"):
            raise ValidationError("System directories cannot be used as download targets.")

    try:
        resolved.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValidationError(f"Cannot create or access directory: {exc.strerror or exc}") from exc

    if not resolved.is_dir():
        raise ValidationError("Download destination must be a directory.")

    if not os.access(resolved, os.W_OK | os.X_OK):
        raise ValidationError("Download directory is not writable.")

    return resolved


def ensure_path_within_dir(target_path: Path, base_dir: Path) -> Path:
    """Ensure a file path stays strictly inside the configured download directory."""
    resolved_base = base_dir.resolve()
    resolved_target = target_path.resolve()
    if not resolved_target.is_relative_to(resolved_base):
        raise ValidationError("Refusing access outside configured download directory.")
    return resolved_target


def resolve_unique_stem(output_dir: Path, safe_title: str) -> str:
    """Return a collision-free filename stem inside output_dir."""
    base = sanitize_filename(safe_title, default="video")
    existing_stems = {p.stem for p in output_dir.iterdir() if p.is_file()}
    if base not in existing_stems:
        return base
    counter = 2
    while f"{base} ({counter})" in existing_stems:
        counter += 1
    return f"{base} ({counter})"


def resolve_unique_filepath(output_dir: Path, filename: str) -> Path:
    """Return a collision-free file Path strictly inside output_dir."""
    clean_name = sanitize_filename_with_ext(filename)
    candidate = ensure_path_within_dir(output_dir / clean_name, output_dir)
    if not candidate.exists() and not candidate.with_name(candidate.name + ".part").exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    counter = 2
    while True:
        alt = ensure_path_within_dir(output_dir / f"{stem} ({counter}){suffix}", output_dir)
        if not alt.exists() and not alt.with_name(alt.name + ".part").exists():
            return alt
        counter += 1


def validate_tool_path(raw_path: str) -> str:
    """Validate an optional user-supplied executable path safely."""
    text = str(raw_path or "").strip()
    if not text:
        return ""
    if "\x00" in text or any(ch in text for ch in ("\r", "\n")):
        raise ValidationError("Executable path contains invalid characters.")
    candidate = Path(text).expanduser().resolve()
    if not candidate.exists() or not candidate.is_file():
        raise ValidationError(f"Executable not found at: {candidate}")
    return str(candidate)


def validate_cookies_file(raw_path: str) -> str:
    """Validate an optional user-supplied Netscape cookies.txt file path safely."""
    text = str(raw_path or "").strip()
    if not text:
        return ""
    if "\x00" in text or any(ch in text for ch in ("\r", "\n")):
        raise ValidationError("Cookies file path contains invalid characters.")
    candidate = Path(text).expanduser().resolve()
    if not candidate.exists() or not candidate.is_file():
        raise ValidationError(f"Cookies file not found at: {candidate}")
    return str(candidate)


def _clean_error_detail(raw_msg: str, max_len: int = 240) -> str:
    """Return a concise single-line diagnostic without tracebacks or ANSI codes."""
    cleaned = re.sub(r"\x1b\[[0-9;]*m", "", str(raw_msg or "")).strip()
    lines = [
        ln.strip()
        for ln in cleaned.splitlines()
        if ln.strip() and not ln.strip().startswith(("File \"", "Traceback (most recent call last)"))
    ]
    summary = lines[-1] if len(lines) > 1 and lines[-1].startswith("ERROR:") else (" ".join(lines) if lines else "")
    summary = re.sub(r"^ERROR:\s*", "", summary).strip()
    summary = re.sub(r"\s+", " ", summary)
    if len(summary) > max_len:
        summary = summary[: max_len - 3].rstrip() + "..."
    return summary


def classify_error(exc: Exception) -> tuple[str, str]:
    """Map yt-dlp, Streamlink, gallery-dl, aria2, HTTP, FFmpeg, and OS errors cleanly."""
    if isinstance(exc, DownloadCancelledError):
        return "cancelled", "Download cancelled by user."

    if isinstance(exc, DownloadPausedError):
        return "paused", "Download paused by user."

    if isinstance(exc, ValidationError):
        return "validation_error", str(exc)

    if isinstance(exc, OSError):
        if exc.errno == errno.ENOSPC:
            return "disk_full", "Insufficient disk space in the download directory."
        if exc.errno in (errno.EACCES, errno.EPERM):
            return "permission_denied", "Permission denied while writing to the download directory."

    raw_msg = str(exc)
    lower = raw_msg.lower()
    detail = _clean_error_detail(raw_msg)

    if "no space left" in lower or "disk full" in lower:
        return "disk_full", "Insufficient disk space in the download directory."
    if "html page instead of a downloadable" in lower or "not a downloadable file" in lower:
        return (
            "html_not_media",
            "The URL returned a webpage instead of a downloadable media file.",
        )
    if "sign in to confirm you're not a bot" in lower or "confirm you are not a bot" in lower:
        return (
            "bot_check_required",
            "Source requested bot verification. Choose your browser under Settings -> Browser Cookies (or install Deno) and retry.",
        )
    if "http error 403" in lower or "403 forbidden" in lower or "access denied by server" in lower:
        return (
            "http_forbidden",
            f"Server returned HTTP 403 Forbidden ({detail}). Try Browser Cookies or switching engine in Settings."
            if detail
            else "Server returned HTTP 403 Forbidden. Try selecting your browser cookies or switching extraction engine in Settings.",
        )
    if (
        "private video" in lower
        or "this video is private" in lower
        or "sign in to confirm your age" in lower
        or "age-restricted" in lower
        or "inappropriate for some users" in lower
        or "login required" in lower
        or "unauthorized" in lower
        or "http error 401" in lower
    ):
        return (
            "auth_required",
            f"Authentication required by source ({detail}). Select Browser Cookies or a cookies.txt file in Settings."
            if detail
            else "Source platform denied unauthenticated access. Select your browser cookies or a cookies.txt file in Settings.",
        )
    if (
        "video unavailable" in lower
        or "this video has been removed" in lower
        or "does not exist" in lower
        or "terminated" in lower
        or "no playable streams" in lower
        or "stream is offline" in lower
        or "http error 404" in lower
        or "http error 410" in lower
    ):
        return "unavailable", detail or "This media or live stream is currently offline or unavailable."
    if "not available in your country" in lower or ("geo" in lower and "restrict" in lower):
        return "geo_restricted", detail or "This content is restricted in your geographic region."
    if (
        "unsupported url" in lower
        or "no plugin can handle url" in lower
        or "no suitable extractor" in lower
    ):
        return (
            "unsupported_url",
            detail or "This URL is not supported by the selected engine or does not expose downloadable media.",
        )
    if "drm" in lower or "widevine" in lower:
        return "drm_protected", "This content is DRM-protected and cannot be downloaded."
    if any(
        tok in lower
        for tok in (
            "ffmpeg not installed",
            "ffmpeg is not installed",
            "ffmpeg is required",
            "ffmpeg not found",
            "ffprobe is not installed",
            "ffprobe not found",
            "ffmpeg stream download failed",
            "postprocessing",
        )
    ):
        return (
            "ffmpeg_error",
            detail or "FFmpeg is required for merging streams or audio conversion. Verify FFmpeg is installed.",
        )
    if (
        "timed out" in lower
        or "timeout" in lower
        or "connection" in lower
        or "ssl" in lower
        or "temporary failure in name resolution" in lower
        or "unable to download webpage" in lower
        or "http error 5" in lower
        or "http error 429" in lower
        or "remote end closed" in lower
    ):
        return (
            "network_error",
            detail or "Network error while communicating with the media server. Please try again.",
        )

    return "extraction_or_download_error", detail or "Unable to process this URL."
