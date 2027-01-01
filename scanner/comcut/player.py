"""Pictures and playable video from recordings, made on request.

Broadcast video (MPEG-2, AC-3) does not play in a browser. It is converted while it is being watched,
from wherever the viewer jumps to, so nothing has to be prepared or stored.
"""

from __future__ import annotations

import math
import os
import subprocess
import threading
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path

from . import media

TILE_W, TILE_H = 160, 90
COLUMNS = 20
_MOST_TILES = 720
# The shape a viewer sees: broadcast pixels are rarely square.
_SHAPE = "scale='2*trunc(min({w},{h}*dar)/2)':'2*trunc(min({h},{w}/dar)/2)':flags=area"
_TILE = _SHAPE.format(w=TILE_W, h=TILE_H)
_SIZES = {"tile": _TILE, "small": _SHAPE.format(w=320, h=180)}


def film_layout(duration: float) -> dict:
    """How the pictures of a filmstrip are arranged: one every `step` seconds, row by row."""
    step = max(10, math.ceil(duration / _MOST_TILES / 5) * 5)
    count = int(duration // step) + 1
    return {"step": step, "count": count, "columns": COLUMNS, "width": TILE_W, "height": TILE_H}


class Busy(RuntimeError):
    """Too many conversions at once."""


class Player:
    def __init__(self, folder: Path, data: Path):
        self.folder = folder
        self.films = data / "film"
        self.cache: OrderedDict[tuple, bytes] = OrderedDict()
        self.probes: dict[tuple, media.Probe] = {}
        self.lock = threading.Lock()
        self.frames = threading.Semaphore(2)
        self.streams = threading.Semaphore(3)

    def probe(self, row) -> media.Probe:
        key = (row["id"], row["mtime"])
        with self.lock:
            known = self.probes.get(key)
        if known is None:
            known = media.probe(self.folder / row["path"])
            with self.lock:
                if len(self.probes) > 200:
                    self.probes.clear()
                self.probes[key] = known
        return known

    # --- single pictures ---

    def frame(self, row, t: float, size: str = "small") -> bytes | None:
        """The picture at `t`, or rather the nearest keyframe, which is several times faster."""
        if size not in _SIZES:
            raise ValueError("unknown size")
        key = (row["id"], row["mtime"], round(t, 2), size)
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
        command = ["ffmpeg", "-v", "error", "-nostdin", "-skip_frame", "nokey", "-noaccurate_seek", "-ss", f"{t:.3f}", "-i", str(self.folder / row["path"]),
                   "-frames:v", "1", "-an", "-vf", f"{_SIZES[size]},setsar=1", "-c:v", "mjpeg", "-q:v", "5", "-f", "image2pipe", "-"]
        with self.frames:
            try:
                picture = subprocess.run(command, capture_output=True, timeout=30, check=False).stdout
            except subprocess.TimeoutExpired:
                return None
        if not picture:
            return None
        with self.lock:
            self.cache[key] = picture
            while len(self.cache) > 600:
                self.cache.popitem(last=False)
        return picture

    # --- filmstrips ---

    def film_file(self, row) -> Path:
        return self.films / f"{row['id']}-{int(row['mtime'])}.jpg"

    def make_film(self, row) -> bool:
        """One picture every few seconds in a single file, so that dragging along a recording is instant."""
        target = self.film_file(row)
        if target.is_file() or not row["duration"]:
            return target.is_file()
        layout = film_layout(row["duration"])
        rows = math.ceil(layout["count"] / COLUMNS)
        info = self.probe(row)
        self.films.mkdir(parents=True, exist_ok=True)
        for old in self.films.glob(f"{row['id']}-*.jpg"):
            old.unlink(missing_ok=True)
        draft = target.with_suffix(".tmp")
        step = layout["step"]
        filters = (f"setpts=PTS-{info.start}/TB,fps=fps=1/{step}:start_time=0,"
                   f"{_TILE},pad={TILE_W}:{TILE_H}:-1:-1,setsar=1,"
                   f"tile={COLUMNS}x{rows}")
        try:
            subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-threads", "2", "-skip_frame", "nokey", "-copyts", "-i", str(self.folder / row["path"]),
                            "-an", "-sn", "-dn", "-vf", filters, "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "6", "-f", "image2", str(draft)],
                           capture_output=True, timeout=1800, check=False)
            if draft.is_file() and draft.stat().st_size:
                os.replace(draft, target)
                return True
            return False
        finally:
            draft.unlink(missing_ok=True)

    def forget_films(self, keep: set[str]) -> None:
        """Remove the filmstrips of recordings that are gone."""
        if self.films.is_dir():
            for file in self.films.glob("*.jpg"):
                if file.name not in keep:
                    file.unlink(missing_ok=True)

    # --- video ---

    @contextmanager
    def stream(self, row, start: float, stop: float):
        """Playable video of a stretch, as it is converted. Times in it count from `start`."""
        if not self.streams.acquire(timeout=5):
            raise Busy
        process = None
        try:
            info = self.probe(row)
            heavy = info.codec == "mpeg2video" and info.height >= 720
            zero = info.start + start
            command = ["ffmpeg", "-v", "error", "-nostdin", "-copyts"]
            if heavy:
                command += ["-lowres", "1"]
            # A jump can land on the keyframe after the spot, so aim earlier and drop what comes before it.
            early = max(start - 1.5, 0)
            command += ["-ss", f"{early:.3f}", "-t", f"{stop - early:.3f}", "-i", str(self.folder / row["path"])]
            if not info.has_audio:
                command += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-shortest"]
            picture = f"trim=start={zero:.3f}," + ("" if heavy else "bwdif=mode=send_frame:deint=interlaced,")
            picture += "scale='2*trunc(min(480,ih)*dar/2)':'2*trunc(min(480,ih)/2)':flags=fast_bilinear,setsar=1,format=yuv420p"
            command += [
                "-map", "0:v:0", "-map", "0:a:0" if info.has_audio else "1:a:0", "-vf", picture,
                "-c:v", "libx264", "-profile:v", "baseline", "-level", "3.1", "-preset", "ultrafast", "-tune", "zerolatency", "-crf", "25",
                "-g", "15", "-fps_mode", "passthrough",
                "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "112k", "-af", f"atrim=start={zero:.3f},aresample=async=1000" if info.has_audio else "anull",
                "-output_ts_offset", f"{-zero:.3f}", "-avoid_negative_ts", "disabled",
                "-movflags", "frag_keyframe+empty_moov+default_base_moof+frag_discont", "-f", "mp4", "pipe:1"]
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            yield process.stdout
        finally:
            if process is not None:
                process.kill()
                process.stdout.close()
                process.wait()
            self.streams.release()


def sound_levels(features_file: Path) -> bytes:
    """Loudness twenty times a second as one byte each: 0 is silence, 255 is full volume."""
    import numpy as np

    from .features import LEVEL_RATE

    with np.load(features_file, allow_pickle=False) as data:
        level = data["level"].astype(np.float32)
    hop = LEVEL_RATE // 20
    level = np.nan_to_num(level[: len(level) // hop * hop], nan=-90).reshape(-1, hop).max(1)
    return np.round(np.clip((level + 60) / 55, 0, 1) * 255).astype(np.uint8).tobytes()


def film_info(path: Path, duration: float | None) -> dict | None:
    return film_layout(duration) if duration and path.is_file() else None


