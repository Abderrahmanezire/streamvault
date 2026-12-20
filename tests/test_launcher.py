"""Comprehensive tests for StreamVault multi-engine routing, HTTP transfers, security, and queue lifecycle."""

from __future__ import annotations

import errno
import http.server
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import launcher  # noqa: E402
import streamvault.backends as sv_backends  # noqa: E402
import streamvault.deps as sv_deps  # noqa: E402
import streamvault.engine_manager as sv_engine  # noqa: E402
import streamvault.extractors as sv_extractors  # noqa: E402
import streamvault.queue_manager as sv_queue  # noqa: E402
import streamvault.webpage_sniffer as sv_sniffer  # noqa: E402
from streamvault.backends import Aria2Backend, parse_aria2_progress_line  # noqa: E402
from streamvault.config import AppConfig, StateStore  # noqa: E402
from streamvault.deps import DependencyManager  # noqa: E402
from streamvault.http_downloader import HttpDownloader, probe_direct_url  # noqa: E402


SAMPLE_4K_FORMATS = [
    {
        "format_id": "sb0",
        "ext": "mhtml",
        "vcodec": "images",
        "acodec": "none",
        "protocol": "mhtml",
    },
    {
        "format_id": "140",
        "ext": "m4a",
        "vcodec": "none",
        "acodec": "mp4a.40.2",
        "abr": 128.0,
        "filesize": 3_200_000,
    },
    {
        "format_id": "251",
        "ext": "webm",
        "vcodec": "none",
        "acodec": "opus",
        "abr": 160.0,
        "filesize": 4_000_000,
    },
    {
        "format_id": "18",
        "ext": "mp4",
        "width": 640,
        "height": 360,
        "fps": 30,
        "vcodec": "avc1.42001E",
        "acodec": "mp4a.40.2",
        "tbr": 500.0,
        "filesize": 12_000_000,
    },
    {
        "format_id": "137",
        "ext": "mp4",
        "width": 1920,
        "height": 1080,
        "fps": 30,
        "vcodec": "avc1.640028",
        "acodec": "none",
        "vbr": 3200.0,
        "filesize": 80_000_000,
    },
    {
        "format_id": "299",
        "ext": "mp4",
        "width": 1920,
        "height": 1080,
        "fps": 60,
        "vcodec": "avc1.64002A",
        "acodec": "none",
        "vbr": 4500.0,
        "filesize": 110_000_000,
    },
    {
        "format_id": "315",
        "ext": "webm",
        "width": 3840,
        "height": 2160,
        "fps": 60,
        "vcodec": "vp09.02.51.10",
        "acodec": "none",
        "dynamic_range": "HDR10",
        "vbr": 18000.0,
        "filesize": 420_000_000,
    },
]

SAMPLE_720P_ONLY_FORMATS = [
    {
        "format_id": "140",
        "ext": "m4a",
        "vcodec": "none",
        "acodec": "mp4a.40.2",
        "abr": 128.0,
        "filesize": 2_000_000,
    },
    {
        "format_id": "136",
        "ext": "mp4",
        "width": 1280,
        "height": 720,
        "fps": 30,
        "vcodec": "avc1.4d401f",
        "acodec": "none",
        "vbr": 1800.0,
        "filesize": 25_000_000,
    },
    {
        "format_id": "18",
        "ext": "mp4",
        "width": 640,
        "height": 360,
        "fps": 30,
        "vcodec": "avc1.42001E",
        "acodec": "mp4a.40.2",
        "tbr": 450.0,
        "filesize": 9_000_000,
    },
]


def _make_test_http_server(payload: bytes):
    """Create a thread-safe local HTTP test server supporting Range, redirects, 503 retry, and HTML."""
    state = {"flaky_hits": 0}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_HEAD(self) -> None:
            if self.path == "/protected.mp4":
                cookie_hdr = self.headers.get("Cookie", "")
                ua_hdr = self.headers.get("User-Agent", "")
                if "session=valid123" not in cookie_hdr or not ua_hdr.startswith("Mozilla/5.0"):
                    self.send_response(403)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                return
            if self.path == "/webpage":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", "20")
                self.end_headers()
                return
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/media.mp4")
                self.end_headers()
                return
            if self.path == "/redirect-ssrf":
                self.send_response(302)
                self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(payload)))
            if self.path == "/named":
                self.send_header(
                    "Content-Disposition",
                    "attachment; filename*=UTF-8''Studio%20Master%20Clip.mp4",
                )
            self.end_headers()

        def do_GET(self) -> None:
            if self.path == "/protected.mp4":
                cookie_hdr = self.headers.get("Cookie", "")
                ua_hdr = self.headers.get("User-Agent", "")
                if "session=valid123" not in cookie_hdr or not ua_hdr.startswith("Mozilla/5.0"):
                    self.send_response(403)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            if self.path == "/webpage":
                body = b"<html><body>Not media</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/media.mp4")
                self.end_headers()
                return

            if self.path == "/flaky.mp4":
                state["flaky_hits"] += 1
                if state["flaky_hits"] == 1:
                    self.send_response(503)
                    self.end_headers()
                    return

            if self.path == "/slow.mp4":
                range_header = self.headers.get("Range")
                start = 0
                if range_header and range_header.startswith("bytes="):
                    start = int(range_header.split("=")[1].split("-")[0] or 0)
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(payload)-1}/{len(payload)}")
                    self.send_header("Content-Length", str(len(payload) - start))
                else:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                pos = start
                chunk_sz = max(1024, len(payload) // 16)
                while pos < len(payload):
                    try:
                        self.wfile.write(payload[pos : pos + chunk_sz])
                        self.wfile.flush()
                    except OSError:
                        break
                    pos += chunk_sz
                    time.sleep(0.03)
                return

            range_header = self.headers.get("Range")
            if range_header and range_header.startswith("bytes="):
                spec = range_header.split("=")[1]
                start_s, end_s = spec.split("-")
                start = int(start_s) if start_s else 0
                end = int(end_s) if end_s else len(payload) - 1
                end = min(end, len(payload) - 1)
                slice_data = payload[start : end + 1]
                self.send_response(206)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                self.send_header("Content-Length", str(len(slice_data)))
                self.end_headers()
                self.wfile.write(slice_data)
                return

            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(payload)))
            if self.path == "/named":
                self.send_header(
                    "Content-Disposition",
                    "attachment; filename*=UTF-8''Studio%20Master%20Clip.mp4",
                )
            self.end_headers()
            self.wfile.write(payload)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, state


