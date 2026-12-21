"""The OLED eyes: moods from what the Pi knows, blinking, and fitting the screen."""

import random
from dataclasses import replace

import pytest

from desk_presence import config
from desk_presence.display import Display, Snapshot, observed, render
import time

from desk_presence.eyes import SHAPES, EyeAnimator, Look, choose, draw, energy_at, toward
from desk_presence.presence import PresenceTracker, State
from helpers import frame, person
from test_display import FakeBackend


def seen(**changes):
    return replace(Snapshot(phase="watching", frame_time=10, state=State.SEATED, people=1,
                            upper_points=7, lux=100, pc_status="UNLOCKED", look_x=0.5,
                            face="FACE PRACTICE READY"), **changes)


@pytest.mark.parametrize("changes, mood, caption", [
    ({}, "calm", ""),
    ({"state": State.STOOD_UP}, "calm", ""),
    ({"state": State.AWAY, "look_x": None}, "calm", ""),
    ({"state": State.AWAY, "lock_seconds": 1.24}, "worried", "TEST LOCK IN 1.2S"),
    ({"state": State.AWAY, "lock_seconds": 1.0, "practice": False}, "worried", "LOCK IN 1.0S"),
    ({"action": "HELD: TYPING", "action_until": 20}, "curious", "TYPING: LOCK HELD"),
    ({"action": "WOULD LOCK", "action_until": 20}, "sleep", "TEST: WOULD LOCK"),
    ({"pc_status": "LOCK_SCREEN"}, "sleep", ""),
    ({"pc_status": "LOCK_SCREEN", "face": "TEST MATCH 2/5"}, "focused", "LOOKING FOR YOU"),
    ({"face_result": "WOULD UNLOCK", "face_until": 20}, "happy", "TEST: WOULD UNLOCK"),
    ({"state": State.TOO_DARK}, "sleepy", "TOO DARK TO SEE"),
    ({"second_person": True}, "surprised", "SOMEONE BEHIND YOU"),
    ({"pause_until": 10 + 30 * 60}, "happy", "PAUSED 30 MIN"),
    ({"holding": "hands_up", "hold": 0.5}, "focused", "HOLD FOR PAUSE"),
    ({"holding": "hands_up", "hold": 0.5, "pause_until": 100}, "focused", "HOLD TO RESUME"),
    ({"holding": "phone", "hold": 0.5, "pause_until": 100}, "happy", "PAUSED 2 MIN"),
    ({"action": "HELLO", "action_until": 21.0, "holding": "phone", "hold": 0.4}, "focused", "HOLD FOR MUSIC"),
    ({"action": "HELLO", "action_until": 15.0, "second_person": True}, "surprised", "SOMEONE BEHIND YOU"),
    ({"action": "HELLO", "action_until": 15.0, "lock_seconds": 1.2}, "worried", "TEST LOCK IN 1.2S"),
    ({"action": "HELLO", "action_until": 15.0, "face_result": "FACE REFUSED", "face_until": 20}, "annoyed", "FACE REFUSED"),
    ({"action": "HELLO", "action_until": 21.0, "pause_until": 100}, "happy", "HI THERE!"),
    ({"wave_hint": True}, "curious", ""),
    ({"face": "MANUAL UNLOCK NEEDED"}, "worried", "UNLOCK PC MANUALLY"),
])
def test_moods_follow_what_the_pi_knows(changes, mood, caption):
    look = choose(seen(**changes), 10.0)
    assert (look.mood, look.caption) == (mood, caption)


def test_eyes_look_toward_you():
    assert toward(0.5) == 0
    assert toward(0.1) > 0.5  # left of the picture is Buddy's left: the viewer's right
    assert toward(0.9) < -0.5
    assert toward(0.1, mirror=True) < -0.5
    assert choose(seen(state=State.STOOD_UP), 10).y < -0.5  # up at you
    assert choose(seen(state=State.AWAY, lock_seconds=2.0), 10).x == -1.0  # at the door


def test_every_mood_and_caption_fits_the_screen():
    moods = list(SHAPES)
    for mood in moods:
        for x, y in ((-1, -1), (0, 0), (1, 1)):
            for caption, alert in (("", False), ("SOMEONE BEHIND YOU", True), ("TEST LOCK IN 4.9S", False)):
                image = draw(Look(mood, x, y, caption, alert), x, y)
                assert image.size == (128, 64) and image.mode == "1"
                assert image.getbbox() is not None  # something is drawn


def test_blinks_every_few_seconds():
    eyes = EyeAnimator(rng=random.Random(1))
    lit = []
    for i in range(200):  # 20 seconds at the eyes' 10 frames a second
        lit.append(sum(bin(b).count("1") for b in eyes.render(seen(), 10 + i * 0.1 + 0.03).tobytes()))
    open_eyes = max(lit)
    blinks = sum(1 for a, b in zip(lit, lit[1:]) if b < 0.6 * open_eyes <= a)
    assert 2 <= blinks <= 10


