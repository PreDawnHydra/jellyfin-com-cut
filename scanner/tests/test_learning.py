"""What Com-Cut learns over time, and how it notices that something has changed."""

import sqlite3
from dataclasses import replace

import numpy as np
import pytest
from helpers import Tape
from test_captions import stream as television

from comcut import health, stream
from comcut.__main__ import main
from comcut.detect import Settings, detect
from comcut.library import Library, difference, verdict

UNUSUAL = (24, 24, 24, 24)


@pytest.fixture
def library(tmp_path):
    lib = Library(tmp_path / "data", Settings())
    yield lib
    lib.close()


def add(library, n, features, show="Show"):
    """Put a recording in the library as if the service had analysed it."""
    path = f"Shows/{show}/{show} {n}.ts"
    known = {r["path"]: (r["size"], r["mtime"]) for r in library.all()}
    library.sync({**known, path: (1000 + n, 1000.0 * n)})
    rid = next(r["id"] for r in library.all() if r["path"] == path)
    features.save(library.features_file(rid))
    library.judge(rid, features)
    return rid


def episode(seed, lengths, station="100.1"):
    f = Tape(seed).show(300 + 10 * seed).ads(*lengths).show(400).ads(*lengths).show(300).features()
    f.station = station
    return f


# --- advert lengths ---


def test_a_new_advert_length_is_learned_and_forgotten(library):
    for n in range(3):
        add(library, n, episode(n, (30, 24.0, 24.0, 15)))
    assert library.lengths() == []  # three recordings are not a trend
    for n in range(3, 6):
        add(library, n, episode(n, (30, 24.0, 24.0, 15)))
    assert library.lengths() == pytest.approx([24.0], abs=0.2)
    rid = add(library, 6, episode(0, (30, 30)))  # and then nobody sells them any more
    with library.lock:
        for n in range(7, 70):
            library.db.execute("INSERT INTO recordings (path, size, mtime, status, revision, automatic, extra) "
                               "SELECT ?, size, ?, status, ?, automatic, extra FROM recordings WHERE id = ?", (f"{n}.ts", 1000.0 * n, 100 + n, rid))
    assert library.lengths() == []


def test_random_lengths_teach_nothing(library):
    rng = np.random.default_rng(8)
    for n in range(12):
        add(library, n, episode(n, tuple(rng.uniform(8, 80, 5))))
    assert library.lengths() == []


def test_a_learned_length_helps():
    # No logo, and nothing but the lengths and fades to go by.
    f = Tape(3, logo=False).show(400).ads(*UNUSUAL).show(400).features()
    plain, taught = detect(f), detect(f, lengths=[24.0])
    sure = [max((b.confidence for b in r.breaks if abs(b.start - 400) < 2), default=0) for r in (plain, taught)]
    assert sure[1] >= sure[0]
    assert any("4 of 4 parts have an advert's exact length" in b.reasons for b in taught.breaks)


# --- the channel ---


@pytest.mark.parametrize("owner, number, name", [(0x04D2, 5, "1234.5"), (1, 3, "1.3"), (1, 1, "")])  # the last is ffmpeg's own
def test_station_is_read_from_the_stream(tmp_path, owner, number, name):
    pat = bytes([0, 0xB0, 13, owner >> 8, owner & 255, 0xC1, 0, 0, 0, number, 0xE0 | 1, 0, 1, 2, 3, 4])
    packet = bytes([0x47, 0x40, 0, 0x10, 0]) + pat
    data = (packet + b"\xff" * (188 - len(packet))) + television([(0, 0)] * 300)
    path = tmp_path / "x.ts"
    path.write_bytes(data)
    assert stream.station(path) == name


def test_a_file_without_a_station(tmp_path):
    path = tmp_path / "x.mkv"
    path.write_bytes(np.random.default_rng(1).integers(0, 256, 400_000, np.uint8).tobytes())
    assert stream.station(path) == ""


def test_logo_comes_from_the_same_channel(library):
    one, two = episode(1, (30, 30)), episode(2, (30, 30))
    one.station, two.station = "100.1", "200.2"
    one.logo_template, two.logo_template = np.full((4, 4), 0.25, np.float32), np.full((4, 4), 0.75, np.float32)
    add(library, 1, one, "First")
    add(library, 2, two, "Second")
    assert library.known_logo("Shows/Third/x.ts", "100.1").max() == pytest.approx(0.25)
    assert library.known_logo("Shows/Third/x.ts", "200.2").max() == pytest.approx(0.75)
    assert library.known_logo("Shows/Third/x.ts", "300.5") is None
    assert library.known_logo("Shows/Second/x.ts").max() == pytest.approx(0.75)  # channel unknown


# --- warnings ---


def facts(n, share=0.25, channel="100.1", doubtful=0, logo=True, captions=True, series="Show", duration=3600.0):
    return health.Facts(n, f"{series} {n}", channel, series, duration, share * duration, doubtful, logo, captions)


def kinds(rows):
    return [n["kind"] for n in health.notices(rows)]


def test_a_steady_channel_gives_no_warnings():
    rng = np.random.default_rng(2)
    assert kinds([facts(n, rng.uniform(0.18, 0.33), doubtful=int(rng.random() < 0.15)) for n in range(40)]) == []


