"""Signing in, and what each role may do."""

import io
import json
import socket
import stat
import sys
import threading
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from comcut import __main__, accounts as module
from comcut.accounts import Accounts, Refused
from comcut.detect import Settings
from comcut.library import Library
from comcut.service import Service
from comcut.web import make_server

WORD = "correct horse"


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(module, "_COST", (1 << 4, 8, 1))


@pytest.fixture
def book(tmp_path):
    book = Accounts(tmp_path)
    yield book
    book.close()


@pytest.fixture
def site(tmp_path):
    (tmp_path / "recordings").mkdir()
    (tmp_path / "recordings/a.ts").write_bytes(b"x")
    library = Library(tmp_path / "data", Settings())
    service = Service(library, tmp_path / "recordings", settle=-1e9)
    service.scan()
    book = Accounts(tmp_path / "data")
    server = make_server(("127.0.0.1", 0), library, service, book)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(method, path, body=None, cookie=None, headers=None):
        """Returns the status, the answer and the cookie that was set."""
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}", method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={"X-ComCut": "1", **({"Cookie": cookie} if cookie else {}), **(headers or {})})
        try:
            reply = urllib.request.urlopen(request, timeout=10)
        except urllib.error.HTTPError as error:
            reply = error
        with reply:
            data = reply.read()
            return reply.status, json.loads(data) if "json" in reply.headers["Content-Type"] else data, reply.headers["Set-Cookie"]

    call.place = server.server_address
    yield book, call
    server.shutdown()
    server.server_close()
    book.close()
    library.close()


def enter(call, name, password=WORD):
    status, data, cookie = call("POST", "/api/session", {"name": name, "password": password})
    assert status == 200, data
    return cookie.split(";")[0]


def test_first_account(site):
    book, call = site
    assert call("GET", "/api/session")[1] == {"setup": True, "user": None}
    assert call("POST", "/api/setup", {"name": "Ann", "password": "short"})[0] == 400
    assert call("POST", "/api/setup", {"name": " ", "password": WORD})[0] == 400
    assert call("POST", "/api/setup", {"name": "Ann", "password": WORD}, headers={"X-ComCut": "0"})[0] == 403
    status, data, cookie = call("POST", "/api/setup", {"name": " Ann ", "password": WORD})
    assert status == 200 and data["user"] == {"id": 1, "name": "Ann", "role": "admin"}
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Secure" not in cookie
    mine = cookie.split(";")[0]
    assert call("GET", "/api/session", cookie=mine)[1]["user"]["name"] == "Ann"
    assert call("POST", "/api/setup", {"name": "Eve", "password": WORD})[0] == 409  # only once
    assert [u["name"] for u in book.all()] == ["Ann"]


def test_signing_in_and_out(site):
    book, call = site
    book.first("Ann", WORD)
    assert call("POST", "/api/session", {"name": "Ann", "password": "wrong word"})[0] == 401
    assert call("POST", "/api/session", {"name": "Nobody", "password": WORD})[1] == call("POST", "/api/session", {"name": "Ann", "password": ""})[1]
    assert call("POST", "/api/session", ["Ann", WORD])[0] == 400
    mine = enter(call, "ann")  # names do not depend on capitals
    assert call("GET", "/api/recordings", cookie=mine)[0] == 200
    for other in ("comcut_session=x", "comcut_session=", "other=1", "%%;;=,", mine + "x"):
        assert call("GET", "/api/recordings", cookie=other)[0] == 401
    status, _, gone = call("DELETE", "/api/session", cookie=mine)
    assert status == 200 and "Max-Age=0" in gone
    assert call("GET", "/api/recordings", cookie=mine)[0] == 401
    secure = call("POST", "/api/session", {"name": "Ann", "password": WORD}, headers={"X-Forwarded-Proto": "https"})[2]
    assert "Secure" in secure


LEAST = {  # the least role for everything the server answers
    ("GET", "/"): None, ("GET", "/app.js"): None, ("GET", "/api/session"): None, ("GET", "/api/status"): None,
    ("GET", "/api/segments?path=a.ts"): None, ("GET", "/api/changes?since=0"): None, ("PUT", "/api/padding"): None,
    ("PUT", "/api/session/password"): "viewer", ("GET", "/api/recordings"): "viewer", ("GET", "/api/recordings/1"): "viewer",
    ("GET", "/api/recordings/1/frame?t=1"): "viewer", ("GET", "/api/recordings/1/film"): "viewer", ("GET", "/api/recordings/1/film.jpg"): "viewer",
    ("GET", "/api/recordings/1/sound"): "viewer", ("GET", "/api/recordings/1/video?t=0&to=1"): "viewer",
    ("PUT", "/api/recordings/1/breaks"): "editor", ("DELETE", "/api/recordings/1/breaks"): "editor", ("POST", "/api/recordings/1/rescan"): "editor",
    ("POST", "/api/recordings/1/delete-breaks"): "admin", ("DELETE", "/api/recordings/1/delete-breaks"): "admin",
    ("GET", "/api/users"): "admin", ("POST", "/api/users"): "admin", ("PUT", "/api/users/99"): "admin", ("DELETE", "/api/users/99"): "admin",
}
RANKS = [None, "viewer", "editor", "admin"]