def test_display_shows_eyes_while_watching_and_status_otherwise():
    device = FakeBackend(None)
    d = Display(config.DisplaySettings(), backend=lambda s: device)
    assert d.refresh == 0.1
    d.publish(seen())
    d._tick(10.0)
    assert device.shown[-1].tobytes() != render(seen(), 10.0).tobytes()
    starting = Snapshot()
    d.publish(starting)
    d._tick(10.5)
    assert device.shown[-1].tobytes() == render(starting, 10.5).tobytes()
    d.publish(seen())
    d._tick(40.0)  # results went stale: the status screen says so
    assert device.shown[-1].tobytes() == render(seen(), 40.0).tobytes()


def test_snapshot_says_where_your_head_is():
    tracker = PresenceTracker(config.PresenceSettings(), config.SecondPersonSettings())
    f = frame(1, [person(x=0.3)])
    assert observed(f, tracker.update(f), tracker).look_x == pytest.approx(0.3)
    f = frame(2)
    assert observed(f, tracker.update(f), tracker).look_x is None


def test_style_setting_is_checked(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[display]\nstyle = "status"\neyes_mirror = true\n')
    s = config.load(path).display
    assert s.style == "status" and s.eyes_mirror
    path.write_text('[display]\nstyle = "googly"\n')
    with pytest.raises(ValueError):
        config.load(path)



NOON = lambda: time.struct_time((2026, 12, 21, 12, 0, 0, 0, 355, 0))
LATE = lambda: time.struct_time((2026, 12, 21, 23, 40, 0, 0, 355, 0))


def lit(image):
    return sum(bin(b).count("1") for b in image.tobytes())


def test_extras_match_the_moment():
    assert choose(seen(state=State.AWAY, lock_seconds=2.0), 10).extra == "sweat"
    assert choose(seen(action="HELD: TYPING", action_until=20), 10).extra == "question"
    assert choose(seen(second_person=True), 10).extra == "bang"
    assert choose(seen(pc_status="LOCK_SCREEN"), 10).extra == "zzz"
    assert choose(seen(face_result="WOULD UNLOCK", face_until=20), 10).extra == "heart"
    assert choose(seen(face="FACE REFUSED"), 10).mood == "annoyed"
    assert choose(seen(face="UNLOCK FAILED"), 10).mood == "sad"
    assert choose(seen(action="THUMBS UP", action_until=20), 10).extra == "heart"


def test_sleep_without_explicit_extra_still_shifts_eyes_for_zzz():
    with_extra = draw(Look("sleep", extra="zzz"), 0.0, 0.0, now=0.5)
    without_extra = draw(Look("sleep"), 0.0, 0.0, now=0.5)
    assert with_extra.tobytes() == without_extra.tobytes()


def test_looks_first_then_reacts():
    eyes = EyeAnimator(rng=random.Random(1), clock=NOON)
    eyes.render(seen(), 10.0)
    eyes.render(seen(second_person=True), 10.1)
    assert eyes.mood == "calm"  # still turning toward it
    eyes.render(seen(second_person=True), 10.4)
    assert eyes.mood == "surprised"


def test_moods_blend_instead_of_jumping():
    eyes = EyeAnimator(rng=random.Random(1), clock=NOON)
    eyes.render(seen(), 10.0)
    sizes = [eyes.render(seen(second_person=True), 10.0 + i * 0.05) and eyes.parts["h"].value for i in range(1, 30)]
    steps = [b - a for a, b in zip(sizes, sizes[1:])]
    assert max(abs(x) for x in steps) < 4  # no snap
    assert max(sizes) > 34 + 7  # overshoots the surprised size a touch: stretch


def test_buddy_breathes_while_you_sit():
    eyes = EyeAnimator(rng=random.Random(1), clock=NOON)
    eyes.next_blink = eyes.next_glance = 1e9  # no blinks or glances
    heights = [eyes.render(seen(), 10 + i * 0.25).getbbox() for i in range(17)]
    assert len({b[3] - b[1] for b in heights}) > 1


def test_drowsy_late_at_night():
    assert energy_at(12) == 1.0 and energy_at(23.5) < 0.6 and energy_at(3) < 0.6
    day, night = (EyeAnimator(rng=random.Random(1), clock=c) for c in (NOON, LATE))
    for e in (day, night):
        e.next_blink = e.next_glance = 1e9
    assert lit(night.render(seen(), 10)) < 0.8 * lit(day.render(seen(), 10))


def test_a_happy_hop_when_you_come_back():
    eyes = EyeAnimator(rng=random.Random(1), clock=NOON)
    eyes.render(seen(state=State.AWAY, look_x=None), 10.0)
    eyes.render(seen(), 10.1)
    assert eyes.cheer > 0.8
    eyes.render(seen(), 10.5)
    assert eyes.mood == "calm" and eyes.parts["bottom"].value > 0.2  # smiling while it greets you


def test_sometimes_blinks_twice():
    eyes = EyeAnimator(rng=random.Random(4), clock=NOON)
    eyes.next_glance = 1e9
    shut = [lit(eyes.render(seen(), 10 + i * 0.04)) for i in range(1500)]
    full = max(shut)
    starts = [i for i, (a, b) in enumerate(zip(shut, shut[1:])) if b < 0.5 * full <= a]
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert any(g * 0.04 < 0.5 for g in gaps)  # two blinks close together
