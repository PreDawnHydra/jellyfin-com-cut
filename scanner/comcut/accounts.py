"""Who may use the web interface, and what they may do there."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import sqlite3
import threading
import time
from pathlib import Path

log = logging.getLogger("comcut.accounts")

OPEN, VIEWER, EDITOR, ADMIN = 0, 1, 2, 3
ROLES = {"viewer": VIEWER, "editor": EDITOR, "admin": ADMIN}

SESSION = 30 * 86400.0  # a session ends this long after its last use
_NOTED = 3600.0  # how often the last use is written down
_COST = (1 << 14, 8, 5)  # scrypt: 16 MB, about half a second on a small NAS
_TRIES = 5  # wrong passwords before the first wait
_LONGEST_WAIT = 300.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    role TEXT NOT NULL,
    password TEXT NOT NULL,
    created REAL NOT NULL,
    seen REAL
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,           -- only a hash: a copy of this file lets nobody in
    user INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    seen REAL NOT NULL
);
"""


class Refused(Exception):
    """A sign-in that failed, or has to wait."""

    def __init__(self, text: str, wait: float = 0):
        super().__init__(text)
        self.wait = wait


def _scrypt(password: str, salt: bytes, cost: tuple[int, int, int]) -> bytes:
    n, r, p = cost
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=256 * n * r, dklen=32)


def seal(password: str) -> str:
    salt = secrets.token_bytes(16)
    made = _scrypt(password, salt, _COST)
    return "$".join(("scrypt", *map(str, _COST), base64.b64encode(salt).decode(), base64.b64encode(made).decode()))


def fits(password: str, sealed: str) -> bool:
    _, n, r, p, salt, made = sealed.split("$")
    return hmac.compare_digest(_scrypt(password, base64.b64decode(salt), (int(n), int(r), int(p))), base64.b64decode(made))


def _name(value) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if not 1 <= len(name) <= 40 or not name.isprintable():
        raise ValueError("The name must have 1 to 40 characters.")
    return name


def _password(value) -> str:
    if not isinstance(value, str) or len(value) < 8:
        raise ValueError("The password must have at least 8 characters.")
    if len(value) > 256:
        raise ValueError("The password is too long.")
    return value


