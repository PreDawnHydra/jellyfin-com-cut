"""Write a recording without its breaks: as a copy, or to take the place of the original.

Nothing is encoded again, so a part can only start at a keyframe, about twice a second in broadcasts.
Each part starts at the last keyframe before the programme resumes: a trace of the break may stay,
but nothing of the programme is lost.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from . import media
from .features import LEVEL_RATE, Features

EDITABLE = {".ts", ".m2ts", ".mts"}


class EditError(RuntimeError):
    """The file was not changed, and this is why."""


def _keyframes(path: Path, info: media.Probe, a: float, b: float) -> list[float]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals", f"{info.start + max(a, 0)}%{info.start + b}",
         "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", "-i", str(path)],
        capture_output=True, text=True, check=False).stdout
    keys = []
    for line in out.splitlines():
        cell = line.split(",")
        if len(cell) >= 2 and "K" in cell[1] and cell[0] != "N/A":
            keys.append(float(cell[0]) - info.start)
    return sorted(keys)


def _copy(source: Path, target: Path, seek: float, length: float, begin: float | None = None) -> None:
    """Copy a stretch with its original times. Sound from before `begin`, a time in the file, is left out."""
    command = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-copyts"]
    if seek > 0:
        command += ["-ss", f"{seek:.3f}"]
    command += ["-t", f"{length:.3f}", "-i", str(source), "-map", "0:v:0", "-map", "0:a?", "-map", "0:s?",
                "-c", "copy", "-copy_unknown", *(["-bsf:a", f"noise=drop='lt(pts*tb\\,{begin:.3f})'"] if begin is not None else []),
                "-muxdelay", "0", "-muxpreload", "0", "-f", "mpegts", str(target)]
    subprocess.run(command, check=True)


def _first_picture(path: Path) -> float | None:
    """The time of the first keyframe in a part that kept its original times."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+3", "-show_entries", "packet=pts_time,flags",
         "-of", "csv=p=0", "-i", str(path)], capture_output=True, text=True, check=False).stdout
    for line in out.splitlines():
        cell = line.split(",")
        if len(cell) >= 2 and "K" in cell[1] and cell[0] != "N/A":
            return float(cell[0])
    return None


def _seek_for(source: Path, info: media.Probe, t: float, folder: Path) -> tuple[float, float]:
    """Where to jump so that copying starts at the last keyframe before `t`, and where that keyframe is.

    A jump in a transport stream can land on a later keyframe than asked for, so the result is checked.
    """
    keys = [k for k in _keyframes(source, info, t - 6, t + 1) if k <= t + 0.02]
    if not keys:
        raise EditError("No keyframe was found before the end of a break.")
    sample = folder / "sample.ts"
    for seek in [k + 0.005 for k in reversed(keys[-4:])] + [max(t - s, 0) for s in (3, 4, 5)]:
        _copy(source, sample, seek, 2)
        first = _first_picture(sample)
        if first is not None and first - info.start <= t + 0.02:
            return seek, max(first - info.start, 0.0)
    raise EditError("The recording cannot be cut at the end of a break.")


def keep(breaks: list[dict], duration: float) -> list[tuple[float, float]]:
    """The parts between the breaks."""
    parts, at = [], 0.0
    for b in sorted(breaks, key=lambda b: b["start"]):
        if b["start"] - at > 1:
            parts.append((at, b["start"]))
        at = max(at, b["end"])
    if duration - at > 1:
        parts.append((at, duration))
    return parts


def cut(source: Path, target: Path, breaks: list[dict]) -> list[tuple[float, float]]:
    """Write `target` without the breaks. Returns the parts of `source` that are in it."""
    source, target = Path(source), Path(target)
    if target.exists():
        raise FileExistsError(f"{target} already exists")
    if not breaks:
        raise ValueError("there is nothing to cut")
    info = media.probe(source)
    parts = keep(breaks, info.duration)
    if not parts:
        raise ValueError("nothing would be left")
    target.parent.mkdir(parents=True, exist_ok=True)
    kept = []
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".comcut-") as tmp:
        names = []
        for n, (a, b) in enumerate(parts):
            seek, begin = _seek_for(source, info, a, Path(tmp)) if a > 0 else (0.0, 0.0)
            # A little more at the end: pictures are not stored in the order they are shown.
            stop = min(b + 0.1, info.duration + 1)
            name = Path(tmp, f"{n}.ts")
            _copy(source, name, seek, stop - seek, info.start + begin if begin > 0 else None)
            names.append(f"file '{name.name}'\n")
            kept.append((begin, b))
        Path(tmp, "list.txt").write_text("".join(names))
        done = Path(tmp, "whole" + target.suffix)
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "concat", "-safe", "0", "-i", str(Path(tmp, "list.txt")),
                        "-map", "0", "-c", "copy", "-copy_unknown", str(done)], check=True)
        done.rename(target)
    return kept


