"""Independent native HTTP/HTTPS downloader with probe, validated redirects, Range resume, and retries."""

from __future__ import annotations

import email.message
import http.cookiejar
import mimetypes
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .models import (
    DownloadCancelledError,
    DownloadPausedError,
    PROGRESS_THROTTLE_SEC,
    TransientNetworkError,
    ValidationError,
)
from .security import (
    ensure_path_within_dir,
    resolve_unique_filepath,
    sanitize_filename_with_ext,
    validate_url,
)

try:
    import requests

    REQUESTS_AVAILABLE = True
except ImportError:
    requests = None  # type: ignore[assignment]
    REQUESTS_AVAILABLE = False

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MAX_REDIRECTS = 6
HTML_CONTENT_TYPES = {"text/html", "application/xhtml+xml"}
DIRECT_MEDIA_EXTENSIONS = {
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


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


def _parse_content_disposition_filename(header_val: str | None) -> str | None:
    if not header_val:
        return None
    # Try RFC 5987 filename*=UTF-8''...
    ext_match = re.search(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)", header_val)
    if ext_match:
        decoded = urllib.parse.unquote(ext_match.group(1).strip().strip('"'))
        if decoded:
            return decoded

    msg = email.message.Message()
    msg["content-disposition"] = header_val
    param = msg.get_param("filename", header="content-disposition")
    if isinstance(param, tuple):
        param = param[2]
    if isinstance(param, str) and param.strip():
        return urllib.parse.unquote(param.strip().strip('"'))
    return None


def _parse_content_range_total(header_val: str | None) -> int | None:
    if not header_val:
        return None
    match = re.search(r"/(\d+)$", header_val.strip())
    if match:
        try:
            total = int(match.group(1))
            return total if total > 0 else None
        except ValueError:
            return None
    return None


def _guess_extension_from_mime(content_type: str) -> str:
    clean_ct = content_type.split(";")[0].strip().lower()
    overrides = {
        "video/mp4": "mp4",
        "video/webm": "webm",
        "video/x-matroska": "mkv",
        "video/quicktime": "mov",
        "audio/mpeg": "mp3",
        "audio/mp4": "m4a",
        "audio/ogg": "ogg",
        "audio/opus": "opus",
        "audio/flac": "flac",
        "image/jpeg": "jpg",
        "image/png": "png",
        "image/webp": "webp",
        "image/gif": "gif",
        "application/zip": "zip",
    }
    if clean_ct in overrides:
        return overrides[clean_ct]
    guessed = mimetypes.guess_extension(clean_ct)
    return guessed.lstrip(".") if guessed else ""


def _resolve_filename(
    url: str, headers: dict[str, str], requested_filename: str | None = None
) -> str:
    if requested_filename:
        return sanitize_filename_with_ext(requested_filename)

    cd_name = _parse_content_disposition_filename(headers.get("content-disposition"))
    if cd_name:
        return sanitize_filename_with_ext(cd_name)

    parsed = urllib.parse.urlparse(url)
    path_name = urllib.parse.unquote(Path(parsed.path).name)
    content_type = headers.get("content-type", "")
    default_ext = _guess_extension_from_mime(content_type)
    if path_name and path_name not in {"/", ""}:
        return sanitize_filename_with_ext(path_name, fallback_stem="download", default_ext=default_ext)

    host_stem = (parsed.hostname or "download").replace(".", "_")
    if default_ext:
        return f"{sanitize_filename_with_ext(host_stem)}.{default_ext}"
    return sanitize_filename_with_ext(host_stem, default_ext="bin")


def _load_cookie_jar(cookies_file: str | None) -> http.cookiejar.MozillaCookieJar | None:
    if not cookies_file:
        return None
    jar = http.cookiejar.MozillaCookieJar()
    try:
        jar.load(cookies_file, ignore_discard=True, ignore_expires=True)
        for cookie in jar:
            if cookie.expires == 0:
                cookie.expires = None
        return jar
    except Exception:
        return None


def _http_open_no_redirect(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
    cookies_file: str | None = None,
) -> tuple[int, dict[str, str], Any]:
    """Open an HTTP request without automatically following redirects."""
    parsed = urllib.parse.urlparse(url)
    default_referer = f"{parsed.scheme}://{parsed.netloc}/" if parsed.scheme and parsed.netloc else ""
    req_headers: dict[str, str] = {
        "User-Agent": USER_AGENT,
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if default_referer:
        req_headers["Referer"] = default_referer
    if headers:
        req_headers.update(headers)

    cookie_jar = _load_cookie_jar(cookies_file)

    if REQUESTS_AVAILABLE and requests is not None:
        resp = requests.request(
            method=method,
            url=url,
            headers=req_headers,
            cookies=cookie_jar,
            stream=True,
            allow_redirects=False,
            timeout=timeout,
        )
        lower_headers = {k.lower(): v for k, v in resp.headers.items()}
        return resp.status_code, lower_headers, resp

    req = urllib.request.Request(url, headers=req_headers, method=method)
    handlers: list[Any] = [_NoRedirectHandler()]
    if cookie_jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(cookie_jar))
    opener = urllib.request.build_opener(*handlers)
    try:
        resp = opener.open(req, timeout=timeout)
        lower_headers = {k.lower(): v for k, v in resp.headers.items()}
        return resp.status, lower_headers, resp
    except urllib.error.HTTPError as err:
        lower_headers = {k.lower(): v for k, v in err.headers.items()} if err.headers else {}
        return err.code, lower_headers, err


def _close_response(resp_obj: Any) -> None:
    if resp_obj is None:
        return
    try:
        resp_obj.close()
    except Exception:
        pass


def _follow_validated_redirects(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
    allow_private_hosts: bool = False,
    cookies_file: str | None = None,
) -> tuple[str, int, dict[str, str], Any]:
    """Execute HTTP request and manually validate every redirect target."""
    current_url = validate_url(url, allow_private_hosts=allow_private_hosts)
    current_method = method

    for _hop in range(MAX_REDIRECTS + 1):
        status, resp_headers, resp_obj = _http_open_no_redirect(
            current_url,
            method=current_method,
            headers=headers,
            timeout=timeout,
            cookies_file=cookies_file,
        )
        if status in {301, 302, 303, 307, 308}:
            location = resp_headers.get("location")
            _close_response(resp_obj)
            if not location:
                raise TransientNetworkError(f"HTTP {status} redirect without Location header.")
            next_url = urllib.parse.urljoin(current_url, location)
            current_url = validate_url(next_url, allow_private_hosts=allow_private_hosts)
            if status == 303 and current_method not in {"GET", "HEAD"}:
                current_method = "GET"
            continue
        return current_url, status, resp_headers, resp_obj

    raise TransientNetworkError("Too many HTTP redirects while contacting remote server.")


def probe_direct_url(
    url: str,
    *,
    timeout: float = 15.0,
    allow_private_hosts: bool = False,
    extra_headers: dict[str, str] | None = None,
    cookies_file: str | None = None,
) -> dict[str, Any]:
    """Inspect a direct URL via HEAD (with Range 0-0 GET fallback) cleanly."""
    validated_url = validate_url(url, allow_private_hosts=allow_private_hosts)
    final_url = validated_url
    status = 0
    headers: dict[str, str] = {}

    try:
        final_url, status, headers, resp = _follow_validated_redirects(
            validated_url,
            method="HEAD",
            headers=extra_headers,
            timeout=timeout,
            allow_private_hosts=allow_private_hosts,
            cookies_file=cookies_file,
        )
        _close_response(resp)
    except ValidationError:
        raise
    except Exception as exc:
        raise TransientNetworkError(f"Connection failed while probing URL: {exc}") from exc

    should_probe_get = (
        status in {400, 403, 405, 501}
        or (200 <= status < 300 and not headers.get("content-length") and not headers.get("content-type"))
    )
    if should_probe_get:
        range_headers = {"Range": "bytes=0-0", **(extra_headers or {})}
        try:
            final_url, status, headers, resp = _follow_validated_redirects(
                final_url,
                method="GET",
                headers=range_headers,
                timeout=timeout,
                allow_private_hosts=allow_private_hosts,
                cookies_file=cookies_file,
            )
            _close_response(resp)
        except ValidationError:
            raise
        except Exception as exc:
            raise TransientNetworkError(f"Connection failed while probing URL: {exc}") from exc

        # Some CDNs/stream servers reject both HEAD and Range: bytes=0-0 yet allow plain streaming GET
        if status in {400, 403, 405, 416, 501}:
            try:
                final_url, status, headers, resp = _follow_validated_redirects(
                    final_url,
                    method="GET",
                    headers=extra_headers,
                    timeout=timeout,
                    allow_private_hosts=allow_private_hosts,
                    cookies_file=cookies_file,
                )
                _close_response(resp)
            except ValidationError:
                raise
            except Exception as exc:
                raise TransientNetworkError(f"Connection failed while probing URL: {exc}") from exc

    if status in {401, 403}:
        raise RuntimeError(f"HTTP error {status}: Access denied by server.")
    if status in {404, 410}:
        raise RuntimeError(f"HTTP error {status}: File not found.")
    if status == 429 or status >= 500:
        raise TransientNetworkError(f"HTTP error {status}: Server unavailable.")
    if status >= 400:
        raise RuntimeError(f"HTTP error {status}: Cannot retrieve file.")

    content_type = headers.get("content-type", "").split(";")[0].strip().lower()
    is_html = content_type in HTML_CONTENT_TYPES

    content_length: int | None = None
    if status == 206:
        content_length = _parse_content_range_total(headers.get("content-range"))
    if content_length is None and headers.get("content-length"):
        try:
            parsed_len = int(headers["content-length"])
            if parsed_len > 0:
                content_length = parsed_len
        except ValueError:
            content_length = None

    accept_ranges = "bytes" in headers.get("accept-ranges", "").lower() or status == 206
    filename = _resolve_filename(final_url, headers)
    ext = Path(filename).suffix.lower()
    url_path_ext = Path(urllib.parse.urlparse(final_url).path).suffix.lower()

    is_manifest = (
        ext in {".m3u8", ".mpd"}
        or url_path_ext in {".m3u8", ".mpd"}
        or ".m3u8" in final_url.lower()
        or ".mpd" in final_url.lower()
        or any(
            tok in content_type
            for tok in (
                "application/vnd.apple.mpegurl",
                "application/x-mpegurl",
                "audio/mpegurl",
                "audio/x-mpegurl",
                "application/dash+xml",
            )
        )
    )

    is_media_mime = content_type.startswith(("video/", "audio/", "image/")) or content_type in {
        "application/octet-stream",
        "application/zip",
        "application/x-zip-compressed",
        "application/pdf",
        "binary/octet-stream",
    }
    is_direct_media = (not is_html) and (not is_manifest) and (is_media_mime or ext in DIRECT_MEDIA_EXTENSIONS)

    return {
        "url": validated_url,
        "final_url": final_url,
        "status": status,
        "content_type": content_type or "application/octet-stream",
        "filesize": content_length,
        "accept_ranges": accept_ranges,
        "filename": filename,
        "ext": ext.lstrip(".") or "bin",
        "is_html": is_html,
        "is_manifest": is_manifest,
        "is_direct_media": is_direct_media,
    }


def _iter_response_chunks(resp_obj: Any, chunk_size: int) -> Any:
    if REQUESTS_AVAILABLE and requests is not None and hasattr(resp_obj, "iter_content"):
        return resp_obj.iter_content(chunk_size=chunk_size)

    def _urllib_gen() -> Any:
        while True:
            chunk = resp_obj.read(chunk_size)
            if not chunk:
                break
            yield chunk

    return _urllib_gen()


def fetch_text_document(
    url: str,
    *,
    timeout: float = 15.0,
    max_bytes: int = 2_500_000,
    allow_private_hosts: bool = False,
    extra_headers: dict[str, str] | None = None,
    cookies_file: str | None = None,
) -> dict[str, Any]:
    """Fetch an HTML or text playlist safely with redirect SSRF checks and byte limit."""
    validated_url = validate_url(url, allow_private_hosts=allow_private_hosts)
    req_headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        **(extra_headers or {}),
    }

    resp_obj = None
    try:
        final_url, status, headers, resp_obj = _follow_validated_redirects(
            validated_url,
            method="GET",
            headers=req_headers,
            timeout=timeout,
            allow_private_hosts=allow_private_hosts,
            cookies_file=cookies_file,
        )
        if status in {401, 403}:
            raise RuntimeError(f"HTTP error {status}: Access denied by server.")
        if status in {404, 410}:
            raise RuntimeError(f"HTTP error {status}: Page not found.")
        if status == 429 or status >= 500:
            raise TransientNetworkError(f"HTTP error {status}: Server unavailable.")
        if status >= 400:
            raise RuntimeError(f"HTTP error {status}: Cannot retrieve webpage.")

        chunks: list[bytes] = []
        total = 0
        for chunk in _iter_response_chunks(resp_obj, 32768):
            if not chunk:
                continue
            remaining = max_bytes - total
            if remaining <= 0:
                break
            if len(chunk) > remaining:
                chunks.append(chunk[:remaining])
                break
            chunks.append(chunk)
            total += len(chunk)
        raw_bytes = b"".join(chunks)
    except (ValidationError, TransientNetworkError, RuntimeError):
        raise
    except Exception as exc:
        raise TransientNetworkError(f"Connection failed while loading webpage: {exc}") from exc
    finally:
        _close_response(resp_obj)

    ct_raw = headers.get("content-type", "")
    charset = "utf-8"
    charset_match = re.search(r"charset=([A-Za-z0-9\-_]+)", ct_raw, re.IGNORECASE)
    if charset_match:
        charset = charset_match.group(1).strip()

    try:
        text = raw_bytes.decode(charset, errors="replace")
    except LookupError:
        text = raw_bytes.decode("utf-8", errors="replace")

    return {
        "url": validated_url,
        "final_url": final_url,
        "status": status,
        "content_type": ct_raw.split(";")[0].strip().lower(),
        "text": text,
    }


