"""Tests for Buddy's inner life (mind.py) and its EyeAnimator / Display wiring."""

from __future__ import annotations

import math
import random
import time

from desk_presence import config, display, eyes, mind
from desk_presence.presence import State


def _fake_time(hour: int, minute: int = 0):
    return lambda: time.struct_time((2026, 12, 24, hour, minute, 0, 3, 358, 0))


def _calm_snap(state=State.SEATED, now=100.0, **kw):
    return display.Snapshot(phase="watching", frame_time=now, state=state, **kw)


def test_slow_blink_openness_curve_and_edge_cases():
    assert mind.slow_blink_openness(-0.1) == 1.0
    assert mind.slow_blink_openness(0.0) == 1.0
    assert mind.slow_blink_openness(0.55) == 0.0
    assert 0.0 < mind.slow_blink_openness(0.22) < 1.0
    assert 0.0 < mind.slow_blink_openness(1.0) < 1.0
    assert mind.slow_blink_openness(mind.SLOW_BLINK_SECONDS) == 1.0
    assert mind.slow_blink_openness(float("nan")) == 1.0
    assert mind.slow_blink_openness(float("inf")) == 1.0


def test_usual_arrival_median_and_corrupt_entries():
    class FakeDay:
        def __init__(self, first_at):
            self.first_at = first_at

    class FakeHabits:
        today = type("T", (), {"date": "2026-12-24"})()

        def days(self):
            return ["2026-12-20", "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"]

        def load_day(self, name):
            return {
                "2026-12-20": FakeDay("08:30"),
                "2026-12-21": FakeDay("09:00"),
                "2026-12-22": FakeDay("bad"),
                "2026-12-23": FakeDay("09:30"),
                "2026-12-24": FakeDay("07:00"),  # excluded (today)
            }.get(name)

    assert mind.usual_arrival(FakeHabits()) == 9 * 60.0

    class SparseHabits(FakeHabits):
        def days(self):
            return ["2026-12-20", "2026-12-21"]

    assert mind.usual_arrival(SparseHabits()) is None


def test_greet_by_absence_tiers_and_early_late_arrival():
    s = config.MindSettings()
    m = mind.Mind(s, rng=random.Random(1), clock=_fake_time(8, 0))
    calm = eyes.Look("calm")

    # Short step away (< notice_seconds) -> soft pleased look
    m.step(_calm_snap(State.AWAY, 10.0), calm, 10.0)
    n = m.step(_calm_snap(State.SEATED, 30.0), calm, 30.0)
    assert n.mood == "pleased" and not n.caption

    # Break (>= 10 min) -> happy/pleased bounce
    m2 = mind.Mind(s, rng=random.Random(2), clock=_fake_time(14, 0))
    m2.step(_calm_snap(State.AWAY, 0.0), calm, 0.0)
    n2 = m2.step(_calm_snap(State.SEATED, mind.BREAK_SECONDS + 5.0), calm, mind.BREAK_SECONDS + 5.0)
    assert n2.mood in ("happy", "pleased")

    # First arrival earlier than usual -> EARLY TODAY!
    m3 = mind.Mind(s, rng=random.Random(3), clock=_fake_time(7, 30))
    m3.step(_calm_snap(State.AWAY, 0.0), calm, 0.0)
    snap_early = _calm_snap(State.SEATED, 200.0, today_minutes=0.2, usual_arrival=9 * 60.0)
    m3.step(snap_early, calm, 200.0)  # surprised frame first
    n3 = m3.step(snap_early, calm, 200.6)
    assert n3.caption == "EARLY TODAY!"

    # Late-night return after break -> STILL UP?
    m4 = mind.Mind(s, rng=random.Random(4), clock=_fake_time(23, 30))
    m4.step(_calm_snap(State.AWAY, 0.0), calm, 0.0)
    snap_late = _calm_snap(State.SEATED, mind.BREAK_SECONDS + 10.0)
    m4.step(snap_late, calm, mind.BREAK_SECONDS + 10.0)
    n4 = m4.step(snap_late, calm, mind.BREAK_SECONDS + 10.6)
    assert n4.caption == "STILL UP?"


def test_dozing_and_sleeping_while_away():
    m = mind.Mind(config.MindSettings(doze_after_minutes=2.0, sleep_after_minutes=10.0), rng=random.Random(1))
    calm = eyes.Look("calm", wander=True)
    assert m.step(_calm_snap(State.AWAY, 0.0), calm, 0.0) == mind.NOTHING
    doze = m.step(_calm_snap(State.AWAY, 121.0), calm, 121.0)
    assert doze.mood == "sleepy" and doze.wander_slow is True
    sleep = m.step(_calm_snap(State.AWAY, 601.0), calm, 601.0)
    assert sleep.mood == "sleep" and sleep.extra == "zzz"


