"""Media extraction adapters for yt-dlp, Streamlink, gallery-dl, and direct HTTP URLs."""

from __future__ import annotations

import json
import re
import subprocess
import urllib.parse
from pathlib import Path
from typing import Any

from . import deps
from .http_downloader import fetch_text_document, probe_direct_url
from .models import ExtractorUnsupportedError, TransientNetworkError, ValidationError
from .security import sanitize_filename, validate_url
from .webpage_sniffer import (
    extract_media_candidates_from_html,
    parse_hls_master_playlist,
)

try:
    from yt_dlp.utils import ExtractorError
except ImportError:
    ExtractorError = Exception  # type: ignore[assignment,misc]


def normalize_codec(codec: str | None) -> str:
    """Convert raw yt-dlp codec identifiers into readable codec names."""
    if not codec or codec == "none":
        return "None"
    lower = codec.lower()
    if lower.startswith("avc1") or lower.startswith("h264"):
        return "H.264"
    if lower.startswith(("hev1", "hvc1", "hevc", "h265")):
        return "HEVC"
    if lower.startswith("vp09") or lower == "vp9":
        return "VP9"
    if lower.startswith("vp08") or lower == "vp8":
        return "VP8"
    if lower.startswith("av01"):
        return "AV1"
    if lower.startswith("mp4a"):
        return "AAC"
    if "opus" in lower:
        return "Opus"
    if "vorbis" in lower:
        return "Vorbis"
    if lower.startswith("mp3") or lower == "mp4a.40.34":
        return "MP3"
    if "flac" in lower:
        return "FLAC"
    return codec.split(".")[0].upper()


def detect_hdr(fmt: dict[str, Any]) -> str | None:
    """Detect HDR metadata from yt-dlp format fields without inventing HDR."""
    dynamic_range = fmt.get("dynamic_range")
    if isinstance(dynamic_range, str) and dynamic_range.strip():
        dr_upper = dynamic_range.strip().upper()
        if dr_upper != "SDR":
            return dr_upper

    color_transfer = str(fmt.get("color_transfer") or "").lower()
    if "smpte2084" in color_transfer or "pq" in color_transfer:
        return "HDR10"
    if "arib-std-b67" in color_transfer or "hlg" in color_transfer:
        return "HLG"

    vcodec = str(fmt.get("vcodec") or "").lower()
    if vcodec.startswith("vp09.02") or vcodec.startswith("dvhe") or vcodec.startswith("dvh1"):
        return "HDR"
    return None


def estimate_format_size(fmt: dict[str, Any], duration: float | None) -> tuple[int | None, bool]:
    """Return (bytes, is_approximate) from genuine format metadata."""
    exact = fmt.get("filesize")
    if isinstance(exact, (int, float)) and exact > 0:
        return int(exact), False

    approx = fmt.get("filesize_approx")
    if isinstance(approx, (int, float)) and approx > 0:
        return int(approx), True

    tbr = fmt.get("tbr") or fmt.get("vbr") or fmt.get("abr")
    if isinstance(tbr, (int, float)) and tbr > 0 and isinstance(duration, (int, float)) and duration > 0:
        estimated = int((tbr * 1000.0 / 8.0) * duration)
        if estimated > 0:
            return estimated, True

    return None, False


def format_resolution_label(resolution_p: int) -> str:
    if resolution_p >= 4320:
        return f"{resolution_p}p (8K)"
    if resolution_p >= 2160:
        return f"{resolution_p}p (4K)"
    if resolution_p >= 1440:
        return f"{resolution_p}p (2K)"
    return f"{resolution_p}p"


def parse_formats(raw_formats: list[dict[str, Any]], duration: float | None) -> list[dict[str, Any]]:
    """Filter and normalize raw yt-dlp formats into clean stream descriptors."""
    parsed: list[dict[str, Any]] = []
    for fmt in raw_formats:
        if not isinstance(fmt, dict):
            continue
        format_id = str(fmt.get("format_id") or "").strip()
        if not format_id:
            continue

        ext = str(fmt.get("ext") or "").lower()
        protocol = str(fmt.get("protocol") or "").lower()
        vcodec_raw = str(fmt.get("vcodec") or "none")
        acodec_raw = str(fmt.get("acodec") or "none")

        if ext == "mhtml" or protocol == "mhtml" or vcodec_raw == "images":
            continue

        has_video = vcodec_raw != "none"
        has_audio = acodec_raw != "none"
        if not has_video and not has_audio:
            continue

        width = fmt.get("width") if isinstance(fmt.get("width"), (int, float)) else None
        height = fmt.get("height") if isinstance(fmt.get("height"), (int, float)) else None
        width_int = int(width) if width and width > 0 else None
        height_int = int(height) if height and height > 0 else None

        resolution_p: int | None = None
        if has_video:
            if width_int and height_int:
                resolution_p = min(width_int, height_int)
            elif height_int:
                resolution_p = height_int

        fps_val = fmt.get("fps")
        fps = int(round(fps_val)) if isinstance(fps_val, (int, float)) and fps_val > 0 else None

        tbr_val = fmt.get("tbr")
        vbr_val = fmt.get("vbr")
        abr_val = fmt.get("abr")
        tbr = round(float(tbr_val), 1) if isinstance(tbr_val, (int, float)) and tbr_val > 0 else None
        vbr = round(float(vbr_val), 1) if isinstance(vbr_val, (int, float)) and vbr_val > 0 else None
        abr = round(float(abr_val), 1) if isinstance(abr_val, (int, float)) and abr_val > 0 else None

        size_bytes, is_approx = estimate_format_size(fmt, duration)

        if has_video and has_audio:
            stream_type = "muxed"
        elif has_video:
            stream_type = "video_only"
        else:
            stream_type = "audio_only"

        parsed.append(
            {
                "format_id": format_id,
                "ext": ext or "unknown",
                "protocol": protocol or "https",
                "stream_type": stream_type,
                "width": width_int,
                "height": height_int,
                "resolution_p": resolution_p,
                "fps": fps,
                "vcodec_raw": vcodec_raw,
                "acodec_raw": acodec_raw,
                "vcodec": normalize_codec(vcodec_raw) if has_video else None,
                "acodec": normalize_codec(acodec_raw) if has_audio else None,
                "tbr": tbr,
                "vbr": vbr,
                "abr": abr,
                "filesize": size_bytes,
                "filesize_approx": is_approx,
                "hdr": detect_hdr(fmt) if has_video else None,
            }
        )
    return parsed


def _video_codec_rank(vcodec_label: str | None) -> int:
    ranks = {"AV1": 4, "VP9": 3, "HEVC": 3, "H.264": 2}
    return ranks.get(vcodec_label or "", 1)


def _audio_codec_rank(acodec_label: str | None) -> int:
    ranks = {"Opus": 4, "FLAC": 4, "AAC": 3, "Vorbis": 2, "MP3": 2}
    return ranks.get(acodec_label or "", 1)


