"""Notice when recordings start to look different from what is normal.

Advertising changes, stations change their logo, and a detector that slowly gets worse does so in
silence. So each channel is compared with its own past, and the review page says when something is off.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

RECENT = 3  # recordings in a row before it counts as a change
PAST = 30  # recordings that make up what is normal
LEAST_PAST = 6
LONG_ENOUGH = 15 * 60  # shorter recordings may well lack adverts


@dataclass
class Facts:
    """What matters about one recording, newest first in every list."""

    id: int
    title: str
    channel: str  # empty: unknown
    series: str
    duration: float
    adverts: float  # seconds marked as commercials
    doubtful: int
    logo: bool
    captions: bool
    corrected: bool = False

    @property
    def share(self) -> float:
        return self.adverts / self.duration if self.duration else 0.0


def _notice(kind: str, about: str, text: str, *recordings: Facts) -> dict:
    """`about` tells notices of one kind apart, so that dismissing one keeps the others."""
    return {"kind": kind, "key": f"{kind} {about}", "text": text, "recordings": [r.id for r in recordings]}


def _change(name: str, recent: list[Facts], past: list[Facts]) -> list[dict]:
    if any(r.corrected for r in recent):
        return []  # someone has looked already
    out = []
    about = recent[0].channel
    usual = float(np.median([r.share for r in past]))
    now = [r.share for r in recent]
    if usual >= 0.08 and max(now) < usual / 2:
        out.append(_notice("fewer", about, f"The last {len(recent)} recordings from {name} have far fewer commercials marked than usual "
                                    f"({np.median(now):.0%} instead of {usual:.0%}). Please check one: its breaks may have changed.", *recent))
    elif usual > 0 and min(now) > max(2 * usual, usual + 0.15):
        out.append(_notice("more", about, f"The last {len(recent)} recordings from {name} have far more commercials marked than usual "
                                   f"({np.median(now):.0%} instead of {usual:.0%}). Please check that no show is skipped.", *recent))
    unsure = [r.doubtful > 0 for r in past]
    if all(r.doubtful for r in recent) and np.mean(unsure) < 0.34:
        out.append(_notice("doubt", about, f"The last {len(recent)} recordings from {name} all have doubtful breaks, which is unusual. "
                                    "Correcting one or two helps with the rest.", *recent))
    for what, label in (("logo", "station logo"), ("captions", "captions")):
        if not any(getattr(r, what) for r in recent) and np.mean([getattr(r, what) for r in past]) >= 0.8:
            out.append(_notice(what, about, f"The {label} of {name} can no longer be found. Breaks there are harder to tell from now on.", *recent))
    return out


def notices(recordings: list[Facts], lengths: list[float] = (), exam: dict | None = None) -> list[dict]:
    """Everything worth telling, the most important first. `recordings` are sorted newest first."""
    out = []
    if exam and exam["worse"]:
        out.append(_notice("exam", str(exam["recordings"]), f"This version does worse than the one before on {exam['recordings']} recordings that you corrected: "
                                   f"it would skip {exam['skipped']:.0f} s of show (before: {exam['skipped_before']:.0f} s) "
                                   f"and miss {exam['missed']:.0f} s of commercials (before: {exam['missed_before']:.0f} s)."))
    usable = [r for r in recordings if r.duration >= LONG_ENOUGH]
    channels: dict[str, list[Facts]] = {}
    for r in usable:
        channels.setdefault(r.channel, []).append(r)
    empty = []
    for channel, rows in channels.items():
        # Names of channels are not part of a recording, so say what is on there.
        series = [r.series for r in rows]
        name = f"the channel with “{max(series, key=series.count)}”" if channel else "your channels"
        recent, past = rows[:RECENT], rows[RECENT : RECENT + PAST]
        if len(past) >= LEAST_PAST:
            found = _change(name, recent, past)
            out += found
            if any(n["kind"] == "fewer" for n in found):
                continue
        if any(r.corrected and r.adverts == 0 for r in rows[:RECENT]):
            continue  # someone confirmed that this happens here
        for i, r in enumerate(rows[:RECENT]):
            others = rows[i + 1 : i + 1 + PAST]
            shares = [o.share for o in others]
            # Nearly all others must have some: a channel may well show the odd film without a pause.
            if r.adverts == 0 and not r.corrected and len(others) >= 4 and np.quantile(shares, 0.25) >= 0.08:
                empty.append(_notice("none", str(r.id), f"No commercials were found in “{r.title}”, although {np.median(shares):.0%} is usual on that channel.", r))
    out += empty[:3]
    if lengths:
        names = [f"{x:g}" for x in lengths]
        text = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        out.append(_notice("lengths", text, f"Commercials of {text} seconds have become common in your recordings and are now recognised by their length."))
    return out
