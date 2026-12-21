"""Whole-arm gestures from the body points, and what Buddy does about them."""

import json
import math

from desk_presence import config, protocol
from desk_presence.app import DeskPresence
from desk_presence.config import GestureSettings
from desk_presence.events import EventLog
from desk_presence.gestures import GestureDetector
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.pose import Frame, Person
from test_parts import FakeHelper

# Shoulders 0.3 apart at y 0.6, head at y 0.4 (the picture's top is y 0).
NOSE_Y, SHOULDER_Y = 0.4, 0.6


def body(left=None, right=None, score=0.9):
    """A seated body. left/right: (wrist x, wrist y) for that arm, or None for a resting arm."""
    pts = [(0.0, 0.0, 0.0)] * 17
    pts[0] = (0.5, NOSE_Y, score)
    pts[1], pts[2] = (0.47, 0.38, score), (0.53, 0.38, score)
    pts[3], pts[4] = (0.44, 0.4, score), (0.56, 0.4, score)
    pts[5], pts[6] = (0.35, SHOULDER_Y, score), (0.65, SHOULDER_Y, score)
    for wrist_i, elbow_i, shoulder_x, wrist in ((9, 7, 0.35, left), (10, 8, 0.65, right)):
        if wrist is None:
            pts[elbow_i] = (shoulder_x, 0.8, score)
            pts[wrist_i] = (0.5, 0.85, score)  # hands on the desk
        else:
            pts[elbow_i] = ((shoulder_x + wrist[0]) / 2, (SHOULDER_Y + wrist[1]) / 2 + 0.05, score)
            pts[wrist_i] = (wrist[0], wrist[1], score)
    return Person(pts)


def play(detector, poses, step=0.1, start=0.0):
    """Feeds one body (or None) every step seconds; returns [(time, gesture)]."""
    out = []
    for i, p in enumerate(poses):
        t = round(start + i * step, 3)
        g = detector.update(p, t)
        if g:
            out.append((t, g))
    return out


def detector(**changes):
    return GestureDetector(GestureSettings(**changes))


def waving(seconds=2.0, hz=1.5, step=0.1):
    return [body(right=(0.75 + 0.1 * math.sin(2 * math.pi * hz * i * step), 0.35)) for i in range(int(seconds / step))]


def test_a_wave_is_seen():
    found = play(detector(), waving())
    assert [g for _, g in found] == ["wave"]
    assert found[0][0] < 1.5


def test_resting_typing_and_stretching_do_nothing():
    resting = [body()] * 100
    stretch = [body(left=(0.3, 0.5), right=(0.7, 0.5))] * 30  # arms out, below the head
    assert play(detector(), resting + stretch) == []


def test_both_hands_up_held_for_a_second():
    up = [body(left=(0.35, 0.2), right=(0.65, 0.2))]
    assert play(detector(), up * 9) == []
    assert play(detector(), up * 12) == [(1.0, "hands_up")]


def test_a_held_gesture_fires_once_until_you_lower_your_hands():
    up = [body(left=(0.35, 0.2), right=(0.65, 0.2))]
    rest = [body()]
    assert [g for _, g in play(detector(), up * 80)] == ["hands_up"]
    assert [g for _, g in play(detector(), up * 15 + rest * 40 + up * 15)] == ["hands_up", "hands_up"]


def test_hand_at_your_ear():
    phone = [body(right=(0.58, 0.42))]
    assert play(detector(), phone * 12) == [(1.0, "phone")]


def test_one_still_hand_up_for_two_seconds_locks():
    up = [body(right=(0.7, 0.2))]
    assert play(detector(), up * 15) == []
    assert play(detector(), up * 25) == [(2.0, "lock")]


def test_hands_on_or_behind_your_head_do_nothing():
    on_head = [body(right=(0.52, 0.27))]
    behind_head = [body(left=(0.42, 0.33), right=(0.58, 0.33))]
    assert play(detector(), on_head * 40 + behind_head * 40) == []


