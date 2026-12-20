"""Download execution backends: Native HTTP, aria2c, yt-dlp, Streamlink, and gallery-dl."""

from __future__ import annotations

import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import deps
from .config import AppConfig
from .http_downloader import HttpDownloader, USER_AGENT, probe_direct_url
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
    sanitize_filename,
    sanitize_filename_with_ext,
    validate_url,
)

ARIA2_PROGRESS_RE = re.compile(
    r"([\d.]+)(B|KiB|MiB|GiB|KB|MB|GB)/([\d.]+)(B|KiB|MiB|GiB|KB|MB|GB)\((\d+)%\).*?DL:([\d.]+)(B|KiB|MiB|GiB|KB|MB|GB)(?:.*?ETA:([0-9hms]+))?"
)

UNIT_MULTIPLIERS = {
    "B": 1,
    "KB": 1000,
    "MB": 1000**2,
    "GB": 1000**3,
    "TB": 1000**4,
    "KiB": 1024,
    "MiB": 1024**2,
    "GiB": 1024**3,
    "TiB": 1024**4,
}


def _parse_size_token(value: str, unit: str) -> int:
    try:
        return int(float(value) * UNIT_MULTIPLIERS.get(unit, 1))
    except ValueError:
        return 0


def _parse_eta_token(token: str | None) -> int | None:
    if not token:
        return None
    total = 0
    for amount, unit in re.findall(r"(\d+)(h|m|s)", token.lower()):
        n = int(amount)
        if unit == "h":
            total += n * 3600
        elif unit == "m":
            total += n * 60
        else:
            total += n
    return total


def parse_aria2_progress_line(line: str) -> dict[str, Any] | None:
    """Parse real aria2c stdout status line into structured byte/speed/ETA metrics."""
    match = ARIA2_PROGRESS_RE.search(line)
    if not match:
        return None
    dl_val, dl_unit, tot_val, tot_unit, pct_str, spd_val, spd_unit, eta_str = match.groups()
    return {
        "downloaded_bytes": _parse_size_token(dl_val, dl_unit),
        "total_bytes": _parse_size_token(tot_val, tot_unit),
        "percent": float(min(100, int(pct_str))),
        "speed_bytes": _parse_size_token(spd_val, spd_unit),
        "eta_seconds": _parse_eta_token(eta_str),
    }


def cleanup_partial_files(
    output_dir: Path, stems: str | list[str] | tuple[str, ...], *, include_aria2: bool = True
) -> None:
    """Safely remove leftover temporary partial files inside output_dir."""
    stem_list = [stems] if isinstance(stems, str) else [s for s in stems if s]
    suffixes = {".part", ".ytdl", ".temp"}
    if include_aria2:
        suffixes.add(".aria2")
    try:
        for item in output_dir.iterdir():
            if not item.is_file():
                continue
            if any(item.name.startswith(st) for st in stem_list) and (
                item.suffix in suffixes or ".part-Frag" in item.name
            ):
                ensure_path_within_dir(item, output_dir)
                item.unlink(missing_ok=True)
    except (OSError, ValidationError):
        pass


