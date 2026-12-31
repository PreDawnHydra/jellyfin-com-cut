"""Build recordings from scratch, so tests need no broadcast material."""

from __future__ import annotations

import numpy as np

from comcut.features import LEVEL_RATE, VERSION, Features

RATE = 30000 / 1001


class Tape:
    """A made-up recording, described as a list of scenes."""

    def __init__(self, seed: int = 1, logo: bool = True, captions: bool = False):
        self.rng = np.random.default_rng(seed)
        self.logo = logo
        self.captions = captions
        self.parts: list[tuple[str, float, dict]] = []

    def add(self, kind: str, seconds: float, **look) -> "Tape":
        self.parts.append((kind, seconds, look))
        return self

    def show(self, seconds: float, **look) -> "Tape":
        return self.add("show", seconds, **look)

    def ads(self, *lengths: float, **look) -> "Tape":
        for length in lengths:
            self.add("ad", length, **look)
        return self

    def features(self, gaps=()) -> Features:
        """Every part ends in a few black, silent frames unless it says fade=False."""
        total = sum(p[1] for p in self.parts)
        n, m, s = int(total * RATE), int(total * LEVEL_RATE), int(np.ceil(total)) + 1
        rng = self.rng
        luma = np.clip(rng.normal(95, 6, n), 40, 200).astype(np.uint8)
        bright = np.full(n, 190, np.uint8)
        colour = np.zeros(n, np.float32)
        change = np.abs(rng.normal(1.0, 0.4, n))
        box = np.zeros((n, 4), np.uint8)
        tint = np.full((n, 2), 128, np.uint8)
        level = np.zeros(m)
        channels = np.full(s, 2, np.int16)
        logo = np.full(s, np.nan)
        captions = np.full(s, 0 if self.captions else -1, np.int8)
        restyled = []
        style = 0
        at = 0.0
        for kind, seconds, look in self.parts:
            a, b = int(at * RATE), int((at + seconds) * RATE)
            ad = kind == "ad"
            colour[a:b] = look.get("colour", 22 if ad else 12) + rng.normal(0, 1, b - a)
            tint[a:b] = look.get("tint", rng.integers(112, 145, 2) if ad else (122, 135))
            box[a:b, :2] = look.get("pillar", 0)
            level[int(at * LEVEL_RATE) : int((at + seconds) * LEVEL_RATE)] = look.get("loud", -20 if ad else -25)
            channels[int(at) : int(at + seconds)] = look.get("channels", 2)
            if self.logo:
                on = look.get("logo", not ad)
                logo[int(round(at)) : int(round(at + seconds))] = (0.95 if on else 0.05) + rng.normal(0, 0.02, int(round(at + seconds)) - int(round(at)))
            new = look.get("captions", 0 if ad else 1) if self.captions else 0
            if new:
                captions[int(at) + 1 : int(at + seconds) : 2] = new
                if style and new != style:
                    restyled.append(at + 1.2)
                style = new
            pace = look.get("shot", 2.5 if ad else 6.0)
            for t in np.arange(at + pace, at + seconds - 0.5, pace):
                change[int(t * RATE)] = 40
            at += seconds
            if look.get("fade", True):
                luma[b - 5 : b] = bright[b - 5 : b] = 16
                change[b - 5], change[min(b, n - 1)] = 60, 60
                level[int((at - 0.18) * LEVEL_RATE) : int(at * LEVEL_RATE)] = -80
            else:
                change[min(b, n - 1)] = 50
        level += rng.normal(0, 1.5, m)
        valid = np.ones(n, bool)
        for a, b in gaps:
            valid[int(a * RATE) : int(b * RATE)] = False
            level[int(a * LEVEL_RATE) : int(b * LEVEL_RATE)] = np.nan
            logo[int(a) : int(b)] = np.nan
            channels[int(a) : int(b)] = 0
        return Features(
            version=VERSION, rate=RATE, duration=total, valid=valid, luma=luma, bright=bright,
            colour=np.clip(colour, 0, 255).astype(np.uint8), change=np.clip(change, 0, 255).astype(np.uint8),
            tint=tint, box=box, level=level.astype(np.float16), channels=channels.astype(np.int8),
            prints=rng.integers(1, 2**32, int(total * 31.25), dtype=np.uint32),
            logo_score=logo.astype(np.float16), logo_quality=1.0 if np.nanmin(logo, initial=1) < 0.5 else 0.0,  # one that never leaves tells nothing
            logo_template=np.zeros(0, np.float16), gaps=np.array(gaps, np.float64).reshape(-1, 2),
            captions=captions, restyled=np.array(restyled),
        )


def breaks(result, kind: str = "commercial"):
    return [(round(b.start, 1), round(b.end, 1)) for b in result.breaks if b.kind == kind]


def close(found, wanted, slack: float = 0.5) -> bool:
    return len(found) == len(wanted) and all(
        abs(a - c) <= slack and abs(b - d) <= slack for (a, b), (c, d) in zip(found, wanted))
