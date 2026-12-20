"""Flask HTTP + Server-Sent Events server factory for StreamVault."""

from __future__ import annotations

import json
import logging
import queue
from pathlib import Path
from typing import Any

from .config import StateStore
from .deps import DependencyManager
from .engine_manager import EngineManager
from .models import APP_NAME, APP_VERSION, ValidationError
from .queue_manager import DownloadManager
from .security import classify_error

try:
    from flask import Flask, Response, jsonify, render_template, request, stream_with_context

    FLASK_AVAILABLE = True
except ImportError:
    Flask = None  # type: ignore[assignment]
    Response = None  # type: ignore[assignment]
    FLASK_AVAILABLE = False

logger = logging.getLogger("streamvault")
ROOT_DIR = Path(__file__).resolve().parent.parent


def create_app(
    store: StateStore | None = None,
    ffmpeg_available: bool | None = None,
    ffmpeg_version: str | None = None,
    *,
    allow_private_hosts: bool = False,
) -> Any:
    """Create and configure the Flask application bound strictly to localhost."""
    if not FLASK_AVAILABLE or Flask is None:
        raise RuntimeError("Flask is required to start the web server.")

    app = Flask(
        __name__,
        template_folder=str(ROOT_DIR / "templates"),
        static_folder=str(ROOT_DIR / "static"),
    )
    app.config["JSON_SORT_KEYS"] = False

    state_store = store or StateStore()
    manager = DownloadManager(
        state_store,
        ffmpeg_available=ffmpeg_available,
        allow_private_hosts=allow_private_hosts,
    )
    engine_mgr = EngineManager(allow_private_hosts=allow_private_hosts)

    app.extensions["state_store"] = state_store
    app.extensions["download_manager"] = manager
    app.extensions["engine_manager"] = engine_mgr
    app.extensions["override_ffmpeg"] = (ffmpeg_available, ffmpeg_version)

    def _current_deps_summary() -> dict[str, Any]:
        cfg = state_store.get_config()
        summary = DependencyManager(cfg.tool_paths).inspect_all()
        if ffmpeg_available is not None:
            summary["ffmpeg_available"] = ffmpeg_available
            if ffmpeg_version is not None:
                summary["ffmpeg_version"] = ffmpeg_version
            for tool in summary.get("tools", []):
                if tool["id"] == "ffmpeg":
                    tool["installed"] = ffmpeg_available
                    tool["status"] = "ready" if ffmpeg_available else "missing"
                    if ffmpeg_version:
                        tool["version"] = ffmpeg_version
        return summary

    @app.after_request
    def apply_security_headers(response: Any) -> Any:
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/")
    def index() -> str:
        return render_template("index.html", app_name=APP_NAME, app_version=APP_VERSION)

    @app.get("/manifest.webmanifest")
    def webmanifest() -> Any:
        manifest_path = ROOT_DIR / "static" / "manifest.webmanifest"
        return Response(
            manifest_path.read_text(encoding="utf-8"),
            mimetype="application/manifest+json",
        )

    @app.get("/sw.js")
    def service_worker() -> Any:
        sw_path = ROOT_DIR / "static" / "sw.js"
        resp = Response(
            sw_path.read_text(encoding="utf-8"),
            mimetype="application/javascript",
        )
        resp.headers["Service-Worker-Allowed"] = "/"
        return resp

    @app.get("/manifest.webmanifest")
    def webmanifest() -> Any:
        manifest_path = ROOT_DIR / "static" / "manifest.webmanifest"
        return Response(
            manifest_path.read_text(encoding="utf-8"),
            mimetype="application/manifest+json",
        )

    @app.get("/sw.js")
    def service_worker() -> Any:
        sw_path = ROOT_DIR / "static" / "sw.js"
        resp = Response(
            sw_path.read_text(encoding="utf-8"),
            mimetype="application/javascript",
        )
        resp.headers["Service-Worker-Allowed"] = "/"
        return resp

    @app.get("/api/status")
    def api_status() -> Any:
        cfg = state_store.get_config()
        deps = _current_deps_summary()
        return jsonify(
            {
                "app": APP_NAME,
                "version": APP_VERSION,
                **{k: v for k, v in deps.items() if k != "tools"},
                "tools": deps["tools"],
                "config": cfg.to_dict(),
            }
        )

    @app.get("/api/dependencies")
    def api_dependencies() -> Any:
        deps = _current_deps_summary()
        return jsonify({"ok": True, **deps})

    @app.post("/api/dependencies/install")
    def api_dependencies_install() -> Any:
        payload = request.get_json(silent=True) or {}
        package_key = str(payload.get("package") or "").strip()
        consent = bool(payload.get("consent"))
        cfg = state_store.get_config()
        try:
            result = DependencyManager(cfg.tool_paths).install_or_upgrade_package(
                package_key, user_consented=consent
            )
            status_code = 200 if result["ok"] else 500
            deps = _current_deps_summary()
            return jsonify({**result, "dependencies": deps}), status_code
        except ValidationError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    def _handle_analyze_request() -> Any:
        payload = request.get_json(silent=True) or {}
        raw_url = payload.get("url", "")
        engine_override = payload.get("engine")
        allow_playlist = payload.get("allow_playlist")
        cfg = state_store.get_config()
        try:
            data = engine_mgr.analyze(
                raw_url,
                cfg,
                engine_override=str(engine_override) if engine_override else None,
                allow_playlist=allow_playlist,
            )
            return jsonify({"ok": True, "video": data, "media": data})
        except ValidationError as exc:
            return jsonify({"ok": False, "code": "validation_error", "error": str(exc)}), 400
        except Exception as exc:
            logger.warning("URL analysis failed: %s", exc)
            code, msg = classify_error(exc)
            status_code = 502 if code == "network_error" else 422
            return jsonify({"ok": False, "code": code, "error": msg}), status_code

    @app.post("/api/analyze")
    def api_analyze() -> Any:
        return _handle_analyze_request()

    @app.post("/api/formats")
    def api_formats() -> Any:
        return _handle_analyze_request()

    @app.get("/api/downloads")
    def api_downloads_list() -> Any:
        return jsonify({"jobs": manager.list_jobs(), "tasks": manager.list_jobs()})

    @app.get("/api/downloads/<task_id>")
    def api_downloads_detail(task_id: str) -> Any:
        try:
            job = manager.get_job(task_id)
            return jsonify({"ok": True, "job": job, "task": job})
        except ValidationError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 404

    @app.post("/api/downloads")
    def api_downloads_start() -> Any:
        payload = request.get_json(silent=True) or {}
        raw_url = payload.get("url", "")
        title = str(payload.get("title") or "media")
        quality_option = payload.get("quality_option")
        batch_items = payload.get("batch_items")

        try:
            # Support multi-item playlist enqueue when user selects playlist entries
            if isinstance(batch_items, list) and batch_items and isinstance(quality_option, dict):
                jobs = []
                for entry in batch_items[:100]:
                    if not isinstance(entry, dict) or not entry.get("url"):
                        continue
                    j = manager.enqueue_download(
                        str(entry["url"]),
                        str(entry.get("title") or title),
                        quality_option,
                        engine=str(payload.get("engine") or quality_option.get("engine") or "yt-dlp"),
                        detected_site=payload.get("detected_site"),
                        downloader_backend=payload.get("downloader_backend"),
                        allow_duplicate=bool(payload.get("allow_duplicate")),
                    )
                    jobs.append(j)
                if not jobs:
                    raise ValidationError("No valid items selected for batch download.")
                return jsonify({"ok": True, "job": jobs[0], "jobs": jobs}), 202

            if not isinstance(quality_option, dict):
                return (
                    jsonify({"ok": False, "error": "Missing or invalid quality selection."}),
                    400,
                )

            job = manager.enqueue_download(
                raw_url,
                title,
                quality_option,
                engine=payload.get("engine"),
                detected_site=payload.get("detected_site"),
                downloader_backend=payload.get("downloader_backend"),
                items=payload.get("items"),
                is_live=bool(payload.get("is_live")),
                allow_duplicate=bool(payload.get("allow_duplicate")),
            )
            return jsonify({"ok": True, "job": job, "task": job}), 202
        except ValidationError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception as exc:
            logger.error("Failed to enqueue download: %s", exc)
            _, msg = classify_error(exc)
            return jsonify({"ok": False, "error": msg}), 500

    @app.post("/api/downloads/<task_id>/cancel")
    def api_downloads_cancel(task_id: str) -> Any:
        try:
            job = manager.cancel_job(task_id)
            return jsonify({"ok": True, "job": job, "task": job})
        except ValidationError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 404

    @app.post("/api/downloads/<task_id>/pause")
    def api_downloads_pause(task_id: str) -> Any:
        try:
            job = manager.pause_job(task_id)
            return jsonify({"ok": True, "job": job, "task": job})
        except ValidationError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 404

    @app.post("/api/downloads/<task_id>/resume")
    def api_downloads_resume(task_id: str) -> Any:
        try:
            job = manager.resume_job(task_id)
            return jsonify({"ok": True, "job": job, "task": job})
        except ValidationError as exc:
            status_code = 404 if "not found" in str(exc).lower() else 400
            return jsonify({"ok": False, "error": str(exc)}), status_code

    @app.post("/api/downloads/<task_id>/retry")
    def api_downloads_retry(task_id: str) -> Any:
        try:
            job = manager.retry_job(task_id)
            return jsonify({"ok": True, "job": job, "task": job})
        except ValidationError as exc:
            status_code = 404 if "not found" in str(exc).lower() else 400
            return jsonify({"ok": False, "error": str(exc)}), status_code

    @app.get("/api/downloads/stream")
    def api_downloads_stream() -> Any:
        subscriber = manager.subscribe()

        def event_stream() -> Any:
            try:
                snapshot = {"jobs": manager.list_jobs()}
                yield f"event: snapshot\ndata: {json.dumps(snapshot, ensure_ascii=False)}\n\n"
                while True:
                    try:
                        msg = subscriber.get(timeout=15)
                        yield msg
                    except queue.Empty:
                        yield ": keepalive\n\n"
            finally:
                manager.unsubscribe(subscriber)

        return Response(
            stream_with_context(event_stream()),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/history")
    def api_history_get() -> Any:
        return jsonify({"history": state_store.get_history()})

    @app.delete("/api/history")
    def api_history_clear() -> Any:
        state_store.clear_history()
        return jsonify({"ok": True})

    @app.get("/api/settings")
    def api_settings_get() -> Any:
        return jsonify({"config": state_store.get_config().to_dict()})

    @app.put("/api/settings")
    def api_settings_update() -> Any:
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"ok": False, "error": "Invalid JSON settings payload."}), 400
        try:
            updated = state_store.update_config(payload)
            manager.refresh_executor_if_needed(updated.max_concurrent_jobs)
            return jsonify({"ok": True, "config": updated.to_dict(), "dependencies": _current_deps_summary()})
        except ValidationError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    return app
