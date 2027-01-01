"""What Com-Cut knows about every recording: results, corrections and what they teach."""

from __future__ import annotations

import json
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path

import numpy as np

from . import fingerprint, health
from .captions import NOTHING
from .detect import ALGORITHM, SPOTS, Break, Repeat, Settings, detect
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
    extra TEXT,                       -- profile and curve for the review page, JSON
    station TEXT,                     -- the channel, see stream.py
    facts TEXT,                       -- what health.py wants to know, JSON
    padding TEXT,                     -- the padding Jellyfin used at the time, JSON; empty if nobody told us
    edited TEXT                       -- breaks were deleted from the file itself: when and how much, JSON
);
CREATE INDEX IF NOT EXISTS by_revision ON recordings (revision);
CREATE TABLE IF NOT EXISTS repeats (  -- the same audio in two recordings
    a INTEGER NOT NULL, a_start REAL NOT NULL, a_end REAL NOT NULL,
    b INTEGER NOT NULL, b_start REAL NOT NULL, b_end REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS repeats_a ON repeats (a);
CREATE INDEX IF NOT EXISTS repeats_b ON repeats (b);
CREATE TABLE IF NOT EXISTS identity (id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS padding (pre REAL NOT NULL, post REAL NOT NULL);  -- told by the plugin
CREATE TABLE IF NOT EXISTS exams (    -- how each version did on recordings that a person corrected
    recording INTEGER NOT NULL, algorithm INTEGER NOT NULL, skipped REAL NOT NULL, missed REAL NOT NULL,
    PRIMARY KEY (recording, algorithm)
);
"""
_ADDED = {"station": "TEXT", "facts": "TEXT", "padding": "TEXT", "edited": "TEXT"}  # columns that older databases lack


MANUAL = "Source: Manual"
# Results stored by 0.3.0 and older are worded differently.
_OLD_WORDING = [(re.compile(old), new) for old, new in (
    (r'"station logo missing (\d+%) of the time"', r'"Station logo: Absent \1"'),
    (r'"no captions"', '"Captions: None"'),
    (r'"different picture shape"', '"Aspect ratio: Changed"'),
    (r"\"(\d+ of \d+) parts have an advert's exact length\"", r'"Standard ad lengths: \1"'),
    (r'"black and silent at both ends"', '"Black and silence: Both ends"'),
    (r'"black and silent at the edge"', '"Black and silence: One end"'),
    (r'"(\d+ s) of adverts heard in other recordings"', r'"Seen in other recordings: \1"'),
    (r'"but most of this recording would be adverts"', '"Commercial time: Above expected range"'),
    (r'"ends before the scheduled start"', '"Schedule: Before start"'),
    (r'"starts after the scheduled end"', '"Schedule: After end"'),
    (r'"set by you"', f'"{MANUAL}"'))]

_CATEGORIES = {"shows": "Shows", "tv": "Shows", "tv shows": "Shows", "series": "Shows", "movies": "Movies", "films": "Movies",
               "sports": "Sports", "kids": "Kids", "news": "News", "other": "Other"}
_EPISODE = re.compile(r"\bS(\d{1,4})E(\d{1,4})\b", re.I)
_SEASON = re.compile(r"season (\d{1,4})", re.I)
_STAMP = re.compile(r"\d{4}[_-]\d\d[_-]\d\d(?:[_ T-]\d\d){0,3}")


def describe(path: str) -> dict:
    """Where a recording belongs in the library, read from its folders and its name."""
    *folders, file = Path(path).parts
    stem = Path(file).stem
    show = series_of(path)
    episode = _EPISODE.search(stem)
    season = next((int(m[1]) for f in folders if (m := _SEASON.fullmatch(f))), int(episode[1]) if episode else None)
    category = next((_CATEGORIES[f.lower()] for f in folders if f.lower() in _CATEGORIES), None)
    if category is None:
        category = "Shows" if season is not None else "Other"
    name = stem[episode.end():] if episode else stem
    if name.lower().startswith(show.lower()):
        name = name[len(show):]
    name = _STAMP.sub("", name).strip(" -–_.")
    return {"category": category, "show": show, "season": season, "episode": int(episode[2]) if episode else None, "name": name}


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
        self.db.execute("PRAGMA synchronous=NORMAL")  # waiting for the disk takes seconds on a busy NAS
        self.db.executescript(_SCHEMA)
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(recordings)")}
        for name, kind in _ADDED.items():
            if name not in have:
                self.db.execute(f"ALTER TABLE recordings ADD COLUMN {name} {kind}")
        if "edited" not in have:
            for row in self.db.execute("SELECT id, automatic, corrected FROM recordings").fetchall():
                texts = [row["automatic"], row["corrected"]]
                for old, new in _OLD_WORDING:
                    texts = [old.sub(new, t) if t else t for t in texts]
                self.db.execute("UPDATE recordings SET automatic = ?, corrected = ? WHERE id = ?", (*texts, row["id"]))
        # Padding set by hand counts. Otherwise the plugin tells what Jellyfin uses.
        self.padding_by_hand = settings.pre_padding > 0 or settings.post_padding > 0
        self._lengths: tuple[int, list[float]] = (-1, [])
        # Lets the plugin notice that this is a fresh database whose revisions mean nothing to it.
        self.db.execute("INSERT INTO identity SELECT ? WHERE NOT EXISTS (SELECT 1 FROM identity)", (secrets.token_hex(8),))
        self.identity: str = self.db.execute("SELECT id FROM identity").fetchone()[0]
        # A new version may judge better. The stored measurements make that quick.
        for row in self.db.execute("SELECT id, extra FROM recordings WHERE status = 'done'").fetchall():
            if json.loads(row["extra"] or "{}").get("algorithm") != ALGORITHM:
                self.db.execute("UPDATE recordings SET status = 'waiting' WHERE id = ?", (row["id"],))
        self.db.commit()

    # --- padding ---

    def padding(self) -> dict | None:
        """How early recordings start and how late they stop, or None if nobody said so yet."""
        if self.padding_by_hand:
            return {"pre": self.settings.pre_padding, "post": self.settings.post_padding, "by_hand": True}
        with self.lock:
            row = self.db.execute("SELECT pre, post FROM padding").fetchone()
        return {"pre": row["pre"], "post": row["post"], "by_hand": False} if row else None

    def set_padding(self, pre: float, post: float) -> list[int]:
        """Store what Jellyfin uses from now on. Returns the recordings that were judged without knowing it."""
        if self.padding_by_hand:
            return []
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x <= 7200 for x in (pre, post)):
            raise ValueError("padding must be between 0 and 7200 seconds")
        with self.lock:
            self.db.execute("DELETE FROM padding")
            self.db.execute("INSERT INTO padding VALUES (?, ?)", (pre, post))
            rows = self.db.execute("SELECT id FROM recordings WHERE status = 'done' AND padding IS NULL").fetchall()
            self.db.commit()
        return [r["id"] for r in rows]

    def _settings_for(self, row: sqlite3.Row) -> Settings:
        """The settings for one recording. It keeps the padding of its day when Jellyfin's changes later."""
        if self.padding_by_hand:
            return self.settings
        known = json.loads(row["padding"]) if row["padding"] else None
        if known is None and (now := self.padding()):
            known = [now["pre"], now["post"]]
            with self.lock:
                self.db.execute("UPDATE recordings SET padding = ? WHERE id = ?", (json.dumps(known), row["id"]))
                self.db.commit()
        return replace(self.settings, pre_padding=known[0], post_padding=known[1]) if known else self.settings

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
                "SELECT id, path, size, mtime, status, error, duration, analysed, revision, automatic, corrected, station, facts, edited "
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
                        "UPDATE recordings SET size = ?, mtime = ?, status = 'waiting', error = NULL, corrected = NULL, automatic = NULL, padding = NULL, edited = NULL WHERE id = ?",
                        (size, mtime, row["id"]))
                    self.db.execute("DELETE FROM exams WHERE recording = ?", (row["id"],))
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
        if breaks is None and row["edited"]:
            breaks = []  # the breaks are gone from the file, so there is nothing to go back to
        if breaks is not None:
            text = json.dumps(clean_breaks(breaks, row["duration"] or 0))
        with self.lock:
            self.db.execute("UPDATE recordings SET corrected = ?, revision = ? WHERE id = ?", (text, self._next_revision(), rid))
            # The answers of older versions were to another question.
            self.db.execute("DELETE FROM exams WHERE recording = ?", (rid,))
            self._mark(rid)
            self.db.commit()

    def requeue(self, rid: int, decode: bool) -> None:
        with self.lock:
            if decode:
                self.features_file(rid).unlink(missing_ok=True)
            self.db.execute("UPDATE recordings SET status = 'waiting', error = NULL WHERE id = ?", (rid,))
            self.db.commit()

    def replaced(self, rid: int, size: int, mtime: float, duration: float, removed: list[dict]) -> None:
        """The file of a recording was replaced by one without its breaks.

        What was known about the original moves to an entry of its own, as if that recording had been
        deleted: the adverts in it still help to recognise the same ones elsewhere.
        """
        columns = "size, mtime, duration, analysed, revision, automatic, corrected, extra, station, facts, padding, edited"
        with self.lock:
            row = self.get(rid)
            earlier = json.loads(row["edited"] or "{}")
            old = self.db.execute(f"INSERT INTO recordings (path, status, {columns}) SELECT path || '.original-' || revision || '-' || CAST(size AS TEXT), "
                                  f"'missing', {columns} FROM recordings WHERE id = ?", (rid,)).lastrowid
            self.db.execute("UPDATE repeats SET a = ? WHERE a = ?", (old, rid))
            self.db.execute("UPDATE repeats SET b = ? WHERE b = ?", (old, rid))
            self.db.execute("UPDATE exams SET recording = ? WHERE recording = ?", (old, rid))
            if self.features_file(rid).is_file():
                self.features_file(rid).replace(self.features_file(old))
            edited = {"when": time.time(), "breaks": earlier.get("breaks", 0) + len(removed),
                      "seconds": round(earlier.get("seconds", 0) + sum(b["end"] - b["start"] for b in removed), 1)}
            self.db.execute("UPDATE recordings SET size = ?, mtime = ?, duration = ?, status = 'waiting', error = NULL, automatic = NULL, corrected = '[]', "
                            "extra = NULL, facts = NULL, padding = '[0, 0]', edited = ?, revision = ? WHERE id = ?",
                            (size, mtime, duration, json.dumps(edited), self._next_revision(), rid))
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
            if row["id"] == rid or not row["automatic"] or row["edited"] or series_of(row["path"]) != series:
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

    def known_logo(self, path: str, station: str = "") -> np.ndarray | None:
        """The newest clear logo of this channel, or of this show where the channel is not known."""
        for row in self.all():
            if not row["automatic"] or row["path"] == path:
                continue
            if row["station"] != station if station else series_of(row["path"]) != series_of(path):
                continue
            try:
                with np.load(self.features_file(row["id"]), allow_pickle=False) as data:
                    if float(data["logo_quality"]) > 0.5:
                        return data["logo_template"].astype(np.float32)
            except (OSError, KeyError, ValueError):
                continue
        return None

    def lengths(self) -> list[float]:
        """Advert lengths that have become common here although they are not among the usual ones.

        Only clear cuts inside certain breaks count, and only the newest recordings, so a length that
        goes out of fashion is forgotten again.
        """
        revision = self.revision()
        if self._lengths[0] == revision:
            return self._lengths[1]
        found: list[tuple[float, int]] = []
        with self.lock:
            rows = self.db.execute("SELECT id, automatic, corrected, extra FROM recordings WHERE automatic IS NOT NULL ORDER BY mtime DESC LIMIT 60").fetchall()
        for row in rows:
            clear = np.array([(a + b) / 2 for a, b, strength in json.loads(row["extra"] or "{}").get("junctions", []) if strength >= 0.7])
            for b in self.breaks_of(row):
                if b["kind"] == "commercial" and b["confidence"] >= 0.9:
                    inside = clear[(clear >= b["start"] - 0.3) & (clear <= b["end"] + 0.3)]
                    found += [(float(x), row["id"]) for x in np.diff(inside) if 5 <= x <= 130]
        new: list[float] = []
        if found:
            length = np.array([x for x, _ in found])
            source = np.array([r for _, r in found])
            unusual = np.abs(length[:, None] - SPOTS).min(1) > 0.8
            for x in np.arange(5, 130, 0.5):
                near = np.abs(length - x) <= 0.3
                around = (np.abs(length - x) <= 4) & unusual
                # Often, in several recordings, and standing out from the lengths around it.
                if near.sum() >= 8 and len(np.unique(source[near])) >= 4 and near.sum() > 3 * around.sum() * 0.6 / 8 and np.abs(SPOTS - x).min() > 0.8:
                    new.append(round(float(np.median(length[near])), 1))
        kept: list[float] = []
        for x in sorted(new, key=lambda v: -(np.abs(length - v) <= 0.3).sum()):
            if len(kept) < 5 and all(abs(x - k) > 0.8 for k in kept):
                kept.append(x)
        self._lengths = revision, sorted(kept)
        return self._lengths[1]

    # --- looking after itself ---

    def _mark(self, rid: int) -> None:
        """Score the automatic breaks of a corrected recording against what the person said."""
        row = self.get(rid)
        if not row["corrected"] or not row["automatic"] or row["edited"]:
            return
        offered = [b for b in json.loads(row["automatic"]) if b["confidence"] >= self.settings.min_confidence]
        skipped, missed = difference(offered, json.loads(row["corrected"]))
        algorithm = json.loads(row["extra"] or "{}").get("algorithm", 0)
        self.db.execute("INSERT OR REPLACE INTO exams VALUES (?, ?, ?, ?)", (rid, algorithm, skipped, missed))

    def exam(self) -> dict | None:
        """How the newest version compares with the one before on the same corrected recordings."""
        with self.lock:
            versions = [r[0] for r in self.db.execute("SELECT DISTINCT algorithm FROM exams ORDER BY algorithm DESC LIMIT 2")]
            if len(versions) < 2:
                return None
            row = self.db.execute(
                "SELECT COUNT(*) n, SUM(a.skipped) s, SUM(a.missed) m, SUM(b.skipped) sb, SUM(b.missed) mb FROM exams a "
                "JOIN exams b ON a.recording = b.recording WHERE a.algorithm = ? AND b.algorithm = ?", versions).fetchone()
        if not row["n"]:
            return None
        return verdict(row["n"], row["s"], row["m"], row["sb"], row["mb"])

    def facts(self) -> list[health.Facts]:
        out = []
        for row in self.all():
            if row["status"] not in ("done", "missing") or not row["automatic"] or row["edited"]:
                continue
            known = json.loads(row["facts"] or "{}")
            offered = self.published(row)
            out.append(health.Facts(
                id=row["id"], title=title_of(row["path"]), channel=row["station"] or "", series=series_of(row["path"]),
                duration=row["duration"] or 0, adverts=sum(b["end"] - b["start"] for b in offered if b["kind"] == "commercial"),
                doubtful=len(self.breaks_of(row)) - len(offered), logo=known.get("logo", False), captions=known.get("captions", False),
                corrected=row["corrected"] is not None))
        return out

    def notices(self) -> list[dict]:
        return health.notices(self.facts(), self.lengths(), self.exam())

    @classmethod
    def rehearsal(cls, data: Path, settings: Settings) -> "Library":
        """A copy of the database to try things on. The measurements are shared, not copied."""
        if not (data / "comcut.db").is_file():
            raise FileNotFoundError(f"there is no Com-Cut database in {data}")
        folder = Path(tempfile.mkdtemp(prefix="comcut-"))
        source = sqlite3.connect(f"file:{(data / 'comcut.db').resolve().as_posix()}?mode=ro", uri=True)
        target = sqlite3.connect(folder / "comcut.db")
        with source, target:
            source.backup(target)
        source.close()
        target.close()
        (folder / "features").symlink_to((data / "features").resolve())
        library = cls(folder, settings)
        library.temporary = True
        return library

    temporary = False

    def judge(self, rid: int, features: Features) -> bool:
        """Find the breaks and store them. Returns whether what players are offered changed."""
        with self.lock:
            self.db.execute("UPDATE recordings SET duration = ? WHERE id = ?", (features.duration, rid))
            self.db.commit()
        row = self.get(rid)
        settings = self._settings_for(row).for_recording(row["mtime"], features.duration)
        result = detect(features, settings, self.repeats_for(rid), self.known_looks(rid), self.lengths())
        breaks = [as_dict(b) for b in result.breaks]
        step = 2
        curve = result.evidence[: len(result.evidence) // step * step].reshape(-1, step).mean(1)
        extra = {
            "algorithm": ALGORITHM, "profile": result.profile, "step": step,
            "curve": [round(float(x), 2) for x in curve],
            "gaps": [[round(float(a), 1), round(float(b), 1)] for a, b in features.gaps],
            "junctions": [[round(j.start, 2), round(j.end, 2), round(j.strength, 2)] for j in result.junctions],
        }
        facts = {"logo": features.logo_quality > 0.3, "captions": bool((features.captions > NOTHING).any())}
        with self.lock:
            before = self.get(rid)
            row_before = self.published(before) if before["automatic"] else None
            self._mark(rid)  # the answer that is about to be replaced, in case nobody scored it yet
            self.db.execute("UPDATE recordings SET status = 'done', error = NULL, analysed = ?, automatic = ?, extra = ?, station = ?, facts = ? WHERE id = ?",
                            (time.time(), json.dumps(breaks), json.dumps(extra), features.station, json.dumps(facts), rid))
            self._mark(rid)
            changed = row_before != self.published(self.get(rid))
            if changed:
                self.db.execute("UPDATE recordings SET revision = ? WHERE id = ?", (self._next_revision(), rid))
            self.db.commit()
        return changed

    def close(self) -> None:
        with self.lock:
            self.db.close()
        if self.temporary:
            shutil.rmtree(self.data, ignore_errors=True)


def difference(offered: list[dict], wanted: list[dict]) -> tuple[float, float]:
    """Seconds of show that would be skipped by mistake, and seconds of commercials left in."""
    def common(x, y):
        return sum(max(0.0, min(a["end"], b["end"]) - max(a["start"], b["start"])) for a in x for b in y)

    both = common(offered, wanted)
    length = [sum(b["end"] - b["start"] for b in x) for x in (offered, wanted)]
    return round(max(length[0] - both, 0.0), 2), round(max(length[1] - both, 0.0), 2)


def verdict(count: int, skipped: float, missed: float, skipped_before: float, missed_before: float) -> dict:
    """Losing a piece of the show is worse than watching an advert, so it counts three times."""
    now, before = 3 * skipped + missed, 3 * skipped_before + missed_before
    return {"recordings": count, "skipped": skipped, "missed": missed, "skipped_before": skipped_before,
            "missed_before": missed_before, "worse": now > before * 1.1 + 10}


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
            raise ValueError("The end must be after the start")
        kind = b.get("kind", "commercial")
        out.append({"start": round(start, 3), "end": round(end, 3), "kind": kind if kind in KINDS else "commercial",
                    "confidence": 1.0, "spots": [], "reasons": [MANUAL]})
    out.sort(key=lambda b: b["start"])
    if any(a["end"] > b["start"] + 0.001 for a, b in zip(out, out[1:])):
        raise ValueError("Breaks cannot overlap")
    return out