class Aria2Backend:
    """Segmented HTTP/HTTPS acceleration backend wrapping aria2c without shell=True."""

    def __init__(self, *, allow_private_hosts: bool = False) -> None:
        self.allow_private_hosts = allow_private_hosts

    def build_command(
        self,
        aria2_bin: str,
        url: str,
        output_dir: Path,
        filename: str,
        cfg: AppConfig,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> list[str]:
        connections = max(1, min(8, int(cfg.aria2_connections)))
        split = max(1, min(8, int(cfg.aria2_split)))
        cmd = [
            aria2_bin,
            f"--dir={output_dir}",
            f"--out={filename}",
            f"--user-agent={USER_AGENT}",
            f"--max-connection-per-server={connections}",
            f"--split={split}",
            "--min-split-size=1M",
            "--continue=true",
            "--auto-file-renaming=false",
            "--allow-overwrite=true",
            "--max-tries=5",
            "--retry-wait=2",
            "--connect-timeout=20",
            "--summary-interval=1",
            "--console-log-level=notice",
        ]
        if extra_headers:
            for key, val in extra_headers.items():
                clean_k = re.sub(r"[\r\n\x00:]", "", str(key)).strip()
                clean_v = re.sub(r"[\r\n\x00]", "", str(val)).strip()
                if clean_k and clean_v and clean_k.lower() != "user-agent":
                    cmd.append(f"--header={clean_k}: {clean_v}")
        if cfg.cookies_file:
            cmd.append(f"--load-cookies={cfg.cookies_file}")
        cmd.extend(["--", url])
        return cmd

    def download(
        self,
        url: str,
        output_dir: Path,
        filename: str,
        cfg: AppConfig,
        *,
        progress_cb: Callable[[dict[str, Any]], None],
        cancel_event: threading.Event,
        pause_event: threading.Event,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        ok, _ver, aria2_bin = deps.detect_aria2(cfg.tool_paths.get("aria2c"))
        if not ok or not aria2_bin:
            raise RuntimeError("aria2c executable was not found.")

        validated_url = validate_url(url, allow_private_hosts=self.allow_private_hosts)
        probe = probe_direct_url(
            validated_url,
            allow_private_hosts=self.allow_private_hosts,
            extra_headers=extra_headers,
            cookies_file=cfg.cookies_file or None,
        )
        if probe["is_html"]:
            raise ValidationError(
                "The URL returned an HTML page instead of a downloadable media file."
            )

        safe_name = sanitize_filename_with_ext(filename or probe["filename"])
        dest_path = ensure_path_within_dir(output_dir / safe_name, output_dir)
        aria2_ctrl = ensure_path_within_dir(
            dest_path.with_name(dest_path.name + ".aria2"), output_dir
        )

        # Avoid overwriting an already-finished unrelated file unless its .aria2 control file exists
        if dest_path.exists() and not aria2_ctrl.exists():
            dest_path = resolve_unique_filepath(output_dir, safe_name)
            aria2_ctrl = ensure_path_within_dir(
                dest_path.with_name(dest_path.name + ".aria2"), output_dir
            )

        cmd = self.build_command(
            aria2_bin,
            probe["final_url"],
            output_dir,
            dest_path.name,
            cfg,
            extra_headers=extra_headers,
        )
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            shell=False,
        )

        progress_cb(
            {
                "status": "downloading",
                "stage": f"Downloading via aria2c ({cfg.aria2_connections} connections)",
                "filename": dest_path.name,
                "total_bytes": probe.get("filesize"),
                "resumable": True,
            }
        )

        last_lines: list[str] = []
        try:
            if proc.stdout is not None:
                for raw_line in proc.stdout:
                    if cancel_event.is_set():
                        proc.terminate()
                        proc.wait(timeout=5)
                        dest_path.unlink(missing_ok=True)
                        aria2_ctrl.unlink(missing_ok=True)
                        raise DownloadCancelledError()
                    if pause_event.is_set():
                        proc.terminate()
                        proc.wait(timeout=5)
                        raise DownloadPausedError()

                    line = raw_line.strip()
                    if line:
                        last_lines.append(line)
                        if len(last_lines) > 15:
                            last_lines.pop(0)
                    parsed = parse_aria2_progress_line(line)
                    if parsed:
                        progress_cb(
                            {
                                "status": "downloading",
                                "stage": f"Downloading via aria2c ({cfg.aria2_connections} connections)",
                                "filename": dest_path.name,
                                **parsed,
                                "resumable": True,
                            }
                        )

            ret = proc.wait()
            if cancel_event.is_set():
                dest_path.unlink(missing_ok=True)
                aria2_ctrl.unlink(missing_ok=True)
                raise DownloadCancelledError()
            if pause_event.is_set():
                raise DownloadPausedError()
            if ret != 0 or not dest_path.exists():
                tail = " ".join(last_lines[-3:])
                raise RuntimeError(f"aria2c exited with status {ret}: {tail}")
        finally:
            if proc.poll() is None:
                proc.kill()

        final_size = dest_path.stat().st_size
        return {
            "filepath": str(dest_path),
            "filename": dest_path.name,
            "filesize": final_size,
            "resumable": True,
        }


def _parse_ytdlp_cli_progress(line: str) -> dict[str, Any] | None:
    """Parse yt-dlp CLI '--newline' progress lines when Python API isn't used."""
    clean = line.strip()
    if not clean.startswith("[download]"):
        return None
    pct_match = re.search(r"([0-9]+(?:\.[0-9]+)?)%", clean)
    if not pct_match:
        return None
    percent = min(100.0, float(pct_match.group(1)))

    size_match = re.search(r"of\s+~?\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGTP]?i?B)", clean, re.IGNORECASE)
    speed_match = re.search(r"at\s+([0-9]+(?:\.[0-9]+)?)\s*([KMGTP]?i?B)/s", clean, re.IGNORECASE)
    eta_match = re.search(r"ETA\s+([0-9]+:[0-9]{2}(?::[0-9]{2})?)", clean)

    total_bytes: int | None = None
    downloaded_bytes: int | None = None
    if size_match:
        total_bytes = _parse_size_token(size_match.group(1), size_match.group(2))
        if total_bytes:
            downloaded_bytes = int(total_bytes * (percent / 100.0))

    speed_bytes: int | None = None
    if speed_match:
        speed_bytes = _parse_size_token(speed_match.group(1), speed_match.group(2))

    eta_seconds: int | None = None
    if eta_match:
        parts = [int(p) for p in eta_match.group(1).split(":")]
        if len(parts) == 2:
            eta_seconds = parts[0] * 60 + parts[1]
        elif len(parts) == 3:
            eta_seconds = parts[0] * 3600 + parts[1] * 60 + parts[2]

    out: dict[str, Any] = {"percent": percent}
    if total_bytes is not None:
        out["total_bytes"] = total_bytes
    if downloaded_bytes is not None:
        out["downloaded_bytes"] = downloaded_bytes
    if speed_bytes is not None:
        out["speed_bytes"] = speed_bytes
    if eta_seconds is not None:
        out["eta_seconds"] = eta_seconds
    return out


class YtdlpDownloadBackend:
    """Runs yt-dlp downloads (Python API with CLI fallback), JS runtimes, aria2, and FFmpeg."""

    def execute(
        self,
        job_data: dict[str, Any],
        cfg: AppConfig,
        output_dir: Path,
        safe_stem: str,
        *,
        progress_cb: Callable[[dict[str, Any]], None],
        cancel_event: threading.Event,
        pause_event: threading.Event,
        use_aria2: bool = False,
    ) -> dict[str, Any]:
        custom_ytdlp = cfg.tool_paths.get("yt-dlp") or None
        cli_bin = deps.detect_ytdlp_cli(custom_ytdlp)
        py_available = bool(deps.YTDLP_AVAILABLE and deps.yt_dlp is not None)

        if not py_available and not cli_bin:
            raise RuntimeError("yt-dlp is not installed in this Python environment or system PATH.")

        prefer_cli = bool(custom_ytdlp and cli_bin) or not py_available
        if prefer_cli and cli_bin:
            try:
                return self._execute_via_cli(
                    cli_bin,
                    job_data,
                    cfg,
                    output_dir,
                    safe_stem,
                    progress_cb=progress_cb,
                    cancel_event=cancel_event,
                    pause_event=pause_event,
                    use_aria2=use_aria2,
                )
            except (DownloadCancelledError, DownloadPausedError):
                raise
            except Exception:
                if not py_available:
                    raise

        try:
            return self._execute_via_python_api(
                job_data,
                cfg,
                output_dir,
                safe_stem,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
                pause_event=pause_event,
                use_aria2=use_aria2,
            )
        except (DownloadCancelledError, DownloadPausedError):
            raise
        except Exception:
            if cli_bin and not custom_ytdlp:
                return self._execute_via_cli(
                    cli_bin,
                    job_data,
                    cfg,
                    output_dir,
                    safe_stem,
                    progress_cb=progress_cb,
                    cancel_event=cancel_event,
                    pause_event=pause_event,
                    use_aria2=use_aria2,
                )
            raise

    def _find_finished_file(self, output_dir: Path, safe_stem: str) -> Path | None:
        matches = [
            p
            for p in output_dir.iterdir()
            if p.is_file()
            and p.stem == safe_stem
            and p.suffix.lower() not in {".part", ".ytdl", ".temp", ".aria2", ".srt", ".vtt"}
        ]
        if matches:
            return max(matches, key=lambda p: p.stat().st_mtime)
        return None

    def _execute_via_python_api(
        self,
        job_data: dict[str, Any],
        cfg: AppConfig,
        output_dir: Path,
        safe_stem: str,
        *,
        progress_cb: Callable[[dict[str, Any]], None],
        cancel_event: threading.Event,
        pause_event: threading.Event,
        use_aria2: bool = False,
    ) -> dict[str, Any]:
        assert deps.yt_dlp is not None
        last_emit = 0.0
        final_filepath: Path | None = None

        def check_interrupt() -> None:
            if cancel_event.is_set():
                raise DownloadCancelledError()
            if pause_event.is_set():
                raise DownloadPausedError()

        def progress_hook(d: dict[str, Any]) -> None:
            nonlocal last_emit, final_filepath
            check_interrupt()

            status = d.get("status")
            filename = d.get("filename")
            if isinstance(filename, str) and filename:
                candidate = Path(filename)
                try:
                    ensure_path_within_dir(candidate, output_dir)
                    final_filepath = candidate
                except ValidationError:
                    pass

            now = time.monotonic()
            if status == "downloading":
                if now - last_emit < PROGRESS_THROTTLE_SEC:
                    return
                last_emit = now

                downloaded = d.get("downloaded_bytes") or 0
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                percent = (
                    min(100.0, round((downloaded / total) * 100.0, 1))
                    if isinstance(total, (int, float)) and total > 0
                    else 0.0
                )
                speed = d.get("speed")
                eta = d.get("eta")

                progress_cb(
                    {
                        "status": "downloading",
                        "stage": "Downloading via aria2c" if use_aria2 else "Downloading",
                        "percent": percent,
                        "downloaded_bytes": int(downloaded),
                        "total_bytes": int(total) if total else None,
                        "speed_bytes": int(speed) if isinstance(speed, (int, float)) else None,
                        "eta_seconds": int(eta) if isinstance(eta, (int, float)) else None,
                        "filename": final_filepath.name if final_filepath else safe_stem,
                    }
                )
            elif status == "finished":
                total = d.get("total_bytes") or d.get("downloaded_bytes")
                progress_cb(
                    {
                        "status": "processing",
                        "stage": "Finalizing stream...",
                        "percent": 100.0,
                        "downloaded_bytes": int(total) if total else 0,
                        "total_bytes": int(total) if total else None,
                        "speed_bytes": None,
                        "eta_seconds": 0,
                        "filename": final_filepath.name if final_filepath else safe_stem,
                    }
                )

        def postprocessor_hook(d: dict[str, Any]) -> None:
            nonlocal final_filepath
            check_interrupt()

            pp_status = d.get("status")
            pp_name = str(d.get("postprocessor") or "")
            info_dict = d.get("info_dict") or {}
            filepath = info_dict.get("filepath") or info_dict.get("_filename")
            if isinstance(filepath, str) and filepath:
                candidate = Path(filepath)
                try:
                    ensure_path_within_dir(candidate, output_dir)
                    final_filepath = candidate
                except ValidationError:
                    pass

            if pp_status == "started":
                stage = (
                    "Converting to MP3..."
                    if "Audio" in pp_name
                    else "Merging streams via FFmpeg..."
                )
                progress_cb({"status": "processing", "stage": stage})
            elif pp_status == "finished" and final_filepath and final_filepath.exists():
                progress_cb(
                    {
                        "filename": final_filepath.name,
                        "total_bytes": final_filepath.stat().st_size,
                    }
                )

        template_stem = safe_stem.replace("%", "%%")
        outtmpl = str(output_dir / f"{template_stem}.%(ext)s")
        ydl_opts: dict[str, Any] = {
            "format": job_data["format_selector"],
            "outtmpl": outtmpl,
            "continuedl": True,
            "concurrent_fragment_downloads": cfg.concurrent_fragments,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "noprogress": False,
            "progress_hooks": [progress_hook],
            "postprocessor_hooks": [postprocessor_hook],
            "socket_timeout": 30,
            "retries": 5,
            "fragment_retries": 5,
        }

        ff_ok, _ff_ver, ff_bin = deps.detect_ffmpeg(cfg.tool_paths.get("ffmpeg"))
        if ff_ok and ff_bin:
            ydl_opts["ffmpeg_location"] = str(Path(ff_bin).parent)

        js_runtimes: dict[str, dict[str, str]] = {}
        deno_ok, _d_ver, deno_bin = deps.detect_deno(cfg.tool_paths.get("deno"))
        if deno_ok and deno_bin:
            js_runtimes["deno"] = {"path": deno_bin}
        node_ok, _n_ver, node_bin = deps.detect_node()
        if node_ok and node_bin:
            js_runtimes["node"] = {"path": node_bin}
        if js_runtimes:
            ydl_opts["js_runtimes"] = js_runtimes
            ydl_opts["remote_components"] = ["ejs:github"]

        if cfg.cookies_from_browser and cfg.cookies_from_browser != "none":
            ydl_opts["cookiesfrombrowser"] = (cfg.cookies_from_browser,)
        if cfg.cookies_file:
            ydl_opts["cookiefile"] = cfg.cookies_file
        if isinstance(job_data.get("headers"), dict) and job_data["headers"]:
            ydl_opts["http_headers"] = dict(job_data["headers"])

        if cfg.download_subtitles:
            ydl_opts["writesubtitles"] = True
            ydl_opts["writeautomaticsub"] = True
            ydl_opts["subtitlesformat"] = "srt/vtt/best"

        if use_aria2:
            ar_ok, _ar_ver, ar_bin = deps.detect_aria2(cfg.tool_paths.get("aria2c"))
            if ar_ok and ar_bin:
                conns = max(1, min(8, int(cfg.aria2_connections)))
                split = max(1, min(8, int(cfg.aria2_split)))
                aria_args = [
                    f"-x{conns}",
                    f"-s{split}",
                    "-k1M",
                    "--continue=true",
                    f"--user-agent={USER_AGENT}",
                ]
                if cfg.cookies_file:
                    aria_args.append(f"--load-cookies={cfg.cookies_file}")
                ydl_opts["external_downloader"] = ar_bin
                ydl_opts["external_downloader_args"] = {"aria2c": aria_args}

        if job_data.get("extract_audio"):
            audio_fmt = job_data.get("audio_format") or "mp3"
            ydl_opts["postprocessors"] = [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": audio_fmt,
                    "preferredquality": "320" if audio_fmt == "mp3" else "0",
                }
            ]
        elif job_data.get("merge_container"):
            ydl_opts["merge_output_format"] = job_data["merge_container"]

        with deps.yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([job_data["url"]])

        check_interrupt()

        if not final_filepath or not final_filepath.exists():
            final_filepath = self._find_finished_file(output_dir, safe_stem)

        final_size = (
            final_filepath.stat().st_size
            if final_filepath and final_filepath.exists()
            else job_data.get("downloaded_bytes")
        )
        return {
            "filepath": str(final_filepath) if final_filepath else None,
            "filename": final_filepath.name if final_filepath else safe_stem,
            "filesize": final_size or 0,
            "resumable": True,
        }

    def _build_cli_command(
        self,
        ytdlp_bin: str,
        job_data: dict[str, Any],
        cfg: AppConfig,
        output_dir: Path,
        safe_stem: str,
        *,
        use_aria2: bool = False,
        include_ejs: bool = True,
    ) -> list[str]:
        template_stem = safe_stem.replace("%", "%%")
        outtmpl = str(output_dir / f"{template_stem}.%(ext)s")
        cmd: list[str] = [
            ytdlp_bin,
            "-f",
            str(job_data["format_selector"]),
            "-o",
            outtmpl,
            "--no-playlist",
            "--continue",
            "--concurrent-fragments",
            str(max(1, int(cfg.concurrent_fragments))),
            "--newline",
            "--progress",
            "--no-warnings",
            "--socket-timeout",
            "30",
            "--retries",
            "5",
            "--fragment-retries",
            "5",
        ]

        ff_ok, _ff_ver, ff_bin = deps.detect_ffmpeg(cfg.tool_paths.get("ffmpeg"))
        if ff_ok and ff_bin:
            cmd.extend(["--ffmpeg-location", str(Path(ff_bin).parent)])

        if include_ejs:
            has_js = False
            deno_ok, _d_ver, deno_bin = deps.detect_deno(cfg.tool_paths.get("deno"))
            if deno_ok and deno_bin:
                cmd.extend(["--js-runtimes", f"deno:{deno_bin}"])
                has_js = True
            node_ok, _n_ver, node_bin = deps.detect_node()
            if node_ok and node_bin:
                cmd.extend(["--js-runtimes", f"node:{node_bin}"])
                has_js = True
            if has_js:
                cmd.extend(["--remote-components", "ejs:github"])

        if cfg.cookies_from_browser and cfg.cookies_from_browser != "none":
            cmd.extend(["--cookies-from-browser", cfg.cookies_from_browser])
        if cfg.cookies_file:
            cmd.extend(["--cookies", cfg.cookies_file])
        if isinstance(job_data.get("headers"), dict):
            for k, v in job_data["headers"].items():
                clean_k = re.sub(r"[\r\n\x00:]", "", str(k)).strip()
                clean_v = re.sub(r"[\r\n\x00]", "", str(v)).strip()
                if clean_k and clean_v:
                    cmd.extend(["--add-header", f"{clean_k}: {clean_v}"])

        if cfg.download_subtitles:
            cmd.extend(["--write-subs", "--write-auto-subs", "--sub-format", "srt/vtt/best"])

        if use_aria2:
            ar_ok, _ar_ver, ar_bin = deps.detect_aria2(cfg.tool_paths.get("aria2c"))
            if ar_ok and ar_bin:
                conns = max(1, min(8, int(cfg.aria2_connections)))
                split = max(1, min(8, int(cfg.aria2_split)))
                aria_args = f"-x{conns} -s{split} -k1M --continue=true"
                cmd.extend(["--downloader", ar_bin, "--downloader-args", f"aria2c:{aria_args}"])

        if job_data.get("extract_audio"):
            audio_fmt = job_data.get("audio_format") or "mp3"
            cmd.extend(
                [
                    "-x",
                    "--audio-format",
                    str(audio_fmt),
                    "--audio-quality",
                    "320K" if audio_fmt == "mp3" else "0",
                ]
            )
        elif job_data.get("merge_container"):
            cmd.extend(["--merge-output-format", str(job_data["merge_container"])])

        cmd.extend(["--", job_data["url"]])
        return cmd

    def _execute_via_cli(
        self,
        ytdlp_bin: str,
        job_data: dict[str, Any],
        cfg: AppConfig,
        output_dir: Path,
        safe_stem: str,
        *,
        progress_cb: Callable[[dict[str, Any]], None],
        cancel_event: threading.Event,
        pause_event: threading.Event,
        use_aria2: bool = False,
    ) -> dict[str, Any]:
        for include_ejs in (True, False):
            cmd = self._build_cli_command(
                ytdlp_bin,
                job_data,
                cfg,
                output_dir,
                safe_stem,
                use_aria2=use_aria2,
                include_ejs=include_ejs,
            )
            progress_cb(
                {
                    "status": "downloading",
                    "stage": "Downloading via yt-dlp",
                    "filename": safe_stem,
                }
            )
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                shell=False,
            )
            last_emit = 0.0
            tail_lines: list[str] = []
            try:
                if proc.stdout is not None:
                    for raw_line in proc.stdout:
                        if cancel_event.is_set():
                            proc.terminate()
                            proc.wait(timeout=5)
                            cleanup_partial_files(output_dir, [safe_stem])
                            raise DownloadCancelledError()
                        if pause_event.is_set():
                            proc.terminate()
                            proc.wait(timeout=5)
                            raise DownloadPausedError()
                        stripped = raw_line.strip()
                        if stripped:
                            tail_lines.append(stripped)
                            if len(tail_lines) > 25:
                                tail_lines.pop(0)
                        if "[Merger]" in stripped or "[VideoRemuxer]" in stripped:
                            progress_cb(
                                {"status": "processing", "stage": "Merging streams via FFmpeg..."}
                            )
                            continue
                        if "[ExtractAudio]" in stripped:
                            progress_cb(
                                {"status": "processing", "stage": "Extracting / converting audio..."}
                            )
                            continue
                        parsed = _parse_ytdlp_cli_progress(stripped)
                        if parsed:
                            now = time.monotonic()
                            if now - last_emit >= PROGRESS_THROTTLE_SEC or parsed["percent"] >= 100.0:
                                last_emit = now
                                progress_cb(
                                    {
                                        "status": "downloading",
                                        "stage": "Downloading via aria2c" if use_aria2 else "Downloading",
                                        "filename": safe_stem,
                                        **parsed,
                                    }
                                )
                ret = proc.wait()
            finally:
                if proc.poll() is None:
                    proc.kill()

            if cancel_event.is_set():
                cleanup_partial_files(output_dir, [safe_stem])
                raise DownloadCancelledError()
            if pause_event.is_set():
                raise DownloadPausedError()

            combined_tail = "\n".join(tail_lines)
            if ret != 0 and include_ejs and "no such option" in combined_tail.lower():
                continue

            if ret != 0:
                raise RuntimeError(combined_tail or f"yt-dlp exited with code {ret}")
            break

        final_filepath = self._find_finished_file(output_dir, safe_stem)
        final_size = (
            final_filepath.stat().st_size
            if final_filepath and final_filepath.exists()
            else job_data.get("downloaded_bytes")
        )
        return {
            "filepath": str(final_filepath) if final_filepath else None,
            "filename": final_filepath.name if final_filepath else safe_stem,
            "filesize": final_size or 0,
            "resumable": True,
        }


