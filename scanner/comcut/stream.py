"""The transport stream itself: whole packets, and which station they came from."""

from __future__ import annotations

import numpy as np

PACKET = 188


def packets(path, block: int = 40000):
    """The file as arrays of whole transport packets, finding the beat again after damage."""
    with open(path, "rb") as src:
        rest = b""
        while True:
            data = src.read(block * PACKET)
            if not data:
                return
            data = rest + data
            at = 0
            while len(data) - at >= PACKET:
                n = (len(data) - at) // PACKET
                rows = np.frombuffer(data, np.uint8, n * PACKET, at).reshape(n, PACKET)
                wrong = np.flatnonzero(rows[:, 0] != 0x47)
                good = int(wrong[0]) if len(wrong) else n
                if good:
                    yield rows[:good]
                    at += good * PACKET
                if len(wrong):
                    left = len(data) - at
                    if left < 5 * PACKET:
                        break
                    for reach in (min(left, 50 * PACKET), left):  # nearly always it is close by
                        window = np.frombuffer(data, np.uint8, reach, at)
                        beat = np.all([window[k * PACKET : reach - (4 - k) * PACKET] == 0x47 for k in range(5)], axis=0)
                        beat[0] = False
                        found = np.flatnonzero(beat)
                        if len(found):
                            break
                    at += int(found[0]) if len(found) else max(left - 5 * PACKET, 1)
            rest = data[at:]


def station(path) -> str:
    """A name for the channel that stays the same: the station's id and the number of its programme.

    Every broadcast repeats these several times a second. Other files have none.
    """
    for n, rows in enumerate(packets(path, 20000)):
        first = rows[(rows[:, 1] & 0x5F == 0x40) & (rows[:, 2] == 0) & (rows[:, 3] & 0x10 > 0)]
        for row in first:
            at = 5 + int(row[4]) if row[3] & 0x20 else 4
            at += 1 + int(row[at]) if at < PACKET else PACKET
            if at + 12 > PACKET or row[at] != 0:  # not a list of programmes
                continue
            end = at + 3 + ((int(row[at + 1]) & 15) << 8 | int(row[at + 2])) - 4
            owner = int(row[at + 3]) << 8 | int(row[at + 4])
            numbers = [int(row[k]) << 8 | int(row[k + 1]) for k in range(at + 8, min(end, PACKET - 3), 4)]
            numbers = [x for x in numbers if x]
            if (owner, numbers) == (1, [1]):
                return ""  # what ffmpeg writes into every file it makes
            if len(numbers) == 1:
                return f"{owner}.{numbers[0]}"
            if numbers:
                return str(owner)
        if n >= 3:
            break
    return ""
