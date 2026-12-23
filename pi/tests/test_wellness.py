"""Tests for eye-health coaching, yawn/drowsiness alerts, and active blink liveness.

Uses synthetic MediaPipe ARKit blendshape streams only — zero camera, MediaPipe,
OLED, or Pi hardware required.
"""

from __future__ import annotations

import ast
import concurrent.futures
import json
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from desk_presence import config, face_worker, protocol
from desk_presence.__main__ import format_wellness_status
from desk_presence.app import DeskPresence
from desk_presence.config import Settings, UnlockSettings, WellnessSettings
from desk_presence.events import EventLog
from desk_presence.expressions import FaceReading
from desk_presence.faces import FaceCheck, Faceprint
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.presence import Observation, State
from desk_presence.wellness import BlinkCounter, WellnessDecision, WellnessMonitor
from fake_faces import IMAGE, YOU, FakeEngine
from helpers import frame, person
from test_unlock import LivePC


def reading(
    *,
    blink_left: float = 0.05,
    blink_right: float = 0.05,
    jaw_open: float = 0.05,
    smile: float = 0.1,
    turn: float = 0.5,
    nod: float = 0.5,
    gaze_away: float = 0.1,
) -> FaceReading:
    return FaceReading(blink_left, blink_right, smile, turn, nod, gaze_away, jaw_open=jaw_open)


def obs(t: float, state: State = State.SEATED) -> Observation:
    return Observation(t, state)