class StreamlinkDownloadBackend:
    """Records live streams via Streamlink with bounded automatic reconnect on interruptions."""

    def execute(
        self,
        job_data: dict[str, Any],
        cfg: AppConfig,
        output_dir: Path,
        safe_stem: str,
        *,
        progress_cb: Callable[[dict[str, Any]], None],
        cancel_event: threading.Event,
        pause_event: threading.Event,
    ) -> dict[str, Any]:
        stream_quality = str(job_data.get("format_selector") or "best")
        dest_path = ensure_path_within_dir(output_dir / f"{safe_stem}.ts", output_dir)
        part_path = ensure_path_within_dir(output_dir / f"{safe_stem}.ts.part", output_dir)

        if deps.STREAMLINK_AVAILABLE and deps.streamlink is not None:
            return self._record_via_python_api(
                job_data["url"],
                stream_quality,
                dest_path,
                part_path,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
                pause_event=pause_event,
            )

        ok, _ver, binary, _mode = deps.detect_streamlink(cfg.tool_paths.get("streamlink"))
        if not ok or not binary:
            raise RuntimeError("Streamlink is not installed.")
        return self._record_via_cli(
            binary,
            job_data["url"],
            stream_quality,
            dest_path,
            part_path,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
            pause_event=pause_event,
        )

    def _record_via_python_api(
        self,
        url: str,
        quality: str,
        dest_path: Path,
        part_path: Path,
        *,
        progress_cb: Callable[[dict[str, Any]], None],
        cancel_event: threading.Event,
        pause_event: threading.Event,
    ) -> dict[str, Any]:
        assert deps.streamlink is not None
        session = deps.streamlink.Streamlink()
        total_written = part_path.stat().st_size if part_path.exists() else 0
        reconnects = 0
        max_reconnects = 4

        while True:
            if cancel_event.is_set():
                part_path.unlink(missing_ok=True)
                raise DownloadCancelledError()
            if pause_event.is_set():
                raise DownloadPausedError()

            streams = session.streams(url)
            chosen = streams.get(quality) or streams.get("best")
            if chosen is None:
                if total_written > 0:
                    # Live stream ended cleanly
                    break
                raise RuntimeError("Selected live stream quality is offline or unavailable.")

            fd = None
            started_at = time.monotonic()
            session_bytes = 0
            last_emit = 0.0
            try:
                fd = chosen.open()
                with part_path.open("ab") as fh:
                    while True:
                        if cancel_event.is_set():
                            raise DownloadCancelledError()
                        if pause_event.is_set():
                            raise DownloadPausedError()

                        chunk = fd.read(65536)
                        if not chunk:
                            break
                        fh.write(chunk)
                        total_written += len(chunk)
                        session_bytes += len(chunk)

                        now = time.monotonic()
                        if now - last_emit >= PROGRESS_THROTTLE_SEC:
                            last_emit = now
                            elapsed = max(0.001, now - started_at)
                            speed = int(session_bytes / elapsed)
                            progress_cb(
                                {
                                    "status": "downloading",
                                    "stage": f"Recording live stream ({quality})",
                                    "filename": dest_path.name,
                                    "downloaded_bytes": total_written,
                                    "total_bytes": None,
                                    "percent": 0.0,
                                    "speed_bytes": speed,
                                    "eta_seconds": None,
                                }
                            )
                break
            except (DownloadCancelledError, DownloadPausedError):
                if cancel_event.is_set():
                    part_path.unlink(missing_ok=True)
                raise
            except Exception as exc:
                if reconnects >= max_reconnects:
                    if total_written > 0:
                        break
                    raise TransientNetworkError(f"Live stream interrupted: {exc}") from exc
                reconnects += 1
                progress_cb(
                    {
                        "status": "downloading",
                        "stage": f"Live stream interrupted — reconnecting ({reconnects}/{max_reconnects})...",
                        "filename": dest_path.name,
                        "downloaded_bytes": total_written,
                        "speed_bytes": 0,
                    }
                )
                time.sleep(1.5)
            finally:
                if fd is not None:
                    try:
                        fd.close()
                    except Exception:
                        pass

        if not part_path.exists() or part_path.stat().st_size == 0:
            raise RuntimeError("No stream data was recorded.")
        part_path.replace(dest_path)
        final_size = dest_path.stat().st_size
        return {
            "filepath": str(dest_path),
            "filename": dest_path.name,
            "filesize": final_size,
            "resumable": False,
        }

    def _record_via_cli(
        self,
        binary: str,
        url: str,
        quality: str,
        dest_path: Path,
        part_path: Path,
        *,
        progress_cb: Callable[[dict[str, Any]], None],
        cancel_event: threading.Event,
        pause_event: threading.Event,
    ) -> dict[str, Any]:
        cmd = [
            binary,
            "--retry-streams",
            "5",
            "--retry-max",
            "5",
            "--output",
            str(part_path),
            "--force",
            url,
            quality,
        ]
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, shell=False
        )
        started_at = time.monotonic()
        try:
            while proc.poll() is None:
                if cancel_event.is_set():
                    proc.terminate()
                    proc.wait(timeout=5)
                    part_path.unlink(missing_ok=True)
                    raise DownloadCancelledError()
                if pause_event.is_set():
                    proc.terminate()
                    proc.wait(timeout=5)
                    raise DownloadPausedError()
                written = part_path.stat().st_size if part_path.exists() else 0
                elapsed = max(0.001, time.monotonic() - started_at)
                progress_cb(
                    {
                        "status": "downloading",
                        "stage": f"Recording live stream ({quality})",
                        "filename": dest_path.name,
                        "downloaded_bytes": written,
                        "total_bytes": None,
                        "speed_bytes": int(written / elapsed),
                        "eta_seconds": None,
                    }
                )
                time.sleep(0.35)
        finally:
            if proc.poll() is None:
                proc.kill()

        if not part_path.exists() or part_path.stat().st_size == 0:
            raise RuntimeError("Streamlink finished without writing recorded media.")
        part_path.replace(dest_path)
        return {
            "filepath": str(dest_path),
            "filename": dest_path.name,
            "filesize": dest_path.stat().st_size,
            "resumable": False,
        }


