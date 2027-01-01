"""Fingerprints, clock repair, the library and the web API."""

import json
import os
import threading
import urllib.error
import urllib.request

import numpy as np
import pytest
from helpers import Tape

from comcut import fingerprint, media
from comcut.__main__ import main
from comcut.accounts import Accounts
from comcut.detect import Settings
from comcut.export import keep
from comcut.library import MANUAL, Library, clean_breaks, describe, series_of
from comcut.service import Service
from comcut.web import find_by_path, make_server, merged


def noise(seconds, seed):
    """Something that sounds a little like television: hiss whose colour keeps changing."""
    rng = np.random.default_rng(seed)
    parts = []
    for _ in range(int(seconds * 5)):
        spectrum = np.fft.rfft(rng.normal(0, 0.1, 3200))
        shape = np.interp(np.arange(len(spectrum)), np.linspace(0, len(spectrum), 24), rng.uniform(0.05, 1.5, 24))
        parts.append(np.fft.irfft(spectrum * shape))
    return np.concatenate(parts).astype(np.float32)


def prints(samples):
    return fingerprint.Printer(16000).feed(samples)


def test_finds_the_same_advert_in_two_recordings():
    rng = np.random.default_rng(5)
    advert = noise(30, 1)
    a = np.concatenate([noise(60, 2), advert, noise(60, 3)])
    b = np.concatenate([noise(101.37, 4), advert * 0.5, noise(20, 6)])
    b += rng.normal(0, 0.002, len(b)).astype(np.float32)
    found = fingerprint.find_repeats(prints(a), prints(b))
    assert len(found) == 1
    start, end, other, _ = found[0]
    offset = len(noise(101.37, 4)) / 16000
    assert abs(start - 60) < 1.5 and abs(end - 90) < 1.5 and abs((other - start) - (offset - 60)) < 0.2


def test_does_not_invent_repeats():
    assert fingerprint.find_repeats(prints(noise(120, 7)), prints(noise(120, 8))) == []


def test_finds_an_advert_shown_twice():
    advert = noise(30, 1)
    a = np.concatenate([noise(40, 2), advert, noise(60, 3), advert, noise(10, 9)])
    found = fingerprint.find_repeats(prints(a), prints(a), same=True)
    assert found and all(abs(abs(o - s) - 90) < 0.2 for s, _, o, _ in found)


def test_clock_keeps_real_time_across_lost_reception():
    pts = np.concatenate([np.arange(0, 100, 0.0334), np.arange(200, 300, 0.0334)])
    clock = media.repair_clock(pts, 0.0334, 301)
    assert np.allclose(clock.time[-1], pts[-1])
    assert len(clock.gaps) == 1 and abs(clock.gaps[0][0] - 100) < 0.1 and abs(clock.gaps[0][1] - 200) < 0.1


def test_clock_drops_wild_timestamps():
    pts = np.arange(0, 100, 0.0334)
    pts[1000:1005] += 90224
    clock = media.repair_clock(pts, 0.0334, 101)
    good = np.isfinite(clock.time)
    assert np.nanmax(clock.time) < 101 and good.sum() >= len(pts) - 5


def test_keep_is_the_opposite_of_breaks():
    breaks = [{"start": 0, "end": 10}, {"start": 50, "end": 60}, {"start": 60, "end": 70}, {"start": 90, "end": 100}]
    assert keep(breaks, 100) == [(10, 50), (70, 90)]
    assert keep([], 100) == [(0, 100)]


def test_series_name():
    assert series_of("Shows/The Show/Season 3/Episode.ts") == "The Show"
    assert series_of("Movies/Film (1999)/Film.ts") == "Film (1999)"
    assert series_of("Episode.ts") == "Episode"


@pytest.mark.parametrize("path, expected", [
    ("Shows/A Show/Season 2/A Show S02E08 Mr. X Meets Y.ts", ("Shows", "A Show", 2, 8, "Mr. X Meets Y")),
    ("Shows/A Show/A Show 2026_12_30_18_00_00.ts", ("Shows", "A Show", None, None, "")),
    ("Series/A Show/Season 1/A Show S01E02.ts", ("Shows", "A Show", 1, 2, "")),
    ("A Show/Season 1/A Show S01E02 - Title.ts", ("Shows", "A Show", 1, 2, "Title")),
    ("Movies/Film (1999)/Film (1999).ts", ("Movies", "Film (1999)", None, None, "")),
    ("Other/Evening News/Evening News.ts", ("Other", "Evening News", None, None, "")),
    ("Loose file.ts", ("Other", "Loose file", None, None, "")),
])
def test_where_a_recording_belongs(path, expected):
    assert tuple(describe(path).values()) == expected