# --- taking the place of the original ---


def obstacle(folder: Path, path: str) -> str | None:
    """Why breaks cannot be deleted from a recording, or None if they can."""
    file = folder / path
    place = file.parent if file.parent.is_dir() else folder
    if os.statvfs(place).f_flag & os.ST_RDONLY:
        return "The recordings folder is read-only."
    if not os.access(place, os.W_OK) or (file.exists() and not os.access(file, os.W_OK)):
        return "The scanner has no write permission for this recording."
    if file.suffix.lower() not in EDITABLE:
        return f"{file.suffix} files cannot be edited."
    if file.is_symlink():
        return "Symbolic links cannot be edited."
    return None


def same_content(before: Features, after: Features, parts: list[tuple[float, float]]) -> str | None:
    """Compare the new file with the parts of the original it should consist of. Returns what is wrong, if anything.

    Both were measured on a clock that survives damaged timestamps, so this does not repeat a mistake
    that was made while cutting.
    """
    wanted = sum(b - a for a, b in parts)
    if abs(after.duration - wanted) > 1 + 0.5 * len(parts):
        return f"It is {after.duration:.1f} s long instead of {wanted:.1f} s."
    if abs(before.rate - after.rate) > 0.01:
        return "The frame rate differs."
    rate = before.rate
    old_sound = np.maximum(np.nan_to_num(before.level.astype(np.float32), nan=-90), -70)
    new_sound = np.maximum(np.nan_to_num(after.level.astype(np.float32), nan=-90), -70)
    clock = lambda t: f"{int(t) // 3600}:{int(t) // 60 % 60:02}:{int(t) % 60:02}"
    compared = False
    at = lag = 0.0  # lag: how much later things come than they should, a few frames more at every join
    for a, b in parts:
        size = min(20.0, b - a - 0.5)
        checked = 0
        for offset in sorted({0.25, max((b - a - size) / 2, 0.25), max(b - a - size - 0.25, 0.25)}):
            x = before.luma[int((a + offset) * rate) : int((a + offset + size) * rate)].astype(np.float32)
            s = old_sound[int((a + offset) * LEVEL_RATE) : int((a + offset + size) * LEVEL_RATE)]
            slack = 1.0
            if len(x) >= rate and x.std() >= 1:  # a still picture would fit anywhere
                fit, shift = _best_fit(x, after.luma, (at + offset + lag) * rate, rate)
                if fit < 0.95:
                    return f"The picture differs at {clock(a + offset)}."
                lag += shift / rate
                slack = 0.15
                checked += 1
            if len(s) >= LEVEL_RATE and s.std() >= 1:
                fit, _ = _best_fit(s, new_sound, (at + offset + lag) * LEVEL_RATE, slack * LEVEL_RATE)
                if fit < 0.9:
                    return f"The sound differs at {clock(a + offset)}."
                checked += 1
        if not checked and b - a > 20:
            return f"Nothing to compare between {clock(a)} and {clock(b)}."
        compared |= checked > 0
        at += b - a
    return None if compared else "Nothing to compare."


def _best_fit(piece: np.ndarray, whole: np.ndarray, start: float, slack: float) -> tuple[float, int]:
    """How well `piece` matches `whole` around `start`, from 0 to 1, and how far from there."""
    best, where = 0.0, 0
    for shift in sorted(range(-int(slack), int(slack) + 1), key=abs):
        i = int(start) + shift
        other = whole[i : i + len(piece)].astype(np.float32) if i >= 0 else piece[:0]
        if len(other) == len(piece) and other.std() > 0:
            fit = float(np.corrcoef(piece, other)[0, 1])
            if fit > best + 1e-4:
                best, where = fit, shift
    return best, where


def room_for(file: Path) -> bool:
    """The parts and the finished file exist side by side for a while."""
    return shutil.disk_usage(file.parent).free > 2.1 * file.stat().st_size + 100e6
