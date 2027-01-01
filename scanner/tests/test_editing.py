"""Playback, and deleting breaks from the file itself. Everything runs on recordings made here."""

import json
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import replace

import numpy as np
import pytest

from comcut import export, features
from comcut.accounts import Accounts
from comcut.detect import Settings
from comcut.library import Library
from comcut.service import Service
from comcut.web import make_server

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
FPS = 30000 / 1001
SHOWN = "Shows/A Show/Season 1/A Show S01E01 Pilot.ts"


def record(path, seconds=70, seed=4, lost=None):
    """A recording whose picture and sound change all the time, like television."""
    rng = np.random.default_rng(seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    tone = np.repeat(rng.normal(0, 1, seconds * 8), 2000)
    wave = (rng.normal(0, 1, len(tone)) * 10 ** ((tone * 9 - 28) / 20)).clip(-1, 1)
    sound = path.with_suffix(".raw")
    sound.write_bytes((wave * 32767).astype("<i2").tobytes())
    maker = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", "176x120", "-r", "30000/1001", "-i", "-",
         "-f", "s16le", "-ar", "16000", "-ac", "1", "-i", str(sound), "-vf", "setsar=40/33", "-c:v", "mpeg2video", "-b:v", "1M", "-g", "15", "-bf", "2",
         "-c:a", "ac3", "-ar", "48000", "-output_ts_offset", "70000", "-f", "mpegts", str(path)], stdin=subprocess.PIPE)
    picture = rng.integers(0, 255, (8, 11)).astype(float)
    for _ in range(int(seconds * FPS)):
        if rng.random() < 1 / 70:
            picture = rng.integers(0, 255, (8, 11)) * rng.uniform(0.3, 1)
        picture = (picture + rng.normal(0, 3, picture.shape) + rng.normal(0, 2)).clip(0, 255)
        maker.stdin.write(np.kron(picture, np.ones((15, 16))).astype(np.uint8).tobytes())
    maker.stdin.close()
    assert maker.wait() == 0
    sound.unlink()
    if lost:
        data = path.read_bytes()
        a, b = (int(len(data) * x) // 188 * 188 for x in lost)
        path.write_bytes(data[:a] + data[b:])
    return path


@pytest.fixture(scope="module")
def tape(tmp_path_factory):
    return record(tmp_path_factory.mktemp("tape") / "tape.ts")


@pytest.fixture
def place(tmp_path, tape):
    folder = tmp_path / "recordings"
    file = folder / SHOWN
    file.parent.mkdir(parents=True)
    shutil.copy2(tape, file)
    library = Library(tmp_path / "data", Settings())
    service = Service(library, folder, settle=-1e9)
    service.scan()
    while service.work():
        pass
    assert library.all()[0]["status"] == "done", library.all()[0]["error"]
    accounts = Accounts(library.data)
    server = make_server(("127.0.0.1", 0), library, service, accounts)
    cookie = f"comcut_session={accounts.begin(accounts.first('boss', 'long enough')['id'])}"
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(path, method="GET", body=None):
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/api/recordings{path}", method=method,
                                         data=None if body is None else json.dumps(body).encode(), headers={"X-ComCut": "1", "Cookie": cookie})
        try:
            with urllib.request.urlopen(request, timeout=30) as reply:
                data = reply.read()
                return reply.status, json.loads(data) if "json" in reply.headers["Content-Type"] else data
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    yield library, service, file, call
    server.shutdown()
    server.server_close()
    accounts.close()
    library.close()


CUTS = [{"start": 0, "end": 8.4}, {"start": 30.2, "end": 41.7}]


@pytest.mark.parametrize("lost", [None, (0.6, 0.7)])
def test_cutting_keeps_everything_else(tmp_path, tape, lost):
    source = record(tmp_path / "lost.ts", lost=lost) if lost else tape
    parts = export.cut(source, tmp_path / "new.ts", CUTS)
    for (a, _), wanted in zip(parts, (8.4, 41.7)):
        assert wanted - 0.6 < a <= wanted + 0.02  # never later: that would lose some of the show
    before, after = features.extract(source), features.extract(tmp_path / "new.ts")
    assert export.same_content(before, after, parts) is None
    for wrong in ([(a + 1.5, b + 1.5) for a, b in parts], parts[::-1], parts[:1], [parts[0], (parts[1][0] + 1.2, parts[1][1] + 1.2)]):
        assert export.same_content(before, after, wrong)
    assert not list(tmp_path.glob(".comcut-*"))


def test_deleting_breaks(place):
    library, service, file, call = place
    rid = library.all()[0]["id"]
    size, recorded = file.stat().st_size, file.stat().st_mtime
    shown = [[b["start"], b["end"]] for b in CUTS]
    assert call(f"/{rid}/delete-breaks", "POST", {"breaks": shown})[0] == 409  # nobody reviewed it
    assert call(f"/{rid}/breaks", "PUT", CUTS)[0] == 200
    assert call(f"/{rid}/delete-breaks", "POST", {"breaks": shown[:1]})[0] == 409  # not what was shown
    assert call(f"/{rid}/delete-breaks", "POST")[0] == 409
    assert file.stat().st_size == size
    assert call(f"/{rid}/delete-breaks", "POST", {"breaks": shown})[0] == 202
    assert call(f"/{rid}/breaks", "PUT", [])[0] == 409  # too late to change anything
    assert call("")[1][0]["edit"] == {"state": "queued"}
    assert service.work()
    now = call(f"/{rid}")[1]
    assert now["status"] == "done" and now["edit"] is None and now["edited"]["breaks"] == 2 and now["list"] == []
    assert file.stat().st_size < 0.8 * size and 49 < now["duration"] < 52 and file.stat().st_mtime > recorded
    assert call("")[1][0]["id"] == rid and len(call("")[1]) == 1
    assert library.published(library.get(rid)) == []
    assert [p.name for p in file.parent.iterdir()] == [file.name]
    service.scan()  # the smaller file is the same recording, not a new one
    assert library.get(rid)["status"] == "done" and library.get(rid)["edited"]
    assert call(f"/{rid}/breaks", "DELETE")[0] == 200 and library.published(library.get(rid)) == []
    # What the original taught stays.
    old = next(r for r in library.all() if r["status"] == "missing")
    assert json.loads(old["corrected"])[0]["end"] == 8.4 and library.features_file(old["id"]).is_file()
    assert [f.id for f in library.facts()] == [old["id"]]


