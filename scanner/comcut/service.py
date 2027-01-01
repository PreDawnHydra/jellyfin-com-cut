"""Watch the recordings folder and analyse what is finished, one recording at a time."""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from pathlib import Path

from . import export, features, stream
from .library import VIDEO_TYPES, Library
from .media import MediaError
from .player import Player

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
        self.player = Player(folder, library.data)
        self.wanted_films: list[int] = []  # filmstrips someone is waiting for
        self.no_film: set[str] = set()
        self.edits: dict[int, dict] = {}  # recordings to delete breaks from, and how that is going
        self.approved: dict[int, str] = {}  # the breaks as they were when deleting them was confirmed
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
            self.trouble(f"Recordings folder not found: {self.folder}")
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
                self.trouble(f"No read permission for the recordings folder. Scanner user: {whoami()}. Set `user:` in the compose file to an account with access.")
            else:
                self.trouble(f"Recordings folder not readable: {self.folder}")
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
        self.current = {"id": rid, "path": row["path"], "since": started, "task": "analysis"}
        log.info("Analysing %s", row["path"])
        try:
            if not os.access(path, os.R_OK):
                raise MediaError(f"No read permission for this file. Scanner user: {whoami()}. Set `user:` in the compose file to an account with access.")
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
            self.make_film(rid)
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
        now = {f"{n['title']}. {n['text']}" for n in self.library.notices()}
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

    # --- filmstrips ---

    def make_film(self, rid: int) -> None:
        row = self.library.get(rid)
        if row is None or row["status"] == "missing":
            return
        try:
            if not self.player.make_film(row):
                self.no_film.add(self.player.film_file(row).name)
        except Exception as exc:  # a convenience, not worth failing for
            log.warning("No filmstrip for %s: %s", row["path"], exc)
            self.no_film.add(self.player.film_file(row).name)

    def missing_film(self) -> int | None:
        """The next recording without a filmstrip: one that someone opened, or else the newest."""
        while self.wanted_films:
            return self.wanted_films.pop()
        for row in self.library.all():
            if row["status"] == "done":
                file = self.player.film_file(row)
                if file.name not in self.no_film and not file.is_file():
                    return row["id"]
        return None

    # --- deleting breaks from a file ---

    def request_edit(self, row) -> None:
        self.edits[row["id"]] = {"state": "queued"}
        self.approved[row["id"]] = row["corrected"]
        self.wake.set()

    def next_edit(self) -> int | None:
        return next((rid for rid, e in self.edits.items() if e["state"] == "queued"), None)

    def edit(self, rid: int) -> None:
        """Replace a recording by one without its breaks. The original stays until the new file has been checked."""
        row = self.library.get(rid)
        state = self.edits[rid]
        draft = None
        self.current = {"id": rid, "path": row["path"], "since": time.time(), "task": "edit"}
        log.info("Deleting breaks from %s", row["path"])
        try:
            file = self.folder / row["path"]
            if reason := export.obstacle(self.folder, row["path"]):
                raise export.EditError(reason)
            if row["corrected"] is None or row["corrected"] != self.approved.pop(rid, None):
                raise export.EditError("The breaks have changed since deletion was confirmed.")
            before = file.stat()
            if before.st_size != row["size"] or abs(before.st_mtime - row["mtime"]) > 2:
                raise export.EditError("The file has changed since it was analyzed.")
            if not export.room_for(file):
                raise export.EditError("Not enough free disk space.")
            try:
                known = features.Features.load(self.library.features_file(rid))
            except (OSError, ValueError, KeyError):
                raise export.EditError("Analysis data is missing. Analyze the recording again first.") from None
            breaks = self.library.published(row)
            state["state"] = "writing"
            draft = file.with_name(f".comcut-{rid}{file.suffix}")
            draft.unlink(missing_ok=True)
            parts = export.cut(file, draft, breaks)
            state["state"] = "verifying"
            made = features.extract(draft, self.threads, known.logo_template if known.logo_quality > 0.5 else None)
            if wrong := export.same_content(known, made, parts):
                raise export.EditError(f"Verification failed. {wrong}")
            if self.stopping:
                raise export.EditError("Interrupted by a restart.")
            now = file.stat()
            if (now.st_size, now.st_mtime) != (before.st_size, before.st_mtime):
                raise export.EditError("The file has changed in the meantime.")
            os.chmod(draft, before.st_mode & 0o7777)
            try:
                os.chown(draft, before.st_uid, before.st_gid)
            except OSError:
                pass  # only root may give files away
            # A little later than before: Jellyfin takes that as a sign to read the file again.
            os.utime(draft, (before.st_atime, before.st_mtime + 5))
            with open(draft, "rb+") as handle:
                os.fsync(handle.fileno())
            os.replace(draft, file)
            after = file.stat()
            self.library.replaced(rid, after.st_size, after.st_mtime, made.duration, breaks)
            made.save(self.library.features_file(rid))
            self.library.index_repeats(rid, made.prints)
            self.library.judge(rid, made)
            self.make_film(rid)
            del self.edits[rid]
            log.info("Deleted %d breaks from %s: %.1f GB before, %.1f GB now", len(breaks), row["path"], before.st_size / 1e9, after.st_size / 1e9)
        except (export.EditError, MediaError, OSError, ValueError) as exc:
            text = str(exc) if isinstance(exc, (export.EditError, MediaError)) else f"{type(exc).__name__}: {exc}"
            self.edits[rid] = {"state": "failed", "error": text}
            log.warning("Breaks were not deleted from %s: %s", row["path"], text)
        except Exception as exc:
            self.edits[rid] = {"state": "failed", "error": f"{type(exc).__name__}: {exc}"}
            log.exception("Breaks were not deleted from %s", row["path"])
        finally:
            if draft is not None:
                try:
                    draft.unlink(missing_ok=True)
                except OSError:
                    pass
            self.current = None

    def clear_drafts(self) -> None:
        """Remove what an interrupted edit left behind."""
        for root, dirs, files in os.walk(self.folder):
            if os.access(root, os.W_OK):
                for name in files:
                    if name.startswith(".comcut-"):
                        Path(root, name).unlink(missing_ok=True)
                for name in dirs:
                    if name.startswith(".comcut-"):
                        shutil.rmtree(Path(root, name), ignore_errors=True)
            dirs[:] = [d for d in dirs if not d.startswith((".", "#", "@"))]

    def look_again(self) -> None:
        while self.second_look and not self.stopping:
            self.reconsider({self.second_look.pop()})

    def work(self) -> bool:
        """Do the most urgent thing. Returns whether there was anything."""
        if (rid := self.next_edit()) is not None:
            self.edit(rid)
        elif self.wanted_films:
            self.make_film(self.missing_film())
        elif (row := self.library.next_waiting()) is not None:
            self.analyse(row)
        elif (rid := self.missing_film()) is not None:
            self.make_film(rid)
        else:
            return False
        return True

    def run(self) -> None:
        self.clear_drafts()
        while not self.stopping:
            try:
                self.scan()
                self.look_again()
                while not self.stopping and self.work():
                    self.look_again()
                    self.scan()
                self.player.forget_films({self.player.film_file(r).name for r in self.library.all() if r["status"] != "missing"})
            except Exception:
                log.exception("Something went wrong while looking for recordings")
            self.wake.wait(self.every)
            self.wake.clear()

    def stop(self) -> None:
        self.stopping = True
        self.wake.set()
