"""Intelligent Multi-Engine Routing, Site Classification, and Controlled Fallback."""

from __future__ import annotations

import urllib.parse
from pathlib import Path
from typing import Any

from .config import AppConfig
from .deps import DependencyManager
from .extractors import (
    DirectHttpExtractor,
    GalleryDlExtractor,
    StreamlinkExtractor,
    extract_video_info,
)
from .models import (
    ENGINE_OVERRIDES,
    ExtractorUnsupportedError,
    TransientNetworkError,
    ValidationError,
)
from .security import validate_url

LIVE_STREAM_HOSTS = (
    "twitch.tv",
    "kick.com",
    "trovo.live",
    "chaturbate.com",
    "afreecatv.com",
    "dlive.tv",
)

GALLERY_HOSTS = (
    "pixiv.net",
    "danbooru.donmai.us",
    "gelbooru.com",
    "deviantart.com",
    "artstation.com",
    "behance.net",
    "e-hentai.org",
    "flickr.com",
    "500px.com",
    "kemono.su",
    "kemono.cr",
    "coomer.su",
    "rule34.xxx",
)

VIDEO_PLATFORM_HOSTS = (
    "youtube.com",
    "youtu.be",
    "music.youtube.com",
    "vimeo.com",
    "dailymotion.com",
    "tiktok.com",
    "instagram.com",
    "facebook.com",
    "fb.watch",
    "twitter.com",
    "x.com",
    "bilibili.com",
    "soundcloud.com",
    "bandcamp.com",
    "rumble.com",
    "odysee.com",
)

STREAM_MANIFEST_EXTS = {
    ".m3u8",
    ".mpd",
}

DIRECT_MEDIA_EXTS = {
    ".mp4",
    ".m4v",
    ".mkv",
    ".webm",
    ".mov",
    ".avi",
    ".flv",
    ".ts",
    ".mp3",
    ".m4a",
    ".aac",
    ".flac",
    ".opus",
    ".ogg",
    ".wav",
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".avif",
    ".zip",
    ".tar",
    ".gz",
    ".pdf",
}


def _host_matches(host: str, domains: tuple[str, ...]) -> bool:
    clean = host.lower().lstrip("www.")
    return any(clean == dom or clean.endswith(f".{dom}") for dom in domains)


def detect_site_and_route(url: str) -> dict[str, Any]:
    """Classify URL into a likely site category and ordered candidate extraction engines."""
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    path_lower = parsed.path.lower()
    ext = Path(path_lower).suffix

    # 1. Explicit gallery paths on multi-purpose sites (Reddit gallery, Imgur albums)
    if (
        _host_matches(host, GALLERY_HOSTS)
        or ("imgur.com" in host and ("/a/" in path_lower or "/gallery/" in path_lower))
        or ("reddit.com" in host and "/gallery/" in path_lower)
    ):
        return {
            "category": "image_gallery",
            "detected_site": host,
            "candidates": ["gallery-dl", "yt-dlp", "http"],
        }

    # 2. Dedicated live streaming hosts or /live URLs
    if _host_matches(host, LIVE_STREAM_HOSTS) or (
        "dailymotion.com" in host and "/live" in path_lower
    ):
        return {
            "category": "live_stream",
            "detected_site": host,
            "candidates": ["streamlink", "yt-dlp", "http"],
        }

    # 3. Direct HLS / DASH streaming manifests (.m3u8, .mpd)
    if ext in STREAM_MANIFEST_EXTS or ".m3u8" in path_lower or ".mpd" in path_lower:
        return {
            "category": "stream_manifest",
            "detected_site": host,
            "candidates": ["yt-dlp", "streamlink", "http"],
        }

    # 4. Direct media file extension -> Direct HTTP probe first
    if ext in DIRECT_MEDIA_EXTS:
        return {
            "category": "direct_media_url",
            "detected_site": host,
            "candidates": ["http", "yt-dlp"],
        }

    # 5. Known video/audio platforms -> yt-dlp primary
    if _host_matches(host, VIDEO_PLATFORM_HOSTS):
        return {
            "category": "supported_video_site",
            "detected_site": host,
            "candidates": ["yt-dlp", "streamlink", "gallery-dl", "http"],
        }

    # 6. Unknown website -> yt-dlp first, then gallery-dl, then Direct HTTP / Webpage sniffer
    return {
        "category": "unknown_site",
        "detected_site": host,
        "candidates": ["yt-dlp", "gallery-dl", "http"],
    }


def resolve_downloader_backend(
    engine: str,
    quality_option: dict[str, Any],
    preferred_downloader: str,
    aria2_available: bool,
    *,
    is_live: bool = False,
) -> str:
    """Choose optimal download backend (native, aria2, ytdlp, streamlink) respecting compatibility."""
    if engine == "streamlink":
        return "streamlink"
    if engine == "ffmpeg" or quality_option.get("engine") == "ffmpeg":
        return "ffmpeg"
    if engine == "gallery-dl":
        return "native"

    pref = (preferred_downloader or "auto").lower()
    protocol = str(quality_option.get("protocol") or "https").lower()
    http_compatible = protocol in {"http", "https", ""} and not is_live

    if engine == "http" or quality_option.get("engine") == "http":
        if pref == "native":
            return "native"
        if pref == "aria2" and aria2_available:
            return "aria2"
        if aria2_available and quality_option.get("accept_ranges"):
            return "aria2"
        return "native"

    # engine == "yt-dlp":
    if pref == "aria2" and aria2_available and http_compatible and not quality_option.get("extract_audio"):
        return "aria2"
    return "native"