def _role(value) -> str:
    if not isinstance(value, str) or value not in ROLES:
        raise ValueError("Unknown role.")
    return value


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Accounts:
    """A database of its own, so that copies of the library never contain passwords."""

    def __init__(self, data: Path):
        file = data / "accounts.db"
        if not file.exists():
            file.touch(mode=0o600)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(file, check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")  # waiting for the disk takes seconds on a busy NAS
        self.db.executescript(_SCHEMA)
        self.hashing = threading.Semaphore(2)  # every check takes 16 MB and a while
        self.failures: dict[tuple[str, str], tuple[int, float]] = {}  # (address, name): how many, and when it may go on
        self.nobody = seal(secrets.token_hex(16))

    def close(self) -> None:
        self.db.close()

    # --- people ---

    def empty(self) -> bool:
        with self.lock:
            return self.db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None

    def all(self) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT id, name, role, created, seen FROM users ORDER BY name COLLATE NOCASE")]

    def get(self, uid: int) -> dict | None:
        return next((u for u in self.all() if u["id"] == uid), None)

    def first(self, name, password) -> dict:
        """Create the administrator of a new installation. Works once."""
        name, sealed = _name(name), self._seal(password)
        with self.lock:
            if not self.empty():
                raise PermissionError("An account exists already.")
            return self._add(name, "admin", sealed)

    def add(self, name, password, role) -> dict:
        name, role, sealed = _name(name), _role(role), self._seal(password)
        with self.lock:
            return self._add(name, role, sealed)

    def _seal(self, password) -> str:
        password = _password(password)
        with self.hashing:
            return seal(password)

    def _add(self, name: str, role: str, sealed: str) -> dict:
        self._free(name)
        uid = self.db.execute("INSERT INTO users (name, role, password, created) VALUES (?, ?, ?, ?)", (name, role, sealed, time.time())).lastrowid
        self.db.commit()
        log.info("Account %s created (%s)", name, role)
        return self.get(uid)

    def _free(self, name: str, besides: int = 0) -> None:
        if self.db.execute("SELECT 1 FROM users WHERE name = ? AND id != ?", (name, besides)).fetchone():
            raise ValueError("This name is taken.")

    def _keep_one(self, uid: int) -> None:
        if not self.db.execute("SELECT 1 FROM users WHERE role = 'admin' AND id != ?", (uid,)).fetchone():
            raise ValueError("At least one administrator is required.")

    def change(self, uid: int, *, name=None, role=None, password=None, keep: str | None = None) -> dict:
        """Change what is given. A new password ends the account's sessions, except the one that is kept."""
        name = None if name is None else _name(name)
        role = None if role is None else _role(role)
        sealed = None if password is None else self._seal(password)
        with self.lock:
            user = self.get(uid)
            if user is None:
                raise KeyError(uid)
            if name is not None:
                self._free(name, uid)
            if role not in (None, "admin") and user["role"] == "admin":
                self._keep_one(uid)
            self.db.execute("UPDATE users SET name = coalesce(?, name), role = coalesce(?, role), password = coalesce(?, password) WHERE id = ?",
                            (name, role, sealed, uid))
            if sealed:
                self.db.execute("DELETE FROM sessions WHERE user = ? AND token != ?", (uid, _hash(keep) if keep else ""))
            self.db.commit()
            log.info("Account %s changed", user["name"])
            return self.get(uid)

    def remove(self, uid: int) -> None:
        with self.lock:
            user = self.get(uid)
            if user is None:
                raise KeyError(uid)
            if user["role"] == "admin":
                self._keep_one(uid)
            self.db.execute("DELETE FROM users WHERE id = ?", (uid,))
            self.db.commit()
            log.info("Account %s deleted", user["name"])

    def reset(self, name: str, password: str) -> bool:
        """For the command line: a new password, or a new administrator. Returns whether the account is new."""
        with self.lock:
            row = self.db.execute("SELECT id FROM users WHERE name = ?", (_name(name),)).fetchone()
        if row is None:
            self.add(name, password, "admin")
            return True
        self.change(row["id"], password=password)
        return False

    # --- signing in ---

    def check(self, name, password, address: str = "") -> dict:
        """The account with this name and password. Too many wrong ones have to wait."""
        name = name.strip() if isinstance(name, str) else ""
        password = password if isinstance(password, str) else ""
        key = (address, name.lower()[:40])
        self._pause(key)
        with self.hashing:
            self._pause(key)  # once more: others may have failed while this one was in line
            with self.lock:
                row = self.db.execute("SELECT id, password FROM users WHERE name = ?", (name,)).fetchone()
            # Takes as long for a name that does not exist.
            good = fits(password[:256], row["password"] if row else self.nobody) and row is not None
            with self.lock:
                if good:
                    self.failures.pop(key, None)
                    user = self.get(row["id"])
                    if user is not None:
                        return user
                now, count = time.monotonic(), self.failures.get(key, (0, 0.0))[0] + 1
                wait = min(30.0 * 2 ** min(count - _TRIES, 10), _LONGEST_WAIT) if count >= _TRIES else 0.0
                if len(self.failures) > 1000:
                    self.failures = {k: v for k, v in self.failures.items() if v[1] > now}
                self.failures[key] = (count, now + wait)
        log.warning("Failed sign-in as %r from %s", name[:40], address or "unknown")
        raise Refused("Incorrect name or password.")

    def _pause(self, key: tuple[str, str]) -> None:
        with self.lock:
            left = self.failures.get(key, (0, 0.0))[1] - time.monotonic()
        if left > 0:
            raise Refused(f"Too many attempts. Try again in {int(left) + 1} seconds.", left)

    def begin(self, uid: int) -> str:
        token, now = secrets.token_urlsafe(32), time.time()
        with self.lock:
            self.db.execute("DELETE FROM sessions WHERE seen < ?", (now - SESSION,))
            self.db.execute("INSERT INTO sessions (token, user, seen) VALUES (?, ?, ?)", (_hash(token), uid, now))
            self.db.execute("UPDATE users SET seen = ? WHERE id = ?", (now, uid))
            self.db.commit()
        return token

    def who(self, token: str | None) -> dict | None:
        """The account a session belongs to."""
        if not token:
            return None
        now = time.time()
        with self.lock:
            row = self.db.execute("SELECT u.id, u.name, u.role, s.seen FROM sessions s JOIN users u ON u.id = s.user WHERE s.token = ? AND s.seen >= ?",
                                  (_hash(token), now - SESSION)).fetchone()
            if row is None:
                return None
            if now - row["seen"] > _NOTED:
                self.db.execute("UPDATE sessions SET seen = ? WHERE token = ?", (now, _hash(token)))
                self.db.execute("UPDATE users SET seen = ? WHERE id = ?", (now, row["id"]))
                self.db.commit()
        return {"id": row["id"], "name": row["name"], "role": row["role"]}

    def end(self, token: str | None) -> None:
        with self.lock:
            self.db.execute("DELETE FROM sessions WHERE token = ?", (_hash(token or ""),))
            self.db.commit()
