"""The review page and the small API the Jellyfin plugin talks to."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import threading
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .library import Library, series_of, title_of
from .service import Service

log = logging.getLogger("comcut.web")
_STATIC = Path(__file__).parent / "static"
_MAX_BODY = 256 * 1024


class Frames:
    """Still pictures from recordings, made on request and remembered for a while."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.cache: OrderedDict[tuple, bytes] = OrderedDict()
        self.lock = threading.Lock()
        self.slots = threading.Semaphore(2)

    def get(self, row, t: float) -> bytes | None:
        key = (row["id"], row["mtime"], round(t, 2))
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
        with self.slots:
            # Jumping into broadcast video can land a little late, so jump early and play up to the spot.
            early = max(t - 4, 0)
            try:
                picture = subprocess.run(
                    ["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{early:.3f}", "-i", str(self.folder / row["path"]), "-ss", f"{t - early:.3f}",
                     "-frames:v", "1", "-an", "-vf", "scale=240:-2:flags=area,setsar=1", "-c:v", "mjpeg", "-q:v", "5", "-f", "image2pipe", "-"],
                    capture_output=True, timeout=30, check=False).stdout
            except subprocess.TimeoutExpired:
                return None
        if not picture:
            return None
        with self.lock:
            self.cache[key] = picture
            while len(self.cache) > 400:
                self.cache.popitem(last=False)
        return picture


def find_by_path(library: Library, path: str, size: int = 0):
    """The recording a player's path refers to.

    Jellyfin and Com-Cut usually see the same folder under different names, so the longest matching
    end of the path decides. The size must fit too, or a film in another library with the same name
    could get the recording's breaks. An ambiguous match counts as none.
    """
    wanted = [p for p in path.replace("\\", "/").split("/") if p]
    best, depth, tie = None, 0, False
    for row in library.all():
        if size and row["size"] != size:
            continue
        have = row["path"].split("/")
        same = 0
        while same < min(len(have), len(wanted)) and have[-1 - same] == wanted[-1 - same]:
            same += 1
        if same < min(len(have), 2):
            continue
        if same > depth:
            best, depth, tie = row, same, False
        elif same == depth:
            tie = True
    return None if tie else best


def merged(breaks: list[dict]) -> list[dict]:
    """Breaks that touch become one, so a viewer skips once instead of twice."""
    out: list[dict] = []
    for b in breaks:
        if out and b["start"] - out[-1]["end"] < 1:
            out[-1]["end"] = max(out[-1]["end"], b["end"])
        else:
            out.append({"start": b["start"], "end": b["end"]})
    return out


