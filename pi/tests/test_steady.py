"""Flickers in what the camera sees: smoothed for Buddy's face and desk time, never for the lock."""

import json

from desk_presence import config
from desk_presence.app import DeskPresence
from desk_presence.config import PresenceSettings, SecondPersonSettings, UnlockSettings
from desk_presence.events import EventLog
from desk_presence.faces import FaceCheck
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.presence import Observation, PresenceTracker, State, SteadyState
from desk_presence.unlock import UnlockPolicy
from test_parts import FakeHelper
from helpers import frame, person

import pytest

S, U, A, D = State.SEATED, State.STOOD_UP, State.AWAY, State.TOO_DARK


def steady(states, step=0.1, **settings):
    s = SteadyState(PresenceSettings(**settings))
    return [s.update(Observation(round(i * step, 3), state)).state for i, state in enumerate(states)]


def test_a_short_dropout_is_not_away():
    assert set(steady([S] * 5 + [A] * 9 + [S] * 5)) == {S}


def test_really_leaving_is_away_after_a_second():
    out = steady([S] * 5 + [A] * 20)
    assert out.index(A) == 15  # gone from 0.5 s, away at 1.5 s


def test_a_ghost_in_an_empty_room_is_not_you():
    assert set(steady(([A] * 5 + [S] * 2) * 5)) == {A}


def test_coming_back_counts_from_the_first_frame_sitting_or_standing():
    out = steady([A] * 5 + [U, S, U, S, U, S, S, S])
    assert out[9] is A and out[10] is S


def test_bobbing_at_the_standing_height_does_not_flip():
    assert set(steady([S] * 3 + [U, S] * 20)) == {S}
    assert steady([S] * 3 + [U] * 8)[-1] is U


def test_darkness_counts_at_once():
    assert steady([S, S, D, S]) == [S, S, D, S]


def test_zero_turns_it_off():
    assert steady([S, A, S], flicker_seconds=0) == [S, A, S]


def test_flicker_seconds_has_limits(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("[presence]\nflicker_seconds = 6\n")
    with pytest.raises(ValueError):
        config.load(path)


def test_light_right_at_the_limit_does_not_flip():
    t = PresenceTracker(PresenceSettings(min_lux=5), SecondPersonSettings())
    lux = [6, 4.9, 5.1, 4.9, 5.1, 6.0, 6.3, 5.1]
    assert [t.update(frame(i, [person()], lux=x)).state for i, x in enumerate(lux)] == [S, D, D, D, D, D, S, S]


def test_sitting_down_takes_a_clear_drop():
    t = PresenceTracker(PresenceSettings(stand_rise=0.1), SecondPersonSettings())
    heights = [0.6, 0.49, 0.51, 0.52, 0.56, 0.51]
    assert [t.update(frame(i * 0.1, [person(y)])).state for i, y in enumerate(heights)] == [S, U, U, U, S, S]


def lock_times(tmp_path, flicker):
    """When it would lock for: seated, dropouts, then really gone from 3.0 s with ghosts."""
    folder = tmp_path / str(flicker)
    folder.mkdir()
    settings = config.Settings(event_log=str(folder / "events.jsonl"),
                               presence=PresenceSettings(flicker_seconds=flicker))
    helper = FakeHelper()
    helper.pc_locked = None
    keyboard = PracticeKeyboard()
    app = DeskPresence(settings, keyboard, helper, EventLog(settings.event_log), clock=lambda: 0)
    times = []
    for i in range(150):
        t = round(i * 0.1, 1)
        there = t < 3.0 and i % 7 != 6 or t == 4.5
        before = len((folder / "events.jsonl").read_text().splitlines()) if (folder / "events.jsonl").exists() else 0
        app.handle(frame(t, [person()] if there else []))
        lines = (folder / "events.jsonl").read_text().splitlines()[before:]
        times += [t for line in lines if json.loads(line)["event"] == "would_lock"]
    states = [json.loads(x) for x in (folder / "events.jsonl").read_text().splitlines()]
    return times, sum(e["event"] == "state" for e in states)


def test_smoothing_never_delays_a_lock(tmp_path):
    smooth, few = lock_times(tmp_path, 1.0)
    raw, many = lock_times(tmp_path, 0)
    assert smooth == raw and len(smooth) == 1
    assert few == 2 and many > 8  # seated, then away


def test_refusals_say_why():
    p = UnlockPolicy(UnlockSettings(), enrolled=True, live=False)
    p.note_lock(5.0)
    turned = FaceCheck(found=True, fits_body=True, facing_screen=False, facing_reason="turned_left")
    fake = FaceCheck(found=True, fits_body=True, similarity=0.8, real_score=-1.2, yaw_ratio=0.1234, width=0.15,
                     brightness=160.4, spoof_reason="spoof_model", real_parts={"crop_1.5": -1.2, "silent": 8.0})
    out = []
    for i, check in enumerate([turned, FaceCheck(found=False), turned, fake, fake, fake]):
        out += p.step(Observation(10 + i * 0.2, S), check, None, False)
    assert [d.action for d in out] == ["fake_face"]
    details = out[0].details
    assert details["skipped"] == {"turned_left": 2, "no_face": 1}
    assert len(details["fake_notes"]) == 3
    assert details["fake_notes"][0] == {
        "score": -1.2, "reason": "spoof_model", "turned": 0.12, "width": 0.15, "light": 160.0,
        "parts": {"crop_1.5": -1.2, "silent": 8.0},
    }
    json.dumps(details)


def test_a_hand_at_the_ear_is_off_unless_asked_for():
    assert config.GestureSettings().phone is False


def test_desk_objects_rest_between_bursts_but_never_during_a_face_check():
    from desk_presence.config import ObjectSettings
    from desk_presence.objects import Pacer
    pacer = Pacer(ObjectSettings())  # 1.5 a second, 2 to confirm: 2.5 s bursts every 10 s
    looked = [t / 10 for t in range(650) if pacer.due(t / 10, checking_face=False)]
    assert len(looked) == 175 and looked[0] == 0 and looked[25] == 10.0
    assert all(pacer.due(65 + t / 10, checking_face=True) for t in range(100))
    always = Pacer(ObjectSettings(idle_seconds=0))
    assert all(always.due(t, checking_face=False) for t in range(100))


def test_a_burst_is_long_enough_to_confirm_a_cup():
    from desk_presence.config import ObjectSettings
    from desk_presence.objects import DeskObjectMonitor, DetectedObject, Pacer
    s = ObjectSettings(idle_seconds=30, drink_reminder_minutes=1)
    pacer, monitor, seq, sent, reminders = Pacer(s), DeskObjectMonitor(s), 0, -9.0, []
    cup = [DetectedObject("cup", 0.9, 0.1, 0.1, 0.2, 0.2)]
    for i in range(3000):  # five minutes with a cup on the desk
        now = i / 10
        if pacer.due(now, False) and now - sent >= 1 / s.fps:
            sent, seq = now, seq + 1
        seen = cup if now - sent < 2 else []
        reminders += monitor.step(Observation(now, S), seen, want_faces=False, paused=False,
                                  global_practice=True, seq=seq)[1]
    assert reminders == []