def test_what_each_role_may_do(site):
    book, call = site
    book.first("admin", WORD)
    for role in ("viewer", "editor"):
        book.add(role, WORD, role)
    cookies = {role: enter(call, role) if role else None for role in RANKS}
    for (method, path), least in LEAST.items():
        for role in RANKS:
            status = call(method, path, {} if method in ("PUT", "POST") else None, cookies[role])[0]
            if RANKS.index(role) >= RANKS.index(least):
                assert status not in (401, 403), (method, path, role, status)
            else:
                assert status == (403 if role else 401), (method, path, role, status)


def test_every_address_is_covered():
    """A new address must be added to the list above."""
    source = (__import__("pathlib").Path(module.__file__).parent / "web.py").read_text()
    routes = source[source.index("ROUTES = ["):source.index("server = Threading")]
    assert routes.count("(OPEN, ") + routes.count("(VIEWER, ") + routes.count("(EDITOR, ") + routes.count("(ADMIN, ") == len(LEAST) + 3  # signing in, out, and set up


def test_strangers_learn_little(site):
    book, call = site
    status = call("GET", "/api/status")[1]
    assert status["app"] == "com-cut" and not {"folder", "notices", "current", "editable"} & set(status)
    book.first("Ann", WORD)
    assert {"folder", "notices", "current", "editable"} <= set(call("GET", "/api/status", cookie=enter(call, "Ann"))[1])


def test_managing_accounts(site):
    book, call = site
    book.first("Ann", WORD)
    ann = enter(call, "Ann")
    status, bob, _ = call("POST", "/api/users", {"name": "Bob", "password": WORD, "role": "viewer"}, ann)
    assert status == 201 and bob["role"] == "viewer" and "password" not in bob
    for bad in ({"name": "BOB", "password": WORD, "role": "viewer"}, {"name": "C", "password": WORD, "role": "king"}, {"name": "C", "password": "x", "role": "viewer"},
                {"name": "x" * 41, "password": WORD, "role": "viewer"}, {"name": "a\nb", "password": WORD, "role": "viewer"}, {"name": 5, "password": WORD, "role": "viewer"}):
        assert call("POST", "/api/users", bad, ann)[0] == 400
    his = enter(call, "Bob")
    assert call("PUT", f"/api/users/{bob['id']}", {"role": "editor"}, ann)[1]["role"] == "editor"
    assert call("DELETE", "/api/recordings/1/breaks", None, his)[0] == 200  # counts at once
    assert call("PUT", f"/api/users/{bob['id']}", {"password": "another word"}, ann)[0] == 200
    assert call("GET", "/api/recordings", cookie=his)[0] == 401  # signed out everywhere
    his = enter(call, "Bob", "another word")
    assert all("password" not in u for u in call("GET", "/api/users", cookie=ann)[1])
    for path, method, body in (("/api/users/1", "DELETE", None), ("/api/users/1", "PUT", {"role": "viewer"}), ("/api/users/1", "PUT", {"password": WORD})):
        assert call(method, path, body, ann)[0] == 400  # nobody locks themselves out
    assert call("DELETE", f"/api/users/{bob['id']}", None, ann)[0] == 200
    assert call("GET", "/api/recordings", cookie=his)[0] == 401
    assert call("DELETE", f"/api/users/{bob['id']}", None, ann)[0] == 404


def test_own_password(site):
    book, call = site
    book.first("Ann", WORD)
    here, there = enter(call, "Ann"), enter(call, "Ann")
    assert call("PUT", "/api/session/password", {"current": "wrong word", "password": "new password"}, here)[0] == 400
    assert call("PUT", "/api/session/password", {"current": WORD, "password": "short"}, here)[0] == 400
    assert call("PUT", "/api/session/password", {"current": WORD, "password": "new password"}, here)[0] == 200
    assert call("GET", "/api/recordings", cookie=here)[0] == 200 and call("GET", "/api/recordings", cookie=there)[0] == 401
    enter(call, "Ann", "new password")