def make_server(address: tuple[str, int], library: Library, service: Service) -> ThreadingHTTPServer:
    frames = Frames(service.folder)

    def summary(row) -> dict:
        breaks = library.breaks_of(row)
        offered = library.published(row) if row["automatic"] else []
        commercials = [b for b in breaks if b["kind"] == "commercial"]
        return {
            "id": row["id"], "title": title_of(row["path"]), "series": series_of(row["path"]), "path": row["path"],
            "status": row["status"], "error": row["error"], "duration": row["duration"], "recorded": row["mtime"],
            "corrected": row["corrected"] is not None, "breaks": len(commercials),
            "seconds": round(sum(b["end"] - b["start"] for b in commercials), 1),
            "doubtful": len(breaks) - len(offered),
        }

    class Handler(BaseHTTPRequestHandler):
        server_version = f"ComCut/{__version__}"
        protocol_version = "HTTP/1.1"
        timeout = 60

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

        def send(self, status: int, body: bytes, kind: str, cache: str = "no-store") -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:")
            if status >= 400 and self.command not in ("GET", "HEAD"):
                self.send_header("Connection", "close")  # what was sent along may still be unread
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def json(self, value, status: int = 200) -> None:
            self.send(status, json.dumps(value).encode(), "application/json")

        def error(self, status: int, message: str) -> None:
            self.json({"error": message}, status)

        def recording(self, rid: str):
            row = library.get(int(rid))
            if row is None:
                self.error(404, "no such recording")
            return row

        def route(self, method: str) -> None:
            url = urlsplit(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            for verb, pattern, action in ROUTES:
                if verb == method and (m := pattern.fullmatch(url.path)):
                    try:
                        if method != "GET" and self.headers.get("X-ComCut") != "1":
                            # Browsers do not let other sites send this header, so they cannot change anything here.
                            return self.error(403, "missing X-ComCut header")
                        return action(self, *m.groups(), query=query)
                    except (BrokenPipeError, ConnectionResetError):
                        return None
                    except ValueError as exc:
                        return self.error(400, str(exc))
                    except Exception:
                        log.exception("%s %s failed", method, url.path)
                        return self.error(500, "something went wrong")
            return self.error(404, "not found")

        def body(self):
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("send the data with a Content-Length")
            length = int(self.headers.get("Content-Length") or 0)
            if length > _MAX_BODY:
                self.close_connection = True
                raise ValueError("too much data")
            data = self.rfile.read(length)
            try:
                return json.loads(data or b"null")
            except json.JSONDecodeError:
                raise ValueError("not valid JSON") from None

        def do_GET(self):
            self.route("GET")

        do_HEAD = do_GET

        def do_PUT(self):
            self.route("PUT")

        def do_POST(self):
            self.route("POST")

        def do_DELETE(self):
            self.route("DELETE")

        # --- pages ---

        def page(self, name: str = "", *, query):
            files = {"": ("index.html", "text/html; charset=utf-8"), "app.js": ("app.js", "text/javascript; charset=utf-8"),
                     "style.css": ("style.css", "text/css; charset=utf-8")}
            if name not in files:
                return self.error(404, "not found")
            file, kind = files[name]
            return self.send(200, (_STATIC / file).read_bytes(), kind)

        def status(self, *, query):
            rows = library.all()
            now = service.current
            self.json({
                "app": "com-cut", "version": __version__, "revision": library.revision(),
                "folder_ok": service.folder_ok, "folder_problem": service.folder_problem, "padding": library.padding(),
                "recordings": sum(r["status"] != "missing" for r in rows), "failed": sum(r["status"] == "failed" for r in rows),
                "waiting": sum(r["status"] == "waiting" for r in rows), "current": now,
                "min_confidence": library.settings.min_confidence, "notices": library.notices(),
            })

        def listing(self, *, query):
            self.json([summary(r) for r in library.all() if r["status"] != "missing"])

        def detail(self, rid, *, query):
            if (row := self.recording(rid)) is None:
                return
            extra = json.loads(row["extra"] or "{}")
            extra.pop("profile", None)
            self.json({**summary(row), "list": library.breaks_of(row), "automatic": json.loads(row["automatic"] or "[]"),
                       "min_confidence": library.settings.min_confidence, **{k: extra.get(k) for k in ("curve", "step", "gaps", "junctions")}})

        def save(self, rid, *, query):
            breaks = self.body()
            if (row := self.recording(rid)) is None:
                return
            library.correct(row["id"], breaks)
            service.second_look.update(library.linked(row["id"]))
            service.wake.set()
            self.json({"ok": True})

        def undo(self, rid, *, query):
            if (row := self.recording(rid)) is None:
                return
            library.correct(row["id"], None)
            self.json({"ok": True})

        def rescan(self, rid, *, query):
            options = self.body() or {}
            if (row := self.recording(rid)) is None:
                return
            library.requeue(row["id"], bool(isinstance(options, dict) and options.get("decode")))
            service.wake.set()
            self.json({"ok": True})

        def frame(self, rid, *, query):
            t = float(query.get("t", "0"))
            if not 0 <= t < 1e6:
                raise ValueError("bad time")
            if (row := self.recording(rid)) is None:
                return
            picture = frames.get(row, t)
            if picture is None:
                return self.error(404, "no picture there")
            self.send(200, picture, "image/jpeg", "private, max-age=86400")

        # --- for the plugin ---

        def segments(self, *, query):
            row = find_by_path(library, query.get("path", ""), int(query.get("size") or 0))
            if row is None:
                return self.json({"known": False, "ready": False, "segments": []})
            ready = row["automatic"] is not None or row["corrected"] is not None
            self.json({"known": True, "ready": ready, "revision": row["revision"], "path": row["path"],
                       "segments": merged(library.published(row)) if ready else []})

        def changes(self, *, query):
            since = int(query.get("since", "0"))
            rows = [r for r in library.all() if r["revision"] > since and r["status"] == "done"]
            self.json({"library": library.identity, "revision": library.revision(), "padding": library.padding(),
                       "paths": [r["path"] for r in sorted(rows, key=lambda r: r["revision"])]})

        def padding(self, *, query):
            told = self.body()
            if not isinstance(told, dict):
                raise ValueError("expected pre and post")
            service.second_look.update(library.set_padding(told.get("pre"), told.get("post")))
            service.wake.set()
            self.json({"ok": True, "padding": library.padding()})

    H = Handler
    ROUTES = [(verb, re.compile(pattern), action) for verb, pattern, action in (
        ("GET", r"/", H.page), ("GET", r"/(app\.js|style\.css)", H.page),
        ("GET", r"/api/status", H.status), ("GET", r"/api/recordings", H.listing),
        ("GET", r"/api/recordings/(\d{1,12})", H.detail), ("GET", r"/api/recordings/(\d{1,12})/frame", H.frame),
        ("PUT", r"/api/recordings/(\d{1,12})/breaks", H.save), ("DELETE", r"/api/recordings/(\d{1,12})/breaks", H.undo),
        ("POST", r"/api/recordings/(\d{1,12})/rescan", H.rescan),
        ("GET", r"/api/segments", H.segments), ("GET", r"/api/changes", H.changes),
        ("PUT", r"/api/padding", H.padding),
    )]
    server = ThreadingHTTPServer(address, Handler)
    server.daemon_threads = True
    return server
