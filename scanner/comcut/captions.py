"""Closed captions as a clue.

Whoever makes a programme or an advert also writes its captions, each in their own style: whole
lines that pop on, lines that roll up, letters that appear one by one. Many adverts have none at all.
So a change of style, or captions that stop, gives away that something else has begun. What the
captions say is never looked at or stored.

They travel inside the picture data (CEA-608 in ATSC A/53 user data) and are read straight from the
transport stream. ffmpeg can only hand them over by decoding the whole recording a second time.
"""

from __future__ import annotations

import os
import re

import numpy as np

from .media import Probe, repair_clock
from .stream import PACKET, packets

UNKNOWN, NOTHING, POP_ON, ROLL_UP, PAINT_ON = -1, 0, 1, 2, 3
_STYLE = {0x20: POP_ON, 0x25: ROLL_UP, 0x26: ROLL_UP, 0x27: ROLL_UP, 0x29: PAINT_ON}
_REACH = 256  # longer than any block of caption data
_ODD = np.array([bin(i).count("1") % 2 == 1 for i in range(256)])


def _stamp(b: np.ndarray) -> float:
    b = b.astype(np.int64)
    return float((b[0] >> 1 & 7) << 30 | b[1] << 22 | (b[2] >> 1) << 15 | b[3] << 7 | b[4] >> 1) / 90000


def _pictures(path, pid: int, escaped: bool):
    """(decode time, display time, caption bytes) of every picture that has some, in file order."""
    carry = np.zeros(0, np.uint8)
    base = 0  # how much of the video stream came before `carry`
    marks: list[tuple[int, float, float]] = []  # where pictures begin, and when they are due
    now = (float("nan"), float("nan"))
    for rows in packets(path):
        mine = rows[((rows[:, 1] & 0x1F).astype(int) << 8 | rows[:, 2]) == pid]
        mine = mine[(mine[:, 3] & 0x10 > 0) & (mine[:, 1] & 0x80 == 0)]
        if not len(mine):
            continue
        skip = np.minimum(np.where(mine[:, 3] & 0x20, 5 + mine[:, 4].astype(int), 4), PACKET)
        stream = np.concatenate([carry, mine[np.arange(PACKET) >= skip[:, None]]])
        begins = len(carry) + np.cumsum(PACKET - skip) - (PACKET - skip)
        for at in begins[(mine[:, 1] & 0x40) > 0]:
            head = stream[at : at + 19]
            if len(head) == 19 and not head[0] and not head[1] and head[2] == 1 and head[7] & 0x80:
                shown = _stamp(head[9:14])
                marks.append((base + int(at), _stamp(head[14:19]) if head[7] & 0x40 else shown, shown))
        end = max(len(stream) - _REACH, 0)
        raw = stream.tobytes()
        k = 0
        for m in re.finditer(rb"GA94\x03", raw):
            if m.start() >= end:  # may be cut off: wait for the rest
                break
            while k < len(marks) and marks[k][0] <= base + m.start():
                now = marks[k][1:]
                k += 1
            part = raw[m.end() : m.end() + _REACH - 5]
            if escaped:
                part = part.replace(b"\0\0\3", b"\0\0")
            if part[0] & 0x40:
                yield *now, part[2 : 2 + 3 * (part[0] & 31)]
        marks = marks[k:]
        carry = stream[end:]
        base += end


def read(path, info: Probe, seconds: int, limit: float) -> tuple[np.ndarray, np.ndarray]:
    """The style of the text that arrives in each second, and the moments at which the style changes."""
    nothing = np.full(seconds, UNKNOWN, np.int8), np.zeros(0)
    if info.pid is None or os.path.getsize(path) < 10 * PACKET:
        return nothing
    pictures = list(_pictures(path, info.pid, info.codec != "mpeg2video"))
    if len(pictures) < 100:
        return nothing
    wrap = 2**33 / 90000
    decoded = np.array([p[0] for p in pictures])
    shown = np.array([p[1] for p in pictures])
    ahead = (shown - decoded + wrap / 2) % wrap - wrap / 2
    decoded = (decoded - info.start + 60) % wrap - 60  # the broadcast clock starts over every 26.5 hours
    known = np.isfinite(decoded)
    if known.sum() < 100:
        return nothing
    pictures = [p for p, ok in zip(pictures, known) if ok]
    clock = repair_clock(decoded[known], 1 / info.fps, limit)
    when = clock.time + ahead[known]

    style = current = NOTHING
    mine = True  # the first caption channel; others carry translations
    texts: list[tuple[float, int]] = []
    seen = np.zeros(seconds, bool)
    for i in np.argsort(when, kind="stable"):  # pictures are sent in another order than they are shown
        t = when[i]
        if not np.isfinite(t):
            continue
        if 0 <= t < seconds:
            seen[int(t)] = True
        data = pictures[i][2]
        for k in range(0, len(data) - 2, 3):
            if data[k] & 7 != 4 or not (_ODD[data[k + 1]] and _ODD[data[k + 2]]):
                continue
            a, b = data[k + 1] & 0x7F, data[k + 2] & 0x7F
            if 0x10 <= a < 0x20:
                mine = a < 0x18
                if mine and a in (0x14, 0x15):
                    current = _STYLE.get(b, current)
            elif a >= 0x20 and mine and current:
                texts.append((float(t), current))
    if len(texts) < 50:
        return nothing
    own = np.zeros(seconds, np.int8)
    changes = []
    for t, s in texts:
        if style and s != style:
            changes.append(t)
        style = s
        if 0 <= t < seconds:
            own[int(t)] = s
    own[~seen & (own == NOTHING)] = UNKNOWN
    return own, np.array(changes)