class UrlAndSecurityTests(unittest.TestCase):
    def test_validate_url_accepts_public_http_and_https(self) -> None:
        self.assertEqual(
            launcher.validate_url("  https://example.com/watch?v=123  "),
            "https://example.com/watch?v=123",
        )
        self.assertEqual(
            launcher.validate_url("http://media.example.org/video.mp4"),
            "http://media.example.org/video.mp4",
        )

    def test_validate_url_rejects_unsafe_and_private_inputs(self) -> None:
        invalid_urls = [
            "",
            "   ",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "ftp://example.com/file.mp4",
            "--exec=calc",
            "https://example.com/watch\n--bad",
            "https://example.com/has spaces",
            "not-a-url",
            "https:///missing-host",
            "http://127.0.0.1:8080/secret.mp4",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/internal.mp4",
            "http://192.168.1.50/nas.mp4",
            "http://[::1]/local.mp4",
            "http://localhost:5050/api/status",
            "http://printer.local/stream",
        ]
        for bad in invalid_urls:
            with self.assertRaises(launcher.ValidationError, msg=f"Should reject {bad!r}"):
                launcher.validate_url(bad)

    def test_validate_url_blocks_dns_rebinding_to_private_ip(self) -> None:
        fake_addr = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]
        with mock.patch("streamvault.security.socket.getaddrinfo", return_value=fake_addr):
            with self.assertRaises(launcher.ValidationError):
                launcher.validate_url("https://rebind.example.com/video.mp4")

    def test_sanitize_filename_handles_traversal_and_windows_reserved(self) -> None:
        self.assertEqual(launcher.sanitize_filename("../../etc/passwd"), ".. .. etc passwd")
        self.assertEqual(launcher.sanitize_filename('Bad: "Title"?*<>|'), "Bad Title")
        self.assertEqual(launcher.sanitize_filename("CON"), "_CON")
        self.assertEqual(launcher.sanitize_filename("nul.txt"), "_nul.txt")
        self.assertEqual(launcher.sanitize_filename("   ...  "), "media")

    def test_download_dir_and_path_containment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = launcher.resolve_safe_download_dir(tmp)
            safe_file = base / "clip.mp4"
            self.assertEqual(
                launcher.ensure_path_within_dir(safe_file, base),
                safe_file.resolve(),
            )
            outside = base.parent / "escape.mp4"
            with self.assertRaises(launcher.ValidationError):
                launcher.ensure_path_within_dir(outside, base)

        with self.assertRaises(launcher.ValidationError):
            launcher.resolve_safe_download_dir("/")

        with self.assertRaises(launcher.ValidationError):
            launcher.resolve_safe_download_dir("/tmp/bad\x00path")


class FormatAndYtdlpExtractionTests(unittest.TestCase):
    def test_never_invents_unlisted_resolutions(self) -> None:
        parsed = launcher.parse_formats(SAMPLE_720P_ONLY_FORMATS, duration=120.0)
        options = launcher.build_quality_options(parsed, duration=120.0, ffmpeg_available=True)

        video_resolutions = [
            opt["resolution_p"]
            for opt in options
            if opt["id"].startswith("res_")
        ]
        self.assertEqual(video_resolutions, [720, 360])
        best_opt = next(o for o in options if o["id"] == "best")
        self.assertIn("720p", best_opt["label"])
        self.assertNotIn("1080p", best_opt["label"])
        self.assertNotIn("4K", best_opt["label"])

    def test_parses_4k_hdr_60fps_and_filters_mhtml(self) -> None:
        parsed = launcher.parse_formats(SAMPLE_4K_FORMATS, duration=200.0)
        ids = {f["format_id"] for f in parsed}
        self.assertNotIn("sb0", ids)

        options = launcher.build_quality_options(parsed, duration=200.0, ffmpeg_available=True)
        opt_2160 = next(o for o in options if o["id"] == "res_2160")
        self.assertEqual(opt_2160["resolution_label"], "2160p (4K)")
        self.assertEqual(opt_2160["fps"], 60)
        self.assertEqual(opt_2160["hdr"], "HDR10")
        self.assertEqual(opt_2160["vcodec"], "VP9")
        self.assertEqual(opt_2160["acodec"], "Opus")
        self.assertEqual(opt_2160["estimated_bytes"], 424_000_000)
        self.assertTrue(opt_2160["needs_merge"])
        self.assertEqual(opt_2160["merge_container"], "webm")
        self.assertTrue(opt_2160["available"])

    def test_missing_ffmpeg_disables_merge_and_mp3_gracefully(self) -> None:
        parsed = launcher.parse_formats(SAMPLE_4K_FORMATS, duration=200.0)
        options = launcher.build_quality_options(parsed, duration=200.0, ffmpeg_available=False)

        self.assertFalse(next(o for o in options if o["id"] == "res_2160")["available"])
        self.assertTrue(next(o for o in options if o["id"] == "res_360")["available"])
        self.assertFalse(next(o for o in options if o["id"] == "audio_mp3")["available"])
        self.assertTrue(next(o for o in options if o["id"] == "audio_original")["available"])

    def test_extract_video_info_subtitles_and_playlist(self) -> None:
        single_info = {
            "id": "abc123",
            "title": "Sample 4K Clip",
            "uploader": "Creator Studio",
            "duration": 200,
            "thumbnail": "https://i.ytimg.com/vi/abc123/maxresdefault.jpg",
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "extractor_key": "Youtube",
            "formats": SAMPLE_4K_FORMATS,
            "subtitles": {"en": [{"ext": "vtt"}], "ja": [{"ext": "srv3"}]},
        }
        playlist_info = {
            "_type": "playlist",
            "id": "PL123",
            "title": "Course Playlist",
            "uploader": "Edu Channel",
            "extractor_key": "YoutubeTab",
            "entries": [
                {"id": "vid1", "title": "Lesson 1", "url": "https://www.youtube.com/watch?v=vid1", "duration": 90},
                {"id": "vid2", "title": "Lesson 2", "url": "https://www.youtube.com/watch?v=vid2", "duration": 150},
            ],
        }

        class FakeYDL:
            def __init__(self, opts: dict) -> None:
                self.opts = opts

            def __enter__(self) -> "FakeYDL":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def extract_info(self, url: str, download: bool = True) -> dict:
                assert download is False
                if "playlist" in url:
                    return playlist_info
                return single_info

        fake_module = mock.Mock()
        fake_module.YoutubeDL = FakeYDL

        with (
            mock.patch.object(sv_deps, "YTDLP_AVAILABLE", True),
            mock.patch.object(sv_deps, "yt_dlp", fake_module),
        ):
            res = launcher.extract_video_info(
                "https://www.youtube.com/watch?v=abc123", ffmpeg_available=True
            )
            self.assertEqual(res["engine"], "yt-dlp")
            self.assertEqual([s["lang"] for s in res["subtitles"]], ["en", "ja"])

            pl = launcher.extract_video_info(
                "https://www.youtube.com/playlist?list=PL123",
                ffmpeg_available=True,
                allow_playlist=True,
            )
            self.assertTrue(pl["is_collection"])
            self.assertEqual(pl["collection_type"], "playlist")
            self.assertEqual(len(pl["items"]), 2)


