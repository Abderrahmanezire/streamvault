"""HTML webpage and HLS manifest media link sniffer for embedded videos and streams."""

from __future__ import annotations

import base64
import html
import json
import re
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from .models import ValidationError
from .security import validate_url

MEDIA_URL_EXT_RE = re.compile(
    r"(?:https?:)?//[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+?\.(?:m3u8|mpd|mp4|m4v|webm|mov|ts|mp3|m4a|aac|ogg|opus)(?:[?#][A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]*)?",
    re.IGNORECASE,
)

PLAYER_CONFIG_KV_RE = re.compile(
    r"""(?:["']?(?:file|src|source|url|video_?url|hls_?url|stream_?url|manifest(?:_?url)?|play_?url|media_?url|mp4(?:_?url)?|hd(?:_?url)?|sd(?:_?url)?|uhd(?:_?url)?|fallback_?url)["']?\s*[:=]\s*["'])([^"'\s<>\\]+(?:\?[^"'\s<>\\]*)?)["']""",
    re.IGNORECASE,
)

PERCENT_MEDIA_URL_RE = re.compile(
    r"""https?%3A%2F%2F[A-Za-z0-9\-._~%]+?(?:\.m3u8|\.mpd|\.mp4|\.webm|\.mov|\.m4a|\.mp3)[A-Za-z0-9\-._~%]*""",
    re.IGNORECASE,
)

KNOWN_EMBED_URL_RE = re.compile(
    r"""(?:https?:)?//(?:www\.|player\.)?(?:youtube\.com/embed/|youtube-nocookie\.com/embed/|player\.vimeo\.com/video/|dailymotion\.com/embed/video/|player\.twitch\.tv/|streamable\.com/e/|iframe\.mediadelivery\.net/embed/|fast\.wistia\.(?:net|com)/embed/)[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+""",
    re.IGNORECASE,
)

ATOB_RE = re.compile(r"""atob\(\s*["']([A-Za-z0-9+/=]{16,1200})["']\s*\)""")

IGNORED_MEDIA_EXTS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".avif",
    ".svg",
    ".ico",
    ".css",
    ".js",
    ".mjs",
    ".woff",
    ".woff2",
    ".ttf",
    ".vtt",
    ".srt",
    ".ass",
    ".json",
    ".xml",
}

MEDIA_EXTENSIONS = {
    ".m3u8",
    ".mpd",
    ".mp4",
    ".m4v",
    ".webm",
    ".mov",
    ".ts",
    ".mp3",
    ".m4a",
    ".aac",
    ".ogg",
    ".opus",
}

MANIFEST_EXTENSIONS = {".m3u8", ".mpd"}

IGNORED_IFRAME_SUBSTRINGS = (
    "doubleclick.net",
    "googlesyndication.com",
    "google-analytics.com",
    "googletagmanager.com",
    "recaptcha",
    "hcaptcha",
    "facebook.com/plugins",
    "platform.twitter.com/widgets",
    "accounts.google.com",
    "challenges.cloudflare.com",
    "adservice.",
    "ads.",
)

VIDEO_EMBED_HOST_HINTS = (
    "youtube.com",
    "youtube-nocookie.com",
    "youtu.be",
    "vimeo.com",
    "dailymotion.com",
    "twitch.tv",
    "streamable.com",
    "rumble.com",
    "odysee.com",
    "bitchute.com",
    "ok.ru",
    "vk.com",
    "rutube.ru",
    "wistia",
    "vidyard",
    "brightcove",
    "jwplayer",
    "jwpcdn",
    "cloudflarestream",
    "mediadelivery.net",
    "loom.com",
    "sproutvideo",
    "vdo",
    "vid",
    "stream",
    "player",
    "embed",
)


def _unescape_js_and_html(raw: str) -> str:
    text = html.unescape(raw)
    text = text.replace("\\/", "/")
    text = re.sub(r"\\u00([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), text)
    text = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), text)
    return text


def _normalize_candidate_url(
    raw_url: Any,
    base_url: str,
    *,
    allow_private_hosts: bool = False,
) -> str | None:
    if not isinstance(raw_url, str):
        return None
    cleaned = html.unescape(raw_url).strip().strip("'\"")
    if not cleaned:
        return None
    lower = cleaned.lower()
    if lower.startswith(("blob:", "data:", "javascript:", "mailto:", "about:", "#")):
        return None
    resolved = urllib.parse.urljoin(base_url, cleaned)
    try:
        return validate_url(resolved, allow_private_hosts=allow_private_hosts)
    except ValidationError:
        return None