def test_results_of_older_versions_get_the_new_wording(setup):
    library, _, _ = setup
    rid = library.all()[0]["id"]
    old = [{"start": 1.0, "end": 9.0, "kind": "commercial", "confidence": 0.9, "spots": [], "reasons": [
        "station logo missing 94% of the time", "no captions", "3 of 4 parts have an advert's exact length", "42 s of adverts heard in other recordings"]}]
    library.db.execute("UPDATE recordings SET automatic = ?, corrected = ? WHERE id = ?",
                       (json.dumps(old), json.dumps([{**old[0], "reasons": ["set by you"]}]), rid))
    library.db.execute("ALTER TABLE recordings RENAME COLUMN edited TO unused")
    library.db.commit()
    again = Library(library.data, Settings())
    row = again.get(rid)
    assert json.loads(row["automatic"])[0]["reasons"] == ["Station logo: Absent 94%", "Captions: None", "Standard ad lengths: 3 of 4", "Seen in other recordings: 42 s"]
    assert json.loads(row["corrected"])[0]["reasons"] == [MANUAL]
    again.close()


def test_clean_breaks():
    ok = clean_breaks([{"start": 50, "end": 60}, {"start": -3, "end": 10, "kind": "nonsense"}], 55)
    assert [(b["start"], b["end"], b["kind"]) for b in ok] == [(0, 10, "commercial"), (50, 55, "commercial")]
    for bad in ("x", [1], [{"start": 1}], [{"start": 5, "end": 5}], [{"start": float("nan"), "end": 5}],
                [{"start": 0, "end": 10}, {"start": 5, "end": 15}]):
        with pytest.raises(ValueError):
            clean_breaks(bad, 100)


def test_touching_breaks_are_offered_as_one():
    assert merged([{"start": 0, "end": 57, "kind": "before"}, {"start": 57, "end": 68, "kind": "commercial"},
                   {"start": 300, "end": 330, "kind": "commercial"}]) == [{"start": 0, "end": 68}, {"start": 300, "end": 330}]


@pytest.fixture
def setup(tmp_path):
    folder = tmp_path / "recordings"
    for n, name in enumerate(("Shows/A Show/Season 1/A Show S01E01.ts", "Shows/A Show/Season 1/A Show S01E02.ts", "Movies/Film/Film.ts")):
        file = folder / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"x" * (100 + n))
    library = Library(tmp_path / "data", Settings())
    service = Service(library, folder, settle=0)
    service.scan()
    for n, row in enumerate(sorted(library.all(), key=lambda r: r["path"])):
        f = Tape(n).show(300).ads(30, 30, 30, 30).show(300).features()
        f.save(library.features_file(row["id"]))
        library.index_repeats(row["id"], f.prints)
        library.judge(row["id"], f)
    yield library, service, folder
    library.close()


def test_library_follows_the_folder(setup):
    library, service, folder = setup
    assert len(library.all()) == 3 and all(len(library.published(r)) == 1 for r in library.all())
    film = next(r for r in library.all() if "Film" in r["path"])
    library.correct(film["id"], [{"start": 1, "end": 20}])
    (folder / "Movies/Film/Film.ts").rename(folder / "Movies/Film/Film (1999).ts")
    service.scan()
    again = library.get(film["id"])
    assert again["path"].endswith("Film (1999).ts") and again["corrected"] and again["status"] == "done"
    (folder / "Movies/Film/Film (1999).ts").unlink()
    service.scan()
    assert library.get(film["id"])["status"] == "missing"


def test_an_unmounted_folder_is_not_a_deletion(setup):
    library, service, folder = setup
    folder.rename(folder.with_name("gone"))
    service.scan()
    assert not service.folder_ok and all(r["status"] == "done" for r in library.all())
    folder.mkdir()  # an empty mount point
    service.scan()
    assert not service.folder_ok and all(r["status"] == "done" for r in library.all())
    folder.rmdir()
    folder.with_name("gone").rename(folder)
    service.scan()
    assert service.folder_ok


