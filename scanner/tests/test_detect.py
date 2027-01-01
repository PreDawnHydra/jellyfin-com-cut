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


def test_a_break_does_not_run_on_once_the_logo_is_back():
    # The first scene ends in black after exactly ten seconds, for seven of which the logo was on.
    tape = Tape().show(300).ads(30, 30, 30, 30).show(3, logo=False, fade=False).show(7).show(400)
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


def hush(f):
    """Take away every black frame and every silence."""
    dark = f.bright < 40
    f.bright[dark], f.luma[dark] = 190, 95
    f.level[f.level < -50] = -25
    return f


def test_captions_alone_can_carry_a_break():
    f = hush(Tape(logo=False, captions=True).show(400).ads(30, 30, 15, 45).show(400).ads(30, 60, 30).show(300).features())
    assert close(breaks(detect(f)), [(400, 520), (920, 1040)], 1.5)


def test_captions_in_another_style_give_an_advert_away():
    tape = Tape(logo=False, captions=True).show(400).ads(30, 30, captions=2).ads(15, 45, captions=3).show(500)
    assert close(breaks(detect(tape.features())), [(400, 520)])


def test_a_captioned_advert_is_still_an_advert():
    tape = Tape(captions=True).show(400).ads(30, 90, 30, captions=1).show(500)
    assert close(breaks(detect(tape.features())), [(400, 550)])


def test_an_opening_without_the_logo_is_still_the_show():
    """Stations hide the logo for titles and sponsors. Many short scenes are not many proofs."""
    tape = Tape().show(500).ads(30, 15, 30, 15, 30)
    for scene in (22, 37, 27, 52, 33):
        tape.show(scene, logo=False)
    found = [b for b in detect(tape.show(18, logo=False, fade=False).show(600).features()).breaks if b.confidence >= 0.6]
    assert len(found) == 1 and abs(found[0].start - 500) < 1 and abs(found[0].end - 620) < 1


@pytest.mark.parametrize("length", [23.4, 38.3])
def test_a_doubtful_scene_after_a_break_stays_in(length):
    """It looks different and has no logo or captions yet, but no advert is this long."""
    tape = Tape(captions=True).show(400).ads(30, 30, 15, 30, 15, 30)
    tape.show(length, logo=False, colour=25, captions=0, fade=False).show(600)
    assert close(breaks(detect(tape.features())), [(400, 550)])


def test_credits_without_the_logo_are_still_the_show():
    tape = Tape().show(600).show(18, logo=False)
    for scene in (22, 37, 27, 52):
        tape.show(scene, logo=False)
    found = [b for b in detect(tape.ads(30, 15, 30, 15, 30).show(600).features()).breaks if b.confidence >= 0.6]
    assert len(found) == 1 and abs(found[0].start - 756) < 1 and abs(found[0].end - 876) < 1


def test_an_advert_in_the_colours_of_the_show_does_not_split_a_break():
    """The logo never came back, so the show did not either."""
    look = {"colour": 12, "tint": (122, 135)}
    tape = Tape().show(500).ads(30, 30, 15).ads(82, **look).ads(15, 30, 30).show(600)
    found = [b for b in detect(tape.features()).breaks if b.confidence >= 0.6]
    assert len(found) == 1 and abs(found[0].start - 500) < 1 and abs(found[0].end - 732) < 1


@pytest.mark.parametrize("logo", [True, False])
def test_a_recording_of_mostly_adverts_is_doubted_without_a_logo(logo):
    tape = Tape(logo=logo).show(180).ads(*[30] * 12).show(200).ads(*[30] * 12).show(160)
    found = [b for b in detect(tape.features()).breaks if b.end - b.start > 300]
    assert len(found) == 2 and all((b.confidence >= 0.6) == logo for b in found)


def test_captioned_adverts_count_where_they_are_usual():
    # On this channel most adverts are captioned like the show, so that is no reason to doubt one.
    tape = Tape(captions=True).show(400).ads(30, 30, 15, 45, captions=1).show(400).ads(30, 30, 30, captions=1).show(300)
    assert close(breaks(detect(tape.features())), [(400, 520), (920, 1010)])


def test_captions_that_pause_in_a_quiet_scene_are_not_a_break():
    tape = Tape(captions=True).show(300).show(40, captions=0).show(400).ads(30, 30, 30).show(300)
    assert close(breaks(detect(tape.features())), [(740, 830)])


def test_a_scene_does_not_become_an_advert_by_looking_like_itself():
    # One long stretch in another setting, without any other sign. It may not be its own witness.
    tape = Tape(logo=False).show(400).ads(30, 30, 30).show(200).show(500, tint=(140, 118), colour=20).show(300)
    assert close(breaks(detect(tape.features())), [(400, 490)])


@pytest.mark.parametrize("seed", range(6))
def test_luck_is_not_proof(seed):
    # Junctions everywhere and nothing else: some are bound to be exactly thirty seconds apart.
    rng = np.random.default_rng(seed)
    tape = Tape(seed, logo=False)
    for length in rng.uniform(3, 14, 150):
        tape.show(length)
    found = [b for b in detect(tape.features()).breaks if b.confidence >= 0.6]
    assert sum(b.end - b.start for b in found) == 0


@pytest.mark.parametrize("lengths", [(27, 13, 33, 24), (6, 6, 6, 6, 6, 6, 6), (38, 52, 17, 26)])
def test_adverts_of_unusual_lengths(lengths):
    tape = Tape().show(400).ads(*lengths).show(400).ads(*lengths).show(300)
    total = sum(lengths)
    assert close(breaks(detect(tape.features())), [(400, 400 + total), (800 + total, 800 + 2 * total)])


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
    for _part in range(24):
        for _ in range(24):
            tape.show(20.7)
        tape.ads(30, 30, 30, 30)
    f = tape.features()
    started = time.time()
    detect(f)
    assert time.time() - started < 20


def test_rate_is_ntsc():
    assert abs(RATE - 29.97) < 0.001