class GalleryDownloadBackend:
    """Downloads original-quality gallery collections into a confined subfolder."""

    def __init__(self, *, allow_private_hosts: bool = False) -> None:
        self.http = HttpDownloader(allow_private_hosts=allow_private_hosts)

    def execute(
        self,
        job_data: dict[str, Any],
        output_dir: Path,
        safe_stem: str,
        *,
        progress_cb: Callable[[dict[str, Any]], None],
        cancel_event: threading.Event,
        pause_event: threading.Event,
        cookies_file: str | None = None,
    ) -> dict[str, Any]:
        items: list[dict[str, Any]] = list(job_data.get("items") or [])
        if not items:
            raise ValidationError("Gallery contains no downloadable media items.")

        album_dir = ensure_path_within_dir(output_dir / sanitize_filename(safe_stem), output_dir)
        album_dir.mkdir(parents=True, exist_ok=True)

        total_count = len(items)
        total_downloaded_bytes = 0
        saved_files: list[str] = []

        for idx, item in enumerate(items, start=1):
            if cancel_event.is_set():
                shutil.rmtree(album_dir, ignore_errors=True)
                raise DownloadCancelledError()
            if pause_event.is_set():
                raise DownloadPausedError()

            asset_url = str(item.get("url") or "")
            raw_fname = str(item.get("filename") or f"{idx:03d}.{item.get('ext', 'jpg')}")
            safe_fname = sanitize_filename_with_ext(raw_fname)
            dest_file = ensure_path_within_dir(album_dir / safe_fname, album_dir)

            # Skip files already finished on resume
            if dest_file.exists() and dest_file.stat().st_size > 0:
                total_downloaded_bytes += dest_file.stat().st_size
                saved_files.append(str(dest_file))
                progress_cb(
                    {
                        "status": "downloading",
                        "stage": f"Downloading gallery ({idx}/{total_count})",
                        "filename": f"{album_dir.name}/ ({idx}/{total_count})",
                        "downloaded_bytes": total_downloaded_bytes,
                        "percent": round((idx / total_count) * 100.0, 1),
                    }
                )
                continue

            def _item_progress(ev: dict[str, Any]) -> None:
                item_frac = (ev.get("percent") or 0.0) / 100.0
                overall_pct = round((((idx - 1) + item_frac) / total_count) * 100.0, 1)
                progress_cb(
                    {
                        "status": "downloading",
                        "stage": f"Downloading gallery item {idx}/{total_count}",
                        "filename": f"{album_dir.name}/{safe_fname}",
                        "downloaded_bytes": total_downloaded_bytes + int(ev.get("downloaded_bytes") or 0),
                        "percent": min(100.0, overall_pct),
                        "speed_bytes": ev.get("speed_bytes"),
                    }
                )

            try:
                res = self.http.download(
                    asset_url,
                    album_dir,
                    requested_filename=safe_fname,
                    extra_headers=item.get("headers") or {},
                    progress_cb=_item_progress,
                    cancel_event=cancel_event,
                    pause_event=pause_event,
                    cookies_file=cookies_file,
                )
            except DownloadCancelledError:
                shutil.rmtree(album_dir, ignore_errors=True)
                raise

            total_downloaded_bytes += int(res.get("filesize") or 0)
            if res.get("filepath"):
                saved_files.append(str(res["filepath"]))

        return {
            "filepath": str(album_dir),
            "filename": f"{album_dir.name} ({len(saved_files)} files)",
            "filesize": total_downloaded_bytes,
            "resumable": True,
        }


