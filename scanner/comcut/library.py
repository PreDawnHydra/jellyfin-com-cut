"""What Com-Cut knows about every recording: results, corrections and what they teach."""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np

from . import fingerprint
from .detect import ALGORITHM, Break, Repeat, Settings, detect
from .features import Features

VIDEO_TYPES = {".ts", ".m2ts", ".mts", ".mkv", ".mp4", ".mpg", ".mpeg"}
KINDS = {"commercial", "before", "after"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS recordings (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    status TEXT NOT NULL,             -- waiting, done, failed, missing
    error TEXT,
    duration REAL,
    analysed REAL,
    revision INTEGER NOT NULL DEFAULT 0,
    automatic TEXT,                   -- breaks found, JSON
    corrected TEXT,                   -- breaks set by a person, JSON; always wins
    extra TEXT                        -- profile and curve for the review page, JSON
);
CREATE INDEX IF NOT EXISTS by_revision ON recordings (revision);
CREATE TABLE IF NOT EXISTS repeats (  -- the same audio in two recordings
    a INTEGER NOT NULL, a_start REAL NOT NULL, a_end REAL NOT NULL,
    b INTEGER NOT NULL, b_start REAL NOT NULL, b_end REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS repeats_a ON repeats (a);
CREATE INDEX IF NOT EXISTS repeats_b ON repeats (b);
CREATE TABLE IF NOT EXISTS identity (id TEXT NOT NULL);
"""


def series_of(path: str) -> str:
    """The show a recording belongs to: the folder below "Shows", or its own folder."""
    parts = Path(path).parts[:-1]
    names = [p for p in parts if not p.lower().startswith("season ")]
    return names[-1] if names else Path(path).stem


def title_of(path: str) -> str:
    return Path(path).stem


class Library:
    def __init__(self, data: Path, settings: Settings):
        self.data = data
        self.settings = settings
        (data / "features").mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(data / "comcut.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(_SCHEMA)
        # Lets the plugin notice that this is a fresh database whose revisions mean nothing to it.
        self.db.execute("INSERT INTO identity SELECT ? WHERE NOT EXISTS (SELECT 1 FROM identity)", (secrets.token_hex(8),))
        self.identity: str = self.db.execute("SELECT id FROM identity").fetchone()[0]
        # A new version may judge better. The stored measurements make that quick.
        for row in self.db.execute("SELECT id, extra FROM recordings WHERE status = 'done'").fetchall():
            if json.loads(row["extra"] or "{}").get("algorithm") != ALGORITHM:
                self.db.execute("UPDATE recordings SET status = 'waiting' WHERE id = ?", (row["id"],))
        self.db.commit()

    # --- basics ---

    def _next_revision(self) -> int:
        return self.db.execute("SELECT COALESCE(MAX(revision), 0) + 1 FROM recordings").fetchone()[0]

    def revision(self) -> int:
        with self.lock:
            return self.db.execute("SELECT COALESCE(MAX(revision), 0) FROM recordings").fetchone()[0]

    def get(self, rid: int) -> sqlite3.Row | None:
        with self.lock:
            return self.db.execute("SELECT * FROM recordings WHERE id = ?", (rid,)).fetchone()

    def all(self) -> list[sqlite3.Row]:
        """Every recording, newest first, without the bulky `extra` column."""
        with self.lock:
            return self.db.execute(
                "SELECT id, path, size, mtime, status, error, duration, analysed, revision, automatic, corrected "
                "FROM recordings ORDER BY mtime DESC").fetchall()

    def features_file(self, rid: int) -> Path:
        return self.data / "features" / f"{rid}.npz"

    def sync(self, seen: dict[str, tuple[int, float]]) -> int:
        """Bring the list in line with the files on disk. Returns how many new files were found."""
        new = 0
        with self.lock:
            rows = {r["path"]: r for r in self.db.execute("SELECT * FROM recordings")}
            missing = {p: r for p, r in rows.items() if p not in seen}
            for path, (size, mtime) in seen.items():
                row = rows.get(path)
                if row is None:
                    moved = next((r for r in missing.values() if r["size"] == size and abs(r["mtime"] - mtime) < 2), None)
                    if moved is not None:  # renamed: keep the analysis and any corrections
                        del missing[moved["path"]]
                        self.db.execute(
                            "UPDATE recordings SET path = ?, revision = ?, status = CASE WHEN automatic IS NULL THEN 'waiting' ELSE 'done' END WHERE id = ?",
                            (path, self._next_revision(), moved["id"]))
                        continue
                    self.db.execute("INSERT INTO recordings (path, size, mtime, status) VALUES (?, ?, ?, 'waiting')",
                                    (path, size, mtime))
                    new += 1
                elif row["size"] != size or abs(row["mtime"] - mtime) > 2:
                    # The file was replaced: its old corrections no longer fit.
                    self.db.execute(
                        "UPDATE recordings SET size = ?, mtime = ?, status = 'waiting', error = NULL, corrected = NULL, automatic = NULL WHERE id = ?",
                        (size, mtime, row["id"]))
                    self.features_file(row["id"]).unlink(missing_ok=True)
                    new += 1
                elif row["status"] == "missing":
                    self.db.execute("UPDATE recordings SET status = CASE WHEN automatic IS NULL THEN 'waiting' ELSE 'done' END WHERE id = ?", (row["id"],))
            for row in missing.values():
                if row["status"] != "missing":
                    # What a deleted recording taught about adverts stays useful, so it is only marked.
                    self.db.execute("UPDATE recordings SET status = 'missing' WHERE id = ?", (row["id"],))
            self.db.commit()
        return new

    def next_waiting(self) -> sqlite3.Row | None:
        with self.lock:
            return self.db.execute("SELECT * FROM recordings WHERE status = 'waiting' ORDER BY mtime DESC LIMIT 1").fetchone()

    def fail(self, rid: int, message: str) -> None:
        with self.lock:
            self.db.execute("UPDATE recordings SET status = 'failed', error = ? WHERE id = ?", (message[:500], rid))
            self.db.commit()

    # --- results ---

    @staticmethod
    def breaks_of(row: sqlite3.Row) -> list[dict]:
        return json.loads(row["corrected"] or row["automatic"] or "[]")

    def published(self, row: sqlite3.Row) -> list[dict]:
        """The breaks a player should offer to skip."""
        if row["corrected"]:
            return json.loads(row["corrected"])
        found = json.loads(row["automatic"] or "[]")
        return [b for b in found if b["confidence"] >= self.settings.min_confidence]

    def correct(self, rid: int, breaks: list[dict] | None) -> None:
        """Store a person's version of the breaks, or go back to the automatic one with None."""
        row = self.get(rid)
        if row is None:
            raise KeyError(rid)
        text = None
        if breaks is not None:
            text = json.dumps(clean_breaks(breaks, row["duration"] or 0))
        with self.lock:
            self.db.execute("UPDATE recordings SET corrected = ?, revision = ? WHERE id = ?", (text, self._next_revision(), rid))
            self.db.commit()

    def requeue(self, rid: int, decode: bool) -> None:
        with self.lock:
            if decode:
                self.features_file(rid).unlink(missing_ok=True)
            self.db.execute("UPDATE recordings SET status = 'waiting', error = NULL WHERE id = ?", (rid,))
            self.db.commit()

    # --- learning ---

    def _prints(self, rid: int) -> np.ndarray | None:
        try:
            with np.load(self.features_file(rid), allow_pickle=False) as data:
                return data["prints"]
        except (OSError, KeyError, ValueError):
            return None

    def index_repeats(self, rid: int, prints: np.ndarray, others: int = 80) -> set[int]:
        """Look for this recording's audio in the others. Returns the recordings that share some."""
        with self.lock:
            rows = self.db.execute(
                "SELECT id FROM recordings WHERE id != ? AND automatic IS NOT NULL ORDER BY mtime DESC LIMIT ?", (rid, others)).fetchall()
            self.db.execute("DELETE FROM repeats WHERE a = ? OR b = ?", (rid, rid))
        found = [(rid, a, b, rid, c, c + b - a) for a, b, c, _ in fingerprint.find_repeats(prints, prints, same=True)]
        shared = set()
        for (other,) in rows:
            theirs = self._prints(other)
            if theirs is None:
                continue
            for a, b, c, _ in fingerprint.find_repeats(prints, theirs):
                found.append((rid, a, b, other, c, c + b - a))
                shared.add(other)
        with self.lock:
            self.db.executemany("INSERT INTO repeats VALUES (?, ?, ?, ?, ?, ?)", found)
            self.db.commit()
        return shared

    def linked(self, rid: int) -> set[int]:
        """Recordings that share audio with this one."""
        with self.lock:
            rows = self.db.execute("SELECT b FROM repeats WHERE a = ? UNION SELECT a FROM repeats WHERE b = ?", (rid, rid)).fetchall()
        return {r[0] for r in rows} - {rid}

    def repeats_for(self, rid: int) -> list[Repeat]:
        """What other recordings say about parts of this one."""
        me = self.get(rid)
        with self.lock:
            links = self.db.execute(
                "SELECT a_start s, a_end e, b other, b_start os, b_end oe FROM repeats WHERE a = ? UNION ALL "
                "SELECT b_start, b_end, a, a_start, a_end FROM repeats WHERE b = ? AND a != b", (rid, rid)).fetchall()
        seconds = int(np.ceil(me["duration"] or max([l["e"] for l in links], default=0))) + 2
        advert = np.zeros(seconds)
        show = np.zeros(seconds)
        cache: dict[int, tuple] = {}
        for link in links:
            a, b = int(round(link["s"])), int(round(link["e"]))
            if b <= a:
                continue
            if link["other"] == rid:  # the same advert twice in one recording
                advert[a:b] = np.maximum(advert[a:b], 0.5)
                continue
            if link["other"] not in cache:
                other = self.get(link["other"])
                cache[link["other"]] = (other, series_of(other["path"]) if other else "")
            other, series = cache[link["other"]]
            if other is None:
                continue
            sure = 1.3 if other["corrected"] else 1.0
            covered = padding = 0.0
            for brk in self.breaks_of(other):
                overlap = max(0.0, min(brk["end"], link["oe"]) - max(brk["start"], link["os"]))
                if brk["kind"] != "commercial":
                    padding += overlap
                elif other["corrected"] or brk["confidence"] >= 0.75:
                    covered += overlap
            length = link["oe"] - link["os"]
            if covered / length > 0.7:
                advert[a:b] = np.maximum(advert[a:b], sure)
            elif covered + padding < 0.15 * length and series == series_of(me["path"]):
                show[a:b] = np.maximum(show[a:b], sure)  # a theme tune, or the same episode again
        weight = np.round(-0.18 * advert + 0.12 * show, 3)
        found, a = [], 0
        for t in range(1, seconds + 1):
            if t == seconds or weight[t] != weight[a]:
                if weight[a]:
                    found.append(Repeat(float(a), float(t), float(weight[a])))
                a = t
        return found

    def known_looks(self, rid: int) -> dict | None:
        """What earlier episodes of the same show looked like, inside and outside the breaks."""
        me = self.get(rid)
        series, total, used = series_of(me["path"]), {}, 0
        for row in self.all():
            if row["id"] == rid or not row["automatic"] or series_of(row["path"]) != series:
                continue
            row = self.get(row["id"])
            breaks = self.breaks_of(row)
            if not row["corrected"] and any(b["confidence"] < 0.6 for b in breaks if b["kind"] == "commercial"):
                continue
            for name, (show, brk) in json.loads(row["extra"]).get("profile", {}).items():
                old = total.setdefault(name, [np.zeros(len(show)), np.zeros(len(brk))])
                if len(old[0]) == len(show):
                    old[0] += show
                    old[1] += brk
            used += 1
            if used >= 8:
                break
        return {k: [v[0].tolist(), v[1].tolist()] for k, v in total.items()} or None

    def known_logo(self, path: str) -> np.ndarray | None:
        for row in self.all():
            if row["automatic"] and row["path"] != path and series_of(row["path"]) == series_of(path):
                try:
                    with np.load(self.features_file(row["id"]), allow_pickle=False) as data:
                        if float(data["logo_quality"]) > 0.5:
                            return data["logo_template"].astype(np.float32)
                except (OSError, KeyError, ValueError):
                    continue
        return None

    def judge(self, rid: int, features: Features) -> bool:
        """Find the breaks and store them. Returns whether what players are offered changed."""
        with self.lock:
            self.db.execute("UPDATE recordings SET duration = ? WHERE id = ?", (features.duration, rid))
            self.db.commit()
        settings = self.settings.for_recording(self.get(rid)["mtime"], features.duration)
        result = detect(features, settings, self.repeats_for(rid), self.known_looks(rid))
        breaks = [as_dict(b) for b in result.breaks]
        step = 2
        curve = result.evidence[: len(result.evidence) // step * step].reshape(-1, step).mean(1)
        extra = {
            "algorithm": ALGORITHM, "profile": result.profile, "step": step,
            "curve": [round(float(x), 2) for x in curve],
            "gaps": [[round(float(a), 1), round(float(b), 1)] for a, b in features.gaps],
            "junctions": [[round(j.start, 2), round(j.end, 2), round(j.strength, 2)] for j in result.junctions],
        }
        with self.lock:
            before = self.get(rid)
            row_before = self.published(before) if before["automatic"] else None
            self.db.execute("UPDATE recordings SET status = 'done', error = NULL, analysed = ?, automatic = ?, extra = ? WHERE id = ?",
                            (time.time(), json.dumps(breaks), json.dumps(extra), rid))
            changed = row_before != self.published(self.get(rid))
            if changed:
                self.db.execute("UPDATE recordings SET revision = ? WHERE id = ?", (self._next_revision(), rid))
            self.db.commit()
        return changed

    def close(self) -> None:
        with self.lock:
            self.db.close()


def as_dict(b: Break) -> dict:
    return {"start": round(b.start, 3), "end": round(b.end, 3), "kind": b.kind, "confidence": b.confidence,
            "spots": [round(s, 2) for s in b.spots], "reasons": b.reasons}


def clean_breaks(breaks: list, duration: float) -> list[dict]:
    """Check breaks that came from outside: real numbers, inside the recording, not overlapping."""
    if not isinstance(breaks, list) or len(breaks) > 500:
        raise ValueError("breaks must be a list")
    out = []
    for b in breaks:
        if not isinstance(b, dict):
            raise ValueError("each break needs a start and an end")
        try:
            start, end = float(b["start"]), float(b["end"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("each break needs a start and an end") from None
        if not (np.isfinite(start) and np.isfinite(end)):
            raise ValueError("times must be numbers")
        start, end = max(0.0, start), min(end, duration) if duration else end
        if end - start < 0.5:
            raise ValueError("a break must end after it starts")
        kind = b.get("kind", "commercial")
        out.append({"start": round(start, 3), "end": round(end, 3), "kind": kind if kind in KINDS else "commercial",
                    "confidence": 1.0, "spots": [], "reasons": ["set by you"]})
    out.sort(key=lambda b: b["start"])
    if any(a["end"] > b["start"] + 0.001 for a, b in zip(out, out[1:])):
        raise ValueError("breaks may not overlap")
    return out