class MultiEngineRoutingAndExtractorsTests(unittest.TestCase):
    def test_site_detection_routes_correctly(self) -> None:
        self.assertEqual(
            sv_engine.detect_site_and_route("https://www.youtube.com/watch?v=xyz")["candidates"][0],
            "yt-dlp",
        )
        self.assertEqual(
            sv_engine.detect_site_and_route("https://www.twitch.tv/monstercat")["candidates"][0],
            "streamlink",
        )
        self.assertEqual(
            sv_engine.detect_site_and_route("https://www.pixiv.net/en/artworks/12345")["candidates"][0],
            "gallery-dl",
        )
        self.assertEqual(
            sv_engine.detect_site_and_route("https://cdn.example.org/files/master.mp4")["candidates"][0],
            "http",
        )

    def test_streamlink_extraction_and_reconnect_recording(self) -> None:
        class FakeStream:
            def __init__(self, chunks: list[bytes]) -> None:
                self._chunks = chunks
                self._idx = 0

            def open(self) -> "FakeStream":
                return self

            def read(self, _n: int) -> bytes:
                if self._idx >= len(self._chunks):
                    return b""
                item = self._chunks[self._idx]
                self._idx += 1
                if item == b"DROP":
                    raise ConnectionResetError("Simulated stream drop")
                return item

            def close(self) -> None:
                return None

        calls = {"n": 0}

        class FakeSession:
            def resolve_url(self, _u: str):
                return "twitch", object, "https://www.twitch.tv/livechan"

            def streams(self, _u: str) -> dict:
                calls["n"] += 1
                if calls["n"] <= 2:
                    return {"1080p60": FakeStream([b"chunk1-", b"DROP"]), "720p": FakeStream([b"720"]), "best": FakeStream([b"b"])}
                return {"1080p60": FakeStream([b"chunk2"]), "720p": FakeStream([b"720"]), "best": FakeStream([b"b"])}

        fake_sl = mock.Mock()
        fake_sl.Streamlink = FakeSession
        fake_sl.__version__ = "6.7.0"

        with (
            mock.patch.object(sv_deps, "STREAMLINK_AVAILABLE", True),
            mock.patch.object(sv_deps, "streamlink", fake_sl),
            mock.patch("time.sleep", return_value=None),
        ):
            cfg = AppConfig(download_dir=tempfile.gettempdir())
            info = sv_engine.EngineManager().analyze("https://www.twitch.tv/livechan", cfg)
            self.assertEqual(info["engine"], "streamlink")
            self.assertTrue(info["is_live"])
            self.assertEqual(info["available_resolutions"], [1080, 720])

            with tempfile.TemporaryDirectory() as tmp:
                dl_dir = Path(tmp)
                res = sv_backends.StreamlinkDownloadBackend().execute(
                    {"url": "https://www.twitch.tv/livechan", "format_selector": "1080p60"},
                    cfg,
                    dl_dir,
                    "live_test",
                    progress_cb=lambda _e: None,
                    cancel_event=threading.Event(),
                    pause_event=threading.Event(),
                )
                saved = Path(res["filepath"])
                self.assertTrue(saved.exists())
                self.assertEqual(saved.read_bytes(), b"chunk1-chunk2")

    def test_gallery_dl_extraction_and_real_album_download(self) -> None:
        payload = b"GALLERY_ASSET_BINARY_" * 50
        server, _state = _make_test_http_server(payload)
        try:
            port = server.server_address[1]
            asset_url_1 = f"http://127.0.0.1:{port}/media.mp4"

            fake_extractor = [
                (2, {"title": "Architecture Set", "category": "pixiv"}),
                (3, asset_url_1, {"id": "p1", "filename": "frame_01", "extension": "mp4", "width": 1920, "height": 1080}),
            ]

            class FakeGdlExtractor:
                def initialize(self) -> None:
                    return None

                def __iter__(self):
                    return iter(fake_extractor)

            fake_gdl = mock.Mock()
            fake_gdl.version = mock.Mock(__version__="1.27.0")
            fake_gdl.extractor = mock.Mock()
            fake_gdl.extractor.find = mock.Mock(return_value=FakeGdlExtractor())

            with (
                mock.patch.object(sv_deps, "GALLERYDL_AVAILABLE", True),
                mock.patch.object(sv_deps, "gallery_dl", fake_gdl),
                mock.patch("streamvault.extractors.validate_url", side_effect=lambda u, **kw: u),
                mock.patch("streamvault.engine_manager.validate_url", side_effect=lambda u, **kw: u),
            ):
                cfg = AppConfig(download_dir=tempfile.gettempdir())
                info = sv_engine.EngineManager(allow_private_hosts=True).analyze(
                    "https://www.pixiv.net/en/artworks/999", cfg
                )
                self.assertEqual(info["engine"], "gallery-dl")
                self.assertTrue(info["is_collection"])
                self.assertEqual(len(info["items"]), 1)

                with tempfile.TemporaryDirectory() as tmp:
                    out = sv_backends.GalleryDownloadBackend(allow_private_hosts=True).execute(
                        {"items": info["items"]},
                        Path(tmp),
                        "Architecture Set",
                        progress_cb=lambda _e: None,
                        cancel_event=threading.Event(),
                        pause_event=threading.Event(),
                    )
                    saved_file = Path(tmp) / "Architecture Set" / "frame_01.mp4"
                    self.assertTrue(saved_file.exists())
                    self.assertEqual(saved_file.read_bytes(), payload)
                    self.assertEqual(out["filesize"], len(payload))
        finally:
            server.shutdown()
            server.server_close()

    def test_controlled_fallback_stops_on_network_error(self) -> None:
        with (
            mock.patch.object(sv_deps, "YTDLP_AVAILABLE", True),
            mock.patch.object(sv_deps, "yt_dlp", mock.Mock()),
            mock.patch(
                "streamvault.engine_manager.extract_video_info",
                side_effect=launcher.TransientNetworkError("Connection timed out"),
            ),
            mock.patch("streamvault.engine_manager.DirectHttpExtractor.extract") as http_probe_mock,
        ):
            cfg = AppConfig(download_dir=tempfile.gettempdir())
            with self.assertRaises(launcher.TransientNetworkError):
                sv_engine.EngineManager().analyze("https://unknown-video.example.org/watch/1", cfg)
            http_probe_mock.assert_not_called()