@pytest.mark.parametrize("trouble", ["content", "space", "changed", "crash", "breaks"])
def test_the_original_stays_if_anything_is_wrong(place, monkeypatch, trouble):
    library, service, file, call = place
    rid = library.all()[0]["id"]
    library.correct(rid, CUTS)
    if trouble == "content":
        real = export.cut
        monkeypatch.setattr(export, "cut", lambda s, t, b: [(a + 2, z + 2) for a, z in real(s, t, b)])
    elif trouble == "space":
        monkeypatch.setattr(export, "room_for", lambda _: False)
    elif trouble == "crash":
        monkeypatch.setattr(export, "cut", lambda *_: 1 / 0)
    service.request_edit(library.get(rid))
    if trouble == "changed":
        with open(file, "ab") as handle:
            handle.write(b"\0" * 188)
    if trouble == "breaks":
        library.correct(rid, CUTS[:1])
    content = file.read_bytes()
    service.edit(rid)
    edit = call("")[1][0]["edit"]
    assert edit["state"] == "failed" and edit["error"]
    assert file.read_bytes() == content and [p.name for p in file.parent.iterdir()] == [file.name]
    assert library.get(rid)["corrected"] and not library.get(rid)["edited"]
    assert call(f"/{rid}/delete-breaks", "DELETE")[0] == 200 and call("")[1][0]["edit"] is None


def test_read_only_folders(place):
    library, service, file, call = place
    rid = library.all()[0]["id"]
    file.parent.chmod(0o555)
    try:
        if export.obstacle(service.folder, SHOWN) is None:
            pytest.skip("this user may write everywhere")
        assert "no write permission" in call(f"/{rid}")[1]["obstacle"]
        library.correct(rid, CUTS)
        assert call(f"/{rid}/delete-breaks", "POST", {"breaks": [[b["start"], b["end"]] for b in CUTS]})[0] == 409
    finally:
        file.parent.chmod(0o755)
    (file.parent / "link.ts").symlink_to(file)
    assert "links" in export.obstacle(service.folder, str((file.parent / "link.ts").relative_to(service.folder)))
    (file.parent / "other.mkv").write_bytes(b"x")
    assert ".mkv" in export.obstacle(service.folder, str((file.parent / "other.mkv").relative_to(service.folder)))


def test_still_pictures_are_compared_by_sound(tape):
    measured = features.extract(tape)
    still, other = replace(measured, luma=np.full_like(measured.luma, 90)), replace(measured, luma=np.full_like(measured.luma, 90), level=measured.level[::-1].copy())
    parts = [(0.0, measured.duration)]
    assert export.same_content(still, still, parts) is None
    assert "sound" in export.same_content(still, other, parts)
    silent = replace(still, level=np.full_like(measured.level, -90))
    assert "Nothing to compare" in export.same_content(silent, silent, parts)


def test_leftovers_are_removed(place):
    _, service, file, _ = place
    (file.parent / ".comcut-7.ts").write_bytes(b"x")
    (file.parent / ".comcut-abc").mkdir()
    (file.parent / ".other.ts").write_bytes(b"x")
    service.clear_drafts()
    assert sorted(p.name for p in file.parent.iterdir()) == [".other.ts", file.name]


def test_playback(place, tmp_path):
    library, service, file, call = place
    rid = library.all()[0]["id"]
    status, video = call(f"/{rid}/video?t=20.5&to=32")
    assert status == 200
    (tmp_path / "v.mp4").write_bytes(video)
    levels = lambda path, *at: np.frombuffer(subprocess.run(
        ["ffmpeg", "-v", "error", *at, "-i", str(path), "-vf", "scale=8:8,format=gray", "-r", "10", "-f", "rawvideo", "-"],
        capture_output=True, check=True).stdout, np.uint8).reshape(-1, 64).mean(1)
    played = levels(tmp_path / "v.mp4")
    wanted = levels(file)[205 : 205 + len(played)]
    assert abs(len(played) - 115) <= 2
    assert max(np.corrcoef(played[2:-2], np.roll(wanted, s)[2:-2])[0, 1] for s in (-1, 0, 1)) > 0.97
    codecs = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,profile", "-of", "csv=p=0", str(tmp_path / "v.mp4")],
                            capture_output=True, text=True).stdout
    assert "h264" in codecs and "aac" in codecs
    film = call(f"/{rid}/film")[1]
    assert film["ready"] and film["count"] == 7 and call(f"/{rid}/{film['file']}")[1][:2] == b"\xff\xd8"
    sound = call(f"/{rid}/sound")[1]
    assert abs(len(sound) - 70 * 20) < 30 and len(set(sound)) > 20
    for size in ("tile", "small"):
        assert call(f"/{rid}/frame?t=12&size={size}")[1][:2] == b"\xff\xd8"


def test_a_viewer_who_leaves_ends_the_conversion(place):
    library, service, _, _ = place
    for _ in range(5):
        with service.player.stream(library.all()[0], 0, 60) as source:
            assert source.read(100)
    time.sleep(0.1)
    assert service.player.streams._value == 3
