"""Measurements taken from a recording: everything the detector needs, small enough to keep.

An hour of television becomes a few megabytes, so a recording is only ever decoded once. When the
library teaches the detector something new, old recordings are judged again from these files.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, fields
from pathlib import Path

import numpy as np

from . import captions, fingerprint, media, stream
from .logo import Corners

VERSION = 3
LEVEL_RATE = 100  # audio level measurements per second
log = logging.getLogger(__name__)


@dataclass
class Features:
    version: int
    rate: float  # video grid positions per second
    duration: float
    valid: np.ndarray  # grid positions that really had a picture
    luma: np.ndarray  # mean brightness
    bright: np.ndarray  # 95th percentile brightness: low means a black screen
    colour: np.ndarray  # mean colourfulness
    tint: np.ndarray  # mean blue and red difference, 128 is neutral, (n, 2)
    change: np.ndarray  # how different the picture is from the one before
    box: np.ndarray  # empty border on each side: left, right, top, bottom
    level: np.ndarray  # audio level in dB, LEVEL_RATE per second
    channels: np.ndarray  # audio channel count, once per second
    prints: np.ndarray  # audio fingerprint, one 32-bit word per hop
    logo_score: np.ndarray  # how strongly the station logo shows, once per second (NaN: no logo known)
    logo_quality: float
    logo_template: np.ndarray
    gaps: np.ndarray  # stretches without reception, (n, 2) seconds
    captions: np.ndarray  # style of the caption text arriving in each second, see captions.py (-1: unknown)
    restyled: np.ndarray  # the moments at which the caption style changes
    station: str = ""  # the channel, see stream.py

    def save(self, path: Path) -> None:
        tmp = path.with_suffix(".tmp.npz")
        np.savez_compressed(tmp, **{f.name: getattr(self, f.name) for f in fields(self)})
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: Path) -> "Features":
        with np.load(path, allow_pickle=False) as data:
            if int(data["version"]) != VERSION:
                raise ValueError("made by another version")
            values = {f.name: data[f.name] for f in fields(cls)}
        for name in ("version", "rate", "duration", "logo_quality", "station"):
            values[name] = values[name].item()
        return cls(**values)


class _Video:
    def __init__(self):
        self.rows: list[np.ndarray] = []
        self.previous: np.ndarray | None = None

    def __call__(self, block: bytes) -> None:
        w, h = media.VIDEO_W, media.VIDEO_H
        size = w * h * 3 // 2
        raw = np.frombuffer(block, np.uint8, len(block) // size * size).reshape(-1, size)
        luma = raw[:, : w * h].reshape(-1, h, w)
        chroma = raw[:, w * h :].astype(np.float32) - 128
        half = chroma.shape[1] // 2
        colour = np.sqrt(chroma[:, :half] ** 2 + chroma[:, half:] ** 2).mean(1)
        flat = luma.reshape(len(luma), -1)
        # The 95th percentile, not the maximum: a logo may stay lit on an otherwise black screen.
        bright = np.partition(flat[:, ::2], int(flat.shape[1] // 2 * 0.95), axis=1)[:, int(flat.shape[1] // 2 * 0.95)]
        signed = luma.astype(np.int16)
        before = np.concatenate([signed[:1] if self.previous is None else self.previous, signed[:-1]])
        change = np.abs(signed - before).mean((1, 2))
        self.previous = signed[-1:].copy()
        lit_col = np.partition(luma, h * 9 // 10, axis=1)[:, h * 9 // 10] > 28
        lit_row = np.partition(luma, w * 9 // 10, axis=2)[:, :, w * 9 // 10] > 28

        def border(lit):
            return np.where(lit.any(1), lit.argmax(1), 255)

        self.rows.append(np.column_stack([
            luma.mean((1, 2)), bright, colour, change,
            border(lit_col), border(lit_col[:, ::-1]), border(lit_row), border(lit_row[:, ::-1]),
            chroma[:, :half].mean(1) + 128, chroma[:, half:].mean(1) + 128,
        ]).astype(np.float32))


class _Audio:
    def __init__(self):
        self.level: list[np.ndarray] = []
        self.prints: list[np.ndarray] = []
        self.rest = np.zeros(0, np.float32)
        self.printer = fingerprint.Printer(media.AUDIO_RATE)

    def __call__(self, block: bytes) -> None:
        samples = np.frombuffer(block, "<i2", len(block) // 2).astype(np.float32) / 32768
        self.prints.append(self.printer.feed(samples))
        samples = np.concatenate([self.rest, samples])
        hop = media.AUDIO_RATE // LEVEL_RATE
        whole = len(samples) // hop * hop
        self.rest = samples[whole:]
        self.level.append((samples[:whole].reshape(-1, hop) ** 2).mean(1))


def _to_grid(times: np.ndarray, rate: float, count: int) -> np.ndarray:
    """For every grid position the index of the frame shown there, or -1 where there is none."""
    where = np.full(count, -1, np.int64)
    ok = np.isfinite(times)
    slot = np.round(times[ok] * rate).astype(np.int64)
    inside = (slot >= 0) & (slot < count)
    where[slot[inside]] = np.nonzero(ok)[0][inside]
    # Film material and lost frames leave short holes: keep showing the last frame, as a TV does.
    have = np.nonzero(where >= 0)[0]
    if len(have):
        last = np.maximum.accumulate(np.where(where >= 0, np.arange(count), -1))
        near = (last >= 0) & (np.arange(count) - last <= rate * 0.25)
        where[near] = where[last[near]]
    return where


def _resample(values: np.ndarray, value_time: np.ndarray, rate: float, count: int, fill) -> np.ndarray:
    out = np.full((count,) + values.shape[1:], fill, values.dtype)
    ok = np.isfinite(value_time)
    slot = np.floor(value_time[ok] * rate).astype(np.int64)
    inside = (slot >= 0) & (slot < count)
    out[slot[inside]] = values[ok][inside]
    return out


def extract(path, threads: int = 0, known_logo: np.ndarray | None = None) -> Features:
    info = media.probe(path)
    video, corners, audio = _Video(), Corners(), _Audio()
    vpts, lpts, apts, alen, achan = media.decode(path, info, video, corners.feed, audio, threads)
    rate = info.fps / 2 if info.fps > 40 else info.fps
    limit = info.duration + 30

    rows = np.concatenate(video.rows)
    n = min(len(rows), len(vpts))
    clock = media.repair_clock(vpts[:n], 1 / rate, limit)
    if not np.isfinite(clock.time).any():
        raise media.MediaError(f"{Path(path).name} has no usable timestamps")
    duration = max(info.duration, float(np.nanmax(clock.time)))
    if duration > np.nanmax(clock.time) + 600:  # a damaged last packet can claim any length
        duration = float(np.nanmax(clock.time))
    count = int(np.ceil(duration * rate)) + 1
    where = _to_grid(clock.time, rate, count)
    valid = where >= 0
    table = rows[np.maximum(where, 0)]
    table[~valid] = 0
    change = table[:, 3].copy()
    change[1:][where[1:] == where[:-1]] = 0  # a frame shown again has not changed

    seconds = int(np.ceil(duration)) + 1
    gaps = [g for g in clock.gaps if g[1] - g[0] > 1]

    level = np.full(int(np.ceil(duration * LEVEL_RATE)) + 1, np.nan, np.float32)
    channels = np.zeros(seconds, np.int8)
    prints = np.zeros(int(np.ceil(duration * fingerprint.RATE)) + 1, np.uint32)
    if len(apts):
        aclock = media.repair_clock(apts, alen, limit)
        content = np.concatenate([[0.0], np.cumsum(alen)])  # seconds of audio decoded so far
        good = np.isfinite(aclock.time)

        def when(position):
            """Recording time of a position in the decoded audio."""
            packet = np.clip(np.searchsorted(content, position, "right") - 1, 0, len(apts) - 1)
            return np.where(good[packet], aclock.time[packet] + position - content[packet], np.nan)

        power = np.concatenate(audio.level) if audio.level else np.zeros(0, np.float32)
        db = (10 * np.log10(power + 1e-9)).astype(np.float32)
        level = _resample(db, when((np.arange(len(db)) + 0.5) / LEVEL_RATE), LEVEL_RATE, len(level), np.nan)
        words = np.concatenate(audio.prints) if audio.prints else np.zeros(0, np.uint32)
        prints = _resample(words, when((np.arange(len(words)) + 0.5) / fingerprint.RATE), fingerprint.RATE, len(prints), 0)
        channels = _resample(achan.astype(np.int8), aclock.time, 1, seconds, 0)

    logo_clock = np.interp(lpts, vpts[:n][np.isfinite(clock.time)], clock.time[np.isfinite(clock.time)],
                           left=np.nan, right=np.nan) if len(lpts) else lpts
    try:
        styles, restyled = captions.read(path, info, seconds, limit)
    except (ValueError, IndexError, OSError) as exc:  # a welcome extra, not worth failing for
        log.warning("Captions of %s could not be read: %s", Path(path).name, exc)
        styles, restyled = np.full(seconds, captions.UNKNOWN, np.int8), np.zeros(0)
    score, quality, template = corners.finish(logo_clock, seconds, known_logo)
    return Features(
        version=VERSION, rate=rate, duration=duration, valid=valid,
        luma=table[:, 0].astype(np.float16), bright=table[:, 1].astype(np.uint8),
        colour=table[:, 2].astype(np.float16), tint=np.round(table[:, 8:10]).astype(np.uint8), change=change.astype(np.float16),
        box=table[:, 4:8].astype(np.uint8), level=level.astype(np.float16), channels=channels,
        prints=prints, logo_score=score.astype(np.float16), logo_quality=quality, logo_template=template,
        gaps=np.array(gaps, np.float64).reshape(-1, 2), captions=styles, restyled=restyled,
        station=stream.station(path),
    )