def events_in(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class FakeExpressions:
    def __init__(self, *, active: bool = True, running: bool = True, why_not: str = ""):
        self.now: FaceReading | None = None
        self.boxes: list[tuple[int, int, int, int] | None] = []
        self.running = running
        self.active = active
        self.starts = 1
        self.why_not = why_not
        self.stopped = False

    def show(self, image, box, now=None):
        self.boxes.append(box)

    def reading(self, now=None):
        return self.now

    def stop(self):
        self.stopped = True


def _play_frames(app: DeskPresence, start: float, seconds: float, people, *, step: float = 0.1) -> float:
    t = start
    while t < start + seconds - 1e-9:
        f = frame(round(t, 3), people)
        if app.wants_images:
            f.image = IMAGE
        app.handle(f)
        t = round(t + step, 3)
    return t


def _trigger_blink(tracker: FakeExpressions, app: DeskPresence, start: float, *, closed_seconds: float = 0.2) -> float:
    """Drive a natural bilateral blink (open -> closed -> open) through DeskPresence."""
    t = start
    tracker.now = reading(blink_left=0.05, blink_right=0.05)
    t = _play_frames(app, t, 0.2, [person()], step=0.1)
    tracker.now = reading(blink_left=0.85, blink_right=0.82)
    t = _play_frames(app, t, closed_seconds, [person()], step=0.1)
    tracker.now = reading(blink_left=0.05, blink_right=0.05)
    t = _play_frames(app, t, 0.2, [person()], step=0.1)
    return t


# --- 1. Zero-extra-inference blendshape extraction & fd-1 isolation ---


def test_face_worker_reading_from_clamps_and_computes_bilateral_eye_closed():
    points = [SimpleNamespace(x=0.5, y=0.5) for _ in range(478)]
    points[face_worker.CHEEK_A] = SimpleNamespace(x=0.2, y=0.5)
    points[face_worker.CHEEK_B] = SimpleNamespace(x=0.8, y=0.5)
    points[face_worker.FOREHEAD] = SimpleNamespace(x=0.5, y=0.1)
    points[face_worker.CHIN] = SimpleNamespace(x=0.5, y=0.9)
    points[face_worker.NOSE_TIP] = SimpleNamespace(x=0.5, y=0.5)

    # Bilateral blink + yawn.
    shapes = [
        SimpleNamespace(category_name="eyeBlinkLeft", score=0.88),
        SimpleNamespace(category_name="eyeBlinkRight", score=0.79),
        SimpleNamespace(category_name="jawOpen", score=0.72),
    ]
    got = face_worker.reading_from(SimpleNamespace(face_landmarks=[points], face_blendshapes=[shapes]))
    assert got["blink_left"] == 0.88
    assert got["blink_right"] == 0.79
    assert got["blink_a"] == 0.88
    assert got["blink_b"] == 0.79
    assert got["jaw_open"] == 0.72
    assert got["eye_closed"] == 0.79

    # Out-of-range and NaN scores clamp safely into [0, 1].
    weird = [
        SimpleNamespace(category_name="eyeBlinkLeft", score=1.7),
        SimpleNamespace(category_name="eyeBlinkRight", score=float("nan")),
        SimpleNamespace(category_name="jawOpen", score=-0.4),
    ]
    clamped = face_worker.reading_from(SimpleNamespace(face_landmarks=[points], face_blendshapes=[weird]))
    assert clamped["blink_left"] == 1.0
    assert clamped["blink_right"] == 0.0
    assert clamped["eye_closed"] == 0.0
    assert clamped["jaw_open"] == 0.0


def test_face_worker_preserves_fd1_json_isolation_on_startup_error(tmp_path):
    """Running face_worker without MediaPipe/model must still write clean JSON on fd 1."""
    pkg_parent = str(Path(__file__).resolve().parents[1])
    res = subprocess.run(
        [sys.executable, "-m", "desk_presence.face_worker", str(tmp_path / "missing.task")],
        cwd=pkg_parent,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert res.returncode == 1
    lines = [line for line in res.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert "error" in payload


# --- 2. Bilateral blink counter with hysteresis ---


def test_blink_counter_counts_natural_blinks_at_6fps_and_20fps():
    # 6 FPS cadence (real face_worker default): 1 frame closed (~0.167 s), then open.
    bc = BlinkCounter()
    assert bc.update(0.05, 0.05, 0.000) is False
    assert bc.update(0.85, 0.80, 0.167) is False
    assert bc.update(0.08, 0.06, 0.334) is True
    assert bc.total_blinks == 1

    # Consecutive double blink at 20 FPS (0.05 s steps, 0.15 s closed each).
    bc2 = BlinkCounter()
    t = 0.0
    events = []
    stream = (
        [(0.05, 0.05)] * 4
        + [(0.75, 0.72)] * 3
        + [(0.10, 0.10)] * 4
        + [(0.80, 0.85)] * 4
        + [(0.05, 0.05)] * 3
    )
    for left, right in stream:
        if bc2.update(left, right, t):
            events.append(round(t, 2))
        t = round(t + 0.05, 4)
    assert bc2.total_blinks == 2
    assert len(events) == 2


def test_blink_counter_rejects_winks_hysteresis_noise_short_spikes_and_long_closures():
    bc = BlinkCounter()
    # Arm open.
    assert bc.update(0.05, 0.05, 0.0) is False

    # 1-eye winks (left, right, and asymmetric sympathetic squint).
    for left, right in [(0.90, 0.05), (0.05, 0.90), (0.95, 0.56)]:
        assert bc.update(left, right, 0.2) is False
        assert bc.update(0.05, 0.05, 0.4) is False
    assert bc.total_blinks == 0

    # Hysteresis dead-band oscillation (never reaches close_threshold 0.55).
    for i, val in enumerate([0.30, 0.45, 0.50, 0.35, 0.10]):
        assert bc.update(val, val, 1.0 + i * 0.1) is False
    assert bc.total_blinks == 0

    # Too-short spike (0.03 s < blink_min_seconds 0.08 s).
    assert bc.update(0.05, 0.05, 2.00) is False
    assert bc.update(0.85, 0.85, 2.03) is False
    assert bc.update(0.05, 0.05, 2.06) is False
    assert bc.total_blinks == 0

    # Sustained eye closure (1.2 s > blink_max_seconds 0.70 s).
    assert bc.update(0.85, 0.85, 3.00) is False
    assert bc.update(0.85, 0.85, 3.60) is False
    assert bc.update(0.05, 0.05, 4.20) is False
    assert bc.total_blinks == 0

    # Closed -> wink transition -> open must NOT count as a bilateral blink.
    assert bc.update(0.85, 0.85, 5.00) is False
    assert bc.update(0.90, 0.05, 5.10) is False
    assert bc.update(0.05, 0.05, 5.20) is False
    assert bc.total_blinks == 0


def test_blink_counter_rejects_cold_start_closed_eyes_and_stream_gaps():
    # Cold start with eyes already closed (e.g., closed-eye photo swapped to open photo).
    bc = BlinkCounter()
    assert bc.update(0.90, 0.90, 0.0) is False
    assert bc.update(0.05, 0.05, 0.2) is False
    assert bc.total_blinks == 0

    # Stream gap > max_gap resets in-progress closure.
    assert bc.update(0.85, 0.85, 0.4) is False
    assert bc.update(0.05, 0.05, 5.0) is False
    assert bc.total_blinks == 0

    # Non-finite input and backward clock timestamps are ignored cleanly.
    assert bc.update(0.05, 0.05, 6.0) is False
    assert bc.update(0.85, 0.85, 6.1) is False
    assert bc.update(float("nan"), 0.85, 6.15) is False
    assert bc.update(0.05, 0.05, 6.2) is False
    assert bc.total_blinks == 0
    assert bc.update(0.85, 0.85, 5.5) is False  # backward timestamp
    assert bc.total_blinks == 0


# --- 3. Blink-rate rolling window & 20-20-20 eye-rest coach ---


def test_healthy_blink_rate_does_not_flag_low_blink_rate():
    m = WellnessMonitor(WellnessSettings(low_blink_rate_per_min=6.0, low_blink_min_looking_seconds=60.0))
    decisions: list[WellnessDecision] = []
    # 12 blinks over 60 seconds (one blink every 5 seconds = 12 bpm >= 6 bpm).
    t = 0.0
    for step_idx in range(601):
        phase = round(t % 5.0, 2)
        if 0.2 <= phase < 0.4:
            r = reading(blink_left=0.85, blink_right=0.82)
        else:
            r = reading(blink_left=0.05, blink_right=0.05)
        _, evs = m.step(obs(t), r, global_practice=True)
        decisions.extend(evs)
        t = round(t + 0.1, 3)

    assert not any(d.action == "low_blink_rate" for d in decisions)
    bpm = m.blinks_per_minute(t)
    assert bpm is not None and 10.0 <= bpm <= 14.0


def test_low_blink_rate_emits_once_and_respects_cooldown():
    m = WellnessMonitor(
        WellnessSettings(
            blink_rate_window_seconds=60.0,
            low_blink_rate_per_min=6.0,
            low_blink_min_looking_seconds=60.0,
            low_blink_cooldown_minutes=10.0,
            eye_rest_interval_minutes=0.0,  # isolate low-blink check
        )
    )
    found: list[tuple[float, WellnessDecision]] = []
    # Stare for 300 s with only 2 blinks (at t=15 and t=45 -> 2 bpm < 6 bpm at t=60).
    t = 0.0
    while t <= 300.0:
        is_blink = (15.0 <= t < 15.2) or (45.0 <= t < 45.2)
        r = reading(blink_left=0.85, blink_right=0.85) if is_blink else reading()
        _, evs = m.step(obs(t), r, global_practice=True)
        for ev in evs:
            found.append((t, ev))
        t = round(t + 0.2, 3)

    low_events = [(ts, d) for ts, d in found if d.action == "low_blink_rate"]
    # Fired once at ~60 s, then suppressed during the 10-minute cooldown.
    assert len(low_events) == 1
    assert 59.5 <= low_events[0][0] <= 61.0
    assert low_events[0][1].details["blinks_per_minute"] == 2.0
    assert low_events[0][1].details["practice"] is True


def test_20_20_20_eye_rest_coach_reminds_and_auto_resets_on_20s_break():
    m = WellnessMonitor(
        WellnessSettings(
            eye_rest_interval_minutes=20.0,
            eye_rest_break_seconds=20.0,
            eye_rest_cooldown_minutes=5.0,
            low_blink_rate_per_min=0.0,
        )
    )
    reminds: list[tuple[float, WellnessDecision]] = []

    # Stare continuously for 10 minutes (600 s).
    t = 0.0
    for _ in range(601):
        _, evs = m.step(obs(t), reading(), global_practice=True)
        reminds.extend((t, e) for e in evs if e.action == "would_remind_eyes")
        t += 1.0
    assert reminds == []

    # Brief 5-second glance away must NOT reset the 20-minute timer.
    for _ in range(5):
        m.step(obs(t), reading(turn=0.90), global_practice=True)
        t += 1.0
    assert m.screen_stare_seconds == pytest.approx(600.0, abs=1.0)

    # Continue staring another 10 minutes + 2 seconds -> hits 20 minutes -> reminds once.
    for _ in range(605):
        _, evs = m.step(obs(t), reading(), global_practice=True)
        reminds.extend((t, e) for e in evs if e.action == "would_remind_eyes")
        t += 1.0
    assert len(reminds) == 1
    assert reminds[0][1].details["stare_minutes"] >= 20.0
    assert reminds[0][1].details["rest_seconds"] == 20.0
    assert reminds[0][1].details["practice"] is True

    # Keep staring 2 more minutes -> still in 5-min cooldown -> no spam.
    for _ in range(120):
        _, evs = m.step(obs(t), reading(), global_practice=True)
        reminds.extend((t, e) for e in evs if e.action == "would_remind_eyes")
        t += 1.0
    assert len(reminds) == 1

    # Look away for 20 seconds -> timer resets automatically!
    for _ in range(21):
        m.step(obs(t), reading(turn=0.92), global_practice=True)
        t += 1.0
    assert m.screen_stare_seconds == 0.0

    # Stare for 15 minutes after the break -> no premature reminder.
    for _ in range(900):
        _, evs = m.step(obs(t), reading(), global_practice=True)
        reminds.extend((t, e) for e in evs if e.action == "would_remind_eyes")
        t += 1.0
    assert len(reminds) == 1

    # Stare 6 more minutes -> second 20-minute cycle reminds cleanly.
    for _ in range(360):
        _, evs = m.step(obs(t), reading(), global_practice=True)
        reminds.extend((t, e) for e in evs if e.action == "would_remind_eyes")
        t += 1.0
    assert len(reminds) == 2


def test_20_20_20_live_mode_emits_remind_eyes_and_paused_freezes_timer():
    m = WellnessMonitor(
        WellnessSettings(
            practice_mode=False,
            eye_rest_interval_minutes=1.0,
            eye_rest_break_seconds=20.0,
            low_blink_rate_per_min=0.0,
        )
    )
    events = []
    t = 0.0
    for _ in range(40):
        _, evs = m.step(obs(t), reading(), global_practice=False)
        events.extend(evs)
        t += 1.0
    stare_before_pause = m.screen_stare_seconds
    assert stare_before_pause == pytest.approx(39.0, abs=0.5)

    # Paused for 10 seconds -> freezes timer, emits nothing.
    for _ in range(10):
        _, evs = m.step(obs(t), reading(), paused=True, global_practice=False)
        events.extend(evs)
        t += 1.0
    assert m.screen_stare_seconds == pytest.approx(stare_before_pause, abs=0.5)
    assert events == []

    # Resume for 25 more seconds -> crosses 60 s -> live "remind_eyes".
    for _ in range(25):
        _, evs = m.step(obs(t), reading(), paused=False, global_practice=False)
        events.extend(evs)
        t += 1.0
    assert [e.action for e in events] == ["remind_eyes"]
    assert events[0].details["practice"] is False


# --- 4. Yawn & drowsiness detection ---


def test_yawn_detected_for_sustained_jaw_open_but_ignores_talking_and_smiling():
    m = WellnessMonitor(
        WellnessSettings(
            yawn_jaw_threshold=0.55,
            yawn_min_seconds=1.2,
            yawn_cooldown_seconds=15.0,
            low_blink_rate_per_min=0.0,
            eye_rest_interval_minutes=0.0,
        )
    )
    found: list[WellnessDecision] = []
    t = 0.0

    # Talking: rapid 0.4 s jaw openings interspersed with closures.
    for _ in range(10):
        for jaw in [0.65, 0.70, 0.60, 0.65, 0.10, 0.10]:
            _, evs = m.step(obs(t), reading(jaw_open=jaw), global_practice=True)
            found.extend(evs)
            t = round(t + 0.1, 3)
    assert not any(d.action == "yawn_detected" for d in found)

    # Big open-mouthed smile: jaw_open high, smile high -> NOT a yawn.
    for _ in range(20):
        _, evs = m.step(obs(t), reading(jaw_open=0.65, smile=0.85), global_practice=True)
        found.extend(evs)
        t = round(t + 0.1, 3)
    assert not any(d.action == "yawn_detected" for d in found)

    # Genuine yawn: jaw_open >= 0.55 held for 2.2 s -> fires ONCE (not every frame!).
    for _ in range(23):
        _, evs = m.step(obs(t), reading(jaw_open=0.78, smile=0.15), global_practice=True)
        found.extend(evs)
        t = round(t + 0.1, 3)
    yawns = [d for d in found if d.action == "yawn_detected"]
    assert len(yawns) == 1
    assert yawns[0].details["duration_seconds"] >= 1.2
    assert yawns[0].details["peak_jaw_open"] == 0.78
    assert yawns[0].details["practice"] is True

    # Immediate second yawn within 15 s cooldown is suppressed.
    for _ in range(5):
        m.step(obs(t), reading(jaw_open=0.05), global_practice=True)
        t = round(t + 0.1, 3)
    for _ in range(18):
        _, evs = m.step(obs(t), reading(jaw_open=0.80), global_practice=True)
        found.extend(evs)
        t = round(t + 0.1, 3)
    assert len([d for d in found if d.action == "yawn_detected"]) == 1


def test_drowsiness_triggers_on_slow_eye_closure_perclos_and_repeated_yawns():
    # 1) Slow bilateral eye closure >= 2.0 s (microsleep).
    m1 = WellnessMonitor(
        WellnessSettings(
            drowsy_slow_closure_seconds=2.0,
            drowsy_perclos_threshold=0.0,
            drowsy_yawns_count=0,
            low_blink_rate_per_min=0.0,
            eye_rest_interval_minutes=0.0,
        )
    )
    out1 = []
    t = 0.0
    # 1-eye wink for 3 s must NOT trigger drowsiness.
    for _ in range(30):
        _, evs = m1.step(obs(t), reading(blink_left=0.95, blink_right=0.05))
        out1.extend(evs)
        t = round(t + 0.1, 3)
    assert out1 == []
    # Both eyes droop shut for 2.5 s -> triggers would_nudge_drowsy once.
    for _ in range(26):
        _, evs = m1.step(obs(t), reading(blink_left=0.80, blink_right=0.75))
        out1.extend(evs)
        t = round(t + 0.1, 3)
    assert [d.action for d in out1] == ["would_nudge_drowsy"]
    assert out1[0].details["reason"] == "slow_eye_closure"
    assert out1[0].details["practice"] is True

    # 2) PERCLOS >= 0.25 without any single closure >= 2.0 s.
    m2 = WellnessMonitor(
        WellnessSettings(
            drowsy_slow_closure_seconds=2.0,
            drowsy_perclos_window_seconds=60.0,
            drowsy_perclos_threshold=0.25,
            drowsy_yawns_count=0,
            low_blink_rate_per_min=0.0,
            eye_rest_interval_minutes=0.0,
        )
    )
    out2 = []
    t = 0.0
    # Repeat: 1.0 s droopy (below 2.0 s slow closure), 1.5 s open -> 40% PERCLOS!
    for _ in range(18):
        for _ in range(10):
            _, evs = m2.step(obs(t), reading(blink_left=0.72, blink_right=0.70))
            out2.extend(evs)
            t = round(t + 0.1, 3)
        for _ in range(15):
            _, evs = m2.step(obs(t), reading(blink_left=0.05, blink_right=0.05))
            out2.extend(evs)
            t = round(t + 0.1, 3)
    assert [d.action for d in out2] == ["would_nudge_drowsy"]
    assert out2[0].details["reason"] == "perclos"
    assert out2[0].details["perclos"] >= 0.25

    # 3) Repeated yawns (3 yawns in 15 min) trigger would_nudge_drowsy once.
    m3 = WellnessMonitor(
        WellnessSettings(
            drowsy_slow_closure_seconds=0.0,
            drowsy_perclos_threshold=0.0,
            drowsy_yawns_count=3,
            yawn_cooldown_seconds=10.0,
            low_blink_rate_per_min=0.0,
            eye_rest_interval_minutes=0.0,
        )
    )
    out3 = []
    t = 0.0
    for yawn_idx in range(3):
        t = yawn_idx * 20.0
        for _ in range(15):
            _, evs = m3.step(obs(t), reading(jaw_open=0.75))
            out3.extend(evs)
            t = round(t + 0.1, 3)
        m3.step(obs(t), reading(jaw_open=0.05))
    assert [d.action for d in out3].count("yawn_detected") == 3
    drowsy = [d for d in out3 if d.action == "would_nudge_drowsy"]
    assert len(drowsy) == 1
    assert drowsy[0].details["reason"] == "repeated_yawns"
    assert drowsy[0].details["yawns_in_window"] == 3

    # Stream gap > SHORT_GAP_SECONDS during jaw_open must not fake a yawn.
    m4 = WellnessMonitor(WellnessSettings(low_blink_rate_per_min=0.0, eye_rest_interval_minutes=0.0))
    m4.step(obs(0.0), reading(jaw_open=0.80))
    _, after_gap = m4.step(obs(3.0), reading(jaw_open=0.80))
    assert after_gap == []


# --- 5. Active blink liveness for face unlock (unit + DeskPresence integration) ---


def test_app_practice_blink_liveness_logs_would_block_on_static_photo_and_ok_on_blink(tmp_path):
    # Case A: Static photo (no blink) in practice mode -> logs would_block_unlock_no_blink,
    # while still allowing practice would_unlock as before.
    s = Settings(
        event_log=str(tmp_path / "photo.jsonl"),
        practice_mode=True,
        wellness=WellnessSettings(
            practice_mode=True,
            require_blink_liveness=True,
            liveness_window_seconds=8.0,
            low_blink_rate_per_min=0.0,
            eye_rest_interval_minutes=0.0,
        ),
    )
    fp = Faceprint(np.stack([YOU]), np.array([0.12], dtype=np.float32))
    helper = LivePC("2468")
    helper.status = protocol.UNLOCKED
    tracker = FakeExpressions()
    tracker.now = reading(blink_left=0.05, blink_right=0.05)  # static open eyes
    app = DeskPresence(
        s, PracticeKeyboard(), helper, EventLog(s.event_log),
        face_engine=FakeEngine(), faceprint=fp, expressions=tracker,
    )
    t = _play_frames(app, 0.0, 2.0, [person()])
    t = _play_frames(app, t, 8.0, [])  # away -> practice would_lock
    _play_frames(app, t, 5.0, [person()])  # back with static photo
    names = [e["event"] for e in events_in(tmp_path / "photo.jsonl")]
    assert "would_unlock" in names
    assert "would_block_unlock_no_blink" in names
    assert "liveness_blink_ok" not in names

    # Case B: Real user who blinks naturally during unlock window -> logs liveness_blink_ok,
    # no would_block_unlock_no_blink.
    s2 = Settings(
        event_log=str(tmp_path / "real.jsonl"),
        practice_mode=True,
        wellness=WellnessSettings(
            practice_mode=True,
            require_blink_liveness=True,
            liveness_window_seconds=8.0,
            liveness_grace_seconds=2.0,
            low_blink_rate_per_min=0.0,
            eye_rest_interval_minutes=0.0,
        ),
    )
    tracker2 = FakeExpressions()
    tracker2.now = reading()
    app2 = DeskPresence(
        s2, PracticeKeyboard(), LivePC("2468"), EventLog(s2.event_log),
        face_engine=FakeEngine(), faceprint=fp, expressions=tracker2,
    )
    t = _play_frames(app2, 0.0, 2.0, [person()])
    t = _play_frames(app2, t, 8.0, [])
    # Sit down until SteadyState confirms SEATED, then blink naturally during the unlock window.
    t = _play_frames(app2, t, 0.6, [person()])
    t = _trigger_blink(tracker2, app2, t, closed_seconds=0.2)
    _play_frames(app2, t, 3.0, [person()])
    names2 = [e["event"] for e in events_in(tmp_path / "real.jsonl")]
    assert "would_unlock" in names2
    assert "liveness_blink_ok" in names2
    assert "would_block_unlock_no_blink" not in names2


def test_app_live_blink_liveness_blocks_static_photo_and_wink_then_unlocks_on_real_blink(tmp_path):
    s = Settings(
        event_log=str(tmp_path / "events.jsonl"),
        practice_mode=False,
        unlock=UnlockSettings(mode="on"),
        wellness=WellnessSettings(
            practice_mode=False,
            require_blink_liveness=True,
            liveness_window_seconds=8.0,
            liveness_grace_seconds=1.0,
            low_blink_rate_per_min=0.0,
            eye_rest_interval_minutes=0.0,
        ),
    )
    fp = Faceprint(np.stack([YOU]), np.array([0.12], dtype=np.float32))
    pc = LivePC("2468")
    tracker = FakeExpressions()
    tracker.now = reading()
    app = DeskPresence(
        s, pc, pc, EventLog(s.event_log),
        face_engine=FakeEngine(), faceprint=fp, sleep=lambda _: None, expressions=tracker,
    )

    # Sit down, receive PIN, blink BEFORE leaving (must NOT carry over to unlock!).
    t = _play_frames(app, 0.0, 1.0, [person()])
    app.receive_pin("2468")
    t = _trigger_blink(tracker, app, t)
    t = _play_frames(app, t, 8.0, [])
    assert pc.status == protocol.LOCK_SCREEN

    # Return with a static photo (flat open eyes) for 3 seconds -> blocked!
    tracker.now = reading(blink_left=0.05, blink_right=0.05)
    t = _play_frames(app, t, 3.0, [person()])
    assert pc.status == protocol.LOCK_SCREEN
    assert "PIN" not in pc.pressed
    assert app._face_hint[0] == "BLINK TO UNLOCK"
    # Face worker was fed for liveness even on LOCK_SCREEN, without firing wink/smile!
    assert len(tracker.boxes) > 0
    assert protocol.FACE_WINK not in pc.sent
    assert protocol.FACE_SMILE not in pc.sent

    # A 1-eye wink on LOCK_SCREEN must NOT satisfy liveness OR send FACE_WINK!
    tracker.now = reading(blink_left=0.90, blink_right=0.05)
    t = _play_frames(app, t, 0.5, [person()])
    tracker.now = reading(blink_left=0.05, blink_right=0.05)
    t = _play_frames(app, t, 0.5, [person()])
    assert pc.status == protocol.LOCK_SCREEN
    assert "PIN" not in pc.pressed
    assert protocol.FACE_WINK not in pc.sent

    # Now perform a real bilateral blink -> unlocks cleanly!
    t = _trigger_blink(tracker, app, t, closed_seconds=0.2)
    t = _play_frames(app, t, 3.0, [person()])
    assert pc.status == protocol.UNLOCKED
    assert pc.pressed.count("PIN") == 1

    raw_log = (tmp_path / "events.jsonl").read_text(encoding="utf-8")
    assert "2468" not in raw_log  # PIN never logged!
    names = [e["event"] for e in events_in(tmp_path / "events.jsonl")]
    assert names.count("unlock_blocked_no_blink") == 1
    assert names.count("liveness_blink_ok") == 1
    assert names.count("unlocked") == 1


def test_app_live_blink_liveness_expiry_discards_stale_async_face_check(tmp_path):
    class ManualExecutor:
        def __init__(self):
            self.futures: list[concurrent.futures.Future] = []

        def submit(self, _fn, *_args):
            fut: concurrent.futures.Future = concurrent.futures.Future()
            self.futures.append(fut)
            return fut

    s = Settings(
        event_log=str(tmp_path / "events.jsonl"),
        practice_mode=False,
        unlock=UnlockSettings(mode="on", match_frames=1, match_seconds=0.0),
        wellness=WellnessSettings(
            practice_mode=False,
            require_blink_liveness=True,
            liveness_window_seconds=2.0,
            liveness_grace_seconds=0.5,
            low_blink_rate_per_min=0.0,
            eye_rest_interval_minutes=0.0,
        ),
    )
    fp = Faceprint(np.stack([YOU]), np.array([0.12], dtype=np.float32))
    pc = LivePC("2468")
    tracker = FakeExpressions()
    tracker.now = reading()
    app = DeskPresence(
        s, pc, pc, EventLog(s.event_log),
        face_engine=FakeEngine(), faceprint=fp, sleep=lambda _: None, expressions=tracker,
    )
    executor = ManualExecutor()
    app._executor = executor

    t = _play_frames(app, 0.0, 1.5, [person()])
    app.receive_pin("2468")
    t = _play_frames(app, t, 8.0, [])
    assert pc.status == protocol.LOCK_SCREEN

    # Sit down and blink so an async face check starts.
    t = _play_frames(app, t, 0.6, [person()])
    t = _trigger_blink(tracker, app, t, closed_seconds=0.2)
    t = _play_frames(app, t, 0.3, [person()])
    assert len(executor.futures) == 1

    # Advance past liveness_window_seconds (2.0 s) before resolving the future.
    t = _play_frames(app, t, 2.5, [person()])
    executor.futures[0].set_result((FaceCheck(found=True, fits_body=True, similarity=0.99, real_score=3.0), None))
    f = frame(t, [person()])
    f.image = IMAGE
    app.handle(f)
    assert pc.status == protocol.LOCK_SCREEN
    assert "PIN" not in pc.pressed
    assert app.unlock.streak == []

    # A fresh blink after expiry re-establishes liveness and logs liveness_blink_ok again.
    t = _trigger_blink(tracker, app, round(t + 0.1, 3), closed_seconds=0.2)
    assert app.wellness_monitor.liveness_ok(t) is True
    names = [e["event"] for e in events_in(tmp_path / "events.jsonl")]
    assert names.count("liveness_blink_ok") == 2


def test_app_live_blink_liveness_degrades_gracefully_when_face_worker_unavailable(tmp_path):
    s = Settings(
        event_log=str(tmp_path / "events.jsonl"),
        practice_mode=False,
        unlock=UnlockSettings(mode="on"),
        wellness=WellnessSettings(
            practice_mode=False,
            require_blink_liveness=True,
            low_blink_rate_per_min=0.0,
            eye_rest_interval_minutes=0.0,
        ),
    )
    fp = Faceprint(np.stack([YOU]), np.array([0.12], dtype=np.float32))
    pc = LivePC("2468")
    broken_tracker = FakeExpressions(active=False, running=False, why_not="model missing")
    app = DeskPresence(
        s, pc, pc, EventLog(s.event_log),
        face_engine=FakeEngine(), faceprint=fp, sleep=lambda _: None, expressions=broken_tracker,
    )
    t = _play_frames(app, 0.0, 1.5, [person()])
    app.receive_pin("2468")
    t = _play_frames(app, t, 8.0, [])
    _play_frames(app, t, 4.0, [person()])
    assert pc.status == protocol.UNLOCKED
    names = [e["event"] for e in events_in(tmp_path / "events.jsonl")]
    assert names.count("wellness_liveness_unavailable") == 1
    assert names.count("unlocked") == 1


def test_app_live_drowsy_nudge_reuses_break_time_display_action_without_pressing_keys(tmp_path):
    s = Settings(
        event_log=str(tmp_path / "events.jsonl"),
        practice_mode=False,
        wellness=WellnessSettings(
            practice_mode=False,
            drowsy_slow_closure_seconds=2.0,
            low_blink_rate_per_min=0.0,
            eye_rest_interval_minutes=0.0,
        ),
    )
    kb = PracticeKeyboard()
    helper = LivePC("2468")
    helper.status = protocol.UNLOCKED
    tracker = FakeExpressions()
    tracker.now = reading(blink_left=0.82, blink_right=0.80)
    app = DeskPresence(s, kb, helper, EventLog(s.event_log), expressions=tracker)
    t = _play_frames(app, 0.0, 3.5, [person()])
    assert app._display_action[0] == "BREAK TIME"
    assert kb.would_have_pressed == []
    names = [e["event"] for e in events_in(tmp_path / "events.jsonl")]
    assert names.count("drowsy_nudge") == 1


# --- 6. Config backward compatibility, validation, CLI formatting, and privacy ---


def test_config_without_wellness_section_loads_safely(tmp_path):
    old_cfg = tmp_path / "old.toml"
    old_cfg.write_text("practice_mode = true\n[presence]\naway_seconds = 6.0\n", encoding="utf-8")
    loaded = config.load(old_cfg)
    assert loaded.wellness.enabled is True
    assert loaded.wellness.practice_mode is True
    assert loaded.wellness.require_blink_liveness is False
    assert loaded.wellness.eye_rest_interval_minutes == 20.0
    assert loaded.wellness.eye_rest_break_seconds == 20.0
    assert loaded.wellness.low_blink_rate_per_min == 6.0
    assert loaded.wellness.yawn_jaw_threshold == 0.55
    assert loaded.wellness.yawn_min_seconds == 1.2


def test_config_wellness_accepts_valid_overrides(tmp_path):
    cfg = tmp_path / "valid.toml"
    cfg.write_text(
        textwrap.dedent("""
            practice_mode = false
            [wellness]
            enabled = true
            practice_mode = false
            blink_close_threshold = 0.6
            blink_open_threshold = 0.2
            blink_min_seconds = 0.06
            blink_max_seconds = 0.8
            blink_max_asymmetry = 0.3
            screen_max_turn = 0.35
            screen_min_nod = 0.15
            screen_max_nod = 0.85
            screen_max_gaze_away = 0.9
            blink_rate_window_seconds = 45
            low_blink_rate_per_min = 0
            low_blink_min_looking_seconds = 30
            low_blink_cooldown_minutes = 5
            eye_rest_interval_minutes = 0
            eye_rest_break_seconds = 15
            eye_rest_cooldown_minutes = 3
            yawn_jaw_threshold = 0.6
            yawn_min_seconds = 1.5
            yawn_max_smile = 0.65
            yawn_cooldown_seconds = 20
            drowsy_eye_threshold = 0.65
            drowsy_perclos_window_seconds = 45
            drowsy_perclos_threshold = 0
            drowsy_slow_closure_seconds = 0
            drowsy_yawns_count = 0
            drowsy_yawns_window_minutes = 10
            drowsy_cooldown_minutes = 10
            require_blink_liveness = true
            liveness_window_seconds = 6
            liveness_grace_seconds = 0
            liveness_log_cooldown_seconds = 5
        """),
        encoding="utf-8",
    )
    loaded = config.load(cfg)
    assert loaded.wellness.practice_mode is False
    assert loaded.wellness.require_blink_liveness is True
    assert loaded.wellness.blink_rate_window_seconds == 45.0
    assert loaded.wellness.low_blink_rate_per_min == 0.0
    assert loaded.wellness.eye_rest_interval_minutes == 0.0
    assert loaded.wellness.drowsy_yawns_count == 0


@pytest.mark.parametrize(
    "snippet",
    [
        "enabled = 1",
        "practice_mode = 0",
        "require_blink_liveness = 1",
        "blink_close_threshold = true",
        "blink_close_threshold = 0.0",
        "blink_close_threshold = 1.1",
        "blink_close_threshold = nan",
        "blink_open_threshold = -0.1",
        "blink_open_threshold = 0.6\nblink_close_threshold = 0.5",
        "blink_open_threshold = 0.5\nblink_close_threshold = 0.5",
        "blink_min_seconds = false",
        "blink_min_seconds = -0.1",
        "blink_min_seconds = 0.8\nblink_max_seconds = 0.7",
        "blink_max_seconds = inf",
        "blink_max_asymmetry = 0.0",
        "blink_max_asymmetry = 1.2",
        "screen_max_turn = 0.0",
        "screen_max_turn = 0.6",
        "screen_min_nod = 0.8\nscreen_max_nod = 0.5",
        "screen_max_gaze_away = 0.0",
        "blink_rate_window_seconds = 5.0",
        "blink_rate_window_seconds = nan",
        "low_blink_rate_per_min = -1.0",
        "low_blink_rate_per_min = true",
        "low_blink_min_looking_seconds = 2.0",
        "low_blink_cooldown_minutes = 0.0",
        "eye_rest_interval_minutes = -5.0",
        "eye_rest_interval_minutes = inf",
        "eye_rest_break_seconds = 0.0",
        "eye_rest_cooldown_minutes = -1.0",
        "yawn_jaw_threshold = 0.0",
        "yawn_jaw_threshold = 1.5",
        "yawn_min_seconds = 0.0",
        "yawn_min_seconds = -1.0",
        "yawn_max_smile = 0.0",
        "yawn_cooldown_seconds = -1.0",
        "drowsy_eye_threshold = 0.0",
        "drowsy_perclos_window_seconds = 5.0",
        "drowsy_perclos_threshold = -0.1",
        "drowsy_perclos_threshold = 1.1",
        "drowsy_slow_closure_seconds = -0.5",
        "drowsy_yawns_count = true",
        "drowsy_yawns_count = -1",
        "drowsy_yawns_count = 51",
        "drowsy_yawns_window_minutes = 0.0",
        "drowsy_cooldown_minutes = 0.0",
        "liveness_window_seconds = 0.0",
        "liveness_window_seconds = inf",
        "liveness_grace_seconds = -1.0",
        "liveness_log_cooldown_seconds = -1.0",
        "unknown_setting = 1",
    ],
)
def test_config_wellness_rejects_bool_nan_inf_and_invalid_ranges(tmp_path, snippet):
    cfg = tmp_path / "bad.toml"
    cfg.write_text(f"[wellness]\n{snippet}\n", encoding="utf-8")
    with pytest.raises(ValueError):
        config.load(cfg)


def test_format_wellness_status_outputs_numbers_only():
    m = WellnessMonitor(WellnessSettings())
    m.step(obs(0.0), reading(blink_left=0.05, blink_right=0.05, jaw_open=0.12))
    snap = m.snapshot(0.0)
    line = format_wellness_status(
        reading(blink_left=0.05, blink_right=0.05, jaw_open=0.12),
        snap,
        [WellnessDecision("yawn_detected")],
        now_str="12:34:56",
    )
    assert "12:34:56" in line
    assert "blink=(0.05,0.05)" in line
    assert "jaw=0.12" in line
    assert "blinks=0" in line
    assert "events=[yawn_detected]" in line

    empty = format_wellness_status(None, snap, now_str="00:00:00")
    assert "no face" in empty and "events=" not in empty


def test_wellness_module_is_offline_and_never_touches_network_or_image_io():
    src = (Path(__file__).resolve().parents[1] / "desk_presence" / "wellness.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    forbidden = {"urllib", "http", "socket", "requests", "cv2", "PIL", "mediapipe", "subprocess"}
    assert imported.isdisjoint(forbidden)
