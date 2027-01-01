"""The web interface and the small API the Jellyfin plugin talks to."""

from __future__ import annotations

import json
import logging
import os
import re
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__, export
from .accounts import ADMIN, EDITOR, OPEN, ROLES, SESSION, VIEWER, Accounts, Refused
from .library import Library, describe, title_of
from .media import MediaError
from .player import Busy, film_info, sound_levels
from .service import Service

log = logging.getLogger("comcut.web")
_STATIC = Path(__file__).parent / "static"
_MAX_BODY = 256 * 1024
_COOKIE = "comcut_session"
_KINDS = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}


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


def make_server(address: tuple[str, int], library: Library, service: Service, accounts: Accounts) -> ThreadingHTTPServer:
    player = service.player

    def still(breaks: list[dict], duration: float | None) -> float | None:
        """A moment that stands for the recording: the middle of its longest part without a break."""
        parts = export.keep(breaks, duration or 0)
        a, b = max(parts, key=lambda p: p[1] - p[0], default=(0, duration or 0))
        return round((a + b) / 2, 1) if duration else None

    def summary(row) -> dict:
        breaks = library.breaks_of(row)
        offered = library.published(row)
        commercials = [b for b in offered if b["kind"] == "commercial"]
        return {
            "id": row["id"], "title": title_of(row["path"]), **describe(row["path"]), "path": row["path"],
            "status": row["status"], "error": row["error"], "duration": row["duration"], "recorded": row["mtime"],
            "corrected": row["corrected"] is not None, "breaks": len(commercials),
            "seconds": round(sum(b["end"] - b["start"] for b in commercials), 1),
            "doubtful": len(breaks) - len(offered), "still": still(breaks, row["duration"]),
            "marks": [[round(b["start"]), round(b["end"]), b["kind"], b in offered] for b in breaks],
            "edited": json.loads(row["edited"]) if row["edited"] else None, "edit": service.edits.get(row["id"]),
            "analyzing": bool(service.current and service.current["id"] == row["id"] and service.current["task"] == "analysis"),
        }

    class Handler(BaseHTTPRequestHandler):
        server_version = f"ComCut/{__version__}"
        protocol_version = "HTTP/1.1"
        timeout = 60
        user: dict | None = None  # who is asking
        cookie: str | None = None  # a cookie to set with the answer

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
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:")
            if self.cookie is not None:
                self.send_header("Set-Cookie", self.cookie)
            if self.close_connection:
                self.send_header("Connection", "close")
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
                self.error(404, "Recording not found")
            return row

        def route(self, method: str) -> None:
            url = urlsplit(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            self.user = self.cookie = None  # one connection can carry many requests
            if self.headers.get("Content-Length", "0") != "0" or "Transfer-Encoding" in self.headers:
                self.close_connection = True  # if not all of it is read, the rest must not pass for the next request
            for verb, pattern, action, level in ROUTES:
                if verb == method and (m := pattern.fullmatch(url.path)):
                    try:
                        self.user = accounts.who(self.token())
                        if level > OPEN and self.user is None:
                            return self.error(401, "Sign in required.")
                        if level > self.level():
                            return self.error(403, "Permission denied.")
                        if method != "GET" and self.headers.get("X-ComCut") != "1":
                            # Browsers do not let other sites send this header, so they cannot change anything here.
                            return self.error(403, "missing X-ComCut header")
                        return action(self, *m.groups(), query=query)
                    except (BrokenPipeError, ConnectionResetError):
                        return None
                    except ValueError as exc:
                        return self.error(400, str(exc))
                    except Refused as exc:
                        return self.error(429 if exc.wait else 401, str(exc))
                    except Exception:
                        log.exception("%s %s failed", method, url.path)
                        return self.error(500, "Internal error")
            return self.error(404, "not found")

        def body(self):
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("Content-Length required")
            length = int(self.headers.get("Content-Length") or 0)
            if length > _MAX_BODY:
                self.close_connection = True
                raise ValueError("Request too large")
            data = self.rfile.read(length)
            try:
                return json.loads(data or b"null")
            except json.JSONDecodeError:
                raise ValueError("Invalid JSON") from None

        def do_GET(self):
            self.route("GET")

        do_HEAD = do_GET

        def do_PUT(self):
            self.route("PUT")

        def do_POST(self):
            self.route("POST")

        def do_DELETE(self):
            self.route("DELETE")

        # --- accounts ---

        def token(self) -> str | None:
            try:
                found = SimpleCookie(self.headers.get("Cookie", "")).get(_COOKIE)
            except CookieError:
                return None
            return found.value if found else None

        def level(self) -> int:
            return ROLES[self.user["role"]] if self.user else OPEN

        def remember(self, token: str) -> None:
            """Browsers keep this from scripts, and from requests that other sites cause."""
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto", "").lower() == "https" else ""
            self.cookie = f"{_COOKIE}={token}; Path=/; Max-Age={int(SESSION) if token else 0}; HttpOnly; SameSite=Strict{secure}"

        def told(self, *names: str) -> dict:
            body = self.body()
            if not isinstance(body, dict):
                raise ValueError("Invalid request")
            return {name: body.get(name) for name in names}

        def session(self, *, query):
            if self.user:
                self.remember(self.token())  # counts from the last visit
            self.json({"setup": accounts.empty(), "user": self.user})

        def set_up(self, *, query):
            told = self.told("name", "password")
            try:
                self.user = accounts.first(told["name"], told["password"])
            except PermissionError as exc:
                return self.error(409, str(exc))
            self.welcome()

        def sign_in(self, *, query):
            told = self.told("name", "password")
            self.user = accounts.check(told["name"], told["password"], self.client_address[0])
            accounts.end(self.token())
            self.welcome()

        def welcome(self) -> None:
            self.remember(accounts.begin(self.user["id"]))
            self.json({"setup": False, "user": {k: self.user[k] for k in ("id", "name", "role")}})

        def sign_out(self, *, query):
            accounts.end(self.token())
            self.remember("")
            self.json({"ok": True})

        def own_password(self, *, query):
            told = self.told("current", "password")
            try:
                accounts.check(self.user["name"], told["current"], self.client_address[0])
            except Refused as exc:
                return self.error(429 if exc.wait else 400, str(exc) if exc.wait else "The current password is incorrect.")
            accounts.change(self.user["id"], password=told["password"], keep=self.token())
            self.json({"ok": True})

        def users(self, *, query):
            self.json(accounts.all())

        def add_user(self, *, query):
            told = self.told("name", "password", "role")
            self.json(accounts.add(told["name"], told["password"], told["role"]), 201)

        def change_user(self, uid, *, query):
            told = self.told("name", "password", "role")
            own = int(uid) == self.user["id"]
            if own and told["password"] is not None:
                return self.error(400, "Use your own account's settings to change your password.")
            try:
                self.json(accounts.change(int(uid), **told))
            except KeyError:
                self.error(404, "Account not found")

        def remove_user(self, uid, *, query):
            if int(uid) == self.user["id"]:
                return self.error(400, "You cannot delete your own account.")
            try:
                accounts.remove(int(uid))
            except KeyError:
                return self.error(404, "Account not found")
            self.json({"ok": True})

        # --- pages ---

        def page(self, name: str = "index.html", *, query):
            file = _STATIC / name
            if file.suffix not in _KINDS or not file.is_file():
                return self.error(404, "Not found")
            return self.send(200, file.read_bytes(), _KINDS[file.suffix], "no-cache")

        def status(self, *, query):
            rows = library.all()
            now = service.current
            more = {} if not self.user else {
                "current": now, "min_confidence": library.settings.min_confidence, "notices": library.notices(),
                "folder": str(service.folder), "editable": os.access(service.folder, os.W_OK)}
            self.json({  # what the plugin needs, and for those who signed in the rest
                "app": "com-cut", "version": __version__, "revision": library.revision(),
                "folder_ok": service.folder_ok, "folder_problem": service.folder_problem, "padding": library.padding(),
                "recordings": sum(r["status"] != "missing" for r in rows), "failed": sum(r["status"] == "failed" for r in rows),
                "waiting": sum(r["status"] == "waiting" for r in rows), **more,
            })

        def listing(self, *, query):
            self.json([summary(r) for r in library.all() if r["status"] != "missing"])

        def detail(self, rid, *, query):
            if (row := self.recording(rid)) is None:
                return
            extra = json.loads(row["extra"] or "{}")
            extra.pop("profile", None)
            self.json({**summary(row), "list": library.breaks_of(row), "automatic": json.loads(row["automatic"] or "[]"),
                       "min_confidence": library.settings.min_confidence, **{k: extra.get(k) for k in ("curve", "step", "gaps", "junctions")},
                       "obstacle": export.obstacle(service.folder, row["path"]), "sound": library.features_file(row["id"]).is_file()})

        def free(self, row) -> bool:
            """Nothing may change while the file is being edited."""
            if (service.edits.get(row["id"]) or {}).get("state") in ("queued", "writing", "verifying"):
                self.error(409, "Breaks are being deleted from this recording.")
                return False
            return True

        def save(self, rid, *, query):
            breaks = self.body()
            if (row := self.recording(rid)) is None or not self.free(row):
                return
            library.correct(row["id"], breaks)
            service.second_look.update(library.linked(row["id"]))
            service.wake.set()
            self.json({"ok": True})

        def undo(self, rid, *, query):
            if (row := self.recording(rid)) is None or not self.free(row):
                return
            library.correct(row["id"], None)
            self.json({"ok": True})

        def rescan(self, rid, *, query):
            options = self.body() or {}
            if (row := self.recording(rid)) is None or not self.free(row):
                return
            library.requeue(row["id"], bool(isinstance(options, dict) and options.get("decode")))
            service.wake.set()
            self.json({"ok": True})

        def delete_breaks(self, rid, *, query):
            """Remove the breaks from the file for good. Only what a person reviewed, and only what they were shown."""
            told = self.body()
            if (row := self.recording(rid)) is None or not self.free(row):
                return
            if row["corrected"] is None:
                return self.error(409, "The recording has not been reviewed.")
            breaks = library.published(row)
            shown = told.get("breaks") if isinstance(told, dict) else None
            if not breaks or shown != [[b["start"], b["end"]] for b in breaks]:
                return self.error(409, "The breaks have changed. Reload the page.")
            if reason := export.obstacle(service.folder, row["path"]):
                return self.error(409, reason)
            log.info("%s confirmed deleting %d breaks from %s", self.user["name"], len(breaks), row["path"])
            service.request_edit(row)
            self.json({"ok": True}, 202)

        def dismiss_edit(self, rid, *, query):
            if (service.edits.get(int(rid)) or {}).get("state") == "failed":
                del service.edits[int(rid)]
            self.json({"ok": True})

        @staticmethod
        def moment(text: str) -> float:
            t = float(text)
            if not 0 <= t < 1e6:
                raise ValueError("Invalid time")
            return t

        def frame(self, rid, *, query):
            t = self.moment(query.get("t", "0"))
            if (row := self.recording(rid)) is None:
                return
            picture = player.frame(row, t, query.get("size", "small"))
            if picture is None:
                return self.error(404, "No picture")
            self.send(200, picture, "image/jpeg", "private, max-age=86400")

        def film(self, rid, *, query):
            """Where to find the filmstrip, or that it is still being made."""
            if (row := self.recording(rid)) is None:
                return
            file = player.film_file(row)
            layout = film_info(file, row["duration"])
            if layout is None and row["duration"] and file.name not in service.no_film and row["id"] not in service.wanted_films:
                service.wanted_films.append(row["id"])
                service.wake.set()
            self.json({"ready": layout is not None, "failed": file.name in service.no_film, **(layout or {}), "file": f"film.jpg?v={file.stem}"})

        def film_picture(self, rid, *, query):
            if (row := self.recording(rid)) is None:
                return
            file = player.film_file(row)
            if not file.is_file():
                return self.error(404, "Not ready")
            self.send(200, file.read_bytes(), "image/jpeg", "private, max-age=604800")

        def sound(self, rid, *, query):
            if (row := self.recording(rid)) is None:
                return
            try:
                levels = sound_levels(library.features_file(row["id"]))
            except (OSError, KeyError, ValueError):
                return self.error(404, "No audio data")
            self.send(200, levels, "application/octet-stream")

        def video(self, rid, *, query):
            """Playable video from `t` to `to`, converted as it is sent."""
            start, stop = self.moment(query.get("t", "0")), self.moment(query.get("to", "0"))
            if (row := self.recording(rid)) is None:
                return
            if stop <= start:
                raise ValueError("Invalid time")
            sent = False
            try:
                with player.stream(row, start, stop) as source:
                    self.close_connection = True  # how long it gets is not known in advance
                    while block := source.read1(1 << 16):
                        if not sent:
                            sent = True
                            self.send_response(200)
                            for name, value in (("Content-Type", "video/mp4"), ("Cache-Control", "no-store"), ("Connection", "close")):
                                self.send_header(name, value)
                            self.end_headers()
                        self.wfile.write(block)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                self.close_connection = True  # the viewer jumped elsewhere or left
                return
            except Busy:
                return self.error(503, "Too many videos are playing.")
            except MediaError as exc:
                return self.error(404, str(exc))
            if not sent:
                self.error(404, "No video")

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
    one = r"/api/recordings/(\d{1,12})"
    ROUTES = [(verb, re.compile(pattern), action, level) for level, verb, pattern, action in (
        # Open: the page itself, signing in, and what the plugin uses.
        (OPEN, "GET", r"/", H.page), (OPEN, "GET", r"/([a-z]+\.(?:js|css|svg))", H.page),
        (OPEN, "GET", r"/api/session", H.session), (OPEN, "POST", r"/api/session", H.sign_in), (OPEN, "DELETE", r"/api/session", H.sign_out),
        (OPEN, "POST", r"/api/setup", H.set_up), (OPEN, "GET", r"/api/status", H.status),
        (OPEN, "GET", r"/api/segments", H.segments), (OPEN, "GET", r"/api/changes", H.changes), (OPEN, "PUT", r"/api/padding", H.padding),

        (VIEWER, "PUT", r"/api/session/password", H.own_password),
        (VIEWER, "GET", r"/api/recordings", H.listing), (VIEWER, "GET", one, H.detail), (VIEWER, "GET", one + "/frame", H.frame),
        (VIEWER, "GET", one + "/film", H.film), (VIEWER, "GET", one + r"/film\.jpg", H.film_picture),
        (VIEWER, "GET", one + "/sound", H.sound), (VIEWER, "GET", one + "/video", H.video),

        (EDITOR, "PUT", one + "/breaks", H.save), (EDITOR, "DELETE", one + "/breaks", H.undo), (EDITOR, "POST", one + "/rescan", H.rescan),

        (ADMIN, "POST", one + "/delete-breaks", H.delete_breaks), (ADMIN, "DELETE", one + "/delete-breaks", H.dismiss_edit),
        (ADMIN, "GET", r"/api/users", H.users), (ADMIN, "POST", r"/api/users", H.add_user),
        (ADMIN, "PUT", r"/api/users/(\d{1,12})", H.change_user), (ADMIN, "DELETE", r"/api/users/(\d{1,12})", H.remove_user),
    )]
    server = ThreadingHTTPServer(address, Handler)
    server.daemon_threads = True
    return server