def test_corrections_survive_a_new_analysis(setup):
    library, _, _ = setup
    row = library.all()[0]
    library.correct(row["id"], [{"start": 10, "end": 20}])
    library.judge(row["id"], Tape(9).show(300).ads(30, 30, 30, 30).show(300).features())
    assert [(b["start"], b["end"]) for b in library.published(library.get(row["id"]))] == [(10, 20)]
    library.correct(row["id"], [])  # "there are no commercials here" is a correction as well
    assert library.published(library.get(row["id"])) == []


def test_an_update_judges_again(setup, monkeypatch):
    library, _, _ = setup
    assert Library(library.data, Settings()).next_waiting() is None
    monkeypatch.setattr("comcut.library.ALGORITHM", 999)
    again = Library(library.data, Settings())
    assert again.next_waiting() is not None and all(again.published(r) for r in again.all())
    again.close()


def test_padding_told_by_jellyfin(setup):
    library, service, _ = setup
    rows = sorted(library.all(), key=lambda r: r["path"])
    # The first recording ran from a minute before the hour until three minutes after the half hour.
    tape = Tape(20).show(60).ads(30).show(600).ads(30, 30, 30, 30).show(1050).ads(30).show(120)
    f = tape.features()
    rid, end = rows[0]["id"], 1_800_000_000 + 180
    library.db.execute("UPDATE recordings SET mtime = ? WHERE id = ?", (end, rid))
    f.save(library.features_file(rid))
    kinds = lambda r: {b["kind"] for b in library.breaks_of(library.get(r))}
    early = library.settings.for_recording(end, f.duration)
    assert library.padding() is None and early.pre_padding == early.post_padding == 0
    assert set(library.set_padding(60, 180)) == {r["id"] for r in rows}
    assert library.padding() == {"pre": 60, "post": 180, "by_hand": False}
    library.judge(rid, f)
    kept = library._settings_for(library.get(rid))
    assert (kept.pre_padding, kept.post_padding) == (60, 180)
    # A later change is for later recordings: this one was made with the old padding.
    assert set(library.set_padding(0, 600)) == {r["id"] for r in rows[1:]}
    kept = library._settings_for(library.get(rid))
    assert (kept.pre_padding, kept.post_padding) == (60, 180) and kinds(rid)
    for bad in ((-1, 0), (0, 1e9), (None, 0), ("60", 0), (True, 0), (float("nan"), 0)):
        with pytest.raises(ValueError):
            library.set_padding(*bad)
    library.close()
    again = Library(library.data, Settings())
    assert again.padding() == {"pre": 0, "post": 600, "by_hand": False}
    again.close()
    by_hand = Library(library.data, Settings(pre_padding=30))
    assert by_hand.set_padding(60, 180) == [] and by_hand.padding() == {"pre": 30, "post": 0, "by_hand": True}
    by_hand.close()


def test_padding_that_arrives_late_is_used_for_what_is_there(setup, monkeypatch):
    library, service, _ = setup
    judged = []
    monkeypatch.setattr(service, "reconsider", judged.append)
    service.second_look.update(library.set_padding(60, 180))
    service.look_again()
    assert sorted(x for s in judged for x in s) == sorted(r["id"] for r in library.all())


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read everything")
def test_no_permission_is_explained(setup):
    library, service, folder = setup
    shows = folder / "Shows"
    shows.chmod(0)
    try:
        service.scan()
        assert not service.folder_ok and "user" in service.folder_problem
        assert all(r["status"] == "done" for r in library.all())
    finally:
        shows.chmod(0o755)
    service.scan()
    assert service.folder_ok and service.folder_problem == ""
    film = folder / "Movies/Film/Film.ts"
    film.chmod(0)
    row = next(r for r in library.all() if "Film" in r["path"])
    service.analyse(row)
    assert library.get(row["id"])["status"] == "failed" and "No read permission" in library.get(row["id"])["error"]


def test_a_data_folder_that_cannot_be_written_is_explained(tmp_path, monkeypatch):
    (tmp_path / "data").write_text("not a folder")
    monkeypatch.setattr("sys.argv", ["comcut", "serve", "--data", str(tmp_path / "data"), "--recordings", str(tmp_path), "--port", "0"])
    with pytest.raises(SystemExit, match="cannot write to the data folder"):
        main()