class FfmpegStreamBackend:
    """Downloads HLS (.m3u8) and direct stream URLs via FFmpeg lossless stream copy."""

    def __init__(self, *, allow_private_hosts: bool = False) -> None:
        self.allow_private_hosts = allow_private_hosts

    def build_command(
        self,
        ffmpeg_bin: str,
        url: str,
        part_path: Path,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> list[str]:
        cmd = [
            ffmpeg_bin,
            "-y",
            "-user_agent",
            USER_AGENT,
        ]
        if extra_headers:
            hdr_lines = []
            for key, val in extra_headers.items():
                clean_k = re.sub(r"[\r\n\x00:]", "", str(key)).strip()
                clean_v = re.sub(r"[\r\n\x00]", "", str(val)).strip()
                if clean_k and clean_v and clean_k.lower() != "user-agent":
                    hdr_lines.append(f"{clean_k}: {clean_v}")
            if hdr_lines:
                cmd.extend(["-headers", "\r\n".join(hdr_lines) + "\r\n"])
        cmd.extend(
            [
                "-i",
                url,
                "-c",
                "copy",
                "-f",
                "mp4",
                "-movflags",
                "+faststart",
                "-progress",
                "pipe:1",
                "-nostats",
                str(part_path),
            ]
        )
        return cmd

    def execute(
        self,
        job_data: dict[str, Any],
        cfg: AppConfig,
        output_dir: Path,
        safe_stem: str,
        *,
        progress_cb: Callable[[dict[str, Any]], None],
        cancel_event: threading.Event,
        pause_event: threading.Event,
    ) -> dict[str, Any]:
        ff_ok, _ff_ver, ff_bin = deps.detect_ffmpeg(cfg.tool_paths.get("ffmpeg"))
        if not ff_ok or not ff_bin:
            raise RuntimeError("FFmpeg is required to download HLS streams.")

        validated_url = validate_url(
            job_data["url"], allow_private_hosts=self.allow_private_hosts
        )
        dest_path = resolve_unique_filepath(output_dir, f"{safe_stem}.mp4")
        part_path = ensure_path_within_dir(
            dest_path.with_name(dest_path.name + ".part"), output_dir
        )
        cmd = self.build_command(
            ff_bin,
            validated_url,
            part_path,
            extra_headers=job_data.get("headers") or None,
        )

        progress_cb(
            {
                "status": "downloading",
                "stage": "Downloading HLS stream via FFmpeg...",
                "filename": dest_path.name,
                "resumable": False,
            }
        )

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            shell=False,
        )
        started_at = time.monotonic()
        last_emit = 0.0
        cur_bytes = 0
        try:
            if proc.stdout is not None:
                for raw_line in proc.stdout:
                    if cancel_event.is_set():
                        proc.terminate()
                        proc.wait(timeout=5)
                        part_path.unlink(missing_ok=True)
                        raise DownloadCancelledError()
                    if pause_event.is_set():
                        proc.terminate()
                        proc.wait(timeout=5)
                        raise DownloadPausedError()
                    line = raw_line.strip()
                    if line.startswith("total_size="):
                        val_str = line.split("=", 1)[1].strip()
                        if val_str.isdigit():
                            cur_bytes = int(val_str)
                    elif line.startswith("progress="):
                        now = time.monotonic()
                        if now - last_emit >= PROGRESS_THROTTLE_SEC:
                            last_emit = now
                            elapsed = max(0.001, now - started_at)
                            progress_cb(
                                {
                                    "status": "downloading",
                                    "stage": "Downloading HLS stream via FFmpeg...",
                                    "filename": dest_path.name,
                                    "downloaded_bytes": cur_bytes,
                                    "total_bytes": None,
                                    "speed_bytes": int(cur_bytes / elapsed),
                                }
                            )
            ret = proc.wait()
            if cancel_event.is_set():
                part_path.unlink(missing_ok=True)
                raise DownloadCancelledError()
            if pause_event.is_set():
                raise DownloadPausedError()
            if ret != 0 or not part_path.exists() or part_path.stat().st_size == 0:
                stderr_tail = (proc.stderr.read() if proc.stderr else "").strip()[-400:]
                raise RuntimeError(f"FFmpeg stream download failed ({ret}): {stderr_tail}")
        finally:
            if proc.poll() is None:
                proc.kill()

        part_path.replace(dest_path)
        final_size = dest_path.stat().st_size
        return {
            "filepath": str(dest_path),
            "filename": dest_path.name,
            "filesize": final_size,
            "resumable": False,
        }