@pytest.mark.parametrize("change, kind", [
    ({"share": 0.05}, "fewer"), ({"share": 0.6}, "more"), ({"doubtful": 2}, "doubt"), ({"logo": False}, "logo"), ({"captions": False}, "captions"),
])
def test_a_change_is_noticed_after_three_recordings(change, kind):
    past = [facts(n) for n in range(10, 30)]
    assert kinds([facts(1, **change), facts(2, **change), *past]) == []
    found = health.notices([facts(1, **change), facts(2, **change), facts(3, **change), *past])
    assert [n["kind"] for n in found] == [kind] and found[0]["recordings"] == [1, 2, 3]


def test_a_change_that_someone_checked_is_settled():
    rows = [facts(n, 0.05) for n in range(3)] + [facts(n) for n in range(10, 30)]
    assert kinds(rows) == ["fewer"]
    rows[1].corrected = True
    assert kinds(rows) == []
    rows = [facts(n, 0.0) for n in range(3)] + [facts(n) for n in range(10, 30)]
    rows[0].corrected = True  # and the two others are not brought up one by one either
    assert kinds(rows) == []


def test_channels_are_compared_with_themselves():
    public = [facts(n, 0.0, "400.1") for n in range(0, 20)]
    others = [facts(n, 0.3, "100.1") for n in range(20, 40)]
    assert kinds([x for pair in zip(public, others) for x in pair]) == []


def test_one_recording_without_breaks_is_mentioned():
    rows = [facts(1, 0.0), *[facts(n) for n in range(2, 7)]]
    assert kinds(rows) == ["none"]
    rows[0].corrected = True  # someone looked and agreed
    assert kinds(rows) == []
    assert kinds([facts(1, 0.0, duration=300.0), *rows[1:]]) == []  # too short to expect any


def test_too_little_history_is_no_reason_to_warn():
    assert kinds([facts(n, 0.0 if n < 3 else 0.3) for n in range(5)]) == []


# --- the exam ---


def test_difference():
    def b(*pairs):
        return [{"start": x, "end": y} for x, y in pairs]

    assert difference(b((10, 20), (50, 60)), b((12, 25))) == (12, 5)
    assert difference([], b((0, 30))) == (0, 30)
    assert difference(b((0, 30)), []) == (30, 0)


def test_losing_show_weighs_more_than_missing_adverts():
    assert not verdict(5, 0, 40, 0, 35)["worse"]
    assert verdict(5, 20, 0, 0, 35)["worse"]
    assert not verdict(5, 0, 50, 20, 0)["worse"]


def test_each_version_is_scored_on_corrected_recordings(library, monkeypatch):
    f = episode(1, (30, 30, 30))
    rid = add(library, 1, f)
    right = library.breaks_of(library.get(rid))
    library.correct(rid, right)
    assert library.exam() is None and library.notices() == []
    # An update that finds nothing at all any more
    import comcut.library as module
    monkeypatch.setattr(module, "ALGORITHM", module.ALGORITHM + 1)
    monkeypatch.setattr(module, "detect", lambda f, *a: replace(detect(f), breaks=[]))
    library.judge(rid, f)
    result = library.exam()
    assert result["worse"] and result["missed"] == pytest.approx(180, abs=2) and result["missed_before"] < 1
    assert [n["kind"] for n in library.notices()] == ["exam"]
    assert [(b["start"], b["end"]) for b in library.breaks_of(library.get(rid))] == [(b["start"], b["end"]) for b in right]


def test_exam_command_changes_nothing(tmp_path, monkeypatch, capsys):
    data = tmp_path / "data"
    library = Library(data, Settings())
    rid = add(library, 1, episode(1, (30, 30, 30)))
    library.correct(rid, library.breaks_of(library.get(rid)))
    library.close()

    def state():
        with sqlite3.connect(data / "comcut.db") as db:
            return db.execute("SELECT * FROM recordings").fetchall(), db.execute("SELECT * FROM exams").fetchall()

    before = state()
    monkeypatch.setattr("sys.argv", ["comcut", "exam", "--data", str(data), "--recordings", str(tmp_path)])
    main()
    assert "at least as well" in capsys.readouterr().out
    assert state() == before and (data / "features" / f"{rid}.npz").is_file()
    # The same with an answer that the detector will not reach
    library = Library(data, Settings())
    library.correct(rid, [])
    with library.lock:
        library.db.execute("UPDATE recordings SET automatic = '[]'")
        library.db.commit()
    library.close()
    with pytest.raises(SystemExit) as stop:
        main()
    assert "worse" in str(stop.value)


# The recordings table of version 0.1
FIRST = """
CREATE TABLE recordings (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    status TEXT NOT NULL,             -- waiting, done, failed, missing
    error TEXT,
    duration REAL,
    analysed REAL,
    revision INTEGER NOT NULL DEFAULT 0,
    automatic TEXT,                   -- breaks found, JSON
    corrected TEXT,                   -- breaks set by a person, JSON; always wins
    extra TEXT                        -- profile and curve for the review page, JSON
);
"""


def test_a_database_from_an_older_version_still_opens(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    with sqlite3.connect(data / "comcut.db") as db:
        db.executescript(FIRST)
        db.execute("INSERT INTO recordings (path, size, mtime, status, automatic, corrected, extra) VALUES ('a.ts', 1000, 1000, 'done', '[]', '[]', '{}')")
    db.close()
    library = Library(data, Settings())
    row = library.all()[0]
    assert row["station"] is None and row["corrected"] == "[]" and library.next_waiting()["path"] == "a.ts"
    assert library.notices() == [] and library.lengths() == []
    library.judge(row["id"], episode(1, (30, 30)))
    assert library.get(row["id"])["station"] == "100.1"
    assert library.exam()["worse"]  # nothing was the right answer, and the first version had it
    library.close()
