"""Decode a recording once and hand back small frames and audio on the recording's own clock.

Over-the-air recordings lose signal. When that happens the timestamps inside the file jump, and a
tool that simply counts frames places everything after the dropout too early. Here every frame and
audio packet keeps its broadcast timestamp, damaged timestamps are discarded, and results are
expressed in the same time a player shows.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np

VIDEO_W, VIDEO_H = 128, 72  # plenty for black, colour, picture shape and cuts
LOGO_W, LOGO_H = 384, 216  # a station logo needs a little more detail
AUDIO_RATE = 16000
_WRAP = 2**33 / 90000

_PTS = re.compile(rb"frame:\d+\s+pts:\s*(-?\d+|NOPTS)\s")
_AUDIO = re.compile(rb"\bn:\s*(\d+) pts:(-?\d+|NOPTS) .*? channels:(\d+) .*?rate:(\d+) nb_samples:(\d+)")


class MediaError(RuntimeError):
    """The file could not be read as a recording."""


@dataclass
class Probe:
    duration: float
    start: float
    codec: str
    width: int
    height: int
    fps: float
    has_audio: bool
    pid: int | None = None  # the picture's number in a transport stream


@dataclass
class Clock:
    """Maps positions in decode order to seconds from the start of the recording."""

    time: np.ndarray  # seconds, NaN where the timestamp was unusable
    gaps: list[tuple[float, float]] = field(default_factory=list)


def probe(path: str | os.PathLike) -> Probe:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=format_name,duration,start_time:stream=id,codec_type,codec_name,width,height,avg_frame_rate,r_frame_rate",
         "-of", "json", "-i", str(path)],
        capture_output=True, text=True, timeout=120, check=False,
    ).stdout
    try:
        info = json.loads(out or "{}")
    except json.JSONDecodeError as exc:
        raise MediaError(f"ffprobe gave no usable answer for {Path(path).name}") from exc
    video = next((s for s in info.get("streams", []) if s.get("codec_type") == "video" and s.get("width")), None)
    if video is None:
        raise MediaError(f"no video stream in {Path(path).name}")

    def rate(text: str | None) -> float:
        num, _, den = (text or "0/1").partition("/")
        return float(num) / float(den or 1) if float(den or 1) else 0.0

    fps = rate(video.get("r_frame_rate"))
    if not 10 <= fps <= 130:
        fps = rate(video.get("avg_frame_rate"))
    if not 10 <= fps <= 130:
        fps = 30000 / 1001
    fmt = info.get("format", {})
    return Probe(
        duration=float(fmt.get("duration") or 0),
        start=float(fmt.get("start_time") or 0),
        codec=video.get("codec_name", ""),
        width=int(video["width"]),
        height=int(video["height"]),
        fps=fps,
        has_audio=any(s.get("codec_type") == "audio" for s in info.get("streams", [])),
        pid=int(video["id"], 0) if fmt.get("format_name") == "mpegts" and video.get("id") else None,
    )


def repair_clock(pts: np.ndarray, step: float | np.ndarray, limit: float) -> Clock:
    """Turn raw timestamps into a trustworthy, increasing clock.

    `pts` is in presentation order, `step` how long each entry should last. The timestamps are cut
    into runs that tick along normally; the longest set of runs that moves forward in time is kept
    and everything else (corrupt packets) is dropped.
    """
    pts = np.asarray(pts, np.float64)
    n = len(pts)
    if n == 0:
        return Clock(pts.copy())
    step = np.broadcast_to(np.asarray(step, np.float64), (n,))
    good = np.isfinite(pts) & (pts > -5) & (pts < limit)
    idx = np.nonzero(good)[0]
    if len(idx) == 0:
        return Clock(np.full(n, np.nan))
    ticks = np.concatenate([[0.0], np.cumsum(step)])
    drift = pts[idx] - ticks[idx]  # constant while the clock ticks normally
    # A run ends where the timestamp and the amount of content seen stop agreeing.
    cut = np.nonzero(np.abs(np.diff(drift)) > 0.25)[0] + 1
    starts = np.concatenate([[0], cut])
    ends = np.concatenate([cut, [len(idx)]])
    if len(starts) > 4000:  # hopeless reception: judge only the longest runs
        keep = np.sort(np.argsort(starts - ends)[:4000])
        starts, ends = starts[keep], ends[keep]
    first, last = pts[idx[starts]], pts[idx[ends - 1]]
    weight = (ends - starts).astype(np.float64)
    best = weight.copy()
    back = np.full(len(starts), -1)
    for i in range(1, len(starts)):
        ok = np.nonzero(last[:i] <= first[i] + 0.1)[0]
        if len(ok):
            j = ok[np.argmax(best[ok])]
            best[i] += best[j]
            back[i] = j
    chain = []
    i = int(np.argmax(best))
    while i >= 0:
        chain.append(i)
        i = int(back[i])
    chain.reverse()
    time = np.full(n, np.nan)
    gaps = []
    for k, r in enumerate(chain):
        span = idx[starts[r]:ends[r]]
        time[span] = pts[span]
        if k and first[r] - last[chain[k - 1]] > 0.5:
            gaps.append((float(last[chain[k - 1]]), float(first[r])))
    return Clock(time, gaps)


class _Reader(threading.Thread):
    def __init__(self, stream, size, sink):
        super().__init__(daemon=True)
        self.stream, self.size, self.sink = stream, size, sink
        self.error: Exception | None = None

    def run(self):
        try:
            while True:
                block = self.stream.read(self.size)
                if not block:
                    return
                if self.error is None:
                    self.sink(block)
        except Exception as exc:  # keep draining so ffmpeg never blocks on a full pipe
            self.error = exc
            while self.stream.read(1 << 20):
                pass


class _Stamps(threading.Thread):
    """Collects the timestamps ffmpeg writes for one stream of pictures, in seconds."""

    def __init__(self, pipe):
        super().__init__(daemon=True)
        self.pipe = pipe
        self.times: list[float] = []
        self.error: BaseException | None = None

    def run(self) -> None:
        with self.pipe:
            for line in self.pipe:
                if m := _PTS.match(line):
                    self.times.append(float("nan") if m[1] == b"NOPTS" else int(m[1]) / 90000)


def _scan_packets(path, info: Probe):
    """Raw timestamps and byte positions of the first video and audio stream, straight from the file."""
    proc = subprocess.Popen(
        ["ffprobe", "-v", "error", "-show_entries", "packet=codec_type,stream_index,pts_time,dts_time,pos",
         "-of", "csv=p=0", "-i", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    first: dict[bytes, bytes] = {}
    out = {b"video": ([], []), b"audio": ([], [])}
    for line in proc.stdout:
        cell = line.rstrip().split(b",")
        if len(cell) < 5 or cell[0] not in out:
            continue
        if first.setdefault(cell[0], cell[1]) != cell[1]:
            continue
        stamp = cell[3] if cell[3] != b"N/A" else cell[2]
        if stamp == b"N/A" or cell[4] == b"N/A":
            continue
        times, places = out[cell[0]]
        times.append(float(stamp))
        places.append(int(cell[4]))
    proc.wait()
    return {k.decode(): (np.array(t), np.array(p, np.int64)) for k, (t, p) in out.items()}


def healthy_spans(path, info: Probe) -> list[tuple[int, int, float]]:
    """Byte ranges of the file whose timestamps can be trusted, as (from, to, first timestamp).

    One wildly wrong timestamp makes ffmpeg shift its clock for the rest of the file, so stretches
    containing any are left out and the parts around them are decoded on their own.
    """
    size = os.path.getsize(path)
    streams = _scan_packets(path, info)
    video_t, video_p = streams["video"]
    if len(video_t) == 0:
        return [(0, size, info.start)]
    limit = max(info.duration, 0) + 30
    poison = []
    kept = None
    for name, (times, places) in streams.items():
        if len(times) < 2:
            continue
        clock = repair_clock(times - info.start, 1 / info.fps if name == "video" else float(np.median(np.diff(times))), limit)
        good = np.isfinite(clock.time)
        if name == "video":
            kept = good
        if good.all() or not good.any():
            continue
        # How far a rejected timestamp is from what its neighbours say it should be.
        idx = np.arange(len(times))
        expected = np.interp(idx, idx[good], clock.time[good]) + info.start
        for i in np.nonzero(~good & (np.abs(times - expected) > 60))[0]:
            poison.append((int(places[i]), int(places[i + 1]) if i + 1 < len(places) else size))
    if not poison:
        return [(0, size, info.start)]
    slack = int(size / max(info.duration, 1))  # about one second of recording
    merged: list[list[int]] = []
    for a, b in sorted(poison):
        if merged and a <= merged[-1][1] + slack:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, max(a, b)])
    edges = [0] + [x for pair in merged for x in pair] + [size]
    spans = []
    for a, b in zip(edges[::2], edges[1::2]):
        inside = kept & (video_p >= a) & (video_p < b)
        if inside.sum() >= info.fps * 2:
            spans.append((a, b, float(video_t[np.nonzero(inside)[0][0]])))
    return spans or [(0, size, info.start)]


def _feed(path, start: int, stop: int, sink):
    """Copy one byte range into ffmpeg's stdin."""
    try:
        with open(path, "rb") as src, sink:
            src.seek(start)
            left = stop - start
            while left > 0:
                block = src.read(min(left, 1 << 20))
                if not block:
                    break
                sink.write(block)
                left -= len(block)
    except (BrokenPipeError, ValueError):
        pass