def test_glance_at_things_ignores_invalid_entries_and_respects_forget():
    m = mind.Mind(config.MindSettings(forget_seconds=60.0, quirk_seconds=0.0, daydream_after_minutes=0.0))
    calm = eyes.Look("calm")
    bad = _calm_snap(State.SEATED, 10.0, things=(("bad", math.nan, 0.5), ("short", 0.2)))
    assert m.step(bad, calm, 10.0) == mind.NOTHING

    phone = _calm_snap(State.SEATED, 20.0, things=(("cell phone", 0.2, 0.5),))
    n = m.step(phone, calm, 20.0)
    assert n.glance is not None
    # Curious follow-up step for phones
    n_after = m.step(phone, calm, 21.0)
    assert n_after.mood == "curious" and n_after.extra == "question"
    # Still remembered inside forget_seconds -> no repeat glance
    assert m.step(_calm_snap(State.SEATED, 40.0, things=(("cell phone", 0.2, 0.5),)), calm, 40.0) == mind.NOTHING


def test_slow_blink_daydream_and_non_repeating_quirks():
    m = mind.Mind(
        config.MindSettings(slow_blink=True, daydream_after_minutes=0.0, quirk_seconds=0.0),
        rng=random.Random(7),
    )
    calm = eyes.Look("calm")
    gaze = _calm_snap(State.SEATED, 0.0, looking=True)
    assert m.step(gaze, calm, 0.0) == mind.NOTHING
    blink = m.step(_calm_snap(State.SEATED, 3.0, looking=True), calm, 3.0)
    assert blink.blink_from == 3.0

    # Quirks never repeat consecutively
    mq = mind.Mind(config.MindSettings(quirk_seconds=5.0, daydream_after_minutes=0.0), rng=random.Random(5))
    seen = []
    t = 0.0
    for _ in range(30):
        mq.step(_calm_snap(State.SEATED, t), calm, t)
        if mq.last_quirk and (not seen or seen[-1] != mq.last_quirk):
            seen.append(mq.last_quirk)
        elif mq.next_quirk is not None:
            t = mq.next_quirk + 0.1
            continue
        t += 1.0
    assert len(seen) >= 2


def test_non_finite_and_backward_clock_are_safe():
    m = mind.Mind(config.MindSettings())
    calm = eyes.Look("calm")
    assert m.step(_calm_snap(State.SEATED, 10.0), calm, float("nan")) == mind.NOTHING
    m.step(_calm_snap(State.AWAY, 50.0), calm, 50.0)
    # Clock jumps backward -> no crash, resets away_since cleanly
    assert m.step(_calm_snap(State.AWAY, 20.0), calm, 20.0) == mind.NOTHING
    assert m.away_since == 20.0


def test_display_configure_mind_and_eye_animator():
    disp = display.Display(config.DisplaySettings(enabled=False))
    disp.configure_mind(config.MindSettings(enabled=True))
    snap = _calm_snap(State.SEATED, 5.0)
    img = disp.picture(snap, 5.0)
    assert img.size == (128, 64)
    assert disp._eyes is not None and disp._eyes.mind is not None


def test_mind_cup_glance_and_invalid_objects_and_clock_rollback():
    m = mind.Mind(config.MindSettings(forget_seconds=60.0, quirk_seconds=0.0, daydream_after_minutes=0.0))
    calm = eyes.Look("calm")
    assert m.step(None, calm, 1.0) == mind.NOTHING
    assert m.step(_calm_snap(State.SEATED, 1.0), None, 1.0) == mind.NOTHING
    assert m.step(_calm_snap(State.SEATED, 2.0, things="not-a-list"), calm, 2.0) == mind.NOTHING

    cup = _calm_snap(State.SEATED, 10.0, things=(("cup", 0.7, 0.6),))
    assert m.step(cup, calm, 10.0).glance is not None
    after = m.step(cup, calm, 11.0)
    assert after.mood == "pleased" and after.extra == "cup"

    # Backward clock jump clears stale plan and future timers so mind never freezes
    m.step(_calm_snap(State.SEATED, 5.0), calm, 5.0)
    assert m.plan == []
    assert m.next_thing <= 5.0
    # And a cup arriving right at t=5.0 immediately gets noticed instead of blocked until t=15.0
    assert m.step(cup, calm, 5.0).glance is not None