class HttpDownloader:
    """Streaming HTTP/HTTPS downloader with Range resume, exponential backoff, pause & cancel."""

    def __init__(
        self,
        *,
        chunk_size: int = 65536,
        max_retries: int = 4,
        timeout: float = 25.0,
        allow_private_hosts: bool = False,
    ) -> None:
        self.chunk_size = chunk_size
        self.max_retries = max_retries
        self.timeout = timeout
        self.allow_private_hosts = allow_private_hosts

    def download(
        self,
        url: str,
        output_dir: Path,
        requested_filename: str | None = None,
        *,
        extra_headers: dict[str, str] | None = None,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        cancel_event: threading.Event | None = None,
        pause_event: threading.Event | None = None,
        cookies_file: str | None = None,
    ) -> dict[str, Any]:
        validated_url = validate_url(url, allow_private_hosts=self.allow_private_hosts)
        probe = probe_direct_url(
            validated_url,
            timeout=self.timeout,
            allow_private_hosts=self.allow_private_hosts,
            extra_headers=extra_headers,
            cookies_file=cookies_file,
        )
        if probe["is_html"]:
            raise ValidationError(
                "The URL returned an HTML page instead of a downloadable media file."
            )

        target_name = requested_filename or probe["filename"]
        final_path = resolve_unique_filepath(output_dir, target_name)
        part_path = ensure_path_within_dir(
            final_path.with_name(final_path.name + ".part"), output_dir
        )

        # Resume existing .part file if caller intentionally placed or paused it
        if requested_filename:
            direct_candidate = ensure_path_within_dir(
                output_dir / sanitize_filename_with_ext(requested_filename), output_dir
            )
            direct_part = ensure_path_within_dir(
                direct_candidate.with_name(direct_candidate.name + ".part"), output_dir
            )
            if direct_part.exists() and not direct_candidate.exists():
                final_path = direct_candidate
                part_path = direct_part

        total_bytes: int | None = probe.get("filesize")
        attempt = 0

        while True:
            if cancel_event and cancel_event.is_set():
                raise DownloadCancelledError()
            if pause_event and pause_event.is_set():
                raise DownloadPausedError()

            existing_bytes = part_path.stat().st_size if part_path.exists() else 0
            req_headers = dict(extra_headers or {})
            can_resume = existing_bytes > 0 and bool(probe.get("accept_ranges"))
            if can_resume:
                req_headers["Range"] = f"bytes={existing_bytes}-"
            elif existing_bytes > 0:
                existing_bytes = 0

            resp_obj = None
            try:
                _final_url, status, resp_headers, resp_obj = _follow_validated_redirects(
                    probe["final_url"],
                    method="GET",
                    headers=req_headers,
                    timeout=self.timeout,
                    allow_private_hosts=self.allow_private_hosts,
                    cookies_file=cookies_file,
                )

                resp_ct = resp_headers.get("content-type", "").split(";")[0].strip().lower()
                if resp_ct in HTML_CONTENT_TYPES:
                    raise ValidationError(
                        "The URL returned an HTML page instead of a downloadable media file."
                    )

                if status == 416 and existing_bytes > 0:
                    if total_bytes and existing_bytes == total_bytes:
                        _close_response(resp_obj)
                        break
                    # Range stale; restart cleanly
                    part_path.unlink(missing_ok=True)
                    _close_response(resp_obj)
                    continue

                if status in {401, 403}:
                    raise RuntimeError(f"HTTP error {status}: Access denied by server.")
                if status in {404, 410}:
                    raise RuntimeError(f"HTTP error {status}: Media file unavailable.")
                if status == 429 or status >= 500:
                    raise TransientNetworkError(f"HTTP error {status}: Temporary server failure.")
                if status >= 400:
                    raise RuntimeError(f"HTTP error {status}: Download failed.")

                if status == 206:
                    file_mode = "ab"
                    downloaded = existing_bytes
                    cr_total = _parse_content_range_total(resp_headers.get("content-range"))
                    if cr_total:
                        total_bytes = cr_total
                else:
                    file_mode = "wb"
                    downloaded = 0
                    if resp_headers.get("content-length"):
                        try:
                            cl = int(resp_headers["content-length"])
                            if cl > 0:
                                total_bytes = cl
                        except ValueError:
                            pass

                started_at = time.monotonic()
                session_start_bytes = downloaded
                last_emit = 0.0

                with part_path.open(file_mode) as fh:
                    for chunk in _iter_response_chunks(resp_obj, self.chunk_size):
                        if cancel_event and cancel_event.is_set():
                            raise DownloadCancelledError()
                        if pause_event and pause_event.is_set():
                            raise DownloadPausedError()
                        if not chunk:
                            continue

                        fh.write(chunk)
                        downloaded += len(chunk)

                        now = time.monotonic()
                        if progress_cb and (now - last_emit >= PROGRESS_THROTTLE_SEC):
                            last_emit = now
                            elapsed = max(0.001, now - started_at)
                            speed = int((downloaded - session_start_bytes) / elapsed)
                            percent = (
                                min(100.0, round((downloaded / total_bytes) * 100.0, 1))
                                if total_bytes and total_bytes > 0
                                else 0.0
                            )
                            eta = (
                                int((total_bytes - downloaded) / speed)
                                if total_bytes and speed > 0 and total_bytes >= downloaded
                                else None
                            )
                            progress_cb(
                                {
                                    "status": "downloading",
                                    "stage": "Downloading via Native HTTP",
                                    "filename": final_path.name,
                                    "downloaded_bytes": downloaded,
                                    "total_bytes": total_bytes,
                                    "percent": percent,
                                    "speed_bytes": speed,
                                    "eta_seconds": eta,
                                    "resumable": True,
                                }
                            )

                _close_response(resp_obj)
                if total_bytes and downloaded < total_bytes:
                    raise TransientNetworkError(
                        f"Incomplete transfer ({downloaded}/{total_bytes} bytes)."
                    )
                break

            except (DownloadCancelledError, DownloadPausedError, ValidationError):
                _close_response(resp_obj)
                raise
            except (TransientNetworkError, OSError, TimeoutError) as exc:
                _close_response(resp_obj)
                if isinstance(exc, OSError) and exc.errno in {28, 13, 1}:
                    # Disk full / permission error: do not retry
                    raise
                if attempt >= self.max_retries:
                    raise TransientNetworkError(
                        f"Network connection failed after {self.max_retries} retries: {exc}"
                    ) from exc
                backoff = min(8.0, 0.5 * (2**attempt))
                attempt += 1
                if progress_cb:
                    progress_cb(
                        {
                            "status": "downloading",
                            "stage": f"Connection interrupted — retrying ({attempt}/{self.max_retries})...",
                            "filename": final_path.name,
                            "downloaded_bytes": part_path.stat().st_size if part_path.exists() else 0,
                            "total_bytes": total_bytes,
                            "speed_bytes": 0,
                            "eta_seconds": None,
                        }
                    )
                deadline = time.monotonic() + backoff
                while time.monotonic() < deadline:
                    if cancel_event and cancel_event.is_set():
                        raise DownloadCancelledError()
                    if pause_event and pause_event.is_set():
                        raise DownloadPausedError()
                    time.sleep(0.05)

        if not part_path.exists():
            raise RuntimeError("Downloaded temporary file was not written to disk.")

        part_path.replace(final_path)
        final_size = final_path.stat().st_size
        if progress_cb:
            progress_cb(
                {
                    "status": "processing",
                    "stage": "Finalizing file...",
                    "filename": final_path.name,
                    "downloaded_bytes": final_size,
                    "total_bytes": final_size,
                    "percent": 100.0,
                    "speed_bytes": None,
                    "eta_seconds": 0,
                }
            )

        return {
            "filepath": str(final_path),
            "filename": final_path.name,
            "filesize": final_size,
            "resumable": bool(probe.get("accept_ranges")),
        }