def test_a_moving_raised_hand_never_locks():
    moving = [body(right=(0.7 + (0.12 if (i // 5) % 2 else 0), 0.2)) for i in range(40)]
    assert all(g != "lock" for _, g in play(detector(), moving))


def test_gestures_can_be_switched_off():
    up = [body(right=(0.7, 0.2))]
    assert play(detector(lock=False), up * 40) == []
    assert play(detector(enabled=False), waving()) == []


def test_quiet_after_a_gesture():
    phone = [body(right=(0.58, 0.42))]
    found = play(detector(), phone * 12 + [body()] * 2 + waving(1.0))
    assert [g for _, g in found] == ["phone"]  # the wave came within 3 seconds


def test_nobody_resets_everything():
    up = [body(left=(0.35, 0.2), right=(0.65, 0.2))]
    assert play(detector(), up * 6 + [None] + up * 6) == []


def test_hold_progress_for_the_screen():
    d = detector()
    for i in range(6):
        d.update(body(right=(0.58, 0.42)), i * 0.1)
    pose, done = d.progress(0.5)
    assert pose == "phone" and 0.4 < done < 0.6


# What Buddy does.


def frames(people, start, seconds, step=0.1):
    t = start
    while t < start + seconds - 1e-9:
        yield Frame(round(t, 3), list(people(t)) if callable(people) else list(people), 100.0)
        t += step


def buddy(tmp_path):
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    helper = FakeHelper()
    helper.pc_locked = False
    kb = PracticeKeyboard()
    app = DeskPresence(settings, kb, helper, EventLog(settings.event_log), clock=lambda: 0)
    for f in frames([body()], 0, 1.0):
        app.handle(f)
    return app, helper, kb


def events(tmp_path):
    return [json.loads(line) for line in (tmp_path / "events.jsonl").read_text().splitlines()]


def sent(helper):
    return [m for m in helper.sent if m not in protocol.CAMERA.values()]


def test_waving_makes_buddy_wave_back(tmp_path):
    app, helper, kb = buddy(tmp_path)
    for i, f in enumerate(frames(lambda t: [body(right=(0.75 + 0.1 * math.sin(2 * math.pi * 1.5 * t), 0.35))], 1.0, 2.0)):
        app.handle(f)
    assert protocol.GESTURE_WAVE in sent(helper)
    assert app._display_action[0] == "HELLO"
    assert [e["name"] for e in events(tmp_path) if e["event"] == "gesture"] == ["wave"]
    assert kb.would_have_pressed == []


def test_both_hands_up_pauses_and_resumes(tmp_path):
    app, helper, _ = buddy(tmp_path)
    up, rest = [body(left=(0.35, 0.2), right=(0.65, 0.2))], [body()]
    for f in frames(up, 1.0, 1.5):
        app.handle(f)
    assert app.pause.until is not None
    for f in frames(rest, 2.5, 4.0):
        app.handle(f)
    for f in frames(up, 6.5, 1.5):
        app.handle(f)
    assert app.pause.until is None
    assert sent(helper) == [protocol.PAUSED, protocol.RESUMED]


def test_hand_at_ear_asks_the_pc_for_play_pause(tmp_path):
    app, helper, _ = buddy(tmp_path)
    for f in frames([body(right=(0.58, 0.42))], 1.0, 1.5):
        app.handle(f)
    assert sent(helper) == [protocol.MEDIA_PLAY_PAUSE]


def test_raised_hand_locks_without_face_unlock(tmp_path):
    app, helper, kb = buddy(tmp_path)
    for f in frames([body(right=(0.7, 0.2))], 1.0, 2.5):
        app.handle(f)
    assert kb.would_have_pressed == ["Windows+L"]
    assert sent(helper) == [protocol.WOULD_LOCK]
    assert app.unlock.locked_at is None  # you asked for it: you unlock it yourself
    assert [e["reason"] for e in events(tmp_path) if e["event"] == "would_lock"] == ["hand raised"]
