"""Unified thread-safe download queue manager supporting pause, resume, retry, cancel, and SSE."""

from __future__ import annotations

import concurrent.futures
import json
import logging
import queue
import shutil
import threading
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .backends import (
    Aria2Backend,
    FfmpegStreamBackend,
    GalleryDownloadBackend,
    StreamlinkDownloadBackend,
    YtdlpDownloadBackend,
    cleanup_partial_files,
)
from .config import AppConfig, StateStore
from .deps import DependencyManager
from .engine_manager import EngineManager, resolve_downloader_backend
from .http_downloader import HttpDownloader
from .models import (
    ACTIVE_STATUSES,
    DownloadCancelledError,
    DownloadPausedError,
    ValidationError,
)
from .security import (
    classify_error,
    resolve_safe_download_dir,
    resolve_unique_stem,
    validate_url,
)

logger = logging.getLogger("streamvault")


class DownloadManager:
    """Unified multi-engine queue manager with SSE live updates, pause/resume, cancel & retry."""

    def __init__(
        self,
        store: StateStore,
        ffmpeg_available: bool | None = None,
        *,
        allow_private_hosts: bool = False,
    ) -> None:
        self.store = store
        self.allow_private_hosts = allow_private_hosts
        self._explicit_ffmpeg = ffmpeg_available
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._pause_events: dict[str, threading.Event] = {}
        self._subscribers: list[queue.Queue[str]] = []

        cfg = self.store.get_config()
        self._max_workers = cfg.max_concurrent_jobs
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=self._max_workers, thread_name_prefix="dl-worker"
        )

    @property
    def ffmpeg_available(self) -> bool:
        if self._explicit_ffmpeg is not None:
            return self._explicit_ffmpeg
        cfg = self.store.get_config()
        return bool(DependencyManager(cfg.tool_paths).inspect_all()["ffmpeg_available"])

    def refresh_executor_if_needed(self, max_workers: int) -> None:
        with self._lock:
            if max_workers != self._max_workers:
                old_executor = self._executor
                self._max_workers = max_workers
                self._executor = concurrent.futures.ThreadPoolExecutor(
                    max_workers=max_workers, thread_name_prefix="dl-worker"
                )
                old_executor.shutdown(wait=False)

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=256)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def _broadcast(self, event_name: str, payload: dict[str, Any]) -> None:
        message = f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        with self._lock:
            dead: list[queue.Queue[str]] = []
            for q in self._subscribers:
                try:
                    q.put_nowait(message)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._subscribers.remove(q)

    def _emit_job(self, snapshot: dict[str, Any]) -> None:
        self._broadcast("job_update", snapshot)

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(job) for job in reversed(list(self._jobs.values()))]

    def get_job(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(task_id)
            if not job:
                raise ValidationError("Download task not found.")
            return dict(job)

    def enqueue_download(
        self,
        url: str,
        title: str,
        quality_option: dict[str, Any],
        *,
        engine: str | None = None,
        detected_site: str | None = None,
        downloader_backend: str | None = None,
        items: list[dict[str, Any]] | None = None,
        is_live: bool = False,
        allow_duplicate: bool = False,
    ) -> dict[str, Any]:
        raw_target_url = quality_option.get("target_url")
        validated_url = validate_url(
            str(raw_target_url or url), allow_private_hosts=self.allow_private_hosts
        )
        cfg = self.store.get_config()
        output_dir = resolve_safe_download_dir(cfg.download_dir)

        selected_engine = str(quality_option.get("engine") or engine or "yt-dlp").lower()
        deps_info = DependencyManager(cfg.tool_paths).inspect_all()
        ff_ok = self.ffmpeg_available
        aria2_ok = bool(deps_info["aria2_available"])

        if selected_engine == "yt-dlp" and not deps_info["ytdlp_available"]:
            raise ValidationError("yt-dlp is not installed in this Python environment.")
        if selected_engine == "streamlink" and not deps_info["streamlink_available"]:
            raise ValidationError("Streamlink is not installed for this live stream.")
        if selected_engine == "ffmpeg" and not ff_ok:
            raise ValidationError("FFmpeg is required to download this stream.")
        if selected_engine == "gallery-dl" and not deps_info["gallerydl_available"] and not (
            items or quality_option.get("items")
        ):
            raise ValidationError("gallery-dl is not installed for this gallery.")

        if quality_option.get("requires_ffmpeg") and not ff_ok:
            raise ValidationError(
                "FFmpeg is required for this format. Install FFmpeg or pick a direct stream."
            )

        format_selector = str(quality_option.get("format_selector") or "direct").strip()
        if not format_selector:
            raise ValidationError("Invalid format selection.")

        usage = shutil.disk_usage(output_dir)
        if usage.free < 50 * 1024 * 1024:
            raise ValidationError("Insufficient free disk space in the download directory.")

        quality_id = str(quality_option.get("id") or "default")

        with self._lock:
            if not allow_duplicate:
                for existing in self._jobs.values():
                    if (
                        existing["status"] in ACTIVE_STATUSES | {"paused"}
                        and existing["url"] == validated_url
                        and str(existing.get("quality_id")) == quality_id
                        and existing.get("engine") == selected_engine
                    ):
                        raise ValidationError(
                            "A matching download is already active or paused in your queue."
                        )

        chosen_backend = downloader_backend or resolve_downloader_backend(
            selected_engine,
            quality_option,
            cfg.preferred_downloader,
            aria2_ok,
            is_live=is_live,
        )

        raw_headers = quality_option.get("headers") or quality_option.get("http_headers") or {}
        safe_headers: dict[str, str] = {}
        if isinstance(raw_headers, dict):
            for k, v in raw_headers.items():
                if isinstance(k, str) and isinstance(v, str) and "\n" not in k and "\r" not in k and "\n" not in v and "\r" not in v:
                    safe_headers[k] = v

        parsed_host = urllib.parse.urlparse(validated_url).hostname or "unknown"
        site_label = str(detected_site or parsed_host)

        task_id = uuid.uuid4().hex[:12]
        requested_filename = quality_option.get("filename")
        safe_stem = resolve_unique_stem(output_dir, title)
        display_filename = str(requested_filename or safe_stem)
        resolution_label = str(quality_option.get("resolution_label") or "Source")
        collection_items = list(items or quality_option.get("items") or [])

        job: dict[str, Any] = {
            "task_id": task_id,
            "job_id": task_id,
            "url": validated_url,
            "headers": safe_headers,
            "detected_site": site_label,
            "engine": selected_engine,
            "downloader_backend": chosen_backend,
            "title": title,
            "filename": display_filename,
            "safe_stem": safe_stem,
            "quality_id": quality_id,
            "resolution": resolution_label,
            "format_selector": format_selector,
            "merge_container": quality_option.get("merge_container"),
            "extract_audio": bool(quality_option.get("extract_audio")),
            "audio_format": quality_option.get("audio_format"),
            "is_live": bool(is_live),
            "items": collection_items,
            "output_dir": str(output_dir),
            "filepath": None,
            "status": "queued",
            "stage": "Queued",
            "percent": 0.0,
            "downloaded_bytes": 0,
            "total_bytes": quality_option.get("estimated_bytes"),
            "filesize": quality_option.get("estimated_bytes"),
            "speed_bytes": None,
            "eta_seconds": None,
            "resumable": chosen_backend in {"native", "aria2"} and not is_live,
            "retries_used": 0,
            "error": None,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "completed_at": None,
        }

        cancel_event = threading.Event()
        pause_event = threading.Event()
        with self._lock:
            self._jobs[task_id] = job
            self._cancel_events[task_id] = cancel_event
            self._pause_events[task_id] = pause_event

        snapshot = dict(job)
        self._emit_job(snapshot)
        self._executor.submit(self._execute_job, task_id)
        return snapshot

    def enqueue_direct_url(
        self,
        url: str,
        *,
        engine_override: str | None = None,
        allow_playlist: bool = False,
    ) -> dict[str, Any]:
        """Auto-inspect a URL and queue its best matching stream in a single call."""
        cfg = self.store.get_config()
        analyzer = EngineManager(allow_private_hosts=self.allow_private_hosts)
        info = analyzer.analyze(
            url,
            cfg,
            engine_override=engine_override,
            allow_playlist=allow_playlist,
        )
        options = [opt for opt in info.get("quality_options", []) if opt.get("available")]
        if not options:
            raise ValidationError("No compatible downloadable quality found for this URL.")
        chosen = options[0]
        return self.enqueue_download(
            info["webpage_url"],
            info["title"],
            chosen,
            engine=info["engine"],
            detected_site=info.get("detected_site"),
            downloader_backend=chosen.get("downloader_backend"),
            items=info.get("items"),
            is_live=bool(info.get("is_live")),
        )

    def pause_job(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(task_id)
            pause_ev = self._pause_events.get(task_id)
            if not job or not pause_ev:
                raise ValidationError("Download task not found.")

            if job["status"] in {"completed", "failed", "cancelled", "paused"}:
                return dict(job)

            pause_ev.set()
            if job["status"] == "queued":
                job["status"] = "paused"
                job["stage"] = "Paused (resumable)"
                job["speed_bytes"] = None
                job["eta_seconds"] = None
                snapshot = dict(job)
                self._emit_job(snapshot)
                return snapshot

            job["stage"] = "Pausing..."
            snapshot = dict(job)
            self._emit_job(snapshot)
            return snapshot

    def resume_job(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(task_id)
            cancel_ev = self._cancel_events.get(task_id)
            pause_ev = self._pause_events.get(task_id)
            if not job or not cancel_ev or not pause_ev:
                raise ValidationError("Download task not found.")

            if job["status"] != "paused":
                raise ValidationError("Only paused tasks can be resumed.")

            pause_ev.clear()
            cancel_ev.clear()
            job["status"] = "queued"
            job["stage"] = "Resuming in queue..."
            job["error"] = None
            snapshot = dict(job)

        self._emit_job(snapshot)
        self._executor.submit(self._execute_job, task_id)
        return snapshot

    def retry_job(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(task_id)
            cancel_ev = self._cancel_events.get(task_id)
            pause_ev = self._pause_events.get(task_id)
            if not job or not cancel_ev or not pause_ev:
                raise ValidationError("Download task not found.")

            if job["status"] not in {"failed", "cancelled"}:
                raise ValidationError("Only failed or cancelled tasks can be retried.")

            cancel_ev.clear()
            pause_ev.clear()
            job["status"] = "queued"
            job["stage"] = "Queued for retry..."
            job["error"] = None
            job["speed_bytes"] = None
            job["eta_seconds"] = None
            job["completed_at"] = None
            job["retries_used"] = int(job.get("retries_used") or 0) + 1
            snapshot = dict(job)

        self._emit_job(snapshot)
        self._executor.submit(self._execute_job, task_id)
        return snapshot

    def cancel_job(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(task_id)
            cancel_ev = self._cancel_events.get(task_id)
            if not job or not cancel_ev:
                raise ValidationError("Download task not found.")

            if job["status"] in {"completed", "failed", "cancelled"}:
                return dict(job)

            cancel_ev.set()
            if job["status"] in {"queued", "paused"}:
                output_dir = Path(job["output_dir"])
                cleanup_partial_files(
                    output_dir,
                    [job["safe_stem"], Path(str(job.get("filename") or "")).stem, str(job.get("filename") or "")],
                )
                job["status"] = "cancelled"
                job["stage"] = "Cancelled"
                job["speed_bytes"] = None
                job["eta_seconds"] = None
                job["completed_at"] = datetime.now(timezone.utc).isoformat()
                snapshot = dict(job)
                self._emit_job(snapshot)
                self._record_history(snapshot)
                return snapshot

            job["stage"] = "Cancelling..."
            snapshot = dict(job)
            self._emit_job(snapshot)
            return snapshot

    def _update_job(self, task_id: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            job = self._jobs[task_id]
            job.update(fields)
            if "total_bytes" in fields and fields["total_bytes"] is not None:
                job["filesize"] = fields["total_bytes"]
            snapshot = dict(job)
        self._emit_job(snapshot)
        return snapshot

    def _record_history(self, job: dict[str, Any]) -> None:
        self.store.append_history(
            {
                "task_id": job["task_id"],
                "job_id": job["task_id"],
                "url": job["url"],
                "detected_site": job.get("detected_site"),
                "engine": job.get("engine"),
                "downloader_backend": job.get("downloader_backend"),
                "title": job["title"],
                "filename": Path(job["filepath"]).name if job.get("filepath") else job["filename"],
                "resolution": job["resolution"],
                "quality_id": job["quality_id"],
                "filesize": job.get("filesize") or job.get("total_bytes") or job.get("downloaded_bytes"),
                "status": job["status"],
                "output_dir": job["output_dir"],
                "filepath": job.get("filepath"),
                "error": job.get("error"),
                "completed_at": job.get("completed_at") or datetime.now(timezone.utc).isoformat(),
            }
        )

    def _execute_job(self, task_id: str) -> None:
        with self._lock:
            job_data = dict(self._jobs[task_id])
            cancel_ev = self._cancel_events[task_id]
            pause_ev = self._pause_events[task_id]

        if cancel_ev.is_set() or pause_ev.is_set():
            return

        cfg = self.store.get_config()
        output_dir = resolve_safe_download_dir(job_data["output_dir"])
        safe_stem = job_data["safe_stem"]
        engine = job_data["engine"]
        backend = job_data["downloader_backend"]

        self._update_job(task_id, status="extracting", stage=f"Preparing {engine} task...")
        self._update_job(task_id, status="retrieving_formats", stage="Verifying stream source...")

        def on_progress(fields: dict[str, Any]) -> None:
            self._update_job(task_id, **fields)

        try:
            if engine == "http":
                if backend == "aria2":
                    res = Aria2Backend(allow_private_hosts=self.allow_private_hosts).download(
                        job_data["url"],
                        output_dir,
                        job_data["filename"],
                        cfg,
                        progress_cb=on_progress,
                        cancel_event=cancel_ev,
                        pause_event=pause_ev,
                        extra_headers=job_data.get("headers") or None,
                    )
                else:
                    res = HttpDownloader(allow_private_hosts=self.allow_private_hosts).download(
                        job_data["url"],
                        output_dir,
                        requested_filename=job_data.get("filename"),
                        extra_headers=job_data.get("headers") or None,
                        progress_cb=on_progress,
                        cancel_event=cancel_ev,
                        pause_event=pause_ev,
                        cookies_file=cfg.cookies_file or None,
                    )
            elif engine == "ffmpeg":
                res = FfmpegStreamBackend(
                    allow_private_hosts=self.allow_private_hosts
                ).execute(
                    job_data,
                    cfg,
                    output_dir,
                    safe_stem,
                    progress_cb=on_progress,
                    cancel_event=cancel_ev,
                    pause_event=pause_ev,
                )
            elif engine == "streamlink":
                res = StreamlinkDownloadBackend().execute(
                    job_data,
                    cfg,
                    output_dir,
                    safe_stem,
                    progress_cb=on_progress,
                    cancel_event=cancel_ev,
                    pause_event=pause_ev,
                )
            elif engine == "gallery-dl":
                res = GalleryDownloadBackend(
                    allow_private_hosts=self.allow_private_hosts
                ).execute(
                    job_data,
                    output_dir,
                    safe_stem,
                    progress_cb=on_progress,
                    cancel_event=cancel_ev,
                    pause_event=pause_ev,
                    cookies_file=cfg.cookies_file or None,
                )
            else:
                res = YtdlpDownloadBackend().execute(
                    job_data,
                    cfg,
                    output_dir,
                    safe_stem,
                    progress_cb=on_progress,
                    cancel_event=cancel_ev,
                    pause_event=pause_ev,
                    use_aria2=(backend == "aria2"),
                )

            if cancel_ev.is_set():
                raise DownloadCancelledError()
            if pause_ev.is_set():
                raise DownloadPausedError()

            final_size = int(res.get("filesize") or 0)
            snapshot = self._update_job(
                task_id,
                status="completed",
                stage="Completed",
                percent=100.0,
                speed_bytes=None,
                eta_seconds=0,
                total_bytes=final_size,
                filesize=final_size,
                downloaded_bytes=final_size,
                filename=res.get("filename") or safe_stem,
                filepath=res.get("filepath"),
                completed_at=datetime.now(timezone.utc).isoformat(),
            )
            self._record_history(snapshot)

        except DownloadPausedError:
            self._update_job(
                task_id,
                status="paused",
                stage="Paused (resumable)",
                speed_bytes=None,
                eta_seconds=None,
            )

        except DownloadCancelledError:
            cleanup_partial_files(
                output_dir,
                [safe_stem, Path(str(job_data.get("filename") or "")).stem, str(job_data.get("filename") or "")],
            )
            snapshot = self._update_job(
                task_id,
                status="cancelled",
                stage="Cancelled",
                speed_bytes=None,
                eta_seconds=None,
                completed_at=datetime.now(timezone.utc).isoformat(),
            )
            self._record_history(snapshot)

        except Exception as exc:
            logger.error("Download task %s failed: %s", task_id, exc)
            _, user_msg = classify_error(exc)
            snapshot = self._update_job(
                task_id,
                status="failed",
                stage="Failed",
                speed_bytes=None,
                eta_seconds=None,
                error=user_msg,
                completed_at=datetime.now(timezone.utc).isoformat(),
            )
            self._record_history(snapshot)

    def shutdown(self) -> None:
        with self._lock:
            for ev in self._cancel_events.values():
                ev.set()
            self._executor.shutdown(wait=False)
