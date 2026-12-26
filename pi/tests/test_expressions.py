"""Winks and smiles while you look straight at Buddy: reading the face worker's numbers,
finding the head, the moments that count, and what Buddy does about them."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from desk_presence import config, expressions, face_worker, protocol
from desk_presence.app import DeskPresence
from desk_presence.display import Snapshot
from desk_presence.events import EventLog
from desk_presence.expressions import ExpressionDetector, FaceReading, decode, head_box
from desk_presence.eyes import EyeAnimator, Look, choose, draw
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.pose import Frame
from desk_presence.presence import State
from test_gestures import body, events, sent
from test_parts import FakeHelper


def face(blink_a=0.05, blink_b=0.05, smile=0.1, turn=0.5, nod=0.5, gaze_away=0.1):
    return FaceReading(blink_a, blink_b, smile, turn, nod, gaze_away)


def play(readings, step=0.1, start=0.0, **settings):
    """Feed readings (a FaceReading or None each step) and collect (time, moment)."""
    detector = ExpressionDetector(config.ExpressionSettings(**settings))
    out, t = [], start
    for r in readings:
        out += [(round(t, 2), m) for m in detector.update(r, t)]
        t += step
    return out, detector


# Reading the worker's lines.

def test_decode_takes_only_well_formed_lines():
    line = json.dumps({"t": 5, "face": {"blink_a": 0.1, "blink_b": 0.9, "smile": 0.2, "turn": 0.5,
                                        "nod": 0.5, "gaze_away": 0.0}})
    assert decode(line) == (5, FaceReading(0.1, 0.9, 0.2, 0.5, 0.5, 0.0))
    assert decode('{"t": 7, "face": null}') == (7, None)
    for bad in ('{"ready": true}', "nonsense", '{"t": true, "face": null}',
                '{"t": 1, "face": {"blink_a": 1}}', '{"t": 1, "face": {"blink_a": "x", "blink_b": 0, '
                '"smile": 0, "turn": 0, "nod": 0, "gaze_away": 0}}', "[1, 2]"):
        assert decode(bad) is None


def test_reading_from_a_landmarker_result():
    points = [SimpleNamespace(x=0.5, y=0.5) for _ in range(478)]
    points[face_worker.CHEEK_A] = SimpleNamespace(x=0.2, y=0.5)
    points[face_worker.CHEEK_B] = SimpleNamespace(x=0.8, y=0.5)
    points[face_worker.FOREHEAD] = SimpleNamespace(x=0.5, y=0.1)
    points[face_worker.CHIN] = SimpleNamespace(x=0.5, y=0.9)
    points[face_worker.NOSE_TIP] = SimpleNamespace(x=0.56, y=0.54)
    scores = {"eyeBlinkLeft": 0.9, "eyeBlinkRight": 0.05, "jawOpen": 0.42, "mouthSmileLeft": 0.6,
              "mouthSmileRight": 0.8, "eyeLookOutLeft": 0.3}
    shapes = [SimpleNamespace(category_name=k, score=v) for k, v in scores.items()]
    got = face_worker.reading_from(SimpleNamespace(face_landmarks=[points], face_blendshapes=[shapes]))
    assert got == {
        "blink_a": 0.9,
        "blink_b": 0.05,
        "blink_left": 0.9,
        "blink_right": 0.05,
        "jaw_open": 0.42,
        "eye_closed": 0.05,
        "smile": 0.7,
        "turn": 0.6,
        "nod": 0.55,
        "gaze_away": 0.3,
    }
    assert face_worker.reading_from(SimpleNamespace(face_landmarks=[], face_blendshapes=[])) is None


def test_decode_supports_extended_wellness_blendshapes_and_rejects_bad_extras():
    line = json.dumps({
        "t": 12,
        "face": {
            "blink_a": 0.8,
            "blink_b": 0.75,
            "blink_left": 0.8,
            "blink_right": 0.75,
            "jaw_open": 0.65,
            "eye_closed": 0.75,
            "smile": 0.1,
            "turn": 0.5,
            "nod": 0.5,
            "gaze_away": 0.05,
        },
    })
    decoded = decode(line)
    assert decoded == (12, FaceReading(0.8, 0.75, 0.1, 0.5, 0.5, 0.05, jaw_open=0.65))
    reading = decoded[1]
    assert (reading.blink_left, reading.blink_right, reading.eye_closed) == (0.8, 0.75, 0.75)

    # Also accepts payloads that name blink_left / blink_right without blink_a / blink_b.
    alias_line = json.dumps({
        "t": 13,
        "face": {
            "blink_left": 0.2,
            "blink_right": 0.3,
            "jaw_open": 0.15,
            "smile": 0.0,
            "turn": 0.5,
            "nod": 0.5,
            "gaze_away": 0.0,
        },
    })
    assert decode(alias_line) == (13, FaceReading(0.2, 0.3, 0.0, 0.5, 0.5, 0.0, jaw_open=0.15))

    for bad_extra in (
        {"jaw_open": True},
        {"jaw_open": "wide"},
        {"jaw_open": float("nan")},
        {"eye_closed": False},
        {"blink_left": "bad"},
        {"blink_right": float("inf")},
    ):
        payload = {"blink_a": 0.1, "blink_b": 0.1, "smile": 0.1, "turn": 0.5, "nod": 0.5, "gaze_away": 0.0}
        payload.update(bad_extra)
        assert decode(json.dumps({"t": 14, "face": payload})) is None


# Finding the head in the picture.

def test_head_box_is_a_square_around_the_face():
    box = head_box(body(), 640, 480)
    assert box is not None
    x0, y0, x1, y1 = box
    assert x0 < 0.5 * 640 < x1 and 40 <= x1 - x0 <= 640
    nose_y = body().keypoints[0][1] * 480
    assert y0 < nose_y < y1


def test_head_box_needs_both_eyes_and_the_nose():
    side_on = body()
    pts = list(side_on.keypoints)
    pts[2] = (pts[2][0], pts[2][1], 0.0)  # one eye hidden: turned away
    assert head_box(type(side_on)(pts), 640, 480) is None


def test_head_box_skips_a_face_too_small_to_read():
    assert head_box(body(), 60, 45) is None


# Which moments count.

def test_looking_straight_at_buddy_for_half_a_second():
    moments, d = play([face()] * 8)
    assert moments == [(0.3, "look")]  # 0.25s threshold on 0.1s frames
    assert d.looking
    # Desk-offset turn (0.18) now registers as looking; far turned (0.25) still ignored.
    offset_moments, _ = play([face(turn=0.68)] * 8)
    assert [m for _, m in offset_moments] == ["look"]
    moments, _ = play([face(turn=0.75)] * 8)  # head turned to the side
    assert moments == []
    moments, _ = play([face(nod=0.8)] * 8)  # looking down at the keyboard
    assert moments == []
    moments, _ = play([face(gaze_away=0.9)] * 8)  # eyes on another screen
    assert moments == []


def test_looking_away_ends_it_after_a_moment():
    moments, d = play([face()] * 8 + [face(turn=0.8)] * 12)
    assert [m for _, m in moments] == ["look", "look_away"]
    assert not d.looking
    moments, _ = play([face()] * 8 + [None] * 3 + [face()] * 3)  # a short dropout
    assert [m for _, m in moments] == ["look"]


def test_a_held_wink_counts_once():
    wink = face(blink_a=0.8, blink_b=0.1)
    moments, _ = play([face()] * 6 + [wink] * 4 + [face()] * 5)
    assert [m for _, m in moments] == ["look", "wink"]
    moments, _ = play([face()] * 6 + [wink] * 12)  # held: still once
    assert [m for _, m in moments] == ["look", "wink"]


def test_a_blink_or_a_squint_is_not_a_wink():
    moments, _ = play([face()] * 6 + [face(blink_a=0.9, blink_b=0.9)] * 3 + [face()] * 3)
    assert "wink" not in [m for _, m in moments]
    moments, _ = play([face()] * 6 + [face(blink_a=0.8, blink_b=0.1)] + [face()] * 5)  # one picture
    assert "wink" not in [m for _, m in moments]
    moments, _ = play([face()] * 6 + [face(blink_a=0.5, blink_b=0.4)] * 5)  # smiling squint
    assert "wink" not in [m for _, m in moments]


def test_a_wink_counts_only_while_facing_buddy():
    moments, _ = play([face(turn=0.8, blink_a=0.8, blink_b=0.1)] * 10)
    assert moments == []


def test_dim_light_asymmetric_blink_noise_does_not_spam_winks():
    # Borderline dim-light asymmetry and quick 0.1s twitches must NOT trigger false winks.
    noisy_cases = [
        [face(blink_a=0.55, blink_b=0.20)] * 6,
        [face(blink_a=0.65, blink_b=0.28)] * 6,
        [face(blink_a=0.80, blink_b=0.45)] * 6,  # diff 0.35 < 0.42
        [face(blink_a=0.85, blink_b=0.05)] * 2,  # too brief (0.1s < 0.22s)
    ]
    for case in noisy_cases:
        moments, _ = play([face()] * 6 + case + [face()] * 6)
        assert "wink" not in [m for _, m in moments], case

    # A deliberate wink fires once and does NOT re-arm until both eyes open below 0.30.
    deliberate = face(blink_a=0.82, blink_b=0.08)
    half_open = face(blink_a=0.35, blink_b=0.10)  # still >= 0.30 rearm threshold
    open_both = face(blink_a=0.10, blink_b=0.10)
    moments, _ = play(
        [face()] * 5 + [deliberate] * 4 + [half_open] * 20 + [deliberate] * 4
        + [open_both] * 3 + [deliberate] * 4
    )
    assert [m for _, m in moments] == ["look", "wink", "wink"]


def test_a_smile_held_for_a_moment_then_again_only_after_a_rest():
    smile = face(smile=0.8)
    moments, _ = play([face()] * 6 + [smile] * 10)
    assert [m for _, m in moments] == ["look", "smile"]
    assert moments[1][0] == pytest.approx(1.0)  # 0.35s of smiling on 0.1s frames
    moments, _ = play([face()] * 6 + [smile] * 10 + [face()] * 25 + [smile] * 10)
    assert [m for _, m in moments] == ["look", "smile", "smile"]
    moments, _ = play([face()] * 6 + [smile] * 3 + [face()] + [smile] * 3)  # too short each time
    assert [m for _, m in moments] == ["look"]


def test_switched_off_reactions_stay_quiet():
    readings = [face()] * 6 + [face(blink_a=0.8, blink_b=0.1)] * 4 + [face()] * 30 + [face(smile=0.8)] * 10
    moments, _ = play(readings, wink=False, smile=False)
    assert [m for _, m in moments] == ["look"]


def test_nothing_fires_during_the_cooldown():
    readings = [face()] * 6 + [face(blink_a=0.8, blink_b=0.1)] * 4 + [face(smile=0.8)] * 40
    moments, _ = play(readings)
    times = dict((m, t) for t, m in moments)
    assert times["smile"] - times["wink"] >= 1.5


def test_last_gaze_tracks_clamps_and_clears():
    d = ExpressionDetector(config.ExpressionSettings())
    assert d.last_gaze is None

    d.update(face(turn=0.5, nod=0.5), 0.0)
    assert d.last_gaze == pytest.approx((0.0, 0.0))

    d.update(face(turn=0.25, nod=0.7), 0.1)
    assert d.last_gaze == pytest.approx((-0.25, 0.2))

    # Extreme values clamp to [-0.5, 0.5].
    d.update(face(turn=1.8, nod=-0.4), 0.2)
    assert d.last_gaze == pytest.approx((0.5, -0.5))

    # Cleared on None (missing or stale reading).
    d.update(None, 0.3)
    assert d.last_gaze is None

    # Restore valid gaze, then clear on non-finite turn/nod.
    for bad in (
        face(turn=float("nan"), nod=0.5),
        face(turn=0.5, nod=float("inf")),
        face(turn=float("-inf"), nod=0.5),
    ):
        d.update(face(turn=0.6, nod=0.4), 0.4)
        assert d.last_gaze == pytest.approx((0.1, -0.1))
        d.update(bad, 0.5)
        assert d.last_gaze is None


# What Buddy does.

class FakeExpressions:
    def __init__(self):
        self.now: FaceReading | None = None
        self.boxes = []
        self.running = True
        self.starts = 1
        self.why_not = ""
        self.stopped = False

    def show(self, image, box, now=None):
        self.boxes.append(box)

    def reading(self, now=None):
        return self.now

    def stop(self):
        self.stopped = True


def pictured(t):
    return Frame(round(t, 3), [body()], 100.0, np.zeros((480, 640, 3), np.uint8))


def buddy(tmp_path, **settings):
    s = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    for k, v in settings.items():
        setattr(s.expressions, k, v)
    helper = FakeHelper()
    helper.pc_locked = False
    tracker = FakeExpressions()
    app = DeskPresence(s, PracticeKeyboard(), helper, EventLog(s.event_log), clock=lambda: 0, expressions=tracker,
                       display=SimpleNamespace(publish=lambda snapshot: None))
    run(app, 0.0, 1.0)
    return app, helper, tracker


def run(app, start, seconds, step=0.1):
    t = start
    while t < start + seconds - 1e-9:
        app.handle(pictured(t))
        t += step


def test_buddy_smiles_while_you_look_at_it(tmp_path):
    app, helper, tracker = buddy(tmp_path)
    assert app.wants_images
    assert tracker.boxes and tracker.boxes[-1] is not None
    tracker.now = face()
    run(app, 1.0, 1.0)
    assert app.looking and app._display_snapshot.looking
    assert choose(app._display_snapshot, 2.0).mood == "pleased"
    tracker.now = face(turn=0.85)
    run(app, 2.0, 1.5)
    assert not app.looking


def test_buddy_winks_back_and_grins_at_a_smile(tmp_path):
    app, helper, tracker = buddy(tmp_path)
    tracker.now = face()
    run(app, 1.0, 1.0)
    tracker.now = face(blink_a=0.85, blink_b=0.05)
    run(app, 2.0, 0.5)
    assert app._display_action[0] == "WINK"
    look = choose(app._display_snapshot, 2.5)
    assert look.wink and look.mood == "happy"
    tracker.now = face()
    run(app, 2.5, 3.0)
    tracker.now = face(smile=0.9)
    run(app, 5.5, 1.0)
    assert app._display_action[0] == "SMILE BACK"
    assert choose(app._display_snapshot, 6.5).extra == "heart"
    assert sent(helper) == [protocol.FACE_WINK, protocol.FACE_SMILE]
    assert [e["name"] for e in events(tmp_path) if e["event"] == "expression"] == ["wink", "smile"]


def test_no_face_reading_while_paused_or_locked(tmp_path):
    app, helper, tracker = buddy(tmp_path)
    app.toggle_pause()
    tracker.boxes.clear()
    tracker.now = face(blink_a=0.85, blink_b=0.05)
    run(app, 1.0, 2.0)
    assert tracker.boxes == [] and not app.looking
    assert protocol.FACE_WINK not in sent(helper)
    app.toggle_pause()
    helper.pc_locked = True
    run(app, 3.0, 2.0)
    assert tracker.boxes == [] and protocol.FACE_WINK not in sent(helper)


def test_look_back_can_be_switched_off(tmp_path):
    app, _, tracker = buddy(tmp_path, look_back=False)
    tracker.now = face()
    run(app, 1.0, 1.0)
    assert not app.looking


def test_the_tracker_stops_with_buddy(tmp_path):
    app, _, tracker = buddy(tmp_path)
    app.run(iter([]))
    assert tracker.stopped


def test_build_follows_the_settings():
    s = config.ExpressionSettings()
    t = expressions.build(s, "/py")
    assert t.command == ["/py", "-m", "desk_presence.face_worker", s.model]
    assert (t.fps, t.input_size) == (10.0, 192)
    assert expressions.build(config.ExpressionSettings(enabled=False), "/py") is None


def test_a_missing_model_turns_it_off_quietly(tmp_path):
    t = expressions.ExpressionTracker([sys.executable, "-m", "desk_presence.face_worker", str(tmp_path / "none.task")])
    t.show(np.zeros((100, 100, 3), np.uint8), (0, 0, 64, 64), 1.0)
    assert not t.running and "missing" in t.why_not


def test_settings_are_checked(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text("[expressions]\nfps = 0\n")
    with pytest.raises(ValueError):
        config.load(p)
    p.write_text("[expressions]\nmin_nod = 0.7\nmax_nod = 0.6\n")
    with pytest.raises(ValueError):
        config.load(p)


# The face.

def test_the_wink_and_the_pleased_face_draw():
    base = Snapshot(phase="watching", frame_time=10, state=State.SEATED, people=1, upper_points=7,
                    lux=100, pc_status="UNLOCKED", look_x=0.5, face="FACE PRACTICE READY")
    from dataclasses import replace
    assert choose(replace(base, looking=True), 10).mood == "pleased"
    assert choose(replace(base, looking=True, state=State.STOOD_UP), 10).mood == "calm"
    assert choose(replace(base, action="SMILE BACK", action_until=12), 10).caption == "YOU SMILED!"
    open_eyes = draw(Look("happy"), 0, 0)
    winked = draw(Look("happy", wink=True), 0, 0)
    assert winked.getbbox() is not None
    assert list(open_eyes.get_flattened_data()) != list(winked.get_flattened_data())
    # The winking eye (viewer's left) has far less lit than an open one; the other is the same.
    left = lambda im: sum(im.crop((0, 0, 64, 40)).get_flattened_data())
    right = lambda im: sum(im.crop((64, 0, 128, 40)).get_flattened_data())
    assert left(winked) < 0.5 * left(open_eyes)
    assert right(winked) == right(open_eyes)
    frame = EyeAnimator().render(replace(base, looking=True), 10.0)
    assert frame.size == (128, 64)


# The real worker, when this machine has MediaPipe 0.10.18 and the face model.

WORKER_PYTHON = Path("/tmp/mp12/bin/python")
FACE_MODEL = Path("/tmp/face_landmarker.task")


@pytest.mark.skipif(not (WORKER_PYTHON.exists() and FACE_MODEL.exists()), reason="no MediaPipe here")
def test_the_real_worker_finds_no_face_in_a_blank_picture():
    t = expressions.ExpressionTracker([str(WORKER_PYTHON), "-m", "desk_presence.face_worker", str(FACE_MODEL)],
                                      fps=100)
    import time
    try:
        for _ in range(5):
            t.show(np.full((200, 200, 3), 128, np.uint8), (0, 0, 200, 200), time.monotonic())
            time.sleep(0.2)
        assert t.results >= 1 and t.why_not == ""
        assert t.reading() is None
    finally:
        t.stop()