def _pick_best_audio(audio_streams: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not audio_streams:
        return None
    return max(
        audio_streams,
        key=lambda a: (
            a.get("abr") or a.get("tbr") or 0,
            _audio_codec_rank(a.get("acodec")),
            a.get("filesize") or 0,
        ),
    )


def _pick_best_video(
    streams: list[dict[str, Any]], ffmpeg_available: bool
) -> dict[str, Any] | None:
    if not streams:
        return None

    def score(s: dict[str, Any]) -> tuple[Any, ...]:
        playable_no_ffmpeg = 1 if (ffmpeg_available or s["stream_type"] == "muxed") else 0
        return (
            playable_no_ffmpeg,
            s.get("resolution_p") or 0,
            s.get("fps") or 0,
            1 if s.get("hdr") else 0,
            s.get("vbr") or s.get("tbr") or 0,
            _video_codec_rank(s.get("vcodec")),
        )

    return max(streams, key=score)


def choose_merge_container(
    vcodec_label: str | None, acodec_label: str | None, preference: str = "auto"
) -> str:
    """Choose a container format that allows FFmpeg -c copy without transcoding."""
    if preference == "mkv":
        return "mkv"

    mp4_video_ok = vcodec_label in {"H.264", "HEVC", "AV1"}
    mp4_audio_ok = acodec_label in {"AAC", "MP3", None}
    webm_video_ok = vcodec_label in {"VP9", "VP8", "AV1"}
    webm_audio_ok = acodec_label in {"Opus", "Vorbis", None}

    if preference == "mp4":
        if mp4_video_ok and mp4_audio_ok:
            return "mp4"
        return "mkv"

    if mp4_video_ok and mp4_audio_ok:
        return "mp4"
    if webm_video_ok and webm_audio_ok:
        return "webm"
    return "mkv"


def _combine_sizes(
    video_fmt: dict[str, Any], audio_fmt: dict[str, Any] | None
) -> tuple[int | None, bool]:
    v_size = video_fmt.get("filesize")
    v_approx = bool(video_fmt.get("filesize_approx"))
    if video_fmt.get("stream_type") == "muxed" or audio_fmt is None:
        return v_size, v_approx

    a_size = audio_fmt.get("filesize")
    a_approx = bool(audio_fmt.get("filesize_approx"))
    if v_size and a_size:
        return v_size + a_size, (v_approx or a_approx)
    if v_size:
        return v_size, True
    return None, False


def build_quality_options(
    formats: list[dict[str, Any]],
    duration: float | None,
    ffmpeg_available: bool,
    container_preference: str = "auto",
) -> list[dict[str, Any]]:
    """Build genuine quality choices strictly from available source streams."""
    del duration
    video_streams = [f for f in formats if f["stream_type"] in {"muxed", "video_only"}]
    audio_streams = [f for f in formats if f["stream_type"] == "audio_only"]
    best_audio = _pick_best_audio(audio_streams)

    options: list[dict[str, Any]] = []

    top_video = _pick_best_video(video_streams, ffmpeg_available)
    if top_video is not None:
        top_res = top_video.get("resolution_p")
        top_res_label = format_resolution_label(top_res) if top_res else "Source"
        needs_merge = top_video["stream_type"] == "video_only" and best_audio is not None
        paired_audio = best_audio if needs_merge else None

        if needs_merge and not ffmpeg_available:
            muxed = [f for f in video_streams if f["stream_type"] == "muxed"]
            if muxed:
                top_video = _pick_best_video(muxed, True) or top_video
                top_res = top_video.get("resolution_p")
                top_res_label = format_resolution_label(top_res) if top_res else "Source"
                needs_merge = False
                paired_audio = None

        est_size, est_approx = _combine_sizes(top_video, paired_audio)
        acodec_label = paired_audio["acodec"] if paired_audio else top_video.get("acodec")
        merge_container = (
            choose_merge_container(top_video.get("vcodec"), acodec_label, container_preference)
            if needs_merge
            else top_video.get("ext")
        )

        selector = "bv*+ba/b" if ffmpeg_available else "b"
        if needs_merge and best_audio is not None:
            selector = f"{top_video['format_id']}+{best_audio['format_id']}/bv*+ba/b"

        options.append(
            {
                "id": "best",
                "label": f"Best Available ({top_res_label})",
                "category": "video",
                "engine": "yt-dlp",
                "resolution_p": top_res,
                "resolution_label": top_res_label,
                "dimensions": (
                    f"{top_video['width']}x{top_video['height']}"
                    if top_video.get("width") and top_video.get("height")
                    else None
                ),
                "fps": top_video.get("fps"),
                "vcodec": top_video.get("vcodec"),
                "acodec": acodec_label,
                "hdr": top_video.get("hdr"),
                "ext": merge_container,
                "protocol": top_video.get("protocol"),
                "estimated_bytes": est_size,
                "estimated_approx": est_approx,
                "needs_merge": needs_merge,
                "requires_ffmpeg": needs_merge,
                "available": True if (not needs_merge or ffmpeg_available) else False,
                "unavailable_reason": (
                    "FFmpeg required to merge separate video and audio streams."
                    if (needs_merge and not ffmpeg_available)
                    else None
                ),
                "format_selector": selector,
                "merge_container": merge_container if needs_merge else None,
                "extract_audio": False,
                "audio_format": None,
            }
        )

    grouped_by_res: dict[int, list[dict[str, Any]]] = {}
    for fmt in video_streams:
        res = fmt.get("resolution_p")
        if res is not None:
            grouped_by_res.setdefault(res, []).append(fmt)

    for res_p in sorted(grouped_by_res.keys(), reverse=True):
        tier_streams = grouped_by_res[res_p]
        best_tier_vid = _pick_best_video(tier_streams, ffmpeg_available)
        if best_tier_vid is None:
            continue

        needs_merge = best_tier_vid["stream_type"] == "video_only" and best_audio is not None
        paired_audio = best_audio if needs_merge else None
        est_size, est_approx = _combine_sizes(best_tier_vid, paired_audio)
        acodec_label = paired_audio["acodec"] if paired_audio else best_tier_vid.get("acodec")
        merge_container = (
            choose_merge_container(
                best_tier_vid.get("vcodec"), acodec_label, container_preference
            )
            if needs_merge
            else best_tier_vid.get("ext")
        )

        height_bound = best_tier_vid.get("height") or res_p
        if needs_merge and best_audio is not None:
            selector = (
                f"{best_tier_vid['format_id']}+{best_audio['format_id']}"
                f"/bv*[height<={height_bound}]+ba/b[height<={height_bound}]"
            )
        else:
            selector = f"{best_tier_vid['format_id']}/b[height<={height_bound}]"

        res_label = format_resolution_label(res_p)
        tier_available = True if (not needs_merge or ffmpeg_available) else False

        options.append(
            {
                "id": f"res_{res_p}",
                "label": res_label,
                "category": "video",
                "engine": "yt-dlp",
                "resolution_p": res_p,
                "resolution_label": res_label,
                "dimensions": (
                    f"{best_tier_vid['width']}x{best_tier_vid['height']}"
                    if best_tier_vid.get("width") and best_tier_vid.get("height")
                    else None
                ),
                "fps": best_tier_vid.get("fps"),
                "vcodec": best_tier_vid.get("vcodec"),
                "acodec": acodec_label,
                "hdr": best_tier_vid.get("hdr"),
                "ext": merge_container,
                "protocol": best_tier_vid.get("protocol"),
                "estimated_bytes": est_size,
                "estimated_approx": est_approx,
                "needs_merge": needs_merge,
                "requires_ffmpeg": needs_merge,
                "available": tier_available,
                "unavailable_reason": (
                    "FFmpeg required to merge separate video and audio streams."
                    if not tier_available
                    else None
                ),
                "format_selector": selector,
                "merge_container": merge_container if needs_merge else None,
                "extract_audio": False,
                "audio_format": None,
            }
        )

    if best_audio is not None or any(f["stream_type"] == "muxed" for f in video_streams):
        ref_audio = best_audio or next(
            (f for f in video_streams if f["stream_type"] == "muxed"), None
        )
        orig_ext = ref_audio.get("ext") if ref_audio else "m4a"
        orig_codec = ref_audio.get("acodec") if ref_audio else "Audio"
        orig_size = ref_audio.get("filesize") if best_audio else None
        orig_approx = bool(ref_audio.get("filesize_approx")) if best_audio else False

        options.append(
            {
                "id": "audio_original",
                "label": "Audio Only (Original Format)",
                "category": "audio",
                "engine": "yt-dlp",
                "resolution_p": None,
                "resolution_label": "Audio Only",
                "dimensions": None,
                "fps": None,
                "vcodec": None,
                "acodec": orig_codec,
                "hdr": None,
                "ext": orig_ext,
                "protocol": ref_audio.get("protocol") if ref_audio else "https",
                "estimated_bytes": orig_size,
                "estimated_approx": orig_approx,
                "needs_merge": False,
                "requires_ffmpeg": False if best_audio else True,
                "available": True if (best_audio is not None or ffmpeg_available) else False,
                "unavailable_reason": (
                    "FFmpeg required to extract audio from combined stream."
                    if (best_audio is None and not ffmpeg_available)
                    else None
                ),
                "format_selector": f"{best_audio['format_id']}/ba/b" if best_audio else "ba/b",
                "merge_container": None,
                "extract_audio": False if best_audio else True,
                "audio_format": orig_ext if not best_audio else None,
            }
        )

        options.append(
            {
                "id": "audio_mp3",
                "label": "Audio Only (MP3 320 kbps)",
                "category": "audio",
                "engine": "yt-dlp",
                "resolution_p": None,
                "resolution_label": "Audio MP3",
                "dimensions": None,
                "fps": None,
                "vcodec": None,
                "acodec": "MP3",
                "hdr": None,
                "ext": "mp3",
                "protocol": ref_audio.get("protocol") if ref_audio else "https",
                "estimated_bytes": None,
                "estimated_approx": True,
                "needs_merge": False,
                "requires_ffmpeg": True,
                "available": ffmpeg_available,
                "unavailable_reason": (
                    "FFmpeg is required to convert audio to MP3."
                    if not ffmpeg_available
                    else None
                ),
                "format_selector": f"{best_audio['format_id']}/ba/b" if best_audio else "ba/b",
                "merge_container": None,
                "extract_audio": True,
                "audio_format": "mp3",
            }
        )

    return options


def _extract_subtitles_summary(info: dict[str, Any]) -> list[dict[str, Any]]:
    subtitles: list[dict[str, Any]] = []
    manual = info.get("subtitles") or {}
    if isinstance(manual, dict):
        for lang, tracks in sorted(manual.items()):
            if not isinstance(tracks, list) or not tracks:
                continue
            exts = sorted({str(t.get("ext") or "") for t in tracks if isinstance(t, dict) and t.get("ext")})
            subtitles.append({"lang": lang, "auto": False, "exts": exts})
    auto_caps = info.get("automatic_captions") or {}
    if isinstance(auto_caps, dict):
        for lang in sorted(auto_caps.keys())[:15]:
            if any(s["lang"] == lang for s in subtitles):
                continue
            tracks = auto_caps.get(lang) or []
            exts = sorted({str(t.get("ext") or "") for t in tracks if isinstance(t, dict) and t.get("ext")})
            subtitles.append({"lang": lang, "auto": True, "exts": exts})
    return subtitles


def _build_playlist_quality_presets(ffmpeg_available: bool) -> list[dict[str, Any]]:
    presets = [
        ("best", "Best Available (Per Item)", "bv*+ba/b" if ffmpeg_available else "b", ffmpeg_available),
        ("res_1080", "Best Available up to 1080p", "bv*[height<=1080]+ba/b[height<=1080]", ffmpeg_available),
        ("res_720", "Best Available up to 720p", "bv*[height<=720]+ba/b[height<=720]", ffmpeg_available),
        ("res_480", "Best Available up to 480p", "bv*[height<=480]+ba/b[height<=480]", ffmpeg_available),
        ("audio_original", "Audio Only (Original Format)", "ba/b", False),
    ]
    options: list[dict[str, Any]] = []
    for opt_id, label, selector, needs_ff in presets:
        options.append(
            {
                "id": opt_id,
                "label": label,
                "category": "audio" if opt_id.startswith("audio") else "video",
                "engine": "yt-dlp",
                "resolution_p": None,
                "resolution_label": label,
                "dimensions": None,
                "fps": None,
                "vcodec": None,
                "acodec": None,
                "hdr": None,
                "ext": "mp4" if not opt_id.startswith("audio") else "m4a",
                "estimated_bytes": None,
                "estimated_approx": True,
                "needs_merge": needs_ff,
                "requires_ffmpeg": False,
                "available": True,
                "unavailable_reason": None,
                "format_selector": selector,
                "merge_container": "mp4" if (ffmpeg_available and not opt_id.startswith("audio")) else None,
                "extract_audio": False,
                "audio_format": None,
            }
        )
    if ffmpeg_available:
        options.append(
            {
                "id": "audio_mp3",
                "label": "Audio Only (MP3 320 kbps)",
                "category": "audio",
                "engine": "yt-dlp",
                "resolution_p": None,
                "resolution_label": "Audio MP3",
                "dimensions": None,
                "fps": None,
                "vcodec": None,
                "acodec": "MP3",
                "hdr": None,
                "ext": "mp3",
                "estimated_bytes": None,
                "estimated_approx": True,
                "needs_merge": False,
                "requires_ffmpeg": True,
                "available": True,
                "unavailable_reason": None,
                "format_selector": "ba/b",
                "merge_container": None,
                "extract_audio": True,
                "audio_format": "mp3",
            }
        )
    return options


def _build_ytdlp_runtime_opts(tool_paths: dict[str, str] | None = None) -> tuple[dict[str, Any], list[str]]:
    """Build JS runtime (Deno / Node) and FFmpeg location options for Python & CLI yt-dlp."""
    paths = tool_paths or {}
    py_extra: dict[str, Any] = {}
    cli_extra: list[str] = []

    ff_ok, _ff_ver, ff_bin = deps.detect_ffmpeg(paths.get("ffmpeg"))
    if ff_ok and ff_bin:
        ff_dir = str(Path(ff_bin).parent)
        py_extra["ffmpeg_location"] = ff_dir
        cli_extra.extend(["--ffmpeg-location", ff_dir])

    js_runtimes: dict[str, dict[str, str]] = {}
    deno_ok, _d_ver, deno_bin = deps.detect_deno(paths.get("deno"))
    if deno_ok and deno_bin:
        js_runtimes["deno"] = {"path": deno_bin}
        cli_extra.extend(["--js-runtimes", f"deno:{deno_bin}"])

    node_ok, _n_ver, node_bin = deps.detect_node()
    if node_ok and node_bin:
        js_runtimes["node"] = {"path": node_bin}
        cli_extra.extend(["--js-runtimes", f"node:{node_bin}"])

    if js_runtimes:
        py_extra["js_runtimes"] = js_runtimes
        py_extra["remote_components"] = ["ejs:github"]
        cli_extra.extend(["--remote-components", "ejs:github"])

    return py_extra, cli_extra


def _strip_optional_ejs_cli_flags(cmd: list[str]) -> list[str]:
    stripped: list[str] = []
    skip_next = False
    for tok in cmd:
        if skip_next:
            skip_next = False
            continue
        if tok in {"--js-runtimes", "--remote-components"}:
            skip_next = True
            continue
        stripped.append(tok)
    return stripped


def _classify_ytdlp_exception(msg: str, exc: Exception | None = None) -> Exception:
    lower = msg.lower()
    if any(
        tok in lower
        for tok in (
            "unsupported url",
            "no suitable",
            "no video formats",
            "no downloadable video",
            "unable to extract",
            "there is no video",
            "could not find",
        )
    ):
        return ExtractorUnsupportedError(msg)
    if any(
        tok in lower
        for tok in (
            "timed out",
            "connection refused",
            "connection reset",
            "connection aborted",
            "failed to resolve",
            "temporary failure in name resolution",
            "http error 5",
            "http error 429",
            "ssl:",
        )
    ):
        return TransientNetworkError(msg)
    if exc is not None:
        return exc
    return RuntimeError(msg)


def _extract_video_info_cli(
    ytdlp_bin: str,
    validated_url: str,
    *,
    use_playlist: bool,
    cookies_from_browser: str,
    cookies_file: str,
    http_headers: dict[str, str] | None,
    cli_runtime_flags: list[str],
) -> dict[str, Any]:
    cmd: list[str] = [
        ytdlp_bin,
        "-J",
        "--no-warnings",
        "--ignore-errors" if use_playlist else "--no-abort-on-error",
        "--socket-timeout",
        "20",
    ]
    if use_playlist:
        cmd.append("--flat-playlist")
    else:
        cmd.append("--no-playlist")

    if cookies_from_browser and cookies_from_browser != "none":
        cmd.extend(["--cookies-from-browser", cookies_from_browser])
    if cookies_file:
        cmd.extend(["--cookies", cookies_file])
    if http_headers:
        for k, v in http_headers.items():
            clean_k = re.sub(r"[\r\n\x00:]", "", str(k)).strip()
            clean_v = re.sub(r"[\r\n\x00]", "", str(v)).strip()
            if clean_k and clean_v:
                cmd.extend(["--add-header", f"{clean_k}: {clean_v}"])

    cmd.extend(cli_runtime_flags)
    cmd.extend(["--", validated_url])

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=45,
            shell=False,
            check=False,
        )
        # Retry automatically if user's older yt-dlp CLI binary rejects --js-runtimes / --remote-components
        if proc.returncode != 0 and cli_runtime_flags and "no such option" in (proc.stderr or "").lower():
            fallback_cmd = _strip_optional_ejs_cli_flags(cmd)
            proc = subprocess.run(
                fallback_cmd,
                capture_output=True,
                text=True,
                timeout=45,
                shell=False,
                check=False,
            )
    except (OSError, subprocess.SubprocessError) as exc:
        raise TransientNetworkError(f"yt-dlp CLI execution error: {exc}") from exc

    stdout_text = (proc.stdout or "").strip()
    stderr_text = (proc.stderr or "").strip()

    if proc.returncode != 0 and not stdout_text:
        raise _classify_ytdlp_exception(stderr_text or f"yt-dlp exited with code {proc.returncode}")

    # Parse last valid JSON line if extra stdout lines exist
    parsed_info: dict[str, Any] | None = None
    if stdout_text:
        try:
            obj = json.loads(stdout_text)
            if isinstance(obj, dict):
                parsed_info = obj
        except json.JSONDecodeError:
            for line in reversed(stdout_text.splitlines()):
                line_s = line.strip()
                if line_s.startswith("{"):
                    try:
                        obj = json.loads(line_s)
                        if isinstance(obj, dict):
                            parsed_info = obj
                            break
                    except json.JSONDecodeError:
                        continue

    if not isinstance(parsed_info, dict):
        raise _classify_ytdlp_exception(stderr_text or "No media metadata returned by yt-dlp.")
    return parsed_info