class NativeHttpDownloaderLiveTests(unittest.TestCase):
    def test_http_probe_redirects_disposition_html_rejection_and_range_resume(self) -> None:
        payload = bytes((i % 251) for i in range(96_000))
        server, state = _make_test_http_server(payload)
        try:
            port = server.server_address[1]
            base = f"http://127.0.0.1:{port}"

            # 1. HTML webpage rejection
            with self.assertRaises(launcher.ValidationError):
                HttpDownloader(allow_private_hosts=True).download(f"{base}/webpage", Path(tempfile.gettempdir()))

            # 2. Content-Disposition + redirect test
            with tempfile.TemporaryDirectory() as tmp:
                dl_dir = Path(tmp)
                downloader = HttpDownloader(allow_private_hosts=True)

                res_named = downloader.download(f"{base}/named", dl_dir)
                self.assertEqual(res_named["filename"], "Studio Master Clip.mp4")
                self.assertEqual(Path(res_named["filepath"]).read_bytes(), payload)

                res_redir = downloader.download(f"{base}/redirect", dl_dir)
                self.assertEqual(res_redir["filename"], "media.mp4")
                self.assertEqual(Path(res_redir["filepath"]).read_bytes(), payload)

                # 3. Byte-Range .part resume test
                partial_target = dl_dir / "resumed.mp4"
                part_file = dl_dir / "resumed.mp4.part"
                split_pt = 40_000
                part_file.write_bytes(payload[:split_pt])

                res_resumed = downloader.download(
                    f"{base}/media.mp4", dl_dir, requested_filename="resumed.mp4"
                )
                self.assertEqual(partial_target.read_bytes(), payload)
                self.assertFalse(part_file.exists())
                self.assertEqual(res_resumed["filesize"], len(payload))

                # 4. Exponential backoff retry on 503
                with mock.patch("time.sleep", return_value=None):
                    res_retry = downloader.download(
                        f"{base}/flaky.mp4", dl_dir, requested_filename="recovered.mp4"
                    )
                self.assertGreaterEqual(state["flaky_hits"], 2)
                self.assertEqual(Path(res_retry["filepath"]).read_bytes(), payload)
        finally:
            server.shutdown()
            server.server_close()

    def test_aria2_command_and_progress_parsing(self) -> None:
        cfg = AppConfig(download_dir=tempfile.gettempdir(), aria2_connections=6, aria2_split=6)
        cmd = Aria2Backend().build_command(
            "/usr/bin/aria2c",
            "https://cdn.example.com/movie.mp4",
            Path("/tmp/dl"),
            "movie.mp4",
            cfg,
        )
        self.assertIn("--max-connection-per-server=6", cmd)
        self.assertIn("--split=6", cmd)
        self.assertIn("--continue=true", cmd)
        self.assertEqual(cmd[-2:], ["--", "https://cdn.example.com/movie.mp4"])

        parsed = parse_aria2_progress_line(
            "[#2089b0 12.5MiB/50.0MiB(25%) CN:4 DL:2.5MiB ETA:15s]"
        )
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["percent"], 25.0)
        self.assertEqual(parsed["eta_seconds"], 15)


