"""Recognise audio that has been broadcast before.

Commercials repeat, night after night and on every channel. Each 32 ms of sound becomes a 32-bit
word describing how energy moves between neighbouring pitches (after Haitsma and Kalker, 2002).
Two airings of one advert give nearly the same words even through different encoders.
"""

from __future__ import annotations

import numpy as np

HOP = 512
WINDOW = 4096
RATE = 16000 / HOP  # words per second
_LAG = 4  # compare energies 128 ms apart
_WORDS = 250  # match in stretches of 8 seconds


class Printer:
    """Fingerprints a stream of samples fed in blocks of any size."""

    def __init__(self, rate: int):
        self.window = np.hanning(WINDOW).astype(np.float32)
        self.bands = np.round(np.geomspace(300, 3000, 34) / rate * WINDOW).astype(int)
        # Centre the first window on the first sample so word k describes time k / RATE.
        self.rest = np.zeros(WINDOW // 2, np.float32)
        self.edge = np.zeros((_LAG, 32), np.float32)

    def feed(self, samples: np.ndarray) -> np.ndarray:
        data = np.concatenate([self.rest, samples])
        count = (len(data) - WINDOW) // HOP + 1
        if count <= 0:
            self.rest = data
            return np.zeros(0, np.uint32)
        self.rest = data[count * HOP :]
        view = np.lib.stride_tricks.sliding_window_view(data, WINDOW)[: count * HOP : HOP]
        power = np.abs(np.fft.rfft(view * self.window, axis=1)) ** 2
        total = np.concatenate([np.zeros((count, 1), power.dtype), np.cumsum(power, 1)], 1)
        energy = np.log(total[:, self.bands[1:]] - total[:, self.bands[:-1]] + 1e-6).astype(np.float32)
        slope = energy[:, 1:] - energy[:, :-1]
        joined = np.concatenate([self.edge, slope])
        self.edge = joined[-_LAG:]
        bits = (joined[_LAG:] - joined[:-_LAG]) > 0
        words = (bits.astype(np.uint32) << np.arange(32, dtype=np.uint32)).sum(1).astype(np.uint32)
        words[energy.max(1) < -8] = 0  # silence matches silence and means nothing
        return words


def find_repeats(query: np.ndarray, other: np.ndarray, same: bool = False) -> list[tuple[float, float, float, float]]:
    """Stretches of `query` that also occur in `other`: (start, end, start in other, bit error rate)."""
    usable = np.nonzero(other)[0]
    if len(usable) == 0 or len(query) < _WORDS:
        return []
    order = usable[np.argsort(other[usable], kind="stable")]
    ordered = other[order]
    left = np.searchsorted(ordered, query, "left")
    count = np.searchsorted(ordered, query, "right") - left
    keep = (count > 0) & (count < 40) & (query != 0)
    if not keep.any():
        return []
    q = np.repeat(np.nonzero(keep)[0], count[keep])
    step = np.arange(len(q)) - np.repeat(np.cumsum(count[keep]) - count[keep], count[keep])
    p = order[np.repeat(left[keep], count[keep]) + step]
    offset = p - q
    if same:
        far = np.abs(offset) > 10 * RATE
        offset, q = offset[far], q[far]
    if len(q) == 0:
        return []
    # Vote for (offset, stretch) pairs; real repeats line up on one offset for seconds on end.
    half = _WORDS // 2
    key = ((offset // 4).astype(np.int64) << 24) | (q // half)
    pairs, votes = np.unique(key, return_counts=True)
    strong = votes >= 4
    if strong.sum() > 3000:
        strong &= votes >= np.sort(votes)[-3000]
    found = []
    for k in pairs[strong]:
        shift, begin = int(k >> 24) * 4, int(k & 0xFFFFFF) * half
        i = np.arange(begin, min(begin + _WORDS, len(query)))
        best = (1.0, 0)
        for d in range(-3, 8):
            j = i + shift + d
            ok = (j >= 0) & (j < len(other))
            ok[ok] &= (query[i[ok]] != 0) & (other[j[ok]] != 0)
            if ok.sum() < _WORDS * 0.6:
                continue
            best = min(best, (float(np.bitwise_count(query[i[ok]] ^ other[j[ok]]).mean() / 32), shift + d))
        if best[0] < 0.30:
            found.append((begin, best[1], best[0]))
    # Grow each hit to its true length and merge the ones that belong together.
    result = []
    for begin, shift, _ in sorted(found, key=lambda x: x[2]):
        if any(abs(shift - s) <= 3 and a <= begin + half <= b for a, b, s, _ in result):
            continue
        lo, hi = max(0, -shift), min(len(query), len(other) - shift)
        x, y = query[lo:hi], other[lo + shift : hi + shift]
        error = np.bitwise_count(x ^ y) / 32
        error[(x == 0) | (y == 0)] = 0.4
        smooth = np.convolve(error, np.ones(31) / 31, "same")
        middle = begin + half - lo
        bad = smooth > 0.38
        before, after = np.nonzero(bad[:middle])[0], np.nonzero(bad[middle:])[0]
        a = int(before[-1]) + 1 if len(before) else 0
        b = middle + int(after[0]) if len(after) else hi - lo
        if b - a >= 4 * RATE:
            result.append((a + lo, b + lo, shift, float(error[a:b].mean())))
    return sorted((a / RATE, b / RATE, (a + s) / RATE, e) for a, b, s, e in result)