def test_guessing_is_slowed_down(site, monkeypatch):
    book, call = site
    book.first("Ann", WORD)
    for _ in range(5):
        assert call("POST", "/api/session", {"name": "Ann", "password": "guess"})[0] == 401
    status, data, _ = call("POST", "/api/session", {"name": "ANN", "password": WORD})
    assert status == 429 and "30 seconds" in data["error"]
    later = time.monotonic() + 31
    monkeypatch.setattr(module.time, "monotonic", lambda: later)
    enter(call, "Ann")
    assert not book.failures


def test_guessing_all_at_once_does_not_help(book, monkeypatch):
    book.first("Ann", WORD)
    tried = []
    monkeypatch.setattr(module, "fits", lambda *_: (tried.append(1), time.sleep(0.02))[0])  # never fits

    def guess():
        with pytest.raises(Refused):
            book.check("Ann", "guess", "here")

    crowd = [threading.Thread(target=guess) for _ in range(40)]
    for one in crowd:
        one.start()
    for one in crowd:
        one.join()
    assert 5 <= len(tried) <= 6


def test_guessing_for_weeks_does_not_help(book):
    book.first("Ann", WORD)
    book.failures["here", "ann"] = (5000, 0.0)
    with pytest.raises(Refused):
        book.check("Ann", "guess", "here")
    with pytest.raises(Refused, match="300 seconds"):
        book.check("Ann", WORD, "here")
    assert book.check("Ann", WORD, "elsewhere")["name"] == "Ann"  # the owner is not locked out


def test_sent_data_is_no_request(site):
    """What a request carries must not be taken for the next one, even if nobody reads it."""
    book, call = site
    hidden = b"GET /api/session HTTP/1.1\r\nHost: x\r\n\r\n"
    for first in (b"GET /api/status", b"GET /api/recordings", b"DELETE /api/session", b"POST /api/recordings/1/rescan"):
        with socket.create_connection(call.place, timeout=10) as line:
            line.sendall(first + b" HTTP/1.1\r\nHost: x\r\nX-ComCut: 1\r\nContent-Length: %d\r\n\r\n" % len(hidden) + hidden)
            answer = b"".join(iter(lambda: line.recv(65536), b""))
        assert answer.count(b"HTTP/1.1 ") == 1 and b"Connection: close" in answer


def test_sessions_end(book, monkeypatch):
    token = book.begin(book.first("Ann", WORD)["id"])
    now = time.time()
    monkeypatch.setattr(module.time, "time", lambda: now + 20 * 86400)
    assert book.who(token)["name"] == "Ann"  # used, so it lasts longer
    monkeypatch.setattr(module.time, "time", lambda: now + 45 * 86400)
    assert book.who(token)
    monkeypatch.setattr(module.time, "time", lambda: now + 76 * 86400)
    assert book.who(token) is None


def test_what_is_stored(book, tmp_path):
    token = book.begin(book.first("Ann", WORD)["id"])
    content = b"".join(f.read_bytes() for f in tmp_path.glob("accounts.db*"))
    assert WORD.encode() not in content and token.encode() not in content
    assert stat.S_IMODE((tmp_path / "accounts.db").stat().st_mode) == 0o600


def test_sign_in_does_not_wait_for_the_disk(book):
    assert book.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert book.db.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL


def test_last_administrator(book):
    ann = book.first("Ann", WORD)
    with pytest.raises(ValueError, match="administrator"):
        book.remove(ann["id"])
    with pytest.raises(ValueError, match="administrator"):
        book.change(ann["id"], role="editor")
    bob = book.add("Bob", WORD, "admin")
    book.remove(ann["id"])
    assert book.all()[0]["id"] == bob["id"]
    with pytest.raises(PermissionError):
        book.first("Eve", WORD)


def test_password_command(tmp_path, monkeypatch, capsys):
    def run(name, text):
        monkeypatch.setattr(sys, "stdin", io.StringIO(text))
        __main__.password(SimpleNamespace(data=tmp_path, name=name))

    run("Ann", WORD + "\n")
    book = Accounts(tmp_path)
    assert book.check("Ann", WORD)["role"] == "admin" and "created" in capsys.readouterr().out
    run("ann", "another word\n")
    assert "changed" in capsys.readouterr().out and len(book.all()) == 1
    assert book.check("Ann", "another word")
    with pytest.raises(Refused):
        book.check("Ann", WORD)
    with pytest.raises(ValueError):
        run("Ann", "short\n")
    book.close()
