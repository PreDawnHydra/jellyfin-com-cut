"""Decide which parts of a recording are commercials.

No single sign is reliable: shows fade to black, stations drop their logo, some adverts are quiet.
So nothing here is a rule that fires on its own. Each sign adds or subtracts a little evidence, and
the detector looks for the one division of the whole recording into show and breaks that explains
all the evidence best. That search is exact (dynamic programming), not a chain of guesses.

It then learns what this particular show looks and sounds like from that first answer and looks
again, so a black-and-white western and a glossy crime drama each get their own yardstick.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np

from .features import LEVEL_RATE, Features

ALGORITHM = 5

# Adverts are sold in these lengths, in seconds. The library adds others when they become common.
SPOTS = np.array([10, 15, 20, 30, 45, 60, 75, 90, 120, 180], np.float64)
MAX_SPOT = 420.0  # some charity and shopping adverts go on for minutes without a pause
MAX_BREAK = 900.0
MAX_JUNCTIONS = 1500  # more only slows the search down
QUIET_LINES = 15  # seconds without captions that mean more than a pause in the dialogue
LUCK_SAMPLE = 300  # junctions are enough to see what chance can do
LOOKS = 14.0  # what the look of one advert says at most
LEAST_ADS = 60  # seconds of adverts it takes to know what they look like here
NO_LOGO = 3.0  # what a missing station logo says about a whole break, however many adverts are in it
LONG_OFF = 0.04  # and what every second without it adds
TURN = 5.0  # what a logo says that leaves or returns right at a clear junction
TURN_SPAN = 8.0  # seconds around the junction to look at
CLEAR = 0.4  # black or silence, not just a cut
DOUBT = 3.0  # the outer part of a break has to add more than this, or it is left in as show
UNSEEN = 5.0  # what counts against a piece of show between two breaks that never shows the logo
VOICE = 3.0  # what the caption style says about one advert at most
MOST_ADS = 0.55  # more of a recording than this is not believed to be adverts unless a logo says so
CAUTION = 0.03  # what every second of a break has to earn where no station logo vouches for it
TINTS = 13  # steps on each axis of the colour map
APART = 300  # seconds around a moment that may not testify about it: more than a break lasts


@dataclass
class Settings:
    pre_padding: float = 0.0  # how early recordings start, in seconds
    post_padding: float = 0.0  # how late they stop
    mark_padding: bool = True  # also mark the neighbouring programmes caught by the padding
    min_confidence: float = 0.6
    min_break: float = 8.0

    def for_recording(self, finished: float, duration: float) -> "Settings":
        """Work out the padding this recording really got.

        The configured padding is only what was asked for: a tuner may start late, and older
        recordings may have had none. Programmes start and end on five-minute marks, so the time
        the file was finished tells how far it reaches past them. A copied file has lost that time,
        so at least one side has to agree with the settings before either is believed.
        """
        grid = 300
        before = -(finished - duration) % grid
        after = finished % grid
        starts = self.pre_padding > 0 and abs(before - self.pre_padding) <= 10
        stops = self.post_padding > 0 and abs(after - self.post_padding) <= 10
        if not starts and not stops:
            return replace(self, pre_padding=0.0, post_padding=0.0)
        return replace(
            self,
            pre_padding=before if 5 <= before <= self.pre_padding + 30 else 0.0,
            post_padding=after if 5 <= after <= self.post_padding + 30 else 0.0,
        )


@dataclass
class Junction:
    """A moment where one thing could end and another begin."""

    start: float  # the outgoing side: first black frame, or the cut
    end: float  # the incoming side: first picture after it
    strength: float  # 0..1
    black: float = 0.0
    silence: float = 0.0
    rarity: float = 1.0  # 1: stands out from its surroundings, near 0: one of a crowd
    crowd: float = 0.0  # others at least as clear, per second

    @property
    def time(self) -> float:
        return (self.start + self.end) / 2


@dataclass
class Break:
    start: float
    end: float
    confidence: float
    kind: str = "commercial"  # or "before" / "after": a neighbouring programme
    spots: list[float] = field(default_factory=list)  # where one advert follows another
    reasons: list[str] = field(default_factory=list)


@dataclass
class Repeat:
    """Audio in this recording that was also heard somewhere else."""

    start: float
    end: float
    weight: float  # negative: known advert, positive: known to belong to the show
    note: str = ""


@dataclass
class Result:
    breaks: list[Break]
    junctions: list[Junction]
    evidence: np.ndarray  # per second, positive means show
    profile: dict


# --- moments -----------------------------------------------------------------------------------


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    edge = np.diff(np.concatenate([[0], mask.astype(np.int8), [0]]))
    return list(zip(np.nonzero(edge == 1)[0], np.nonzero(edge == -1)[0]))


def _local_median(x: np.ndarray, half: int, step: int) -> np.ndarray:
    at = np.arange(0, len(x), step)
    mid = np.array([np.nanmedian(x[max(0, i - half) : i + half + 1]) if np.isfinite(x[max(0, i - half) : i + half + 1]).any() else np.nan for i in at])
    ok = np.isfinite(mid)
    return np.interp(np.arange(len(x)), at[ok], mid[ok]) if ok.any() else np.zeros(len(x))


def cuts(f: Features) -> np.ndarray:
    """Grid positions where the picture changes abruptly."""
    c = f.change.astype(np.float32)
    around = np.stack([np.roll(c, k) for k in (-4, -3, -2, 2, 3, 4)])
    return np.nonzero((c > 7) & (c > 2.5 * np.median(around, 0) + 3) & (c >= np.roll(c, 1)) & (c >= np.roll(c, -1)) & f.valid)[0]


def find_junctions(f: Features) -> list[Junction]:
    rate = f.rate
    level = f.level.astype(np.float32)
    normal = _local_median(level, 20 * LEVEL_RATE, 2 * LEVEL_RATE)
    quiet = np.where(np.isfinite(level), level < np.minimum(normal - 24, -38), False)
    silences = [(a / LEVEL_RATE, b / LEVEL_RATE) for a, b in _runs(quiet) if b - a >= 3]
    s_start = np.array([a for a, _ in silences]) if silences else np.zeros(0)
    s_end = np.array([b for _, b in silences]) if silences else np.zeros(0)

    def silence_near(a: float, b: float) -> float:
        """How silent the sound is around a..b. Broadcast sound is often a few frames off."""
        near = np.nonzero((s_start < b + 0.35) & (s_end > a - 0.35))[0]
        if len(near) == 0:
            return 0.0
        return float(np.clip((s_end[near] - s_start[near]).max() / 0.12, 0.35, 1.0))

    found: list[Junction] = []
    # Some channels never get blacker than dark grey, but a recording can also have no black at all.
    floor = float(np.clip(np.percentile(f.bright[f.valid], 0.1), 16, 26)) if f.valid.any() else 16.0
    dark = f.valid & (f.bright <= floor + 9) & (f.luma.astype(np.float32) < floor + 7)
    for a, b in _runs(dark):
        x, y = a / rate, b / rate
        depth = 0.75 if b - a == 1 else 1.0
        quietness = silence_near(x, y)
        # A long dark stretch is a dark scene unless the sound stops as well.
        if y - x > 6:
            depth *= 0.5
        strength = 0.45 * depth + 0.45 * quietness + (0.1 if quietness and depth == 1 else 0)
        found.append(Junction(x, y, min(strength, 1.0), depth, quietness))
    taken = np.array([j.start for j in found]), np.array([j.end for j in found])
    for i in cuts(f):
        t = i / rate
        if len(taken[0]) and ((taken[0] - 0.5 < t) & (t < taken[1] + 0.5)).any():
            continue
        quietness = silence_near(t, t)
        if quietness:
            found.append(Junction(t, t, 0.15 + 0.35 * quietness, 0.0, quietness))
    for a, b in f.gaps:  # anything can happen while there is no reception
        found.append(Junction(float(a), float(a), 0.4))
        found.append(Junction(float(b), float(b), 0.4))
    if len(found) > MAX_JUNCTIONS:
        found = sorted(found, key=lambda j: -j.strength)[:MAX_JUNCTIONS]
    return sorted(found, key=lambda j: j.time)


def _rate_rarity(junctions: list[Junction]) -> None:
    """Notice where junctions are too common to mean anything.

    In a quiet studio the sound drops out at nearly every cut. With a candidate every few seconds,
    some will be exactly thirty seconds apart by pure chance.
    """
    times = np.array([j.time for j in junctions])
    strength = np.array([j.strength for j in junctions])
    for j in junctions:
        near = (np.abs(times - j.time) < 30) & (np.abs(times - j.time) > 0.5) & (strength >= j.strength - 0.1)
        # Back-to-back ten-second adverts give six a minute. More than that is something else.
        j.rarity = min(1.0, (6 / max(int(near.sum()), 1)) ** 1.5)
        j.crowd = float(near.sum()) / 60


# --- evidence per second -----------------------------------------------------------------------


def _per_second(x: np.ndarray, rate: float, seconds: int, how, fill=np.nan) -> np.ndarray:
    edge = np.minimum((np.arange(seconds + 1) * rate).astype(int), len(x))
    out = np.full(seconds, fill, np.float32)
    for i in range(seconds):
        part = x[edge[i] : edge[i + 1]]
        part = part[np.isfinite(part)] if part.dtype.kind == "f" else part
        if len(part):
            out[i] = how(part)
    return out


@dataclass
class _Looks:
    """Categories per second, compared between show and breaks to learn what tells them apart."""

    table: dict[str, tuple[np.ndarray, int, float]]  # name -> (bin per second or -1, bins, weight)
    logo: np.ndarray  # -1 off, 0 unknown, 1 on
    logo_weight: float


def _looks(f: Features, seconds: int) -> _Looks:
    rate = f.rate
    usable = _per_second(f.valid.astype(np.float32), rate, seconds, np.mean, 0) > 0.5
    table: dict[str, tuple[np.ndarray, int, float]] = {}

    # Picture shape: full frame, bars at the sides, bars above and below, or a small window.
    # Dark scenes look like borders, so use the smallest border seen in a few seconds.
    box = f.box.astype(np.float32)
    box[(f.box == 255) | (~f.valid)[:, None]] = np.nan
    border = np.stack([_per_second(box[:, k], rate, seconds, np.min) for k in range(4)], 1)
    calm = border.copy()
    for shift in (-1, 1):
        moved = np.roll(border, shift, 0)
        calm = np.fmin(calm, moved)
    side = (np.minimum(calm[:, 0], calm[:, 1]) >= 6) & (np.abs(calm[:, 0] - calm[:, 1]) <= 4)
    bars = (np.minimum(calm[:, 2], calm[:, 3]) >= 4) & (np.abs(calm[:, 2] - calm[:, 3]) <= 3)
    shape = side.astype(int) + 2 * bars.astype(int)
    shape[~usable | ~np.isfinite(calm).all(1)] = -1
    table["picture shape"] = (shape, 4, 0.14)

    colour = _per_second(f.colour.astype(np.float32), rate, seconds, np.median)
    c = np.clip(np.floor(np.log2(np.maximum(colour, 0.25)) + 2), 0, 8)
    table["colour"] = (np.where(usable & np.isfinite(c), c, -1).astype(int), 9, 0.06)

    # The colour a show is graded in, night blue or living-room brown, on a coarse map.
    tint = np.stack([_per_second(f.tint[:, k].astype(np.float32), rate, seconds, np.median) for k in range(2)], 1)
    place = np.clip(np.round((tint - 128) / 3) + TINTS // 2, 0, TINTS - 1)
    spot = np.where(np.isfinite(place).all(1), np.nan_to_num(place[:, 0]) * TINTS + np.nan_to_num(place[:, 1]), -1)
    table["tint"] = (np.where(usable, spot, -1).astype(int), TINTS * TINTS, 0.10)

    loud = _per_second(f.level.astype(np.float32), LEVEL_RATE, seconds, lambda v: 10 * np.log10(np.mean(10 ** (v / 10))))
    typical = np.nanmedian(loud) if np.isfinite(loud).any() else 0
    band = np.clip(np.floor((loud - typical) / 3 + 4), 0, 7)
    table["loudness"] = (np.where(np.isfinite(band), band, -1).astype(int), 8, 0.05)

    hits = np.zeros(seconds)
    np.add.at(hits, np.minimum((cuts(f) / rate).astype(int), seconds - 1), 1)
    pace = np.clip(np.convolve(np.pad(hits, 5), np.ones(11), "valid"), 0, 9)
    table["editing pace"] = (np.where(usable, pace, -1).astype(int), 10, 0.05)

    ch = f.channels[:seconds].astype(int)
    ch = np.pad(ch, (0, seconds - len(ch)))
    if len(np.unique(ch[ch > 0])) > 1:
        table["sound format"] = (np.where(ch > 2, 1, np.where(ch > 0, 0, -1)), 2, 0.14)

    score = np.pad(f.logo_score[:seconds].astype(np.float32), (0, max(0, seconds - len(f.logo_score))), constant_values=np.nan)
    logo = np.zeros(seconds, np.int8)
    if f.logo_quality > 0 and np.isfinite(score).sum() > 1:
        middle = _split(score[np.isfinite(score)])
        steady = score.copy()
        for i in range(1, seconds - 1):  # a bright scene can hide the logo for a moment
            window = score[i - 1 : i + 2]
            if np.isfinite(window).any():
                steady[i] = np.nanmedian(window)
        logo = np.where(np.isfinite(steady), np.where(steady > middle, 1, -1), 0).astype(np.int8)
    return _Looks(table, logo, f.logo_quality)


def _switches(f: Features, looks: _Looks, moments: list[Junction]) -> list[Junction]:
    """Places where the logo or picture shape changes for good, although nothing went black or silent."""
    times = np.array([j.time for j in moments])
    clear = np.array([j.strength > 0.7 for j in moments], bool)
    change = f.change.astype(np.float32)
    shape = looks.table["picture shape"][0]
    signals = [looks.logo] if looks.logo_weight > 0.3 else []
    signals.append(np.where(shape < 0, 0, np.where(shape == 0, 1, -1)))
    found = []
    for signal in signals:
        for t in np.nonzero(signal[1:] * signal[:-1] < 0)[0] + 1:
            before, after = signal[max(0, t - 8) : t], signal[t : t + 8]
            if len(before) < 6 or len(after) < 6 or np.mean(before == before[-1]) < 0.8 or np.mean(after == after[0]) < 0.8:
                continue
            near = np.abs(times - t)
            if (near < 0.8).any() or (near[clear] < 2.5).any():
                continue
            a = max(int((t - 1.5) * f.rate), 0)
            at = (a + int(np.argmax(change[a : int((t + 1.5) * f.rate)]))) / f.rate
            if all(abs(at - j.start) > 2 for j in found) and not (np.abs(times - at) < 0.3).any():
                found.append(Junction(at, at, 0.3))
    return found


def _split(values: np.ndarray) -> float:
    """The level that best divides values into a low and a high group."""
    s = np.sort(values)
    n, total = len(s), np.cumsum(s)
    k = np.arange(1, n)
    gain = k * (n - k) * ((total[-1] - total[:-1]) / (n - k) - total[:-1] / k) ** 2
    i = int(np.argmax(gain))
    return float((s[: i + 1].mean() + s[i + 1 :].mean()) / 2)


def _spread(bins: np.ndarray, name: str, size: int) -> np.ndarray:
    """One row per second with a 1 in its bin. On the colour map neighbours get a share as well."""
    rows = np.zeros((len(bins), size), np.float32)
    ok = np.flatnonzero(bins >= 0)
    if name != "tint":
        rows[ok, bins[ok]] = 1
        return rows
    grid = np.zeros((len(ok), TINTS + 2, TINTS + 2), np.float32)
    x, y = bins[ok] // TINTS + 1, bins[ok] % TINTS + 1
    for dx, wx in ((-1, 0.25), (0, 0.5), (1, 0.25)):
        for dy, wy in ((-1, 0.25), (0, 0.5), (1, 0.25)):
            grid[np.arange(len(ok)), x + dx, y + dy] = wx * wy
    rows[ok] = grid[:, 1:-1, 1:-1].reshape(len(ok), size)
    return rows


def _learned(looks: _Looks, show: np.ndarray, known: dict | None, ours: np.ndarray | None = None) -> tuple[np.ndarray, dict]:
    """Evidence from how much more common each look is in the show than in the breaks.

    Every second is judged by what was learned elsewhere in the recording. Otherwise a wrong guess
    would prove itself right: call any scene an advert, and adverts look exactly like that scene.
    `ours` leaves out the padding, where another programme may be on.
    """
    seconds = len(show)
    breaks = ~show if ours is None else ~show & ours
    show = show if ours is None else show & ours
    evidence = np.zeros(seconds, np.float32)
    counts = {}
    left = np.maximum(np.arange(seconds) - APART, 0)
    right = np.minimum(np.arange(seconds) + APART + 1, seconds)
    for x, y in _runs(breaks):  # and no break may testify about itself, however long it is
        left[x:y], right[x:y] = np.minimum(left[x:y], x), np.maximum(right[x:y], y)
    for name, (bins, size, weight) in looks.table.items():
        ok = bins >= 0
        counts[name] = [np.bincount(bins[ok & side], minlength=size).astype(float).tolist() for side in (show, breaks)]
        if not weight:
            continue
        rows = _spread(bins, name, size)
        here = np.flatnonzero(ok)
        parts = []
        for side, most, other in ((show, 1200, 0), (breaks, 600, 1)):
            total = np.concatenate([np.zeros((1, size), np.float64), np.cumsum(rows * side[:, None], 0, dtype=np.float64)])
            table = total[-1] - (total[right[here]] - total[left[here]])  # everything but the surroundings
            if known and name in known and len(known[name][other]) == size:
                # What earlier episodes taught counts for at most as much as half an hour of this one.
                before = np.array(known[name][other])
                if name == "tint":
                    before = _spread(np.arange(size), name, size).T @ before
                table = table + before * min(1.0, most / max(before.sum(), 1))
            parts.append(table)
        s, b = parts
        blend = s + b + 1
        blend /= blend.sum(1, keepdims=True)
        n, m = s.sum(1), b.sum(1)
        at = np.arange(len(here)), bins[here]
        ratio = np.log((s[at] + 40 * blend[at]) / (n + 40) / ((b[at] + 40 * blend[at]) / (m + 40)))
        # Without adverts to compare with, what is typical of the show still protects it. The reverse
        # would not be fair: a scene in an unusual place is not an advert.
        kinds = np.count_nonzero(rows.any(0))
        typical = np.log(np.maximum(s[at] / np.maximum(n, 1), 1e-6) * kinds)
        ratio = np.where(m >= LEAST_ADS, ratio, 0.5 * np.maximum(typical, 0))
        evidence[here] += weight * np.where(n >= 120, np.clip(ratio, -1.6, 1.6), 0)
    return evidence, counts


def _caption_gaps(f: Features) -> tuple[np.ndarray, list[tuple[int, int]]]:
    """Which seconds could have had captions, and the long stretches among them without any."""
    known = f.captions >= 0
    text = np.flatnonzero(f.captions > 0)
    if len(text) < 20:
        return np.zeros(len(known), bool), []
    ends = np.concatenate([[-1], text, [int(known.nonzero()[0].max()) + 1]])
    return known, [(int(a) + 1, int(b)) for a, b in zip(ends, ends[1:]) if b - a - 1 >= QUIET_LINES and known[a + 1 : b].mean() > 0.9]


class _Captions:
    """Where captions are missing, where they come in the style of the show, and where in another.

    Programmes nearly always have captions, in one style. Adverts have none, the same style or
    another one, and in what proportion differs a lot between channels. So the proportions are
    counted, inside and outside the breaks found so far.
    """

    def __init__(self, f: Features, seconds: int):
        self.own, self.other = np.zeros(seconds, np.float32), np.zeros(seconds, np.float32)
        self.known, self.gaps = _caption_gaps(f)
        self.there = bool(self.known.any())
        if self.there:
            usual = np.bincount(f.captions[f.captions > 0]).argmax()
            for t in np.flatnonzero(f.captions > 0):
                here = self.own if f.captions[t] == usual else self.other
                here[max(t - 1, 0) : t + 3] = 1
            self.other[self.own > 0] = 0

    def silence(self, logo: np.ndarray, show: np.ndarray | None) -> np.ndarray:
        """Evidence from captions that stop. It depends on how rarely the show itself has none."""
        out = np.zeros(len(self.own), np.float32)
        if self.there:
            quiet = np.zeros(len(out), bool)
            for a, b in self.gaps:
                quiet[a:b] = True
            seconds = self.known.sum()
            if show is None:  # nothing known yet, but about a quarter will be adverts
                share = max(quiet.sum() / seconds - 0.2, 0) / 0.8
            else:
                share = (quiet & show).sum() / max(show[: len(self.known)].sum(), 1)
            for a, b in self.gaps:
                out[a + 3 : max(b - 3, a + 3)] = -0.16 * max(0.0, 1 - share / 0.4)
        return np.where(logo > 0, 0, out)  # with the logo on screen it is only a quiet scene

    def odds(self, adverts: list[tuple[float, float]], show: np.ndarray) -> tuple[float, float]:
        """What one advert's length of captions says, in the show's style and in another."""
        if not self.there:
            return 0.0, 0.0

        def kinds(stretches) -> tuple[int, int, int]:
            seen = [(self.own[int(a) : int(b)].mean(), self.other[int(a) : int(b)].mean()) for a, b in stretches]
            return len(seen), sum(x >= 0.15 and x > 3 * y for x, y in seen), sum(y >= 0.15 and y > 3 * x for x, y in seen)

        inside = kinds([(a, b) for a, b in adverts if 9 <= b - a <= 130])
        outside = kinds([(t, t + 30) for t in range(0, len(show) - 30, 30) if show[t : t + 30].all()])
        out = []
        for k, usual_in, usual_out in ((1, 0.4, 0.95), (2, 0.1, 0.02)):
            p, q = (inside[k] + 4 * usual_in) / (inside[0] + 4), (outside[k] + 4 * usual_out) / (outside[0] + 4)
            out.append(float(np.clip(np.log(p / q), -VOICE, VOICE)))
        return out[0], out[1]


def _caption_edges(f: Features, moments: list[Junction]) -> list[Junction]:
    """Cuts at which captions stop or start again, although nothing went black or silent.

    New captions start within a second or two of whatever they belong to, so the last cut before
    them is probably where it began. Where captions stop is vaguer: the last line may be long over.
    """
    times = np.array([j.time for j in moments])
    at = cuts(f) / f.rate
    found: dict[float, float] = {}
    for a, b in _caption_gaps(f)[1]:
        before, after = at[(at >= b - 5) & (at <= b + 1)], at[(at >= a - 2) & (at <= a + 8)]
        for t in (*before, *after):
            found.setdefault(float(t), 0.25)
        if len(before):
            found[float(before[-1])] = 0.5
    return [Junction(t, t, s) for t, s in found.items() if not (np.abs(times - t) < 0.5).any()]


def _restyled(f: Features, moments: list[Junction]) -> None:
    """A change of caption style shows shortly after a new source has begun: trust that junction more."""
    for t in f.restyled:
        near = [j for j in moments if -5 <= j.time - t <= 1.5]
        if near:
            best = max(near, key=lambda j: j.strength)
            best.strength = min(1.0, best.strength + 0.25)


# --- the search --------------------------------------------------------------------------------


def _spot_score(length: np.ndarray, crowd: np.ndarray, spots: np.ndarray) -> np.ndarray:
    """What the length of one stretch says about it being an advert.

    An exact length is only worth something if it is no coincidence. With junctions everywhere, some
    pair is always thirty seconds apart, so the bonus is how much likelier a match is for an advert
    than for two junctions that have nothing to do with each other.
    """
    miss = np.abs(length[..., None] - spots).min(-1)
    chance = 1 - np.exp(-np.maximum(crowd, 1e-3) * 0.4 * len(spots))
    exact = np.clip(np.log(0.85 / chance), 0, 2.0)
    score = np.where(miss < 0.2, exact, np.where(miss < 0.45, 0.7 * exact, np.where(miss < 0.8, 0.0, -1.0)))
    score = np.where(length < 4.5, -3.0, score)
    # Anything longer needs real evidence, not just a fade at either end.
    return score - np.where(length > 125, 3.0, 0) - 0.01 * np.maximum(length - 125, 0)


def _break_score(length: np.ndarray) -> np.ndarray:
    """How plausible a break of this length is before looking at anything else."""
    score = np.full(length.shape, -7.0)
    score -= np.clip((20 - length) / 10, 0, 2) * 3
    score -= np.maximum(length - 330, 0) * 0.02
    return score


def _schedule(times: np.ndarray, duration: float, settings: Settings) -> np.ndarray:
    """Breaks are likely where one programme hands over to the next, and padding tells where that is."""
    bonus = np.zeros((len(times), len(times)))
    if settings.pre_padding > 0:
        due = settings.pre_padding
        bonus += 7.0 * ((times[None, :] <= due + 25) & (times[:, None] > 1))
        # Programmes rarely open with a long break, but stations often hide the logo in the first scene.
        bonus -= 5.0 * ((times[:, None] < due + 10) & (times[None, :] > due + 40))
    if settings.post_padding > 0:
        over = duration - settings.post_padding
        bonus += 7.0 * ((times[:, None] >= over - 45) & (times[:, None] <= over + 45) & (times[None, :] < duration - 1))
    return bonus


def _logo_score(off: np.ndarray, on: np.ndarray, length: np.ndarray, spots: np.ndarray) -> np.ndarray:
    """What the station logo says about one stretch between two junctions being an advert.

    A missing logo says little here. Stations also hide it for opening scenes, credits and sponsors,
    so one hidden stretch is one observation, and `_search` counts it once for the whole break. A logo
    that is on speaks for the show, except in a station's own promos, and those have an advert's length.
    A stretch with the logo on most of the time is no advert, whatever its length.
    """
    odd = np.abs(length[..., None] - spots).min(-1) > 0.8
    return LONG_OFF * off - 0.25 * on - np.where((odd | (on > 0.5 * length)) & (on >= 4), 3.0, 0)


def _voice_score(own: np.ndarray, other: np.ndarray, odds: tuple[float, float]) -> np.ndarray:
    """What the caption style says about one stretch being an advert.

    It says so only once: two minutes of captioned advert are not more like the show than half a
    minute is.
    """
    return odds[0] * (1 - np.exp(-own / 12)) + odds[1] * (1 - np.exp(-other / 5))


def _search(junctions: list[Junction], fixed: np.ndarray, seen: np.ndarray, logo: np.ndarray, voices, bonus: np.ndarray, spots: np.ndarray,
            doubt: float = 0.0):
    """The best set of breaks. Returns [(first junction, last junction, gain, inner junctions)]."""
    times = np.array([j.time for j in junctions])
    rarity = np.array([j.rarity for j in junctions])
    crowd = np.array([j.crowd for j in junctions])
    strength = np.array([j.strength for j in junctions]) * rarity
    edge = np.array([j.strength < 0 for j in junctions])  # start and end of the file
    n = len(times)
    grid = np.concatenate([[0.0], np.cumsum(fixed)])
    total = np.interp(times, np.arange(len(grid)), grid)
    look = np.interp(times, np.arange(len(grid)), np.concatenate([[0.0], np.cumsum(seen)]))
    off, on = (np.interp(times, np.arange(len(grid)), np.concatenate([[0.0], np.cumsum(np.maximum(x, 0))])) for x in (-logo, logo))
    own, other = (np.interp(times, np.arange(len(grid)), np.concatenate([[0.0], np.cumsum(x)])) for x in voices[:2])
    outer = np.where(edge, 0.0, 5.0 * strength - 2.0)
    # Stations drop the logo with the first advert and bring it back with the show. A logo that
    # returns in the middle of a scene was hidden by the show itself.
    turn = TURN * np.where(strength > CLEAR, strength, 0)
    around = []
    for x in (-logo, logo):
        total_x = np.concatenate([[0.0], np.cumsum(np.maximum(x, 0))])
        here = np.interp(times, np.arange(len(grid)), total_x)
        for side in (-TURN_SPAN, TURN_SPAN):
            around.append(np.abs(np.interp(times + side, np.arange(len(grid)), total_x) - here) / TURN_SPAN)
    off_before, off_after, on_before, on_after = around
    opens = outer + turn * on_before * off_after
    closes = outer + turn * off_before * on_after
    inner = np.where(edge, -9.0, 4.0 * strength - 1.6)
    # Strong junctions that a single advert would have to contain count against it.
    skipped = np.concatenate([[0.0], np.cumsum(np.where(edge, 0, np.maximum(strength - 0.55, 0) * 3.5))])

    chain = np.full((n, n), -np.inf)  # best run of adverts from junction i to junction j
    back = np.full((n, n), -1, np.int32)
    first = np.searchsorted(times, times - MAX_SPOT)
    for j in range(1, n):
        lo = first[j]
        if lo == j:  # nothing to come from: no advert is this long
            continue
        k = np.arange(lo, j)
        length = times[j] - times[k]
        said = _logo_score(off[j] - off[k], on[j] - on[k], length, spots) - (total[j] - total[k])
        # Seconds of one scene all look alike: they are one observation, not many.
        said -= LOOKS * np.tanh((look[j] - look[k]) / LOOKS)
        said += _voice_score(own[j] - own[k], other[j] - other[k], voices[2])
        spot = _spot_score(length, np.maximum(crowd[j], crowd[k]), spots) + said - (skipped[j] - skipped[k + 1])
        partial = edge[k] | edge[j]  # an advert cut off by the edge of the file can have any length
        # but something other than its position has to say that it is one.
        spot = np.where(partial & (length < 125), np.maximum(spot, said - np.where(said < 1, 5.0, 0)), spot)
        begin = np.searchsorted(times, times[j] - MAX_BREAK)
        table = chain[begin:j, lo:j] + inner[k] + spot
        start_here = (k >= begin)
        rows = k[start_here] - begin
        table[rows, np.nonzero(start_here)[0]] = spot[start_here]
        pick = table.argmax(1)
        value = table[np.arange(len(pick)), pick]
        chain[begin:j, j] = value
        back[begin:j, j] = lo + pick

    length = times[None, :] - times[:, None]
    gain = chain + opens[:, None] + closes[None, :] + _break_score(np.maximum(length, 0)) + bonus
    # About a quarter of all airtime is adverts, so a file may well start or stop inside a break.
    gain = gain + 5.5 * (edge[:, None] | edge[None, :])
    gain = gain + NO_LOGO * (1 - np.exp(-np.maximum(off[None, :] - off[:, None], 0) / 8))
    # Then choose breaks, preferring decent stretches of show in between.
    came = np.full((n, 2), -1, np.int32)
    ended = np.full(n, -np.inf)  # best total with a break ending exactly here
    opening = np.zeros(n)
    previous = np.full(n, -1, np.int32)
    for j in range(n):
        if j:
            i = np.arange(j)
            value = opening[i] + gain[i, j]
            p = int(np.argmax(value))
            ended[j], came[j] = value[p], (p, previous[p])
        i = np.arange(j + 1)
        apart = times[j] - times[i]
        cost = np.where(apart < 12, 6.0, np.where(apart < 45, 2.0, 0.0))
        hidden, shown = off[j] - off[i], on[j] - on[i]
        cost = cost + np.where(shown < 0.1 * apart, UNSEEN * (1 - np.exp(-hidden / 8)), 0.0)
        value = ended[i] - cost
        value[-1] = -np.inf  # one break may not start where another ends
        p = int(np.argmax(value))
        if value[p] > 0:
            opening[j], previous[j] = value[p], p
    j = int(np.argmax(ended))
    chosen = []
    if ended[j] <= 0:
        return chosen

    def inside(i: int, j: int) -> list[int]:
        path, k = [], j
        while back[i, k] != i:
            k = int(back[i, k])
            path.append(k)
        return path[::-1]

    while j >= 0:
        i, before = came[j]
        path = inside(i, j)
        # Skipping a scene is worse than showing an advert. So where the outer part of a break is not
        # as long as an advert, could as well be show, and the break ends just as clearly without it,
        # it stays in.
        least = gain[i, j] - doubt
        while path and doubt:
            shorter = [(gain[a, b], a, b) for a, b, old, k in ((i, path[-1], j, path[-1]), (path[0], j, i, path[0]))
                       if strength[k] >= strength[old] and gain[a, b] > max(least, 0)
                       and np.abs(abs(times[old] - times[k]) - spots).min() > 0.8]
            if not shorter:
                break
            _, i, j = max(shorter)
            path = inside(i, j)
        chosen.append((int(i), int(j), float(gain[i, j]), path))
        j = int(before)
    return chosen[::-1]


# --- putting it together -----------------------------------------------------------------------


def detect(f: Features, settings: Settings | None = None, repeats: list[Repeat] | None = None,
           known: dict | None = None, lengths: list[float] | None = None) -> Result:
    """`lengths` are advert lengths learned from other recordings, on top of the usual ones."""
    settings = settings or Settings()
    spots = np.union1d(SPOTS, lengths or [])
    repeats = repeats or []
    seconds = int(np.ceil(f.duration)) + 1
    looks = _looks(f, seconds)
    moments = find_junctions(f)
    moments = sorted(moments + _switches(f, looks, moments) + _caption_edges(f, moments), key=lambda j: j.time)
    _restyled(f, moments)
    _rate_rarity(moments)
    nodes = [Junction(0.0, 0.0, -1.0)] + [j for j in moments if 0.2 < j.time < f.duration - 0.2] + [
        Junction(f.duration, f.duration, -1.0)]

    bonus = _schedule(np.array([j.time for j in nodes]), f.duration, settings)

    fixed = np.zeros(seconds, np.float32)
    logo = looks.logo_weight * looks.logo
    for r in repeats:
        a, b = int(round(r.start)), max(int(round(r.end)), int(round(r.start)) + 1)
        fixed[a:b] += r.weight
    captions = _Captions(f, seconds)
    silent = captions.silence(logo, None)

    # Losing a scene is worse than seeing an advert. A clear logo settles which it is; without one
    # there has to be something to say for every second.
    fixed += (1 - looks.logo_weight) * CAUTION

    # First look: only what needs no knowledge of this show. The most common picture shape is
    # nearly always the show's own, so it may speak early.
    shape, _, _ = looks.table["picture shape"]
    shapes = shape[shape >= 0]
    early = np.zeros(seconds, np.float32)
    if len(shapes):
        usual = np.bincount(shapes).argmax()
        share = float((shapes == usual).mean())
        if 0.5 < share < 0.96:
            early = np.where(shape < 0, 0, np.where(shape == usual, 0.05, -0.12)).astype(np.float32)
    ours = np.ones(seconds, bool)
    if settings.pre_padding > 0:
        ours[: max(int(settings.pre_padding) - 30, 0)] = False
    if settings.post_padding > 0:
        ours[int(f.duration - settings.post_padding) + 30 :] = False
    seen = _learned(looks, np.ones(seconds, bool), known, ours)[0] if known else early
    chosen = _search(nodes, fixed + silent, seen, logo, (captions.own, captions.other, captions.odds([], np.zeros(seconds, bool))), bonus, spots)
    counts: dict = {}
    for _ in range(4):
        show = np.ones(seconds, bool)
        for i, j, _, _ in chosen:
            show[int(nodes[i].time) : int(np.ceil(nodes[j].time))] = False
        seen, counts = _learned(looks, show, known, ours)
        silent = captions.silence(logo, show & ours)
        points = [[nodes[k].time for k in (i, *path, j)] for i, j, _, path in chosen]
        odds = captions.odds([x for p in points for x in zip(p, p[1:])], show & ours)
        facts = nodes, fixed + silent, seen, logo, (captions.own, captions.other, odds), bonus, spots
        again = _search(*facts)
        same = [(a[0], a[1]) for a in again] == [(a[0], a[1]) for a in chosen]
        chosen = again
        if same:
            break

    quiet = silent < 0
    breaks = []
    luck = _luck(nodes, spots) if chosen else 0.0

    def proof(i: int, j: int, gain: float, path: list[int]) -> float:
        return gain - min(luck, max(_timing(nodes, i, j, path, spots), 0.0))

    for whole, (i, j, gain, path) in zip(chosen, _search(*facts, doubt=DOUBT)):
        a, b = nodes[i], nodes[j]
        start, end = _over_gaps(float(a.start), float(b.end), f.gaps)
        if end - start < settings.min_break:
            continue
        # Leaving a doubtful part out does not make the rest any surer.
        confidence = float(1 - np.exp(-max(min(proof(*whole), proof(i, j, gain, path)), 0) / 7))
        breaks.append(Break(start, end, round(min(confidence, 0.99), 3), "commercial",
                            [nodes[k].time for k in path], _explain(looks, repeats, nodes, i, j, path, spots, quiet)))
    if f.duration > 900 and looks.logo_weight < 0.3 and sum(b.end - b.start for b in breaks) > MOST_ADS * f.duration:
        # Most likely show and adverts were mixed up. Better to ask than to skip the wrong half.
        for b in breaks:
            b.confidence = min(b.confidence, 0.5)
            b.reasons.append("but most of this recording would be adverts")
    if settings.mark_padding:
        breaks = _neighbours(breaks, f.duration, settings)
    return Result(breaks, moments, fixed + silent + seen + 0.2 * logo, counts)


def _over_gaps(start: float, end: float, gaps) -> tuple[float, float]:
    """Stretch a break over a loss of reception it touches: there is nothing to watch there."""
    for a, b in reversed(sorted(map(tuple, gaps))):
        if a < start <= b + 3:
            start = float(a)
    for a, b in sorted(map(tuple, gaps)):
        if a - 3 <= end < b:
            end = float(b)
    return start, end


def _explain(looks: _Looks, repeats, nodes, i, j, path, spots, quiet) -> list[str]:
    a, b = nodes[i].time, nodes[j].time
    span = slice(int(np.ceil(a)), max(int(b), int(np.ceil(a)) + 1))
    notes = []
    if looks.logo_weight > 0.3:
        part = looks.logo[span]
        if len(part) and (part < 0).mean() > 0.6:
            notes.append(f"station logo missing {(part < 0).mean():.0%} of the time")
    if quiet[span].mean() > 0.6:
        notes.append("no captions")
    bins, _, _ = looks.table["picture shape"]
    seen = bins[bins >= 0]
    if len(seen):
        usual = np.bincount(seen).argmax()
        part = bins[span]
        if (part >= 0).any() and (part[part >= 0] != usual).mean() > 0.6:
            notes.append("different picture shape")
    points = [a] + [nodes[k].time for k in path] + [b]
    lengths = np.diff(points)
    exact = int((np.abs(lengths[:, None] - spots).min(1) < 0.45).sum())
    if exact:
        notes.append(f"{exact} of {len(lengths)} parts have an advert's exact length")
    marks = [nodes[k] for k in (i, j) if nodes[k].strength >= 0]
    if marks and all(m.strength > 0.8 for m in marks):
        notes.append("black and silent at both ends" if len(marks) == 2 else "black and silent at the edge")
    heard = sum(max(0.0, min(r.end, b) - max(r.start, a)) for r in repeats if r.weight < 0)
    if heard > 5:
        notes.append(f"{heard:.0f} s of adverts heard in other recordings")
    return notes


def _luck(nodes: list[Junction], spots: np.ndarray, tries: int = 12) -> float:
    """How good a break this recording's own junctions make when their order means nothing.

    Whatever exact lengths and clear junctions add up to by chance is no proof of a break.
    """
    inner = nodes[1:-1][:LUCK_SAMPLE]
    if len(inner) < 8:
        return 0.0
    steps = np.diff([0.0] + [j.time for j in inner])
    size = int(inner[-1].time) + 2
    nothing = np.zeros(size, np.float32)
    rng = np.random.default_rng(0)  # the same recording must always give the same answer
    best = []
    for _ in range(tries):
        times = np.cumsum(rng.permutation(steps))
        mixed = [Junction(float(t), float(t), inner[k].strength) for t, k in zip(times, rng.permutation(len(inner)))]
        _rate_rarity(mixed)
        # Without the file's edges, which are worth something for another reason.
        found = _search(mixed, nothing, nothing, nothing, (nothing, nothing, (0.0, 0.0)), np.zeros((len(mixed), len(mixed))), spots)
        best.append(max((g for _, _, g, _ in found), default=0.0))
    return float(max(best))


def _timing(nodes: list[Junction], i: int, j: int, path: list[int], spots: np.ndarray) -> float:
    """The part of a break's score that comes from its junctions and lengths alone."""
    keep = [nodes[k] for k in (i, *path, j)]
    times = np.array([k.time for k in keep])
    crowd = np.array([k.crowd for k in keep])
    clear = np.array([k.strength * k.rarity for k in keep])
    edge = np.array([k.strength < 0 for k in keep])
    length = np.diff(times)
    each = _spot_score(length, np.maximum(crowd[1:], crowd[:-1]), spots)
    each = np.where(edge[1:] | edge[:-1], np.maximum(each, -5.0), each)
    outer = np.where(edge, 0.0, 5.0 * clear - 2.0)[[0, -1]].sum()
    return float(each.sum() + (4.0 * clear[1:-1] - 1.6).sum() + outer + _break_score(times[-1:] - times[:1])[0])


def _neighbours(breaks: list[Break], duration: float, settings: Settings) -> list[Break]:
    """Mark the end of the previous programme and the start of the next one.

    A recording that starts early holds the tail of whatever was on before. If that tail ends before
    the scheduled start and a break follows it, it cannot be part of this show.
    """
    out = [b for b in breaks]
    if settings.pre_padding > 0:
        first = next((b for b in out if b.start > 1), None)
        opening = next((b for b in out if b.start <= 1), None)
        if first and not opening and first.start <= settings.pre_padding + 10:
            out.insert(0, Break(0.0, first.start, first.confidence, "before",
                                reasons=["ends before the scheduled start"]))
    if settings.post_padding > 0:
        over = duration - settings.post_padding
        for k, b in enumerate(out):
            if b.kind == "commercial" and b.start > duration / 2 and over - 10 <= b.end < duration - 1:
                # Breaks inside the next programme do not matter any more.
                out = out[: k + 1] + [Break(b.end, duration, b.confidence, "after",
                                            reasons=["starts after the scheduled end"])]
                break
    return out