class DependencyAndQueueLifecycleTests(unittest.TestCase):
    def test_dependency_detection_and_whitelisted_install(self) -> None:
        mgr = DependencyManager()
        report = mgr.inspect_all()
        tool_ids = {t["id"] for t in report["tools"]}
        self.assertEqual(
            tool_ids,
            {"python", "yt-dlp", "yt-dlp-ejs", "deno", "ffmpeg", "streamlink", "gallery-dl", "aria2c"},
        )

        # Requires explicit consent
        with self.assertRaises(launcher.ValidationError):
            mgr.install_or_upgrade_package("yt-dlp", user_consented=False)

        # Rejects non-whitelisted packages
        with self.assertRaises(launcher.ValidationError):
            mgr.install_or_upgrade_package("not-in-whitelist", user_consented=True)

        fake_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout="Successfully installed", stderr="")
        with mock.patch("streamvault.deps.subprocess.run", return_value=fake_proc) as run_mock:
            res = mgr.install_or_upgrade_package("yt-dlp", user_consented=True)
            self.assertTrue(res["ok"])
            called_args = run_mock.call_args.args[0]
            self.assertEqual(called_args, [sys.executable, "-m", "pip", "install", "--upgrade", "yt-dlp"])
            self.assertFalse(run_mock.call_args.kwargs["shell"])

    def test_pause_resume_duplicate_guard_and_retry_with_live_http(self) -> None:
        payload = b"STREAMVAULT_PAUSE_RESUME_" * 15_000
        server, _state = _make_test_http_server(payload)
        try:
            port = server.server_address[1]
            url = f"http://127.0.0.1:{port}/slow.mp4"

            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                store = StateStore(data_dir=tmp_path / "appdata")
                dl_dir = tmp_path / "downloads"
                dl_dir.mkdir()
                store.update_config({"download_dir": str(dl_dir), "max_concurrent_jobs": 2})

                manager = sv_queue.DownloadManager(
                    store=store, ffmpeg_available=True, allow_private_hosts=True
                )

                opt = {
                    "id": "direct_original",
                    "resolution_label": "Direct (MP4)",
                    "format_selector": "direct",
                    "filename": "slow_clip.mp4",
                    "accept_ranges": True,
                }
                task = manager.enqueue_download(
                    url, "Slow Clip", opt, engine="http", downloader_backend="native"
                )
                task_id = task["task_id"]

                # Required unified fields present
                for key in (
                    "task_id",
                    "url",
                    "detected_site",
                    "engine",
                    "downloader_backend",
                    "filename",
                    "filesize",
                    "downloaded_bytes",
                    "percent",
                    "speed_bytes",
                    "eta_seconds",
                    "status",
                    "error",
                ):
                    self.assertIn(key, task)

                # Duplicate task guard
                with self.assertRaises(launcher.ValidationError):
                    manager.enqueue_download(
                        url, "Slow Clip", opt, engine="http", downloader_backend="native"
                    )

                # Wait until active download starts writing .part
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline:
                    snap = manager.get_job(task_id)
                    if snap["status"] == "downloading" and snap["downloaded_bytes"] > 0:
                        break
                    time.sleep(0.03)

                manager.pause_job(task_id)
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline:
                    snap = manager.get_job(task_id)
                    if snap["status"] == "paused":
                        break
                    time.sleep(0.03)
                self.assertEqual(manager.get_job(task_id)["status"], "paused")
                self.assertTrue((dl_dir / "slow_clip.mp4.part").exists())

                manager.resume_job(task_id)
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline:
                    snap = manager.get_job(task_id)
                    if snap["status"] == "completed":
                        break
                    time.sleep(0.05)

                final_snap = manager.get_job(task_id)
                self.assertEqual(final_snap["status"], "completed")
                self.assertEqual(final_snap["percent"], 100.0)
                self.assertEqual((dl_dir / "slow_clip.mp4").read_bytes(), payload)

                # Cancel + Retry lifecycle
                cancel_task = manager.enqueue_download(
                    url,
                    "Cancel Then Retry",
                    {**opt, "filename": "retry_clip.mp4"},
                    engine="http",
                    downloader_backend="native",
                )
                cid = cancel_task["task_id"]
                time.sleep(0.15)
                manager.cancel_job(cid)
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline:
                    if manager.get_job(cid)["status"] == "cancelled":
                        break
                    time.sleep(0.03)
                self.assertEqual(manager.get_job(cid)["status"], "cancelled")
                self.assertFalse((dl_dir / "retry_clip.mp4.part").exists())

                retried = manager.retry_job(cid)
                self.assertEqual(retried["retries_used"], 1)
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline:
                    if manager.get_job(cid)["status"] == "completed":
                        break
                    time.sleep(0.05)
                self.assertEqual(manager.get_job(cid)["status"], "completed")
                self.assertEqual((dl_dir / "retry_clip.mp4").read_bytes(), payload)

                manager.shutdown()
        finally:
            server.shutdown()
            server.server_close()

    def test_error_classification_covers_all_engines(self) -> None:
        cases = [
            (RuntimeError("Private video. Sign in if you've been granted access"), "auth_required"),
            (RuntimeError("No playable streams found (stream is offline)"), "unavailable"),
            (RuntimeError("Sign in to confirm your age"), "auth_required"),
            (RuntimeError("Sign in to confirm you're not a bot"), "bot_check_required"),
            (RuntimeError("HTTP Error 403: Forbidden"), "http_forbidden"),
            (RuntimeError("No plugin can handle URL"), "unsupported_url"),
            (RuntimeError("This video is not available in your country (geo restricted)"), "geo_restricted"),
            (RuntimeError("Requested format is not available; ffmpeg not installed"), "ffmpeg_error"),
            (OSError(errno.ENOSPC, "No space left on device"), "disk_full"),
            (RuntimeError("HTTP Error 503: Service Unavailable (timed out)"), "network_error"),
            (launcher.ValidationError("The URL returned an HTML page instead of a downloadable media file."), "validation_error"),
        ]
        legacy_msg = "This media is private, age-restricted, or requires authentication on the source platform."
        for exc, expected_code in cases:
            code, msg = launcher.classify_error(exc)
            self.assertEqual(code, expected_code)
            self.assertNotEqual(msg, legacy_msg)
            self.assertTrue(len(msg) > 10)
            self.assertNotIn("Traceback", msg)

    def test_cookie_settings_persistence_and_engine_propagation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cookies_txt = tmp_path / "cookies.txt"
            cookies_txt.write_text(
                "# Netscape HTTP Cookie File\n"
                "127.0.0.1\tFALSE\t/\tFALSE\t0\tsession\tvalid123\n",
                encoding="utf-8",
            )
            store = StateStore(data_dir=tmp_path / "appdata")
            updated = store.update_config(
                {"cookies_from_browser": "firefox", "cookies_file": str(cookies_txt)}
            )
            self.assertEqual(updated.cookies_from_browser, "firefox")
            self.assertEqual(updated.cookies_file, str(cookies_txt.resolve()))

            with self.assertRaises(launcher.ValidationError):
                store.update_config({"cookies_from_browser": "unknown_browser"})
            with self.assertRaises(launcher.ValidationError):
                store.update_config({"cookies_file": str(tmp_path / "missing.txt")})

            # Verify Aria2Backend forwards browser UA and --load-cookies
            cmd = Aria2Backend().build_command(
                "/usr/bin/aria2c",
                "https://cdn.example.com/clip.mp4",
                tmp_path,
                "clip.mp4",
                updated,
            )
            self.assertTrue(any(arg.startswith("--user-agent=Mozilla/5.0") for arg in cmd))
            self.assertIn(f"--load-cookies={updated.cookies_file}", cmd)

            # Verify EngineManager + YtdlpDownloadBackend forward cookiesfrombrowser & cookiefile
            captured_extract_opts: list[dict] = []
            captured_dl_opts: list[dict] = []

            class FakeYDL:
                def __init__(self, opts: dict) -> None:
                    self.opts = opts

                def __enter__(self) -> "FakeYDL":
                    return self

                def __exit__(self, *_args: object) -> None:
                    return None

                def extract_info(self, _url: str, download: bool = False) -> dict:
                    captured_extract_opts.append(dict(self.opts))
                    return {
                        "id": "v1",
                        "title": "Session Video",
                        "webpage_url": "https://www.youtube.com/watch?v=v1",
                        "extractor_key": "Youtube",
                        "formats": SAMPLE_720P_ONLY_FORMATS,
                    }

                def download(self, _urls: list[str]) -> None:
                    captured_dl_opts.append(dict(self.opts))
                    (tmp_path / "session_clip.mp4").write_bytes(b"VIDEO")

            fake_ytdlp = mock.Mock()
            fake_ytdlp.YoutubeDL = FakeYDL

            with (
                mock.patch.object(sv_deps, "YTDLP_AVAILABLE", True),
                mock.patch.object(sv_deps, "yt_dlp", fake_ytdlp),
            ):
                sv_engine.EngineManager().analyze("https://www.youtube.com/watch?v=v1", updated)
                sv_backends.YtdlpDownloadBackend().execute(
                    {"url": "https://www.youtube.com/watch?v=v1", "format_selector": "best"},
                    updated,
                    tmp_path,
                    "session_clip",
                    progress_cb=lambda _e: None,
                    cancel_event=threading.Event(),
                    pause_event=threading.Event(),
                )

            self.assertEqual(captured_extract_opts[0]["cookiesfrombrowser"], ("firefox",))
            self.assertEqual(captured_extract_opts[0]["cookiefile"], updated.cookies_file)
            self.assertEqual(captured_dl_opts[0]["cookiesfrombrowser"], ("firefox",))
            self.assertEqual(captured_dl_opts[0]["cookiefile"], updated.cookies_file)

            # Verify HttpDownloader sends Netscape cookie + Chrome UA to protected local HTTP endpoint
            payload = b"COOKIE_PROTECTED_MEDIA_" * 25
            server, _state = _make_test_http_server(payload)
            try:
                port = server.server_address[1]
                downloader = HttpDownloader(allow_private_hosts=True)
                with self.assertRaises(RuntimeError):
                    downloader.download(f"http://127.0.0.1:{port}/protected.mp4", tmp_path)

                res = downloader.download(
                    f"http://127.0.0.1:{port}/protected.mp4",
                    tmp_path,
                    cookies_file=str(cookies_txt),
                )
                self.assertEqual(Path(res["filepath"]).read_bytes(), payload)
            finally:
                server.shutdown()
                server.server_close()


