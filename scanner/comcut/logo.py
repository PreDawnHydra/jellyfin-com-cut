"""Learn the station logo from the recording itself and tell when it is on screen.

Nothing is configured per channel. The corners of the picture are sampled once a second; edges that
sit in the same place, in the same direction, for most of the recording belong to the logo.
"""

from __future__ import annotations

import numpy as np

from .media import LOGO_H, LOGO_W

CW, CH = 136, 64  # each corner; logos sit well inside
_CLIP = 24.0


def _corners(frames: np.ndarray) -> np.ndarray:
    top, bottom = frames[:, :CH], frames[:, -CH:]
    return np.stack([top[:, :, :CW], top[:, :, -CW:], bottom[:, :, :CW], bottom[:, :, -CW:]], 1)


def _edges(corners: np.ndarray) -> np.ndarray:
    """Clipped horizontal and vertical gradients, so one contrasty scene cannot outvote the rest."""
    c = corners.astype(np.float32)
    gx = np.zeros_like(c)
    gy = np.zeros_like(c)
    gx[..., 1:-1] = c[..., 2:] - c[..., :-2]
    gy[..., 1:-1, :] = c[..., 2:, :] - c[..., :-2, :]
    return np.clip(np.stack([gx, gy], 2), -_CLIP, _CLIP)


class Corners:
    def __init__(self):
        self.parts: list[np.ndarray] = []

    def feed(self, block: bytes) -> None:
        size = LOGO_W * LOGO_H
        frames = np.frombuffer(block, np.uint8, len(block) // size * size).reshape(-1, LOGO_H, LOGO_W)
        self.parts.append(_corners(frames).copy())

    def finish(self, times: np.ndarray, seconds: int, known: np.ndarray | None = None):
        none = np.full(seconds, np.nan, np.float32)
        empty = np.zeros((0,), np.float16)
        if not self.parts:
            return none, 0.0, empty
        shots = np.concatenate(self.parts)
        n = min(len(shots), len(times))
        shots, times = shots[:n], times[:n]
        template = learn(shots)
        if template is None:
            template = known if known is not None and known.size else None
        if template is None:
            return none, 0.0, empty
        raw = match(shots, template)
        quality = separation(raw)
        ok = np.isfinite(times)
        slot = np.clip(np.round(times[ok]).astype(int), 0, seconds - 1)
        none[slot] = raw[ok]
        return none, quality, template.astype(np.float16)


def learn(shots: np.ndarray) -> np.ndarray | None:
    """Average edge picture with everything that is not persistently there removed."""
    if len(shots) < 120:
        return None
    pick = shots[np.linspace(0, len(shots) - 1, min(len(shots), 900)).astype(int)]
    total = np.zeros((4, 2, CH, CW), np.float32)
    agree = np.zeros_like(total)
    for i in range(0, len(pick), 64):
        e = _edges(pick[i : i + 64])
        total += e.sum(0)
        agree += (np.sign(e) * (np.abs(e) > 2)).sum(0)
    mean, agree = total / len(pick), agree / len(pick)
    # Straight lines across a whole corner are the edge of a 4:3 picture, not a logo.
    column = np.abs(agree[:, 0]).mean(1, keepdims=True) > 0.35
    row = np.abs(agree[:, 1]).mean(2, keepdims=True) > 0.35
    column = column | np.roll(column, 1, 2) | np.roll(column, -1, 2) | np.roll(column, 2, 2) | np.roll(column, -2, 2)
    row = row | np.roll(row, 1, 1) | np.roll(row, -1, 1) | np.roll(row, 2, 1) | np.roll(row, -2, 1)
    steady = (np.abs(agree) > 0.45) & (np.abs(mean) > 1.5) & ~column[:, None] & ~row[:, None]
    # One corner only: the one with the most persistent edges.
    amount = (np.abs(mean) * steady).sum((1, 2, 3))
    corner = int(np.argmax(amount))
    if steady[corner].any(0).sum() < 14:
        return None
    template = np.zeros_like(mean)
    template[corner] = mean[corner] * steady[corner]
    return template


def match(shots: np.ndarray, template: np.ndarray) -> np.ndarray:
    """Similarity between each sample and the logo, 1 for a perfect match and about 0 for none."""
    mask = template != 0
    corner = int(np.argmax(mask.sum((1, 2, 3))))
    t = template[corner].astype(np.float32)
    ys, xs = np.nonzero(mask[corner].any(0))
    y0, y1, x0, x1 = max(ys.min() - 1, 0), ys.max() + 2, max(xs.min() - 1, 0), xs.max() + 2
    m = mask[corner][:, y0:y1, x0:x1]
    t = t[:, y0:y1, x0:x1]
    norm = np.sqrt((t**2).sum())
    out = np.empty(len(shots), np.float32)
    for i in range(0, len(shots), 256):
        e = _edges(shots[i : i + 256, corner : corner + 1, y0:y1, x0:x1])[:, 0]
        e = e * m
        out[i : i + 256] = (e * t).sum((1, 2, 3)) / (norm * np.sqrt((e**2).sum((1, 2, 3))) + 6 * norm)
    return out


def separation(score: np.ndarray) -> float:
    """0..1: how clearly the scores fall into two groups, logo on and logo off."""
    s = np.sort(score[np.isfinite(score)])
    if len(s) < 60:
        return 0.0
    total, n = np.cumsum(s), len(s)
    k = np.arange(1, n)
    low, high = total[:-1] / k, (total[-1] - total[:-1]) / (n - k)
    between = k * (n - k) / n**2 * (high - low) ** 2
    lo, hi = int(n * 0.03), int(n * 0.9)
    if hi <= lo:
        return 0.0
    i = lo + int(np.argmax(between[lo:hi]))
    spread = float(np.var(s)) + 1e-6
    if high[i] - low[i] < 0.2:
        return 0.0
    return float(np.clip((between[i] / spread - 0.6) / 0.3, 0, 1))