def decode(path, info: Probe, on_video, on_logo, on_audio, threads: int = 0):
    """Decode the recording, a healthy span at a time.

    Returns (video_pts, logo_pts, audio_pts, audio_len, audio_channels), with times in seconds from
    the start of the recording. on_video gets blocks of whole yuv420p frames, on_logo whole grey
    frames and on_audio mono 16-bit samples.
    """
    spans = healthy_spans(path, info)
    whole = len(spans) == 1 and spans[0][0] == 0 and spans[0][1] == os.path.getsize(path)
    parts = []
    for a, b, first in spans:
        part = _decode_span(path, info, None if whole else (a, b), on_video, on_logo, on_audio, threads)
        if part is None:
            continue
        v, l, s, length, channels = part
        # The 33-bit broadcast clock wraps every 26.5 hours; line the span up with the packet scan.
        wrap = 0.0 if whole or not len(v) else round((first - np.nanmedian(v[:30])) / _WRAP) * _WRAP
        parts.append((v + wrap - info.start, l + wrap - info.start, s + wrap - info.start, length, channels))
    if not parts or not sum(len(p[0]) for p in parts):
        raise MediaError(f"ffmpeg decoded nothing from {Path(path).name}")
    return tuple(np.concatenate([p[i] for p in parts]) for i in range(5))