class EngineManager:
    """Coordinates multi-engine URL analysis, controlled fallback, and backend pairing."""

    def __init__(self, *, allow_private_hosts: bool = False) -> None:
        self.allow_private_hosts = allow_private_hosts

    def analyze(
        self,
        raw_url: str,
        cfg: AppConfig,
        *,
        engine_override: str | None = None,
        allow_playlist: bool | None = None,
    ) -> dict[str, Any]:
        validated_url = validate_url(raw_url, allow_private_hosts=self.allow_private_hosts)
        deps_info = DependencyManager(cfg.tool_paths).inspect_all()

        ffmpeg_available = bool(deps_info["ffmpeg_available"])
        aria2_available = bool(deps_info["aria2_available"])
        playlist_flag = cfg.allow_playlists if allow_playlist is None else bool(allow_playlist)

        override = (engine_override or cfg.preferred_engine or "auto").lower().strip()
        if override not in ENGINE_OVERRIDES:
            raise ValidationError(f"Unsupported engine override: {override}")

        route_info = detect_site_and_route(validated_url)
        if override != "auto":
            candidates = [override]
        else:
            candidates = self._filter_available_candidates(
                route_info["candidates"], deps_info
            )

        if not candidates:
            raise RuntimeError(
                "No compatible extraction engine is installed for this URL. Open Settings -> Dependencies to check your tools."
            )

        last_error: Exception | None = None
        attempted: list[str] = []

        for engine_name in candidates:
            attempted.append(engine_name)
            try:
                result = self._run_engine(
                    engine_name,
                    validated_url,
                    cfg,
                    ffmpeg_available=ffmpeg_available,
                    aria2_available=aria2_available,
                    allow_playlist=playlist_flag,
                )
                result["route_category"] = route_info["category"]
                result["engine_override"] = override
                result["attempted_engines"] = attempted
                for opt in result.get("quality_options", []):
                    opt["downloader_backend"] = resolve_downloader_backend(
                        opt.get("engine") or result["engine"],
                        opt,
                        cfg.preferred_downloader,
                        aria2_available,
                        is_live=bool(result.get("is_live")),
                    )
                return result
            except ValidationError as exc:
                # If a primary extractor failed earlier and fallback http sniffer simply found
                # no embedded <video> links, keep cascading/raising the primary extractor's error
                if override == "auto" and engine_name == "http" and last_error is not None:
                    continue
                raise exc
            except TransientNetworkError as exc:
                if override == "auto" and engine_name == "http" and last_error is not None:
                    continue
                raise exc
            except ExtractorUnsupportedError as exc:
                if last_error is None:
                    last_error = exc
                continue
            except Exception as exc:
                if last_error is None or engine_name != "http":
                    last_error = exc
                if override != "auto":
                    raise
                continue

        if last_error is not None:
            raise last_error
        raise ExtractorUnsupportedError("Unable to extract media metadata for this URL.")

    def _filter_available_candidates(
        self, raw_candidates: list[str], deps_info: dict[str, Any]
    ) -> list[str]:
        available_map = {
            "yt-dlp": bool(deps_info.get("ytdlp_available")),
            "streamlink": bool(deps_info.get("streamlink_available")),
            "gallery-dl": bool(deps_info.get("gallerydl_available")),
            "http": True,
        }
        filtered = [c for c in raw_candidates if available_map.get(c, False)]
        if "http" not in filtered:
            filtered.append("http")
        return filtered

    def _run_engine(
        self,
        engine_name: str,
        url: str,
        cfg: AppConfig,
        *,
        ffmpeg_available: bool,
        aria2_available: bool,
        allow_playlist: bool,
    ) -> dict[str, Any]:
        if engine_name == "yt-dlp":
            return extract_video_info(
                url,
                ffmpeg_available=ffmpeg_available,
                container_preference=cfg.container_preference,
                allow_playlist=allow_playlist,
                aria2_available=aria2_available,
                cookies_from_browser=cfg.cookies_from_browser,
                cookies_file=cfg.cookies_file,
                allow_private_hosts=self.allow_private_hosts,
                tool_paths=cfg.tool_paths,
            )
        if engine_name == "streamlink":
            return StreamlinkExtractor(
                cfg.tool_paths.get("streamlink"),
                allow_private_hosts=self.allow_private_hosts,
                cookies_file=cfg.cookies_file,
            ).extract(url)
        if engine_name == "gallery-dl":
            return GalleryDlExtractor(
                cfg.tool_paths.get("gallery-dl"),
                cookies_from_browser=cfg.cookies_from_browser,
                cookies_file=cfg.cookies_file,
                allow_private_hosts=self.allow_private_hosts,
            ).extract(url)
        if engine_name == "http":
            return DirectHttpExtractor(allow_private_hosts=self.allow_private_hosts).extract(
                url,
                aria2_available=aria2_available,
                ffmpeg_available=ffmpeg_available,
                container_preference=cfg.container_preference,
                cookies_from_browser=cfg.cookies_from_browser,
                cookies_file=cfg.cookies_file or None,
                tool_paths=cfg.tool_paths,
            )
        raise ValidationError(f"Unknown extraction engine: {engine_name}")
