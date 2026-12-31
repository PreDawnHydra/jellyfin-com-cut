"""Write a copy of a recording without its commercials. The original is never touched."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from . import media


def _keyframe_from(path: Path, info: media.Probe, t: float) -> float:
    """The first keyframe from `t` on: a copy without re-encoding can only start on one."""
    a = info.start + max(0.0, t - 3)
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals", f"{a}%{info.start + t + 6}",
         "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", "-i", str(path)],
        capture_output=True, text=True, check=False).stdout
    keys = []
    for line in out.splitlines():
        cell = line.split(",")
        if len(cell) >= 2 and "K" in cell[1] and cell[0] != "N/A":
            keys.append(float(cell[0]) - info.start)
    later = [k for k in keys if k >= t - 0.1]
    return min(later) if later else t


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
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".comcut-") as tmp:
        names = []
        for n, (a, b) in enumerate(parts):
            begin = _keyframe_from(source, info, a) if a > 0 else 0.0
            name = Path(tmp, f"{n}.ts")
            command = ["ffmpeg", "-v", "error", "-nostdin", "-y"]
            if begin > 0:
                command += ["-ss", f"{begin + 0.005:.3f}"]
            command += ["-i", str(source), "-t", f"{b - begin:.3f}", "-map", "0:v:0", "-map", "0:a?",
                        "-c", "copy", "-f", "mpegts", str(name)]
            subprocess.run(command, check=True)
            names.append(f"file '{name.name}'\n")
        Path(tmp, "list.txt").write_text("".join(names))
        done = Path(tmp, "whole" + target.suffix)
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "concat", "-safe", "0", "-i", str(Path(tmp, "list.txt")),
                        "-map", "0", "-c", "copy", str(done)], check=True)
        done.rename(target)
    return parts
