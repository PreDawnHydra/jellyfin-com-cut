"""Watch the recordings folder and analyse what is finished, one recording at a time."""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

from . import features, stream
from .library import VIDEO_TYPES, Library
from .media import MediaError

log = logging.getLogger("comcut")


def whoami() -> str:
    return f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else "unknown"


class Service(threading.Thread):
    def __init__(self, library: Library, folder: Path, threads: int = 0, settle: float = 120, every: float = 30):
        super().__init__(daemon=True, name="analysis")
        self.library, self.folder = library, folder
        self.threads, self.settle, self.every = threads, settle, every
        self.current: dict | None = None
        self.folder_ok = True
        self.folder_problem = ""
        self.wake = threading.Event()
        self.second_look: set[int] = set()  # recordings to judge again after someone's correction
        self.told: set[str] = set()  # notices that are in the log already
        self.stopping = False

    def trouble(self, text: str) -> None:
        if text != self.folder_problem:
            log.warning("%s", text)
        self.folder_ok, self.folder_problem = False, text

    def scan(self) -> None:
        """Note every finished recording. A file still growing is left for a later round."""
        if not self.folder.is_dir():
            self.trouble(f"The recordings folder {self.folder} is not there")
            return
        seen: dict[str, tuple[int, float]] = {}
        busy: set[str] = set()
        failed: list[OSError] = []
        now = time.time()
        for root, dirs, files in os.walk(self.folder, onerror=failed.append):
            dirs[:] = [d for d in dirs if not d.startswith((".", "#", "@"))]
            for name in files:
                if name.startswith(".") or Path(name).suffix.lower() not in VIDEO_TYPES:
                    continue
                full = Path(root, name)
                try:
                    info = full.stat()
                except OSError:
                    continue
                path = full.relative_to(self.folder).as_posix()
                if now - info.st_mtime < self.settle or info.st_size == 0:
                    busy.add(path)
                else:
                    seen[path] = (info.st_size, info.st_mtime)
        if failed or (not seen and not busy and any(r["status"] != "missing" for r in self.library.all())):
            # A share that failed to mount looks exactly like everything having been deleted.
            if any(isinstance(exc, PermissionError) for exc in failed):
                self.trouble(f"Com-Cut may not read all of the recordings folder. It runs as user {whoami()}; "
                             "set `user:` in the compose file to one that may")
            else:
                self.trouble(f"Could not read all of {self.folder}; keeping what is known")
            return
        self.folder_ok, self.folder_problem = True, ""
        for row in self.library.all():
            if row["path"] in busy:
                seen[row["path"]] = (row["size"], row["mtime"])
        new = self.library.sync(seen)
        if new:
            log.info("%d new recording%s", new, "" if new == 1 else "s")

    def analyse(self, row) -> None:
        rid, path = row["id"], self.folder / row["path"]
        started = time.time()
        self.current = {"id": rid, "path": row["path"], "since": started}
        log.info("Analysing %s", row["path"])
        try:
            if not os.access(path, os.R_OK):
                raise MediaError(f"Com-Cut may not read this file. It runs as user {whoami()}; set `user:` in the compose file "
                                 "to one that may, then press Analyse again")
            store = self.library.features_file(rid)
            try:
                f = features.Features.load(store)
            except (OSError, ValueError, KeyError):
                f = features.extract(path, self.threads, self.library.known_logo(row["path"], stream.station(path)))
                f.save(store)
            shared = self.library.index_repeats(rid, f.prints)
            self.library.judge(rid, f)
            breaks = [b for b in self.library.breaks_of(self.library.get(rid)) if b["kind"] == "commercial"]
            log.info("Found %d breaks, %.0f s in all, in %s (took %.0f s)", len(breaks),
                     sum(b["end"] - b["start"] for b in breaks), row["path"], time.time() - started)
            self.reconsider(shared)
            self.report()
        except MediaError as exc:
            log.warning("%s: %s", row["path"], exc)
            self.library.fail(rid, str(exc))
        except Exception as exc:
            log.exception("Could not analyse %s", row["path"])
            self.library.fail(rid, f"{type(exc).__name__}: {exc}")
        finally:
            self.current = None

    def report(self) -> None:
        """Put new notices in the log as well, for those who look there."""
        now = {n["text"] for n in self.library.notices()}
        for text in sorted(now - self.told):
            log.warning("%s", text)
        self.told = now

    def reconsider(self, shared: set[int]) -> None:
        """Judge recordings again that share audio with a new one: it may settle old doubts."""
        for rid in sorted(shared, reverse=True)[:20]:
            row = self.library.get(rid)
            if self.stopping or row is None or row["corrected"] or row["status"] != "done":
                continue
            try:
                if self.library.judge(rid, features.Features.load(self.library.features_file(rid))):
                    log.info("Improved %s", row["path"])
            except (OSError, ValueError, KeyError):
                continue

    def look_again(self) -> None:
        while self.second_look and not self.stopping:
            self.reconsider({self.second_look.pop()})

    def run(self) -> None:
        while not self.stopping:
            try:
                self.scan()
                self.look_again()
                while not self.stopping and (row := self.library.next_waiting()) is not None:
                    self.analyse(row)
                    self.look_again()
                    self.scan()
            except Exception:
                log.exception("Something went wrong while looking for recordings")
            self.wake.wait(self.every)
            self.wake.clear()

    def stop(self) -> None:
        self.stopping = True
        self.wake.set()