def _decode_span(path, info: Probe, span, on_video, on_logo, on_audio, threads):
    """Decode one stretch in a single pass.

    Every picture's timestamp travels through a pipe of its own. ffmpeg's log would be easier, but
    since version 7 the streams are handled in parallel and their log lines get mixed up.
    """
    halve = 2 if info.fps > 40 else 1
    logo_every = max(1, round(info.fps))
    pipes = {name: os.pipe() for name in ("logo", "audio", "video_pts", "logo_pts")}

    def stamps(name: str) -> str:
        return ("settb=1/90000,metadata=mode=add:key=k:value=1,"
                f"metadata=mode=print:file='pipe\\:{pipes[name][1]}':direct=1")

    vf = ((f"framestep={halve}," if halve > 1 else "")
          + f"{stamps('video_pts')},scale={VIDEO_W}:{VIDEO_H}:flags=area,format=yuv420p")
    lf = f"framestep={logo_every},{stamps('logo_pts')},scale={LOGO_W}:{LOGO_H}:flags=area,format=gray"
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "info", "-copyts", "-threads", str(threads)]
    if info.codec == "mpeg2video" and info.width >= 1280:
        cmd += ["-lowres", "1"]  # half-size decode: far cheaper, and still bigger than we need
    cmd += (["-f", "mpegts", "-i", "pipe:0"] if span else ["-nostdin", "-i", str(path)])
    cmd += ["-map", "0:v:0", "-vf", vf, "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1",
            "-map", "0:v:0", "-vf", lf, "-fps_mode", "passthrough", "-f", "rawvideo", f"pipe:{pipes['logo'][1]}"]
    if info.has_audio:
        cmd += ["-map", "0:a:0?", "-af",
                f"ashowinfo,aresample={AUDIO_RATE},aformat=sample_fmts=s16:channel_layouts=mono",
                "-f", "s16le", f"pipe:{pipes['audio'][1]}"]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE if span else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=[w for _, w in pipes.values()])
    for _, w in pipes.values():
        os.close(w)
    if span:
        threading.Thread(target=_feed, args=(path, *span, proc.stdin), daemon=True).start()

    out = {name: os.fdopen(r, "rb") for name, (r, _) in pipes.items()}
    video_pts, logo_pts = _Stamps(out["video_pts"]), _Stamps(out["logo_pts"])
    readers = [
        _Reader(proc.stdout, VIDEO_W * VIDEO_H * 3 // 2 * 240, on_video),
        _Reader(out["logo"], LOGO_W * LOGO_H * 16, on_logo),
        _Reader(out["audio"], AUDIO_RATE * 2 * 30, on_audio),
        video_pts, logo_pts,
    ]
    for r in readers:
        r.start()
    sound = _sound_log(proc.stderr)
    for r in readers:
        r.join()
    proc.wait()
    for r in readers:
        if r.error:
            raise r.error
    if not video_pts.times:
        # Newer broadcasts can carry sound that ffmpeg has no decoder for. The picture alone still helps.
        return _decode_span(path, replace(info, has_audio=False), span, on_video, on_logo, on_audio, threads) if info.has_audio else None
    return np.array(video_pts.times), np.array(logo_pts.times), *sound


def _sound_log(log) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Start, length and channel count of every block of sound.

    A decoder warning can still land in the middle of one of these lines. The blocks are numbered,
    so a lost line costs one timestamp and never shifts the ones after it.
    """
    times: list[float] = []
    lengths: list[float] = []
    channels: list[int] = []
    base = 0  # numbering restarts when the sound format changes
    previous = -1
    for line in log:
        m = _AUDIO.search(line)
        if not m:
            continue
        number, rate = int(m[1]), int(m[4])
        if number <= previous:
            base = len(times)
        previous = number
        lost = base + number - len(times)
        if 0 < lost < 200:
            times += [float("nan")] * lost
            lengths += [int(m[5]) / rate] * lost
            channels += [int(m[3])] * lost
        times.append(float("nan") if m[2] == b"NOPTS" else int(m[2]) / rate)
        lengths.append(int(m[5]) / rate)
        channels.append(int(m[3]))
    return np.array(times), np.array(lengths), np.array(channels, np.int16)