class WebpageMediaSnifferTests(unittest.TestCase):
    def test_extracts_html_json_ld_js_atob_and_blocks_private_ssrf(self) -> None:
        import base64

        encoded_mp4 = base64.b64encode(b"https://cdn.example.org/hidden_b64_720p.mp4").decode()
        sample_html = f"""
        <html>
          <head>
            <title>Fallback Title</title>
            <meta property="og:title" content="Sample Embedded Episode">
            <meta property="og:image" content="/posters/thumb.jpg">
            <meta property="og:video" content="https://cdn.example.org/meta_clip.mp4">
            <script type="application/ld+json">
              {{
                "@type": "VideoObject",
                "contentUrl": "https://cdn.example.org/jsonld_1080p.mp4",
                "embedUrl": "https://player.vimeo.com/video/987654"
              }}
            </script>
          </head>
          <body>
            <video poster="/posters/p.jpg">
              <source src="/streams/relative_480p.mp4?token=1&amp;ok=yes" type="video/mp4" label="480p">
              <source src="http://127.0.0.1/internal_secret.mp4" type="video/mp4">
              <track kind="subtitles" srclang="en" src="/subs/en.vtt">
            </video>
            <iframe src="https://doubleclick.net/adframe"></iframe>
            <iframe data-src="https://www.youtube.com/embed/dQw4w9WgXcQ"></iframe>
            <script>
              const playerCfg = {{
                hlsUrl: "https:\\/\\/cdn.example.org\\/hls\\/master.m3u8?token=1\\u0026sig=xyz",
                secret: atob("{encoded_mp4}")
              }};
            </script>
          </body>
        </html>
        """
        found = sv_sniffer.extract_media_candidates_from_html(
            sample_html, "https://example.com/watch/ep1", allow_private_hosts=False
        )
        self.assertEqual(found["title"], "Sample Embedded Episode")
        self.assertEqual(found["thumbnail"], "https://example.com/posters/thumb.jpg")
        self.assertEqual(len(found["subtitles"]), 1)
        self.assertEqual(found["subtitles"][0]["url"], "https://example.com/subs/en.vtt")

        direct_urls = [d["url"] for d in found["direct_urls"]]
        self.assertIn("https://example.com/streams/relative_480p.mp4?token=1&ok=yes", direct_urls)
        self.assertIn("https://cdn.example.org/meta_clip.mp4", direct_urls)
        self.assertIn("https://cdn.example.org/jsonld_1080p.mp4", direct_urls)
        self.assertIn("https://cdn.example.org/hidden_b64_720p.mp4", direct_urls)
        self.assertNotIn("http://127.0.0.1/internal_secret.mp4", direct_urls)

        manifest_urls = [m["url"] for m in found["manifest_urls"]]
        self.assertEqual(manifest_urls, ["https://cdn.example.org/hls/master.m3u8?token=1&sig=xyz"])

        self.assertIn("https://www.youtube.com/embed/dQw4w9WgXcQ", found["iframe_urls"])
        self.assertIn("https://player.vimeo.com/video/987654", found["iframe_urls"])
        self.assertFalse(any("doubleclick.net" in u for u in found["iframe_urls"]))

    def test_webpage_fallback_discovers_referer_protected_video_and_downloads(self) -> None:
        video_bytes = b"EMBEDDED_WEBPAGE_MP4_DATA_" * 40

        class WebpageHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_HEAD(self) -> None:
                if self.path == "/article":
                    body = b"<html></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return
                if self.path == "/empty":
                    body = b"<html></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return
                if self.path == "/cdn/clip_1080p.mp4":
                    ref = self.headers.get("Referer", "")
                    if "/article" not in ref:
                        self.send_response(403)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(len(video_bytes)))
                    self.end_headers()
                    return
                if self.path == "/wrapper":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    return
                if self.path in {"/player/embed", "/hls/master.m3u8"}:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html" if "embed" in self.path else "application/vnd.apple.mpegurl")
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_GET(self) -> None:
                if self.path == "/article":
                    page = (
                        '<!doctype html><html><head><meta property="og:title" content="Hidden Clip Page"></head>'
                        '<body><video><source src="/cdn/clip_1080p.mp4" type="video/mp4" label="1080p"></video></body></html>'
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(page)))
                    self.end_headers()
                    self.wfile.write(page)
                    return
                if self.path == "/empty":
                    page = b"<html><head><title>Plain Text</title></head><body><p>No videos here</p></body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(page)))
                    self.end_headers()
                    self.wfile.write(page)
                    return
                if self.path == "/cdn/clip_1080p.mp4":
                    ref = self.headers.get("Referer", "")
                    if "/article" not in ref:
                        self.send_response(403)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(len(video_bytes)))
                    self.end_headers()
                    self.wfile.write(video_bytes)
                    return
                if self.path == "/wrapper":
                    page = b'<html><head><title>Wrapped Player</title></head><body><iframe src="/player/embed"></iframe></body></html>'
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(page)))
                    self.end_headers()
                    self.wfile.write(page)
                    return
                if self.path == "/player/embed":
                    page = b'<html><body><script>window.cfg={hlsUrl:"/hls/master.m3u8"};</script></body></html>'
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(page)))
                    self.end_headers()
                    self.wfile.write(page)
                    return
                if self.path == "/hls/master.m3u8":
                    m3u8 = (
                        "#EXTM3U\n"
                        '#EXT-X-STREAM-INF:BANDWIDTH=4500000,RESOLUTION=1920x1080,CODECS="avc1.640028,mp4a.40.2"\n'
                        "/hls/1080p.m3u8\n"
                        '#EXT-X-STREAM-INF:BANDWIDTH=2200000,RESOLUTION=1280x720,CODECS="avc1.4d401f,mp4a.40.2"\n'
                        "/hls/720p.m3u8\n"
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                    self.send_header("Content-Length", str(len(m3u8)))
                    self.end_headers()
                    self.wfile.write(m3u8)
                    return
                self.send_response(404)
                self.end_headers()

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), WebpageHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            port = server.server_address[1]
            base = f"http://127.0.0.1:{port}"
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                store = StateStore(data_dir=tmp_path / "appdata")
                dl_dir = tmp_path / "downloads"
                dl_dir.mkdir()
                store.update_config({"download_dir": str(dl_dir)})
                cfg = store.get_config()

                # Simulate yt-dlp unable to extract generic page so EngineManager cascades to webpage sniffer
                with (
                    mock.patch.object(sv_deps, "YTDLP_AVAILABLE", True),
                    mock.patch("streamvault.engine_manager.extract_video_info", side_effect=launcher.ExtractorUnsupportedError("Unsupported URL")),
                ):
                    info = sv_engine.EngineManager(allow_private_hosts=True).analyze(
                        f"{base}/article", cfg
                    )
                self.assertEqual(info["title"], "Hidden Clip Page")
                self.assertTrue(info["extracted_from_webpage"])
                self.assertEqual(info["resolved_media_url"], f"{base}/cdn/clip_1080p.mp4")
                opt = info["quality_options"][0]
                self.assertEqual(opt["target_url"], f"{base}/cdn/clip_1080p.mp4")
                self.assertEqual(opt["headers"]["Referer"], f"{base}/article")

                # Enqueue download using webpage_url + quality_option -> resolves target_url + Referer
                manager = sv_queue.DownloadManager(
                    store=store, ffmpeg_available=True, allow_private_hosts=True
                )
                task = manager.enqueue_download(
                    info["webpage_url"],
                    info["title"],
                    opt,
                    engine=info["engine"],
                )
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    snap = manager.get_job(task["task_id"])
                    if snap["status"] == "completed":
                        break
                    time.sleep(0.03)
                snap = manager.get_job(task["task_id"])
                self.assertEqual(snap["status"], "completed")
                self.assertEqual(Path(snap["filepath"]).read_bytes(), video_bytes)
                manager.shutdown()

                # Test 1-level iframe inspection + HLS playlist resolution
                with mock.patch.object(sv_deps, "YTDLP_AVAILABLE", False):
                    hls_info = sv_engine.EngineManager(allow_private_hosts=True).analyze(
                        f"{base}/wrapper", cfg
                    )
                self.assertEqual(hls_info["title"], "Wrapped Player")
                self.assertEqual(hls_info["available_resolutions"], [1080, 720])
                self.assertEqual(hls_info["quality_options"][0]["engine"], "ffmpeg")
                self.assertEqual(hls_info["quality_options"][0]["target_url"], f"{base}/hls/1080p.m3u8")

                # Empty HTML page without videos still returns ValidationError
                with self.assertRaises(launcher.ValidationError):
                    sv_engine.EngineManager(allow_private_hosts=True).analyze(f"{base}/empty", cfg)
        finally:
            server.shutdown()
            server.server_close()

    def test_direct_m3u8_stream_and_strict_cdn_plain_get_probe(self) -> None:
        media_bytes = b"STRICT_CDN_STREAM_OK" * 30

        class StrictCdnHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_HEAD(self) -> None:
                # Reject HEAD completely (405)
                self.send_response(405)
                self.end_headers()

            def do_GET(self) -> None:
                if self.path == "/stream/playlist.m3u8":
                    m3u8 = (
                        "#EXTM3U\n"
                        '#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1280x720,CODECS="avc1.4d401f,mp4a.40.2"\n'
                        "/stream/720p.m3u8\n"
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                    self.send_header("Content-Length", str(len(m3u8)))
                    self.end_headers()
                    self.wfile.write(m3u8)
                    return

                if self.path == "/cdn/strict.mp4":
                    # Reject Range: bytes=0-0 (403) yet allow normal streaming GET
                    if self.headers.get("Range") == "bytes=0-0":
                        self.send_response(403)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(media_bytes)))
                    self.end_headers()
                    self.wfile.write(media_bytes)
                    return

                self.send_response(404)
                self.end_headers()

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StrictCdnHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            port = server.server_address[1]
            base = f"http://127.0.0.1:{port}"
            with tempfile.TemporaryDirectory() as tmp:
                dl_dir = Path(tmp) / "downloads"
                dl_dir.mkdir()
                store = StateStore(data_dir=Path(tmp) / "appdata")
                cfg = store.update_config({"download_dir": str(dl_dir)})

                # 1. Plain streaming GET fallback when HEAD=405 and Range:bytes=0-0=403
                probe = probe_direct_url(f"{base}/cdn/strict.mp4", allow_private_hosts=True)
                self.assertEqual(probe["status"], 200)
                self.assertTrue(probe["is_direct_media"])
                dl_res = HttpDownloader(allow_private_hosts=True).download(
                    f"{base}/cdn/strict.mp4", dl_dir
                )
                self.assertEqual(Path(dl_res["filepath"]).read_bytes(), media_bytes)

                # 2. Direct .m3u8 link resolves into real HLS stream options (not raw text file)
                with (
                    mock.patch.object(sv_deps, "YTDLP_AVAILABLE", False),
                    mock.patch.object(sv_deps, "STREAMLINK_AVAILABLE", False),
                    mock.patch("streamvault.deps.detect_ytdlp_cli", return_value=None),
                ):
                    info = sv_engine.EngineManager(allow_private_hosts=True).analyze(
                        f"{base}/stream/playlist.m3u8", cfg
                    )
                self.assertEqual(info["route_category"], "stream_manifest")
                self.assertEqual(info["available_resolutions"], [720])
                self.assertEqual(info["quality_options"][0]["engine"], "ffmpeg")
                self.assertEqual(info["quality_options"][0]["target_url"], f"{base}/stream/720p.m3u8")
        finally:
            server.shutdown()
            server.server_close()

    def test_ytdlp_cli_and_deno_fallback_and_percent_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_deno = tmp_path / "deno"
            fake_deno.write_text("#!/usr/bin/env sh\necho 'deno 2.1.0'\n", encoding="utf-8")
            fake_deno.chmod(0o755)

            info_json = {
                "id": "yt123",
                "title": "100% Working Clip",
                "uploader": "TestChannel",
                "duration": 120,
                "webpage_url": "https://www.youtube.com/watch?v=yt123",
                "extractor_key": "Youtube",
                "formats": SAMPLE_720P_ONLY_FORMATS,
            }

            ytdlp_calls: list[list[str]] = []

            def fake_subproc_run(cmd, **_kwargs):
                if "--version" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="deno 2.1.0\n", stderr="")
                if "-version" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="ffmpeg version 6.1\n", stderr="")
                ytdlp_calls.append(list(cmd))
                # Simulate older yt-dlp rejecting --js-runtimes on first call, succeeding on retry
                if "--js-runtimes" in cmd:
                    return subprocess.CompletedProcess(
                        cmd, 2, stdout="", stderr="yt-dlp: error: no such option: --js-runtimes"
                    )
                import json as _json
                return subprocess.CompletedProcess(cmd, 0, stdout=_json.dumps(info_json), stderr="")

            with (
                mock.patch.object(sv_deps, "YTDLP_AVAILABLE", False),
                mock.patch.object(sv_deps, "yt_dlp", None),
                mock.patch("streamvault.deps.detect_ytdlp_cli", return_value="/usr/local/bin/yt-dlp"),
                mock.patch("streamvault.deps.detect_node", return_value=(False, None, None)),
                mock.patch("streamvault.extractors.subprocess.run", side_effect=fake_subproc_run),
            ):
                res = sv_extractors.extract_video_info(
                    "https://www.youtube.com/watch?v=yt123",
                    ffmpeg_available=True,
                    tool_paths={"deno": str(fake_deno)},
                )

            self.assertEqual(res["engine"], "yt-dlp")
            self.assertEqual(res["available_resolutions"], [720, 360])
            self.assertEqual(len(ytdlp_calls), 2)
            self.assertIn("--js-runtimes", ytdlp_calls[0])
            self.assertIn(f"deno:{fake_deno.resolve()}", ytdlp_calls[0])
            self.assertNotIn("--js-runtimes", ytdlp_calls[1])

            # Test CLI download backend with % inside filename stem
            dl_dir = tmp_path / "dl"
            dl_dir.mkdir()
            store = StateStore(data_dir=tmp_path / "appdata")
            cfg = store.update_config(
                {"download_dir": str(dl_dir), "tool_paths": {"deno": str(fake_deno)}}
            )

            orig_popen = subprocess.Popen

            def fake_popen(cmd, *args, **kwargs):
                if not isinstance(cmd, (list, tuple)) or cmd[0] != "/usr/local/bin/yt-dlp":
                    return orig_popen(cmd, *args, **kwargs)

                class FakeYtPopen:
                    def __init__(self, args_list) -> None:
                        self.cmd = args_list
                        self._rc: int | None = None
                        o_idx = args_list.index("-o") + 1
                        assert "100%% Working Clip" in args_list[o_idx]
                        (dl_dir / "100% Working Clip.mp4").write_bytes(b"YT_CLI_MP4_OK")
                        self.stdout = iter(
                            [
                                "[download]  50.0% of 10.00MiB at  2.00MiB/s ETA 00:02\n",
                                "[download] 100.0% of 10.00MiB at  2.50MiB/s ETA 00:00\n",
                            ]
                        )

                    def poll(self):
                        return self._rc

                    def wait(self, timeout=None):
                        self._rc = 0
                        return 0

                    def terminate(self):
                        self._rc = 0

                    def kill(self):
                        self._rc = 0

                return FakeYtPopen(cmd)

            with (
                mock.patch.object(sv_deps, "YTDLP_AVAILABLE", False),
                mock.patch.object(sv_deps, "yt_dlp", None),
                mock.patch("streamvault.deps.detect_ytdlp_cli", return_value="/usr/local/bin/yt-dlp"),
                mock.patch("streamvault.backends.subprocess.Popen", side_effect=fake_popen),
            ):
                dl_out = sv_backends.YtdlpDownloadBackend().execute(
                    {
                        "url": "https://www.youtube.com/watch?v=yt123",
                        "format_selector": "best",
                    },
                    cfg,
                    dl_dir,
                    "100% Working Clip",
                    progress_cb=lambda _e: None,
                    cancel_event=threading.Event(),
                    pause_event=threading.Event(),
                )
            self.assertEqual(dl_out["filename"], "100% Working Clip.mp4")
            self.assertEqual(Path(dl_out["filepath"]).read_bytes(), b"YT_CLI_MP4_OK")

    def test_sniffer_decodes_hex_and_percent_urls_and_engine_fallback_surfaces_real_errors(self) -> None:
        html_doc = """
        <html><head><title>JS Config Player</title></head><body><script>
          var s1 = "https\\x3a\\x2f\\x2fcdn.example.org\\x2fvideo\\x2fmaster.m3u8?a=1\\x26b=2";
          var s2 = "https%3A%2F%2Fcdn.example.org%2Fmedia%2Fclip_720p.mp4%3Ftok%3Dabc";
        </script></body></html>
        """
        found = sv_sniffer.extract_media_candidates_from_html(
            html_doc, "https://example.com/watch", allow_private_hosts=False
        )
        self.assertIn(
            "https://cdn.example.org/video/master.m3u8?a=1&b=2",
            [m["url"] for m in found["manifest_urls"]],
        )
        self.assertIn(
            "https://cdn.example.org/media/clip_720p.mp4?tok=abc",
            [d["url"] for d in found["direct_urls"]],
        )

        # Fallback preserves real primary yt-dlp error even if http webpage fallback finds nothing
        cfg = AppConfig(download_dir=tempfile.gettempdir())
        with (
            mock.patch.object(sv_deps, "YTDLP_AVAILABLE", True),
            mock.patch.object(sv_deps, "yt_dlp", mock.Mock()),
            mock.patch(
                "streamvault.engine_manager.extract_video_info",
                side_effect=launcher.ExtractorUnsupportedError("Signature extraction failed for player XYZ"),
            ),
            mock.patch(
                "streamvault.engine_manager.DirectHttpExtractor.extract",
                side_effect=launcher.ValidationError("No downloadable video or audio links were found"),
            ),
        ):
            with self.assertRaises(launcher.ExtractorUnsupportedError) as ctx:
                sv_engine.EngineManager().analyze("https://www.youtube.com/watch?v=abc", cfg)
            self.assertIn("Signature extraction failed", str(ctx.exception))

        # Unclassified tool error exposes sanitized diagnostic detail instead of generic blurb
        code, detail = launcher.classify_error(RuntimeError("ERROR: Custom extractor choked on JSON token\n"))
        self.assertEqual(code, "extraction_or_download_error")
        self.assertIn("Custom extractor choked on JSON token", detail)


