import time

import numpy as np
import pytest
from helpers import RATE, Tape, breaks, close

from comcut.detect import Repeat, Settings, detect


def episode(**kind) -> Tape:
    return Tape(**kind).show(300).ads(30, 15, 30, 60, 15).show(420).ads(30, 30, 15, 15, 30).show(500)


WANTED = [(300, 450), (870, 990)]


def test_finds_breaks_with_a_station_logo():
    result = detect(episode().features())
    assert close(breaks(result), WANTED)
    assert min(b.confidence for b in result.breaks) > 0.9


def test_finds_breaks_without_any_logo():
    assert close(breaks(detect(episode(logo=False).features())), WANTED)


def test_show_without_commercials_stays_whole():
    # Scenes that fade to black and silence, at lengths no advert has.
    tape = Tape().show(187.3).show(411.9).show(322.4).show(268.7)
    assert detect(tape.features()).breaks == []
    tape = Tape(logo=False).show(187.3).show(411.9).show(322.4).show(268.7)
    assert detect(tape.features()).breaks == []


def test_quiet_dark_scene_with_logo_is_not_a_break():
    tape = Tape().show(400).show(30, colour=3, loud=-45).show(500).ads(30, 30, 30, 30).show(300)
    assert close(breaks(detect(tape.features())), [(930, 1050)])


def test_logo_that_vanishes_for_a_scene_is_not_enough():
    tape = Tape().show(400).show(14, logo=False, fade=False).show(500).ads(30, 30, 30).show(300)
    assert [b for b in breaks(detect(tape.features())) if b[0] < 800] == []


def test_logo_returning_late_does_not_cost_any_show():
    tape = Tape().show(300).ads(30, 30, 30, 30).show(12, logo=False, fade=False).show(400)
    assert close(breaks(detect(tape.features())), [(300, 420)])


def test_picture_shape_alone_can_carry_a_break():
    tape = Tape(logo=False).show(300, pillar=16).ads(30, 30, 15, 45, fade=True).show(600, pillar=16)
    assert close(breaks(detect(tape.features())), [(300, 420)])


def test_break_without_fades_is_found_from_the_logo():
    tape = Tape().show(300, fade=False).ads(30, 30, 30, 30, fade=False).show(400)
    assert close(breaks(detect(tape.features())), [(300, 420)], slack=1.5)


def test_a_studio_that_goes_quiet_at_every_cut():
    # Microphones that switch off between speakers: silence at a cut, every few seconds.
    f = Tape(3, logo=False).show(400, shot=3.1).ads(30, 30, 15, 45).show(400, shot=3.1).features()
    for t in np.flatnonzero(f.change > 35) / RATE:
        if not 398 < t < 521:
            f.level[int((t - 0.08) * 100) : int((t + 0.08) * 100)] = -70
    assert close(breaks(detect(f)), [(400, 520)])


def test_one_very_long_advert():
    tape = Tape().show(500).ads(182, shot=9).show(500)
    assert close(breaks(detect(tape.features())), [(500, 682)])


def test_recording_that_starts_inside_a_break():
    tape = Tape().ads(17, 30, 30, 15).show(600).ads(30, 30, 30, 30).show(300)
    assert close(breaks(detect(tape.features())), [(0, 92), (692, 812)])


def test_start_without_a_logo_is_doubtful_without_other_signs():
    tape = Tape().show(23.4, logo=False, fade=False).show(700).ads(30, 30, 30, 30).show(300)
    assert all(b.confidence < 0.6 for b in detect(tape.features()).breaks if b.start < 1)


def test_padding_marks_the_neighbouring_programmes():
    tape = Tape().show(55).ads(10).show(600).ads(30, 30, 30, 30).show(610).ads(15).show(170)
    f = tape.features()
    result = detect(f, Settings(pre_padding=60, post_padding=180))
    assert close(breaks(result, "before"), [(0, 55)])
    assert close(breaks(result, "after"), [(1410, 1580)])
    assert detect(f, Settings(pre_padding=60, post_padding=180, mark_padding=False)).breaks[0].kind == "commercial"
    assert breaks(detect(f), "before") == []


def test_lost_reception_next_to_a_break_is_skipped_too():
    tape = Tape().show(360, fade=False).ads(30, 30, 30, 30).show(400)
    result = detect(tape.features(gaps=[(305, 359.9)]))
    assert close(breaks(result), [(305, 480)], slack=0.6)


def test_lost_reception_inside_a_show_is_not_a_break():
    tape = Tape().show(600).ads(30, 30, 30, 30).show(500)
    assert close(breaks(detect(tape.features(gaps=[(200, 290)]))), [(600, 720)])


def test_adverts_heard_elsewhere_raise_confidence():
    tape = Tape(logo=False).show(400, colour=20, loud=-21).ads(30, 30).show(500, colour=20, loud=-21)
    f = tape.features()
    plain = detect(f)
    helped = detect(f, repeats=[Repeat(400, 460, -0.18)])
    assert close(breaks(helped), [(400, 460)])
    assert max((b.confidence for b in plain.breaks), default=0) < helped.breaks[0].confidence


@pytest.mark.parametrize("seed", range(6))
def test_random_schedules(seed):
    rng = np.random.default_rng(seed)
    tape, wanted, at = Tape(seed), [], 0.0
    for _ in range(int(rng.integers(2, 5))):
        length = float(rng.uniform(240, 700))
        spots = [float(x) for x in rng.choice([15, 15, 30, 30, 30, 60, 10], int(rng.integers(4, 9)))]
        tape.show(length).ads(*spots)
        wanted.append((at + length, at + length + sum(spots)))
        at += length + sum(spots)
    tape.show(300)
    assert close(breaks(detect(tape.features())), wanted)


@pytest.mark.parametrize("seconds", [0.5, 3, 20])
def test_tiny_recordings_do_not_break_anything(seconds):
    detect(Tape().show(seconds).features(), Settings(pre_padding=60, post_padding=180))


def test_recording_with_hardly_any_black():
    # Only a handful of black frames in all: they must still count as black.
    tape = Tape(logo=False).show(1500).ads(30, 30, 30, 30).show(1500)
    assert close(breaks(detect(tape.features())), [(1500, 1620)])


def test_blank_recording():
    f = Tape(logo=False).show(120).features()
    f.valid[:] = False
    f.level[:] = np.nan
    detect(f)


def test_padding_comes_from_the_clock():
    s = Settings(pre_padding=60, post_padding=180)
    half_past = 1_700_000_100 // 300 * 300
    assert s.for_recording(half_past + 180, 1800 + 240) == Settings(pre_padding=60, post_padding=180)
    late = s.for_recording(half_past + 180, 1800 + 200)  # the tuner only started 20 s early
    assert (late.pre_padding, late.post_padding) == (20, 180)
    none = s.for_recording(half_past, 1800)
    assert (none.pre_padding, none.post_padding) == (0, 0)
    copied = s.for_recording(half_past + 77, 1800 + 240)  # the file's time says nothing any more
    assert (copied.pre_padding, copied.post_padding) == (0, 0)


def test_four_noisy_hours_stay_quick():
    tape = Tape(logo=False)
    for n in range(24):
        for _ in range(24):
            tape.show(20.7)
        tape.ads(30, 30, 30, 30)
    f = tape.features()
    started = time.time()
    detect(f)
    assert time.time() - started < 20


def test_rate_is_ntsc():
    assert abs(RATE - 29.97) < 0.001