def extract_video_info(
    url: str,
    ffmpeg_available: bool,
    container_preference: str = "auto",
    *,
    allow_playlist: bool = False,
    aria2_available: bool = False,
    cookies_from_browser: str = "none",
    cookies_file: str = "",
    http_headers: dict[str, str] | None = None,
    allow_private_hosts: bool = False,
    tool_paths: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Analyze a video or playlist URL using yt-dlp Python API and/or CLI binary."""
    paths = tool_paths or {}
    custom_ytdlp = paths.get("yt-dlp") or None
    cli_bin = deps.detect_ytdlp_cli(custom_ytdlp)
    py_available = bool(deps.YTDLP_AVAILABLE and deps.yt_dlp is not None)

    if not py_available and not cli_bin:
        raise RuntimeError("yt-dlp is not installed in the Python environment or on system PATH.")

    validated_url = validate_url(url, allow_private_hosts=allow_private_hosts)
    parsed_url = urllib.parse.urlparse(validated_url)
    is_explicit_playlist_url = (
        "/playlist" in parsed_url.path.lower()
        and ("list=" in parsed_url.query or "playlist" in parsed_url.path.lower())
    )
    use_playlist = bool(allow_playlist or is_explicit_playlist_url)

    py_runtime_opts, cli_runtime_flags = _build_ytdlp_runtime_opts(paths)

    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": not use_playlist,
        "skip_download": True,
        "extract_flat": "in_playlist" if use_playlist else False,
        "socket_timeout": 20,
        **py_runtime_opts,
    }
    if cookies_from_browser and cookies_from_browser != "none":
        ydl_opts["cookiesfrombrowser"] = (cookies_from_browser,)
    if cookies_file:
        ydl_opts["cookiefile"] = cookies_file
    if http_headers:
        ydl_opts["http_headers"] = dict(http_headers)

    info: Any = None
    prefer_cli = bool(custom_ytdlp and cli_bin) or not py_available

    if prefer_cli and cli_bin:
        try:
            info = _extract_video_info_cli(
                cli_bin,
                validated_url,
                use_playlist=use_playlist,
                cookies_from_browser=cookies_from_browser,
                cookies_file=cookies_file,
                http_headers=http_headers,
                cli_runtime_flags=cli_runtime_flags,
            )
        except Exception as cli_exc:
            if not py_available:
                raise
            # Fall through to Python API if user-supplied CLI failed unexpectedly
            info = None
            _cli_err = cli_exc
        else:
            _cli_err = None
    else:
        _cli_err = None

    if info is None and py_available and deps.yt_dlp is not None:
        try:
            with deps.yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(validated_url, download=False)
        except Exception as py_exc:
            # Older yt_dlp Python builds may fail where the user's standalone yt-dlp CLI works
            if cli_bin and not custom_ytdlp:
                try:
                    info = _extract_video_info_cli(
                        cli_bin,
                        validated_url,
                        use_playlist=use_playlist,
                        cookies_from_browser=cookies_from_browser,
                        cookies_file=cookies_file,
                        http_headers=http_headers,
                        cli_runtime_flags=cli_runtime_flags,
                    )
                except Exception as cli_exc:
                    raise _classify_ytdlp_exception(str(cli_exc), cli_exc) from cli_exc
            else:
                raise _classify_ytdlp_exception(str(py_exc), py_exc) from py_exc
    elif info is None and _cli_err is not None:
        raise _cli_err

    if not isinstance(info, dict):
        raise ExtractorUnsupportedError("No media metadata returned for this URL.")

    if info.get("_type") == "playlist" and not info.get("formats"):
        raw_entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)]
        if len(raw_entries) == 1 and raw_entries[0].get("formats"):
            info = raw_entries[0]
        elif use_playlist and raw_entries:
            items: list[dict[str, Any]] = []
            for idx, entry in enumerate(raw_entries[:200], start=1):
                entry_url = entry.get("webpage_url") or entry.get("url") or ""
                if isinstance(entry_url, str) and not entry_url.startswith(("http://", "https://")) and entry.get("id"):
                    # Resolve relative YouTube ID cleanly
                    if "youtube" in (info.get("extractor_key") or "").lower():
                        entry_url = f"https://www.youtube.com/watch?v={entry['id']}"
                try:
                    entry_url = validate_url(entry_url, allow_private_hosts=allow_private_hosts)
                except ValidationError:
                    continue
                items.append(
                    {
                        "index": idx,
                        "id": str(entry.get("id") or idx),
                        "title": str(entry.get("title") or f"Item {idx}"),
                        "url": entry_url,
                        "duration_seconds": (
                            int(round(entry["duration"]))
                            if isinstance(entry.get("duration"), (int, float)) and entry["duration"] > 0
                            else None
                        ),
                        "thumbnail": entry.get("thumbnail"),
                    }
                )
            if not items:
                raise ExtractorUnsupportedError("Playlist contains no downloadable items.")

            return {
                "id": str(info.get("id") or ""),
                "title": str(info.get("title") or "Untitled Playlist"),
                "uploader": str(info.get("uploader") or info.get("channel") or "Playlist"),
                "duration_seconds": None,
                "thumbnail": items[0].get("thumbnail"),
                "webpage_url": str(info.get("webpage_url") or validated_url),
                "extractor": str(info.get("extractor_key") or info.get("extractor") or "Playlist"),
                "detected_site": str(info.get("extractor_key") or parsed_url.hostname or "Playlist"),
                "engine": "yt-dlp",
                "recommended_downloader": "aria2" if aria2_available else "native",
                "is_live": False,
                "is_collection": True,
                "collection_type": "playlist",
                "items": items,
                "subtitles": [],
                "available_resolutions": [],
                "quality_options": _build_playlist_quality_presets(ffmpeg_available),
                "raw_formats": [],
            }
        else:
            raise ValidationError(
                "Playlist detected. Enable 'Playlist extraction' in Settings or paste a single-video URL."
            )

    duration_raw = info.get("duration")
    duration = (
        float(duration_raw) if isinstance(duration_raw, (int, float)) and duration_raw > 0 else None
    )

    raw_formats = info.get("formats") or []
    if not raw_formats and info.get("url"):
        raw_formats = [info]

    formats = parse_formats(raw_formats, duration)
    if not formats:
        raise ExtractorUnsupportedError("No downloadable video or audio formats were found for this URL.")

    quality_options = build_quality_options(
        formats, duration, ffmpeg_available, container_preference
    )
    if http_headers:
        for opt in quality_options:
            opt["target_url"] = str(info.get("webpage_url") or validated_url)
            opt["http_headers"] = dict(http_headers)
    available_resolutions = sorted(
        {f["resolution_p"] for f in formats if f.get("resolution_p") is not None},
        reverse=True,
    )

    thumbnail = info.get("thumbnail")
    if isinstance(thumbnail, str):
        try:
            thumbnail = validate_url(thumbnail, allow_private_hosts=allow_private_hosts)
        except ValidationError:
            thumbnail = None
    else:
        thumbnail = None

    uploader = (
        info.get("uploader")
        or info.get("channel")
        or info.get("creator")
        or info.get("extractor_key")
        or "Unknown"
    )

    subtitles = _extract_subtitles_summary(info)
    protocols = {f.get("protocol", "") for f in formats}
    is_live = bool(info.get("is_live"))
    direct_http_compatible = bool(protocols & {"http", "https"}) and not is_live

    return {
        "id": str(info.get("id") or ""),
        "title": str(info.get("title") or "Untitled Video"),
        "uploader": str(uploader),
        "duration_seconds": int(round(duration)) if duration else None,
        "thumbnail": thumbnail,
        "webpage_url": str(info.get("webpage_url") or validated_url),
        "extractor": str(info.get("extractor_key") or info.get("extractor") or "Generic"),
        "detected_site": str(info.get("extractor_key") or parsed_url.hostname or "Generic"),
        "engine": "yt-dlp",
        "recommended_downloader": (
            "aria2" if (aria2_available and direct_http_compatible) else "native"
        ),
        "is_live": is_live,
        "is_collection": False,
        "collection_type": None,
        "items": [],
        "subtitles": subtitles,
        "available_resolutions": available_resolutions,
        "quality_options": quality_options,
        "raw_formats": formats,
    }


def _resolution_from_stream_name(name: str) -> int | None:
    match = re.search(r"(\d{3,4})p", name.lower())
    if match:
        return int(match.group(1))
    return None


class StreamlinkExtractor:
    """Live stream inspector using Streamlink Python API with CLI fallback."""

    def __init__(
        self,
        custom_path: str | None = None,
        *,
        allow_private_hosts: bool = False,
        cookies_file: str = "",
    ) -> None:
        self.custom_path = custom_path
        self.allow_private_hosts = allow_private_hosts
        self.cookies_file = cookies_file or ""

    def extract(self, url: str) -> dict[str, Any]:
        validated_url = validate_url(url, allow_private_hosts=self.allow_private_hosts)
        parsed = urllib.parse.urlparse(validated_url)
        detected_site = parsed.hostname or "Live Stream"
        stream_names: list[str] = []

        if deps.STREAMLINK_AVAILABLE and deps.streamlink is not None:
            session = deps.streamlink.Streamlink()
            try:
                plugin_name, _plugin_class, _resolved = session.resolve_url(validated_url)
                if plugin_name:
                    detected_site = str(plugin_name).capitalize()
                streams = session.streams(validated_url)
            except Exception as exc:
                lower = str(exc).lower()
                if "no plugin" in lower or "unsupported" in lower:
                    raise ExtractorUnsupportedError(str(exc)) from exc
                if any(tok in lower for tok in ("timed out", "connection", "ssl")):
                    raise TransientNetworkError(str(exc)) from exc
                raise ExtractorUnsupportedError(str(exc)) from exc
            stream_names = list(streams.keys())
        else:
            ok, _ver, binary, _mode = deps.detect_streamlink(self.custom_path)
            if not ok or not binary:
                raise ExtractorUnsupportedError("Streamlink is not installed in this environment.")
            cmd = [binary, "--json"]
            cmd.extend(["--", validated_url])
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=25,
                    shell=False,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise TransientNetworkError(f"Streamlink execution error: {exc}") from exc

            data = {}
            try:
                data = json.loads(proc.stdout or "{}")
            except json.JSONDecodeError:
                data = {}
            raw_err = str(data.get("error") or proc.stderr or "").strip()
            err_lower = raw_err.lower()
            if proc.returncode != 0 and ("no plugin" in err_lower or "unsupported" in err_lower):
                raise ExtractorUnsupportedError(raw_err or "No Streamlink plugin for URL.")
            if proc.returncode != 0 and raw_err and not data.get("streams"):
                raise ExtractorUnsupportedError(raw_err)
            if data.get("plugin"):
                detected_site = str(data["plugin"]).capitalize()
            streams_dict = data.get("streams") or {}
            if isinstance(streams_dict, dict):
                stream_names = list(streams_dict.keys())

        if not stream_names:
            raise ExtractorUnsupportedError("No playable streams found (stream may be offline or require another engine).")

        # Preserve genuine Streamlink quality names without inventing absent qualities
        ordered_names = [n for n in stream_names if n not in {"worst"}]
        if "best" not in ordered_names and stream_names:
            ordered_names.insert(0, "best")

        quality_options: list[dict[str, Any]] = []
        resolutions: set[int] = set()
        for q_name in ordered_names:
            res_p = _resolution_from_stream_name(q_name)
            if res_p:
                resolutions.add(res_p)
            is_audio = q_name.lower() in {"audio_only", "audio"}
            label = (
                "Best Live Quality"
                if q_name == "best"
                else ("Audio Only (Live)" if is_audio else q_name)
            )
            quality_options.append(
                {
                    "id": f"sl_{q_name}",
                    "label": label,
                    "category": "audio" if is_audio else "video",
                    "engine": "streamlink",
                    "stream_quality": q_name,
                    "resolution_p": res_p,
                    "resolution_label": q_name,
                    "dimensions": None,
                    "fps": None,
                    "vcodec": "Live Stream" if not is_audio else None,
                    "acodec": "Stream Audio",
                    "hdr": None,
                    "ext": "ts",
                    "estimated_bytes": None,
                    "estimated_approx": True,
                    "needs_merge": False,
                    "requires_ffmpeg": False,
                    "available": True,
                    "unavailable_reason": None,
                    "format_selector": q_name,
                    "merge_container": None,
                    "extract_audio": False,
                    "audio_format": None,
                }
            )

        slug = Path(parsed.path.rstrip("/")).name or detected_site
        return {
            "id": slug,
            "title": f"{detected_site} Live — {slug}",
            "uploader": detected_site,
            "duration_seconds": None,
            "thumbnail": None,
            "webpage_url": validated_url,
            "extractor": f"Streamlink ({detected_site})",
            "detected_site": detected_site,
            "engine": "streamlink",
            "recommended_downloader": "native",
            "is_live": True,
            "is_collection": False,
            "collection_type": None,
            "items": [],
            "subtitles": [],
            "available_resolutions": sorted(resolutions, reverse=True),
            "quality_options": quality_options,
            "raw_formats": [
                {
                    "format_id": q["stream_quality"],
                    "ext": "ts",
                    "stream_type": "audio_only" if q["category"] == "audio" else "muxed",
                    "resolution_p": q["resolution_p"],
                    "fps": None,
                    "vcodec": q["vcodec"],
                    "acodec": q["acodec"],
                    "tbr": None,
                    "filesize": None,
                    "filesize_approx": True,
                    "hdr": None,
                }
                for q in quality_options
            ],
        }


class GalleryDlExtractor:
    """Gallery and collection inspector using gallery-dl Python API or CLI JSON output."""

    def __init__(
        self,
        custom_path: str | None = None,
        *,
        cookies_from_browser: str = "none",
        cookies_file: str = "",
        allow_private_hosts: bool = False,
    ) -> None:
        self.custom_path = custom_path
        self.cookies_from_browser = cookies_from_browser or "none"
        self.cookies_file = cookies_file or ""
        self.allow_private_hosts = allow_private_hosts

    def extract(self, url: str) -> dict[str, Any]:
        validated_url = validate_url(url, allow_private_hosts=self.allow_private_hosts)
        parsed = urllib.parse.urlparse(validated_url)
        entries: list[dict[str, Any]] = []
        gallery_title = Path(parsed.path.rstrip("/")).name or parsed.hostname or "Gallery Collection"
        detected_site = parsed.hostname or "Gallery"

        if deps.GALLERYDL_AVAILABLE and deps.gallery_dl is not None:
            entries = self._extract_via_python_api(validated_url)
        else:
            ok, _ver, binary, _mode = deps.detect_gallery_dl(self.custom_path)
            if not ok or not binary:
                raise RuntimeError("gallery-dl is not installed in this environment.")
            entries = self._extract_via_cli(binary, validated_url)

        if not entries:
            raise ExtractorUnsupportedError("No downloadable gallery items returned by gallery-dl.")

        items: list[dict[str, Any]] = []
        for idx, item in enumerate(entries[:250], start=1):
            asset_url = str(item.get("url") or "")
            if not asset_url:
                continue
            try:
                asset_url = validate_url(asset_url, allow_private_hosts=self.allow_private_hosts)
            except ValidationError:
                continue

            ext = str(item.get("extension") or item.get("ext") or Path(urllib.parse.urlparse(asset_url).path).suffix.lstrip(".") or "jpg")
            fname = str(item.get("filename") or f"image_{idx:03d}")
            if not fname.lower().endswith(f".{ext.lower()}"):
                fname = f"{fname}.{ext}"
            if item.get("category"):
                detected_site = str(item["category"]).capitalize()
            if idx == 1 and (item.get("title") or item.get("gallery_title")):
                gallery_title = str(item.get("title") or item.get("gallery_title"))

            items.append(
                {
                    "index": idx,
                    "id": str(item.get("id") or idx),
                    "title": str(item.get("title") or fname),
                    "filename": fname,
                    "url": asset_url,
                    "ext": ext,
                    "width": item.get("width"),
                    "height": item.get("height"),
                    "headers": item.get("_http_headers") if isinstance(item.get("_http_headers"), dict) else {},
                }
            )

        if not items:
            raise ExtractorUnsupportedError("Gallery contains no valid downloadable media URLs.")

        first_thumb = items[0]["url"] if items[0]["ext"].lower() in {"jpg", "jpeg", "png", "webp", "gif"} else None
        quality_options = [
            {
                "id": "gallery_original",
                "label": f"Original Quality Collection ({len(items)} files)",
                "category": "gallery",
                "engine": "gallery-dl",
                "resolution_p": None,
                "resolution_label": f"Original ({len(items)} files)",
                "dimensions": None,
                "fps": None,
                "vcodec": "Original Assets",
                "acodec": None,
                "hdr": None,
                "ext": "collection",
                "estimated_bytes": None,
                "estimated_approx": False,
                "needs_merge": False,
                "requires_ffmpeg": False,
                "available": True,
                "unavailable_reason": None,
                "format_selector": "original",
                "merge_container": None,
                "extract_audio": False,
                "audio_format": None,
                "items": items,
            }
        ]

        return {
            "id": str(parsed.path.strip("/") or "gallery"),
            "title": gallery_title,
            "uploader": detected_site,
            "duration_seconds": None,
            "thumbnail": first_thumb,
            "webpage_url": validated_url,
            "extractor": f"gallery-dl ({detected_site})",
            "detected_site": detected_site,
            "engine": "gallery-dl",
            "recommended_downloader": "native",
            "is_live": False,
            "is_collection": True,
            "collection_type": "gallery",
            "items": items,
            "subtitles": [],
            "available_resolutions": [],
            "quality_options": quality_options,
            "raw_formats": [
                {
                    "format_id": str(it["index"]),
                    "ext": it["ext"],
                    "stream_type": "gallery_asset",
                    "resolution_p": it.get("height"),
                    "fps": None,
                    "vcodec": "Original Image/Media",
                    "acodec": None,
                    "tbr": None,
                    "filesize": None,
                    "filesize_approx": False,
                    "hdr": None,
                }
                for it in items[:50]
            ],
        }

    def _extract_via_python_api(self, url: str) -> list[dict[str, Any]]:
        assert deps.gallery_dl is not None
        gdl_cfg = getattr(deps.gallery_dl, "config", None)
        if gdl_cfg is not None and callable(getattr(gdl_cfg, "set", None)):
            if self.cookies_file:
                gdl_cfg.set(("extractor",), "cookies", self.cookies_file)
            if self.cookies_from_browser and self.cookies_from_browser != "none":
                gdl_cfg.set(("extractor",), "cookies-from-browser", (self.cookies_from_browser,))
        collected: list[dict[str, Any]] = []
        extr = deps.gallery_dl.extractor.find(url)
        if extr is None:
            raise ExtractorUnsupportedError("No gallery-dl extractor matched this URL.")
        extr.initialize()
        for msg in extr:
            if not isinstance(msg, tuple) or len(msg) < 2:
                continue
            code = msg[0]
            # Message codes in gallery_dl.extractor.message: 3 == Url
            if code == 3 and len(msg) >= 3:
                asset_url = msg[1]
                meta = dict(msg[2]) if isinstance(msg[2], dict) else {}
                meta["url"] = asset_url
                collected.append(meta)
        return collected

    def _extract_via_cli(self, binary: str, url: str) -> list[dict[str, Any]]:
        cmd: list[str] = [binary, "--dump-json"]
        if self.cookies_from_browser and self.cookies_from_browser != "none":
            cmd.extend(["--cookies-from-browser", self.cookies_from_browser])
        if self.cookies_file:
            cmd.extend(["--cookies", self.cookies_file])
        cmd.append(url)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=30,
                shell=False,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise TransientNetworkError(f"gallery-dl execution failed: {exc}") from exc

        if proc.returncode != 0 and not proc.stdout:
            err = (proc.stderr or "").lower()
            if "unsupported" in err or "no matching" in err:
                raise ExtractorUnsupportedError(proc.stderr or "Unsupported gallery URL.")
            raise RuntimeError(proc.stderr or "gallery-dl extraction failed.")

        try:
            raw_json = json.loads(proc.stdout or "[]")
        except json.JSONDecodeError as exc:
            raise RuntimeError("Invalid metadata returned from gallery-dl.") from exc

        collected: list[dict[str, Any]] = []
        if isinstance(raw_json, list):
            for entry in raw_json:
                if isinstance(entry, list) and len(entry) >= 3 and entry[0] == 3:
                    meta = dict(entry[2]) if isinstance(entry[2], dict) else {}
                    meta["url"] = entry[1]
                    collected.append(meta)
                elif isinstance(entry, dict) and entry.get("url"):
                    collected.append(entry)
        return collected


class DirectHttpExtractor:
    """Direct HTTP file inspector & HTML webpage embedded video/stream resolver."""

    def __init__(self, *, allow_private_hosts: bool = False) -> None:
        self.allow_private_hosts = allow_private_hosts

    def extract(
        self,
        url: str,
        *,
        aria2_available: bool = False,
        ffmpeg_available: bool = False,
        container_preference: str = "auto",
        cookies_from_browser: str = "none",
        cookies_file: str | None = None,
        tool_paths: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        probe = probe_direct_url(
            url,
            allow_private_hosts=self.allow_private_hosts,
            cookies_file=cookies_file,
        )
        if probe["is_html"]:
            return self._extract_from_webpage(
                probe["final_url"],
                aria2_available=aria2_available,
                ffmpeg_available=ffmpeg_available,
                container_preference=container_preference,
                cookies_from_browser=cookies_from_browser,
                cookies_file=cookies_file,
                tool_paths=tool_paths,
            )

        if probe.get("is_manifest"):
            manifest_res = self._extract_from_manifest(
                probe["final_url"],
                content_type=probe.get("content_type", ""),
                aria2_available=aria2_available,
                ffmpeg_available=ffmpeg_available,
                container_preference=container_preference,
                cookies_from_browser=cookies_from_browser,
                cookies_file=cookies_file,
                tool_paths=tool_paths,
            )
            if manifest_res is not None:
                return manifest_res

        ext = probe["ext"]
        filename = probe["filename"]
        filesize = probe["filesize"]
        rec_backend = "aria2" if (aria2_available and probe.get("accept_ranges")) else "native"

        parsed = urllib.parse.urlparse(probe["final_url"])
        return {
            "id": filename,
            "title": Path(filename).stem or filename,
            "uploader": parsed.hostname or "Direct HTTP",
            "duration_seconds": None,
            "thumbnail": probe["final_url"] if probe["content_type"].startswith("image/") else None,
            "webpage_url": probe["final_url"],
            "extractor": "Direct HTTP",
            "detected_site": parsed.hostname or "Direct HTTP",
            "engine": "http",
            "recommended_downloader": rec_backend,
            "is_live": False,
            "is_collection": False,
            "collection_type": None,
            "items": [],
            "subtitles": [],
            "available_resolutions": [],
            "quality_options": [
                {
                    "id": "direct_original",
                    "label": f"Direct File ({filename})",
                    "category": "direct",
                    "engine": "http",
                    "target_url": probe["final_url"],
                    "resolution_p": None,
                    "resolution_label": f"Direct ({ext.upper()})",
                    "dimensions": None,
                    "fps": None,
                    "vcodec": probe["content_type"],
                    "acodec": None,
                    "hdr": None,
                    "ext": ext,
                    "estimated_bytes": filesize,
                    "estimated_approx": False,
                    "needs_merge": False,
                    "requires_ffmpeg": False,
                    "available": True,
                    "unavailable_reason": None,
                    "format_selector": "direct",
                    "merge_container": None,
                    "extract_audio": False,
                    "audio_format": None,
                    "filename": filename,
                    "accept_ranges": probe["accept_ranges"],
                }
            ],
            "raw_formats": [
                {
                    "format_id": "direct",
                    "ext": ext,
                    "stream_type": "direct",
                    "resolution_p": None,
                    "fps": None,
                    "vcodec": probe["content_type"],
                    "acodec": None,
                    "tbr": None,
                    "filesize": filesize,
                    "filesize_approx": False,
                    "hdr": None,
                }
            ],
        }

    def _extract_from_manifest(
        self,
        manifest_url: str,
        *,
        content_type: str = "",
        aria2_available: bool = False,
        ffmpeg_available: bool = False,
        container_preference: str = "auto",
        cookies_from_browser: str = "none",
        cookies_file: str | None = None,
        tool_paths: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        parsed_url = urllib.parse.urlparse(manifest_url)
        stem = sanitize_filename(Path(parsed_url.path).stem or parsed_url.hostname or "stream", default="stream")
        yt_available = bool(
            (deps.YTDLP_AVAILABLE and deps.yt_dlp is not None)
            or deps.detect_ytdlp_cli((tool_paths or {}).get("yt-dlp"))
        )
        if yt_available:
            try:
                res = extract_video_info(
                    manifest_url,
                    ffmpeg_available=ffmpeg_available,
                    container_preference=container_preference,
                    aria2_available=aria2_available,
                    cookies_from_browser=cookies_from_browser,
                    cookies_file=cookies_file or "",
                    allow_private_hosts=self.allow_private_hosts,
                    tool_paths=tool_paths,
                )
                if res.get("quality_options"):
                    return res
            except Exception:
                pass

        if ".m3u8" not in manifest_url.lower() and "mpegurl" not in content_type.lower():
            return None

        doc = fetch_text_document(
            manifest_url,
            allow_private_hosts=self.allow_private_hosts,
            cookies_file=cookies_file,
        )
        variants = parse_hls_master_playlist(
            doc["text"],
            doc["final_url"],
            allow_private_hosts=self.allow_private_hosts,
        )
        if not variants:
            return None

        quality_options: list[dict[str, Any]] = []
        raw_formats: list[dict[str, Any]] = []
        resolutions: set[int] = set()
        for v_idx, variant in enumerate(variants[:12], start=1):
            v_url = variant["url"]
            res_p = variant.get("resolution_p")
            if res_p:
                resolutions.add(res_p)
            dims = (
                f"{variant['width']}x{variant['height']}"
                if variant.get("width") and variant.get("height")
                else None
            )
            res_label = f"{res_p}p" if res_p else "HLS Stream"
            label = f"HLS Stream ({res_label})" if res_p else f"HLS Stream #{v_idx}"
            opt_id = f"hls_variant_{v_idx}"
            quality_options.append(
                {
                    "id": opt_id,
                    "label": label,
                    "category": "video",
                    "engine": "ffmpeg",
                    "target_url": v_url,
                    "resolution_p": res_p,
                    "resolution_label": res_label,
                    "dimensions": dims,
                    "fps": variant.get("fps"),
                    "vcodec": variant.get("codecs") or "HLS Stream",
                    "acodec": None,
                    "hdr": None,
                    "ext": "mp4",
                    "estimated_bytes": None,
                    "estimated_approx": True,
                    "needs_merge": False,
                    "requires_ffmpeg": True,
                    "available": ffmpeg_available,
                    "unavailable_reason": (
                        "FFmpeg is required to download HLS (.m3u8) streams."
                        if not ffmpeg_available
                        else None
                    ),
                    "format_selector": "ffmpeg_hls",
                    "merge_container": None,
                    "extract_audio": False,
                    "audio_format": None,
                    "filename": f"{stem}.mp4",
                    "accept_ranges": False,
                }
            )
            raw_formats.append(
                {
                    "format_id": opt_id,
                    "ext": "mp4",
                    "stream_type": "hls",
                    "resolution_p": res_p,
                    "fps": variant.get("fps"),
                    "vcodec": variant.get("codecs") or "HLS",
                    "acodec": None,
                    "tbr": variant.get("tbr"),
                    "filesize": None,
                    "filesize_approx": True,
                    "hdr": None,
                }
            )

        return {
            "id": stem,
            "title": stem,
            "uploader": parsed_url.hostname or "HLS Stream",
            "duration_seconds": None,
            "thumbnail": None,
            "webpage_url": doc["final_url"],
            "extractor": "HLS Manifest",
            "detected_site": f"{parsed_url.hostname or 'Stream'} (HLS)",
            "engine": "ffmpeg",
            "recommended_downloader": "native",
            "is_live": False,
            "is_collection": False,
            "collection_type": None,
            "items": [],
            "subtitles": [],
            "available_resolutions": sorted(resolutions, reverse=True),
            "quality_options": quality_options,
            "raw_formats": raw_formats,
        }

    def _extract_from_webpage(
        self,
        page_url: str,
        *,
        aria2_available: bool,
        ffmpeg_available: bool,
        container_preference: str,
        cookies_from_browser: str,
        cookies_file: str | None,
        tool_paths: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        doc = fetch_text_document(
            page_url,
            allow_private_hosts=self.allow_private_hosts,
            cookies_file=cookies_file,
        )
        final_page_url = doc["final_url"]
        parsed_page = urllib.parse.urlparse(final_page_url)
        candidates = extract_media_candidates_from_html(
            doc["text"],
            final_page_url,
            allow_private_hosts=self.allow_private_hosts,
        )

        page_title = candidates.get("title") or (parsed_page.hostname or "Webpage Media")
        page_thumb = candidates.get("thumbnail")
        page_subs = candidates.get("subtitles") or []

        resolved = self._resolve_webpage_candidates(
            candidates,
            page_url=final_page_url,
            page_title=page_title,
            page_thumb=page_thumb,
            page_subs=page_subs,
            aria2_available=aria2_available,
            ffmpeg_available=ffmpeg_available,
            container_preference=container_preference,
            cookies_from_browser=cookies_from_browser,
            cookies_file=cookies_file,
            tool_paths=tool_paths,
        )
        if resolved is not None:
            return resolved

        # Bounded 1-level inspection inside embedded player iframes
        for iframe_url in candidates.get("iframe_urls", [])[:6]:
            try:
                iframe_doc = fetch_text_document(
                    iframe_url,
                    allow_private_hosts=self.allow_private_hosts,
                    extra_headers={"Referer": final_page_url},
                    cookies_file=cookies_file,
                )
            except Exception:
                continue
            iframe_candidates = extract_media_candidates_from_html(
                iframe_doc["text"],
                iframe_doc["final_url"],
                allow_private_hosts=self.allow_private_hosts,
            )
            resolved_iframe = self._resolve_webpage_candidates(
                iframe_candidates,
                page_url=iframe_doc["final_url"],
                page_title=page_title or iframe_candidates.get("title") or "Embedded Video",
                page_thumb=page_thumb or iframe_candidates.get("thumbnail"),
                page_subs=page_subs or iframe_candidates.get("subtitles") or [],
                aria2_available=aria2_available,
                ffmpeg_available=ffmpeg_available,
                container_preference=container_preference,
                cookies_from_browser=cookies_from_browser,
                cookies_file=cookies_file,
                tool_paths=tool_paths,
            )
            if resolved_iframe is not None:
                resolved_iframe["webpage_url"] = final_page_url
                return resolved_iframe

        raise ValidationError(
            "No downloadable video or audio links were found inside this webpage. If the player loads streams dynamically after login or interaction, try Browser Cookies in Settings or copy the direct stream URL."
        )

    def _resolve_webpage_candidates(
        self,
        candidates: dict[str, Any],
        *,
        page_url: str,
        page_title: str,
        page_thumb: str | None,
        page_subs: list[dict[str, Any]],
        aria2_available: bool,
        ffmpeg_available: bool,
        container_preference: str,
        cookies_from_browser: str,
        cookies_file: str | None,
        tool_paths: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        parsed_page = urllib.parse.urlparse(page_url)
        referer_headers = {"Referer": page_url}

        # 1. Try resolving embedded player iframes or HLS/DASH manifests via yt-dlp (Python API or CLI)
        yt_available = bool(
            (deps.YTDLP_AVAILABLE and deps.yt_dlp is not None)
            or deps.detect_ytdlp_cli((tool_paths or {}).get("yt-dlp"))
        )
        if yt_available:
            yt_targets = list(candidates.get("iframe_urls", [])[:6]) + [
                m["url"] for m in candidates.get("manifest_urls", [])[:6]
            ]
            for target_url in yt_targets:
                try:
                    res = extract_video_info(
                        target_url,
                        ffmpeg_available=ffmpeg_available,
                        container_preference=container_preference,
                        aria2_available=aria2_available,
                        cookies_from_browser=cookies_from_browser,
                        cookies_file=cookies_file or "",
                        http_headers=referer_headers,
                        allow_private_hosts=self.allow_private_hosts,
                        tool_paths=tool_paths,
                    )
                    if res.get("quality_options"):
                        if (not res.get("title") or res["title"] == "Untitled Video") and page_title:
                            res["title"] = page_title
                        if not res.get("thumbnail") and page_thumb:
                            res["thumbnail"] = page_thumb
                        if not res.get("subtitles") and page_subs:
                            res["subtitles"] = page_subs
                        res["webpage_url"] = page_url
                        res["detected_site"] = f"{parsed_page.hostname or 'Webpage'} (Embedded)"
                        res["extractor"] = f"{res.get('extractor', 'yt-dlp')} (Webpage)"
                        res["extracted_from_webpage"] = True
                        res["resolved_media_url"] = target_url
                        for opt in res["quality_options"]:
                            opt.setdefault("target_url", target_url)
                            opt.setdefault("http_headers", dict(referer_headers))
                        return res
                except Exception:
                    continue

        quality_options: list[dict[str, Any]] = []
        raw_formats: list[dict[str, Any]] = []
        resolutions: set[int] = set()
        seen_target_urls: set[str] = set()

        def _append_hls_manifest(m_url: str, m_idx: int) -> None:
            try:
                m_doc = fetch_text_document(
                    m_url,
                    allow_private_hosts=self.allow_private_hosts,
                    extra_headers=referer_headers,
                    cookies_file=cookies_file,
                )
                variants = parse_hls_master_playlist(
                    m_doc["text"],
                    m_doc["final_url"],
                    allow_private_hosts=self.allow_private_hosts,
                )
            except Exception:
                return

            for v_idx, variant in enumerate(variants[:10], start=1):
                v_url = variant["url"]
                if v_url in seen_target_urls:
                    continue
                seen_target_urls.add(v_url)
                res_p = variant.get("resolution_p")
                if res_p:
                    resolutions.add(res_p)
                dims = (
                    f"{variant['width']}x{variant['height']}"
                    if variant.get("width") and variant.get("height")
                    else None
                )
                res_label = f"{res_p}p" if res_p else "HLS Stream"
                label = (
                    f"Embedded HLS Stream ({res_label})"
                    if res_p
                    else f"Embedded HLS Stream #{m_idx}"
                )
                opt_id = f"webpage_hls_{m_idx}_{v_idx}"
                quality_options.append(
                    {
                        "id": opt_id,
                        "label": label,
                        "category": "video",
                        "engine": "ffmpeg",
                        "target_url": v_url,
                        "headers": dict(referer_headers),
                        "resolution_p": res_p,
                        "resolution_label": res_label,
                        "dimensions": dims,
                        "fps": variant.get("fps"),
                        "vcodec": variant.get("codecs") or "HLS Stream",
                        "acodec": None,
                        "hdr": None,
                        "ext": "mp4",
                        "estimated_bytes": None,
                        "estimated_approx": True,
                        "needs_merge": False,
                        "requires_ffmpeg": True,
                        "available": ffmpeg_available,
                        "unavailable_reason": (
                            "FFmpeg is required to download HLS (.m3u8) streams."
                            if not ffmpeg_available
                            else None
                        ),
                        "format_selector": "ffmpeg_hls",
                        "merge_container": None,
                        "extract_audio": False,
                        "audio_format": None,
                        "filename": f"{sanitize_filename(page_title, default='video')}.mp4",
                        "accept_ranges": False,
                    }
                )
                raw_formats.append(
                    {
                        "format_id": opt_id,
                        "ext": "mp4",
                        "stream_type": "hls",
                        "resolution_p": res_p,
                        "fps": variant.get("fps"),
                        "vcodec": variant.get("codecs") or "HLS",
                        "acodec": None,
                        "tbr": variant.get("tbr"),
                        "filesize": None,
                        "filesize_approx": True,
                        "hdr": None,
                    }
                )

        # 2. Parse discovered .m3u8 HLS playlists natively when yt-dlp isn't installed or didn't match
        for m_idx, manifest_entry in enumerate(candidates.get("manifest_urls", [])[:6], start=1):
            m_url = manifest_entry["url"]
            if ".m3u8" not in m_url.lower() and "mpegurl" not in manifest_entry.get("mime", "").lower():
                continue
            _append_hls_manifest(m_url, m_idx)

        # 3. Probe discovered direct media URLs (<video>, <source>, og:video, JSON-LD, JS config)
        for d_idx, item in enumerate(candidates.get("direct_urls", [])[:15], start=1):
            d_url = item["url"]
            if d_url in seen_target_urls:
                continue
            try:
                p = probe_direct_url(
                    d_url,
                    allow_private_hosts=self.allow_private_hosts,
                    extra_headers=referer_headers,
                    cookies_file=cookies_file,
                )
            except Exception:
                continue
            if p["is_html"]:
                continue
            if p.get("is_manifest") and (".m3u8" in p["final_url"].lower() or "mpegurl" in p["content_type"].lower()):
                _append_hls_manifest(p["final_url"], 100 + d_idx)
                continue
            if not (p["is_direct_media"] or p["content_type"].startswith(("video/", "audio/"))):
                continue

            seen_target_urls.add(p["final_url"])
            ext = p["ext"]
            fname = p["filename"]
            is_audio = p["content_type"].startswith("audio/") or ext in {"mp3", "m4a", "aac", "ogg", "opus", "flac", "wav"}
            hint = item.get("label") or ""
            label_name = f"{hint} — {fname}" if hint else fname
            res_hint_match = re.search(r"(\d{3,4})p", f"{hint} {fname}".lower())
            res_p = int(res_hint_match.group(1)) if res_hint_match else None
            if res_p and 144 <= res_p <= 4320:
                resolutions.add(res_p)
            else:
                res_p = None

            opt_id = f"webpage_direct_{d_idx}"
            rec_dl = "aria2" if (aria2_available and p.get("accept_ranges")) else "native"
            quality_options.append(
                {
                    "id": opt_id,
                    "label": f"Embedded Media ({label_name})",
                    "category": "audio" if is_audio else "video",
                    "engine": "http",
                    "downloader_backend": rec_dl,
                    "target_url": p["final_url"],
                    "headers": dict(referer_headers),
                    "resolution_p": res_p,
                    "resolution_label": f"{res_p}p" if res_p else f"Source ({ext.upper()})",
                    "dimensions": None,
                    "fps": None,
                    "vcodec": p["content_type"] if not is_audio else None,
                    "acodec": p["content_type"] if is_audio else None,
                    "hdr": None,
                    "ext": ext,
                    "estimated_bytes": p["filesize"],
                    "estimated_approx": False,
                    "needs_merge": False,
                    "requires_ffmpeg": False,
                    "available": True,
                    "unavailable_reason": None,
                    "format_selector": "direct",
                    "merge_container": None,
                    "extract_audio": False,
                    "audio_format": None,
                    "filename": fname,
                    "accept_ranges": p["accept_ranges"],
                }
            )
            raw_formats.append(
                {
                    "format_id": opt_id,
                    "ext": ext,
                    "stream_type": "audio_only" if is_audio else "direct",
                    "resolution_p": res_p,
                    "fps": None,
                    "vcodec": p["content_type"] if not is_audio else None,
                    "acodec": p["content_type"] if is_audio else None,
                    "tbr": None,
                    "filesize": p["filesize"],
                    "filesize_approx": False,
                    "hdr": None,
                }
            )

        if not quality_options:
            return None

        # Prefer highest resolution or largest verified direct file first
        quality_options.sort(
            key=lambda o: (
                1 if o["available"] else 0,
                o.get("resolution_p") or 0,
                1 if o["engine"] == "http" else 0,
                o.get("estimated_bytes") or 0,
            ),
            reverse=True,
        )

        primary_engine = quality_options[0]["engine"]
        return {
            "id": page_title,
            "title": page_title,
            "uploader": parsed_page.hostname or "Webpage",
            "duration_seconds": None,
            "thumbnail": page_thumb,
            "webpage_url": page_url,
            "extractor": "Webpage Media Sniffer",
            "detected_site": f"{parsed_page.hostname or 'Webpage'} (Embedded Media)",
            "engine": primary_engine,
            "recommended_downloader": quality_options[0].get("downloader_backend", "native"),
            "extracted_from_webpage": True,
            "resolved_media_url": quality_options[0]["target_url"],
            "is_live": False,
            "is_collection": False,
            "collection_type": None,
            "items": [],
            "subtitles": page_subs,
            "available_resolutions": sorted(resolutions, reverse=True),
            "quality_options": quality_options,
            "raw_formats": raw_formats,
        }