@unittest.skipUnless(launcher.FLASK_AVAILABLE, "Flask not installed in this environment")
class FlaskApiTests(unittest.TestCase):
    def test_status_dependencies_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = launcher.StateStore(data_dir=Path(tmp) / "appdata")
            app = launcher.create_app(store=store, ffmpeg_available=True, ffmpeg_version="6.1")
            client = app.test_client()

            resp = client.get("/api/status")
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.get_json()["ffmpeg_available"])

            deps_resp = client.get("/api/dependencies")
            self.assertEqual(deps_resp.status_code, 200)
            self.assertTrue(len(deps_resp.get_json()["tools"]) == 8)

            bad_analyze = client.post("/api/analyze", json={"url": "http://127.0.0.1/secret"})
            self.assertEqual(bad_analyze.status_code, 400)


class AndroidSupportTests(unittest.TestCase):
    def test_is_android_termux_and_default_download_dir(self) -> None:
        from streamvault import config as sv_config

        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            termux_dl = fake_home / "storage" / "downloads"
            termux_dl.mkdir(parents=True)
            with (
                mock.patch.dict("os.environ", {"TERMUX_VERSION": "0.118.1"}, clear=False),
                mock.patch.object(Path, "home", return_value=fake_home),
            ):
                self.assertTrue(sv_config.is_android_termux())
                resolved = sv_config.get_default_download_dir()
                self.assertEqual(resolved, (termux_dl / "StreamVault").resolve())
                self.assertTrue(resolved.exists())

    def test_launcher_accepts_share_url_flag(self) -> None:
        args = launcher.parse_args(["--port", "5077", "--no-browser", "--url", "https://example.com/v"])
        self.assertEqual(args.port, 5077)
        self.assertTrue(args.no_browser)
        self.assertEqual(args.share_url, "https://example.com/v")


class AndroidSupportTests(unittest.TestCase):
    def test_is_android_termux_and_default_download_dir(self) -> None:
        from streamvault import config as sv_config

        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            termux_dl = fake_home / "storage" / "downloads"
            termux_dl.mkdir(parents=True)
            with (
                mock.patch.dict("os.environ", {"TERMUX_VERSION": "0.118.1"}, clear=False),
                mock.patch.object(Path, "home", return_value=fake_home),
            ):
                self.assertTrue(sv_config.is_android_termux())
                resolved = sv_config.get_default_download_dir()
                self.assertEqual(resolved, (termux_dl / "StreamVault").resolve())
                self.assertTrue(resolved.exists())

    def test_launcher_accepts_share_url_flag(self) -> None:
        args = launcher.parse_args(["--port", "5077", "--no-browser", "--url", "https://example.com/v"])
        self.assertEqual(args.port, 5077)
        self.assertTrue(args.no_browser)
        self.assertEqual(args.share_url, "https://example.com/v")


if __name__ == "__main__":
    unittest.main()