def _url_extension(url: str) -> str:
    path = urllib.parse.urlparse(url).path
    return Path(path).suffix.lower()


def _is_ignored_asset(url: str) -> bool:
    return _url_extension(url) in IGNORED_MEDIA_EXTS


def _is_manifest_url(url: str, mime_hint: str = "") -> bool:
    ext = _url_extension(url)
    mime_lower = mime_hint.lower()
    if ext in MANIFEST_EXTENSIONS:
        return True
    if ".m3u8" in url.lower() or ".mpd" in url.lower():
        return True
    return any(
        tok in mime_lower
        for tok in ("application/vnd.apple.mpegurl", "application/x-mpegurl", "application/dash+xml")
    )


def _is_likely_video_iframe(url: str) -> bool:
    lower = url.lower()
    if any(bad in lower for bad in IGNORED_IFRAME_SUBSTRINGS):
        return False
    parsed = urllib.parse.urlparse(lower)
    host = parsed.hostname or ""
    path = parsed.path or ""
    if any(hint in host for hint in VIDEO_EMBED_HOST_HINTS):
        return True
    return any(tok in path for tok in ("/embed", "/player", "/video", "/watch", "/v/", "/e/", "iframe"))


class _HTMLMediaParser(HTMLParser):
    """Collect structured media tags, metadata, scripts, tracks, and iframes from HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.title_chunks: list[str] = []
        self._in_title = False
        self._in_script = False
        self._script_type = ""
        self._script_chunks: list[str] = []

        self.meta_tags: dict[str, list[str]] = {}
        self.video_sources: list[dict[str, str]] = []
        self.iframe_sources: list[str] = []
        self.track_sources: list[dict[str, str]] = []
        self.anchor_media: list[dict[str, str]] = []
        self.scripts: list[str] = []
        self.json_ld_blocks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs if k}

        if tag_l == "title":
            self._in_title = True
            return

        if tag_l == "meta":
            key = (attr_map.get("property") or attr_map.get("name") or "").strip().lower()
            content = attr_map.get("content", "").strip()
            if key and content:
                self.meta_tags.setdefault(key, []).append(content)
            return

        if tag_l == "video":
            poster = attr_map.get("poster", "").strip()
            if poster:
                self.meta_tags.setdefault("video:poster", []).append(poster)
            for attr_key in ("src", "data-src", "data-video-src", "data-url", "data-hls", "data-mp4"):
                val = attr_map.get(attr_key, "").strip()
                if val:
                    self.video_sources.append(
                        {
                            "url": val,
                            "mime": attr_map.get("type", "").strip(),
                            "label": attr_map.get("title", "").strip() or attr_map.get("label", "").strip(),
                            "source_kind": "video_tag",
                        }
                    )
            data_setup = attr_map.get("data-setup", "").strip()
            if data_setup:
                try:
                    setup_obj = json.loads(html.unescape(data_setup))
                    if isinstance(setup_obj, dict):
                        for src_item in setup_obj.get("sources") or []:
                            if isinstance(src_item, dict) and src_item.get("src"):
                                self.video_sources.append(
                                    {
                                        "url": str(src_item["src"]),
                                        "mime": str(src_item.get("type") or ""),
                                        "label": str(src_item.get("label") or src_item.get("res") or ""),
                                        "source_kind": "videojs_setup",
                                    }
                                )
                except (json.JSONDecodeError, TypeError, ValueError):
                    pass
            return

        if tag_l == "source":
            for attr_key in ("src", "data-src", "data-url"):
                val = attr_map.get(attr_key, "").strip()
                if val:
                    label = attr_map.get("label") or attr_map.get("res") or attr_map.get("size") or ""
                    self.video_sources.append(
                        {
                            "url": val,
                            "mime": attr_map.get("type", "").strip(),
                            "label": label.strip(),
                            "source_kind": "source_tag",
                        }
                    )
            return

        if tag_l == "track":
            kind = attr_map.get("kind", "").strip().lower()
            src = attr_map.get("src", "").strip()
            if src and kind in {"", "subtitles", "captions"}:
                self.track_sources.append(
                    {
                        "url": src,
                        "lang": attr_map.get("srclang", "").strip() or "und",
                        "label": attr_map.get("label", "").strip(),
                    }
                )
            return

        if tag_l in {"iframe", "embed"}:
            for attr_key in ("src", "data-src", "data-lazy-src", "data-url"):
                val = attr_map.get(attr_key, "").strip()
                if val:
                    self.iframe_sources.append(val)
                    break
            return

        if tag_l == "object":
            data_val = attr_map.get("data", "").strip()
            if data_val:
                self.iframe_sources.append(data_val)
            return

        if tag_l == "a":
            href = attr_map.get("href", "").strip()
            if href:
                ext = Path(urllib.parse.urlparse(href).path).suffix.lower()
                if ext in MEDIA_EXTENSIONS:
                    self.anchor_media.append(
                        {
                            "url": href,
                            "mime": attr_map.get("type", "").strip(),
                            "label": "",
                            "source_kind": "anchor_link",
                        }
                    )
            return

        if tag_l == "script":
            self._in_script = True
            self._script_type = attr_map.get("type", "").strip().lower()
            self._script_chunks = []

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l == "title":
            self._in_title = False
        elif tag_l == "script" and self._in_script:
            body = "".join(self._script_chunks)
            if body.strip():
                if self._script_type == "application/ld+json":
                    self.json_ld_blocks.append(body)
                else:
                    self.scripts.append(body)
            self._in_script = False
            self._script_type = ""
            self._script_chunks = []

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_chunks.append(data)
        elif self._in_script:
            self._script_chunks.append(data)


def _walk_json_ld(node: Any, out: dict[str, Any]) -> None:
    if isinstance(node, list):
        for item in node:
            _walk_json_ld(item, out)
        return
    if not isinstance(node, dict):
        return

    if not out.get("title") and isinstance(node.get("name"), str):
        out["title"] = node["name"].strip()

    thumb = node.get("thumbnailUrl")
    if not out.get("thumbnail"):
        if isinstance(thumb, str) and thumb.strip():
            out["thumbnail"] = thumb.strip()
        elif isinstance(thumb, list) and thumb and isinstance(thumb[0], str):
            out["thumbnail"] = thumb[0].strip()

    for key in ("contentUrl", "url"):
        val = node.get(key)
        if isinstance(val, str) and val.strip():
            if key == "contentUrl" or Path(urllib.parse.urlparse(val).path).suffix.lower() in MEDIA_EXTENSIONS:
                out["direct"].append(val.strip())

    embed_val = node.get("embedUrl")
    if isinstance(embed_val, str) and embed_val.strip():
        out["iframes"].append(embed_val.strip())

    for v in node.values():
        if isinstance(v, (dict, list)):
            _walk_json_ld(v, out)


def extract_media_candidates_from_html(
    html_text: str,
    base_url: str,
    *,
    allow_private_hosts: bool = False,
) -> dict[str, Any]:
    """Extract genuine video, manifest, metadata, subtitle, and iframe URLs from an HTML page."""
    parser = _HTMLMediaParser()
    parser.feed(html_text)
    parser.close()

    og_title = (
        (parser.meta_tags.get("og:title") or [None])[0]
        or (parser.meta_tags.get("twitter:title") or [None])[0]
        or "".join(parser.title_chunks).strip()
    )
    page_title = html.unescape(og_title).strip() if og_title else ""

    raw_thumb = (
        (parser.meta_tags.get("og:image") or [None])[0]
        or (parser.meta_tags.get("twitter:image") or [None])[0]
        or (parser.meta_tags.get("video:poster") or [None])[0]
    )
    page_thumbnail = (
        _normalize_candidate_url(raw_thumb, base_url, allow_private_hosts=allow_private_hosts)
        if raw_thumb
        else None
    )

    json_ld_findings: dict[str, Any] = {"direct": [], "iframes": [], "title": "", "thumbnail": ""}
    for block in parser.json_ld_blocks:
        cleaned_block = html.unescape(block).strip()
        try:
            parsed_json = json.loads(cleaned_block)
            _walk_json_ld(parsed_json, json_ld_findings)
        except json.JSONDecodeError:
            pass

    if not page_title and json_ld_findings["title"]:
        page_title = html.unescape(json_ld_findings["title"])
    if not page_thumbnail and json_ld_findings["thumbnail"]:
        page_thumbnail = _normalize_candidate_url(
            json_ld_findings["thumbnail"], base_url, allow_private_hosts=allow_private_hosts
        )

    subtitles: list[dict[str, Any]] = []
    seen_subs: set[str] = set()
    for tr in parser.track_sources:
        sub_url = _normalize_candidate_url(
            tr["url"], base_url, allow_private_hosts=allow_private_hosts
        )
        if sub_url and sub_url not in seen_subs:
            seen_subs.add(sub_url)
            ext = _url_extension(sub_url).lstrip(".") or "vtt"
            subtitles.append({"lang": tr["lang"], "auto": False, "exts": [ext], "url": sub_url})

    raw_direct_entries: list[dict[str, str]] = []
    raw_direct_entries.extend(parser.video_sources)

    for meta_key in ("og:video:secure_url", "og:video:url", "og:video", "twitter:player:stream"):
        for val in parser.meta_tags.get(meta_key, []):
            raw_direct_entries.append(
                {"url": val, "mime": "", "label": "", "source_kind": "meta_tag"}
            )

    for val in json_ld_findings["direct"]:
        raw_direct_entries.append(
            {"url": val, "mime": "", "label": "", "source_kind": "json_ld"}
        )

    raw_direct_entries.extend(parser.anchor_media)

    raw_iframes: list[str] = list(parser.iframe_sources)
    raw_iframes.extend(json_ld_findings["iframes"])
    for val in parser.meta_tags.get("twitter:player", []):
        raw_iframes.append(val)

    # Inspect inline scripts for player configs, escaped media URLs, base64 strings, and embed URLs
    script_corpus = "\n".join(parser.scripts)
    if script_corpus:
        normalized_scripts = _unescape_js_and_html(script_corpus)

        for match in PLAYER_CONFIG_KV_RE.finditer(normalized_scripts):
            candidate = match.group(1)
            if not _is_ignored_asset(candidate):
                ext = Path(urllib.parse.urlparse(candidate).path).suffix.lower()
                if ext in MEDIA_EXTENSIONS or ".m3u8" in candidate.lower() or ".mpd" in candidate.lower() or candidate.startswith(("http://", "https://", "//")):
                    raw_direct_entries.append(
                        {"url": candidate, "mime": "", "label": "", "source_kind": "js_config"}
                    )

        for match in MEDIA_URL_EXT_RE.finditer(normalized_scripts):
            candidate = match.group(0)
            if not _is_ignored_asset(candidate):
                raw_direct_entries.append(
                    {"url": candidate, "mime": "", "label": "", "source_kind": "script_url"}
                )

        for match in ATOB_RE.finditer(normalized_scripts):
            b64_token = match.group(1)
            try:
                decoded = base64.b64decode(b64_token, validate=True).decode("utf-8", errors="ignore").strip()
            except Exception:
                continue
            if decoded.startswith(("http://", "https://", "//")) and not _is_ignored_asset(decoded):
                ext = Path(urllib.parse.urlparse(decoded).path).suffix.lower()
                if ext in MEDIA_EXTENSIONS or ".m3u8" in decoded.lower() or ".mpd" in decoded.lower():
                    raw_direct_entries.append(
                        {"url": decoded, "mime": "", "label": "", "source_kind": "script_atob"}
                    )

        for match in KNOWN_EMBED_URL_RE.finditer(normalized_scripts):
            raw_iframes.append(match.group(0))

    # Fallback: scan entire raw HTML for unparsed escaped or percent-encoded media URLs
    normalized_html = _unescape_js_and_html(html_text)
    for match in MEDIA_URL_EXT_RE.finditer(normalized_html):
        candidate = match.group(0)
        if not _is_ignored_asset(candidate):
            raw_direct_entries.append(
                {"url": candidate, "mime": "", "label": "", "source_kind": "html_scan"}
            )
    for match in PERCENT_MEDIA_URL_RE.finditer(normalized_html):
        decoded_pct = urllib.parse.unquote(match.group(0))
        if not _is_ignored_asset(decoded_pct):
            raw_direct_entries.append(
                {"url": decoded_pct, "mime": "", "label": "", "source_kind": "html_scan"}
            )

    direct_urls: list[dict[str, str]] = []
    manifest_urls: list[dict[str, str]] = []
    seen_media: set[str] = set()

    for entry in raw_direct_entries:
        norm = _normalize_candidate_url(
            entry["url"], base_url, allow_private_hosts=allow_private_hosts
        )
        if not norm or norm in seen_media or _is_ignored_asset(norm):
            continue
        if entry.get("source_kind") in {"script_url", "html_scan"} and "?" not in norm and "&" not in norm:
            if any(existing.startswith((f"{norm}?", f"{norm}&")) for existing in seen_media):
                continue
        seen_media.add(norm)
        item = {
            "url": norm,
            "mime": entry.get("mime", ""),
            "label": entry.get("label", ""),
            "source_kind": entry.get("source_kind", "html"),
        }
        if _is_manifest_url(norm, entry.get("mime", "")):
            manifest_urls.append(item)
        else:
            direct_urls.append(item)

    iframe_urls: list[str] = []
    seen_iframes: set[str] = set()
    page_norm = _normalize_candidate_url(base_url, base_url, allow_private_hosts=allow_private_hosts)
    for raw_iframe in raw_iframes:
        norm = _normalize_candidate_url(
            raw_iframe, base_url, allow_private_hosts=allow_private_hosts
        )
        if not norm or norm in seen_iframes or norm == page_norm:
            continue
        if _is_likely_video_iframe(norm):
            seen_iframes.add(norm)
            iframe_urls.append(norm)

    return {
        "title": page_title,
        "thumbnail": page_thumbnail,
        "subtitles": subtitles,
        "manifest_urls": manifest_urls,
        "direct_urls": direct_urls,
        "iframe_urls": iframe_urls,
    }


def _parse_hls_attributes(attr_line: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for key, quoted_val, unquoted_val in re.findall(
        r'([A-Z0-9\-]+)=(?:"([^"]*)"|([^,\s]*))', attr_line
    ):
        attrs[key] = quoted_val if quoted_val != "" else unquoted_val
    return attrs


def parse_hls_master_playlist(
    m3u8_text: str,
    manifest_url: str,
    *,
    allow_private_hosts: bool = False,
) -> list[dict[str, Any]]:
    """Parse genuine resolution/bitrate variants from an HLS .m3u8 playlist."""
    lines = [line.strip() for line in m3u8_text.splitlines() if line.strip()]
    variants: list[dict[str, Any]] = []
    pending_attrs: dict[str, str] | None = None

    for line in lines:
        if line.startswith("#EXT-X-STREAM-INF:"):
            pending_attrs = _parse_hls_attributes(line.split(":", 1)[1])
            continue
        if line.startswith("#"):
            continue
        if pending_attrs is not None:
            resolved = _normalize_candidate_url(
                line, manifest_url, allow_private_hosts=allow_private_hosts
            )
            if resolved:
                res_str = pending_attrs.get("RESOLUTION", "")
                width: int | None = None
                height: int | None = None
                res_p: int | None = None
                if "x" in res_str.lower():
                    parts = res_str.lower().split("x", 1)
                    try:
                        width = int(parts[0])
                        height = int(parts[1])
                        res_p = min(width, height) if width and height else height
                    except ValueError:
                        width = height = res_p = None
                bw = pending_attrs.get("BANDWIDTH")
                tbr = round(int(bw) / 1000.0, 1) if bw and bw.isdigit() else None
                fps_raw = pending_attrs.get("FRAME-RATE")
                fps: int | None = None
                if fps_raw:
                    try:
                        fps = int(round(float(fps_raw)))
                    except ValueError:
                        fps = None
                codecs = pending_attrs.get("CODECS", "")
                variants.append(
                    {
                        "url": resolved,
                        "width": width,
                        "height": height,
                        "resolution_p": res_p,
                        "tbr": tbr,
                        "fps": fps,
                        "codecs": codecs,
                    }
                )
            pending_attrs = None

    if variants:
        variants.sort(
            key=lambda v: (v.get("resolution_p") or 0, v.get("tbr") or 0),
            reverse=True,
        )
        return variants

    # Media playlist (#EXTINF segments directly inside manifest_url)
    if any(line.startswith("#EXTINF") for line in lines):
        return [
            {
                "url": manifest_url,
                "width": None,
                "height": None,
                "resolution_p": None,
                "tbr": None,
                "fps": None,
                "codecs": "",
            }
        ]
    return []
