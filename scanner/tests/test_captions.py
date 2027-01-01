"""The caption reader, on a transport stream put together by hand."""

import time

import numpy as np

from comcut import captions
from comcut.media import Probe
from comcut.stream import packets

FPS = 30000 / 1001
PID = 0x31
WRAP = 2**33


def odd(value: int) -> int:
    return value if bin(value).count("1") % 2 else value | 0x80


def stamp(prefix: int, ticks: int) -> bytes:
    t = ticks % WRAP
    return bytes([prefix << 4 | (t >> 30 & 7) << 1 | 1, t >> 22 & 255, (t >> 15 & 127) << 1 | 1, t >> 7 & 255, (t & 127) << 1 | 1])


def stream(pairs, start: float = 1000.0) -> bytes:
    """A video stream in which picture n carries the caption bytes pairs[n]."""
    out = bytearray()
    count = 0
    for n, (a, b) in enumerate(pairs):
        ticks = int((start + n / FPS) * 90000)
        block = b"\0\0\1\xb2GA94\x03" + bytes([0x42, 0xFF, 0xFC, odd(a), odd(b), 0xF9, 0, 0, 0xFF])
        picture = b"\0\0\1\xe0\0\0\x80\xc0\x0a" + stamp(3, ticks + 6006) + stamp(1, ticks) + b"\0\0\1\0" + bytes(150) + block + bytes(60)
        for k in range(0, len(picture), 184):
            part = picture[k : k + 184]
            room = 184 - len(part)
            head = bytearray([0x47, (0x40 if k == 0 else 0) | PID >> 8, PID & 255, (0x30 if room else 0x10) | count & 15])
            if room:
                head += bytes([room - 1]) + (b"\0" + b"\xff" * (room - 2) if room > 1 else b"")
            out += head + part
            count += 1
            out += b"\x47\x1f\xff\x10" + bytes(184)  # packets of no interest in between
    return bytes(out)


def talk(style: int, seconds: float):
    """Two letters every fifth picture, the style announced once a second."""
    for n in range(round(seconds * FPS)):
        yield (0x14, style) if n % 30 == 0 else (0x48, 0x49) if n % 5 == 0 else (0, 0)


def quiet(seconds: float):
    return [(0, 0)] * round(seconds * FPS)


def read(tmp_path, data: bytes, seconds: int, start: float = 1000.0):
    path = tmp_path / "x.ts"
    path.write_bytes(data)
    return captions.read(path, Probe(seconds, start, "mpeg2video", 1280, 720, FPS, True, PID), seconds + 1, seconds + 30)


PROGRAMME = [*talk(0x20, 30), *quiet(20), *talk(0x26, 15), *talk(0x29, 15)]


def check(style, changes):
    assert (style[2:28] == captions.POP_ON).mean() > 0.9
    assert (style[32:49] == captions.NOTHING).all()
    assert (style[52:63] == captions.ROLL_UP).mean() > 0.9
    assert (style[67:78] == captions.PAINT_ON).mean() > 0.9
    assert np.allclose(changes, [50.3, 65.3], atol=0.4)


def test_styles_and_changes(tmp_path):
    check(*read(tmp_path, stream(PROGRAMME), 80))


def test_the_broadcast_clock_starts_over(tmp_path):
    start = WRAP / 90000 - 40
    check(*read(tmp_path, stream(PROGRAMME, start), 80, start))


def test_damaged_packets(tmp_path):
    data = bytearray(stream(PROGRAMME))
    rng = np.random.default_rng(4)
    for at in sorted(rng.integers(0, len(data) - 5000, 25), reverse=True):
        del data[at : at + int(rng.integers(1, 700))]  # the packet grid shifts as well
    check(*read(tmp_path, bytes(data), 80))


def test_thousands_of_interruptions_stay_quick(tmp_path):
    data = np.frombuffer(stream(PROGRAMME) * 8, np.uint8)
    lost = np.random.default_rng(5).integers(0, len(data), 2000)
    path = tmp_path / "x.ts"
    path.write_bytes(np.delete(data, lost).tobytes())
    began = time.monotonic()
    whole = sum(len(rows) for rows in packets(path))
    assert whole > 0.5 * len(data) / 188 and time.monotonic() - began < 5


def test_no_captions_is_unknown_and_not_silence(tmp_path):
    style, changes = read(tmp_path, stream(quiet(60)), 60)
    assert (style == captions.UNKNOWN).all() and len(changes) == 0


def test_translations_are_ignored(tmp_path):
    pairs = [*talk(0x20, 30), *[(a + 8 if a == 0x14 else a, b) for a, b in talk(0x26, 30)]]
    style, changes = read(tmp_path, stream(pairs), 60)
    assert (style[33:58] == captions.NOTHING).all() and len(changes) == 0