def test_path_matching(setup):
    library, _, _ = setup
    path = "/media/Recordings/Shows/A Show/Season 1/A Show S01E02.ts"
    assert find_by_path(library, path)["path"].endswith("E02.ts")
    assert find_by_path(library, path, 101)["path"].endswith("E02.ts")
    assert find_by_path(library, path, 5) is None  # same name, different file
    assert find_by_path(library, "D:\\Recordings\\Movies\\Film\\Film.ts")["path"] == "Movies/Film/Film.ts"
    assert find_by_path(library, "/media/Movies/Other/Film.ts") is None
    assert find_by_path(library, "") is None


@pytest.fixture
def web(setup):
    library, service, folder = setup
    accounts = Accounts(library.data)
    server = make_server(("127.0.0.1", 0), library, service, accounts)
    cookie = f"comcut_session={accounts.begin(accounts.first('boss', 'long enough')['id'])}"
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(path, method="GET", body=None, headers=None, raw=False):
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}", method=method,
                                         data=None if body is None else json.dumps(body).encode(), headers={"Cookie": cookie, **(headers or {})})
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                data = reply.read()
                return reply.status, data if raw else json.loads(data)
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    yield library, call
    server.shutdown()
    server.server_close()
    accounts.close()


def test_api(web):
    library, call = web
    rid = library.all()[0]["id"]
    assert call("/", raw=True)[0] == 200 and call("/app.js", raw=True)[0] == 200
    assert call("/api/status")[1]["revision"] == library.revision()
    assert len(call("/api/recordings")[1]) == 3
    detail = call(f"/api/recordings/{rid}")[1]
    assert len(detail["list"]) == 1 and detail["curve"]
    changes = call("/api/changes?since=0")[1]
    assert len(changes["paths"]) == 3 and changes["library"] == library.identity
    before = changes["revision"]
    ours = {"X-ComCut": "1"}
    assert call(f"/api/recordings/{rid}/breaks", "PUT", [{"start": 5, "end": 50}])[0] == 403
    assert call(f"/api/recordings/{rid}/breaks", "PUT", [{"start": 50, "end": 5}], ours)[0] == 400
    assert call(f"/api/recordings/{rid}/breaks", "PUT", [{"start": 5, "end": 50}], ours)[0] == 200
    path = library.get(rid)["path"]
    assert call(f"/api/changes?since={before}")[1]["paths"] == [path]
    reply = call("/api/segments?path=" + urllib.request.quote("/media/x/" + path))[1]
    assert reply["ready"] and reply["segments"] == [{"start": 5, "end": 50}]
    assert call(f"/api/recordings/{rid}/breaks", "DELETE", None, ours)[0] == 200
    assert call(f"/api/recordings/{rid}")[1]["corrected"] is False
    status = call("/api/status")[1]
    assert status["app"] == "com-cut" and status["recordings"] == 3 and status["failed"] == 0 and status["padding"] is None
    assert call("/api/padding", "PUT", {"pre": 60, "post": 180})[0] == 403
    for bad in (None, [], {}, {"pre": 60}, {"pre": "x", "post": 1}):
        assert call("/api/padding", "PUT", bad, ours)[0] == 400
    assert call("/api/padding", "PUT", {"pre": 1, "post": 1}, {**ours, "Transfer-Encoding": "chunked"})[0] == 400
    assert call("/api/padding", "PUT", {"pre": 60, "post": 180}, ours)[0] == 200
    assert call("/api/changes?since=0")[1]["padding"] == {"pre": 60, "post": 180, "by_hand": False}
    assert call("/api/segments?path=/media/nothing.ts")[1] == {"known": False, "ready": False, "segments": []}


@pytest.mark.parametrize("path", ["/../comcut.db", "/static/app.js", "/api/recordings/999", "/api/recordings/1/frame?t=nan", "/api/recordings/1/frame?t=1&size=huge", "/api/recordings/1/video?t=9&to=3", "/secret.js", "/api/changes?since=x"])
def test_api_refuses(web, path):
    assert web[1](path)[0] in (400, 404)


def test_a_correction_reaches_related_recordings(setup):
    library, service, _ = setup
    a, b = [r["id"] for r in library.all()][:2]
    library.db.execute("INSERT INTO repeats VALUES (?, 300, 330, ?, 300, 330)", (a, b))
    assert library.linked(a) == {b} and library.linked(b) == {a}
    assert [(r.start, r.end) for r in library.repeats_for(b) if r.weight < 0] == [(300, 330)]
    library.correct(a, [])  # so that audio was part of the show after all
    assert all(r.weight > 0 for r in library.repeats_for(b))
