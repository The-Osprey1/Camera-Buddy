"""Architectural regression tests for the Camera Buddy V2 rewrite."""

from __future__ import annotations

import ast
import json
import threading
import time
from pathlib import Path

import pytest

from desk_presence import config, events, helper_link, linux_runtime, protocol
from desk_presence.app import DeskPresence
from desk_presence.cards import CardDetection
from desk_presence.habits import HabitTracker
from desk_presence.hands import Hand, HandReading
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.objects import DetectedObject
from desk_presence.pose import Frame, Person
from desk_presence.presence import State
from desk_presence.ui_state import UiState
from desk_presence.unlock import SecurePin
from helpers import person

PI_DIR = Path(__file__).resolve().parents[1] / "desk_presence"


class _FakeHelper:
    def __init__(self, status=protocol.UNLOCKED):
        self.status = status
        self.sent: list[str] = []
        self.stopped = False

    @property
    def pc_locked(self):
        return None if self.status is None else self.status != protocol.UNLOCKED

    @property
    def input_age(self):
        return None

    @property
    def silent_for(self):
        return 0.0

    def send(self, msg: str) -> None:
        self.sent.append(msg)

    def stop(self) -> None:
        self.stopped = True


def test_frame_context_deduplicates_bodies_once_per_frame(tmp_path):
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    app = DeskPresence(settings, PracticeKeyboard(), _FakeHelper(), events.EventLog(settings.event_log))
    calls = 0
    real_bodies = app.tracker.bodies

    def counting_bodies(frame):
        nonlocal calls
        calls += 1
        return real_bodies(frame)

    app.tracker.bodies = counting_bodies  # type: ignore[method-assign]
    app.handle(Frame(10.0, [person()], 100.0))
    assert calls == 1


def test_ui_state_thread_safety():
    ui = UiState()
    errors: list[Exception] = []

    def writer(tag: str) -> None:
        try:
            for i in range(200):
                ui.set_action(f"{tag}-{i}", float(i))
                ui.set_face_hint("BLINK TO UNLOCK", float(i))
                ui.clear_face_hint_if("BLINK TO UNLOCK")
                ui.snapshot_fields(float(i))
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=writer, args=(f"t{k}",)) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)
    assert not errors


def test_secure_pin_redaction_and_zeroization():
    pin = SecurePin("4829")
    assert pin.is_set is True
    assert bool(pin) is True
    assert pin.get() == "4829"
    assert "4829" not in repr(pin)
    assert "4829" not in str(pin)
    buf_ref = pin._buf
    assert buf_ref is not None
    pin.clear()
    assert pin.is_set is False
    assert pin.get() is None
    assert all(b == 0 for b in buf_ref)


def test_card_focus_and_summary_wire_into_real_controllers(tmp_path):
    class _FixedScanner:
        def __init__(self):
            self.tokens: list[str] = []

        def scan(self, image, now):
            if self.tokens:
                tok = self.tokens.pop(0)
                return CardDetection(tok, tok.split(":")[1].lower(), "qr")
            return None

        def reset(self):
            pass

    scanner = _FixedScanner()
    settings = config.Settings(
        practice_mode=False,
        event_log=str(tmp_path / "events.jsonl"),
        cards=config.CardSettings(enabled=True, practice_mode=False),
        habits=config.HabitSettings(enabled=True, folder=str(tmp_path / "habits")),
    )
    habits = HabitTracker(settings.habits, min_score=0.3)
    app = DeskPresence(
        settings, PracticeKeyboard(), _FakeHelper(), events.EventLog(settings.event_log),
        card_scanner=scanner, habits=habits,
    )
    import numpy as np

    dummy = np.zeros((32, 32, 3), dtype=np.uint8)
    scanner.tokens = ["BUDDY:FOCUS_25"]
    app.handle(Frame(10.0, [person()], 100.0, dummy))
    assert app.active_mode == "focus_25"
    assert app.focus.status(10.0).phase == "focus"
    assert app.focus.status(10.0).label == "FOCUS 25M"

    scanner.tokens = ["BUDDY:SUMMARY"]
    app.handle(Frame(15.0, [person()], 100.0, dummy))
    assert app._display_action[0] == "SUMMARY"
    card, _start, _until = app.ui.get_card()
    assert card is not None and card.title == "TODAY"


def test_drink_reminder_sets_oled_banner(tmp_path):
    class _NoObjects:
        starts = 1
        running = True
        active = True
        why_not = ""
        seq = 0

        def show(self, image):
            pass

        def latest(self):
            self.seq += 1
            return self.seq, []

        def stop(self):
            pass

    settings = config.Settings(
        practice_mode=False,
        event_log=str(tmp_path / "events.jsonl"),
        objects=config.ObjectSettings(
            enabled=True, practice_mode=False, drink_reminder_minutes=1.0, drink_cooldown_minutes=5.0
        ),
    )
    app = DeskPresence(
        settings, PracticeKeyboard(), _FakeHelper(), events.EventLog(settings.event_log),
        objects=_NoObjects(),
    )
    app.handle(Frame(0.0, [person()], 100.0))
    app.handle(Frame(61.0, [person()], 100.0))
    assert app._display_action[0] == "DRINK WATER"


def test_helper_link_stop_and_resilient_event_log(tmp_path, monkeypatch):
    link = helper_link.HelperLink("COM_DOES_NOT_EXIST_99", on_pause=lambda: None)
    link.start()
    time.sleep(0.05)
    link.stop()
    assert link._thread is None

    ev = events.EventLog(str(tmp_path / "events.jsonl"))

    def fail_open(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("builtins.open", fail_open)
    ev.write("started", ok=True)  # must not raise


def test_settings_safe_summary_and_health_mind_flag(tmp_path):
    s = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    summary = s.safe_summary()
    assert "mind" in summary and summary["mind"] is True
    assert "pin" not in json.dumps(summary).lower()
    health = linux_runtime.collect_health(s, throttle_reader=lambda: 0)
    assert health["mind_enabled"] is True


def test_new_pi_modules_python311_and_offline_audit():
    new_modules = ("_validation.py", "worker.py", "ui_state.py", "pipeline.py", "mind.py", "cli.py")
    forbidden_network = {"socket", "ssl", "http", "urllib", "requests", "ftplib", "smtplib"}
    for name in new_modules:
        src = (PI_DIR / name).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=name, feature_version=(3, 11))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_network, f"{name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden_network, f"{name} imports {node.module}"


class _CapturingDisplay:
    def __init__(self):
        self.published = []

    def publish(self, snapshot) -> None:
        self.published.append(snapshot)


def test_air_macro_progress_and_shoulder_y_wire_into_app(tmp_path):
    class _FixedHands:
        starts = 1
        running = True
        why_not = ""

        def __init__(self, reading):
            self._reading = reading

        def show(self, image, person=None):
            pass

        def reading(self):
            return self._reading

        def stop(self):
            pass

    hand = Hand(x=0.35, y=0.25, wrist_x=0.35, wrist_y=0.32, size=0.08, sign=None, score=0.0, fingers=3)
    reading = HandReading(hands=(hand,), fingers=(3,))
    display = _CapturingDisplay()
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    app = DeskPresence(
        settings, PracticeKeyboard(), _FakeHelper(), events.EventLog(settings.event_log),
        clock=lambda: 10.0, display=display, hands=_FixedHands(reading),
    )
    seen_shoulder_y: list[float | None] = []
    real_update = app.air_macros.update

    def spying_update(*args, **kwargs):
        seen_shoulder_y.append(kwargs.get("person_shoulder_y"))
        return real_update(*args, **kwargs)

    app.air_macros.update = spying_update  # type: ignore[method-assign]
    p = person()
    expected_shoulder_y = p.shoulder_y(settings.presence.min_keypoint_score)
    app.handle(Frame(10.0, [p], 100.0))
    app.handle(Frame(10.6, [p], 100.0))

    assert seen_shoulder_y == [expected_shoulder_y, expected_shoulder_y]
    snap = display.published[-1]
    assert snap.macro_holding == "HOLD 3F: MIC MUTE"
    assert snap.macro_progress == pytest.approx(0.5)

    # When paused, macro progress bar clears from the published snapshot.
    app.toggle_pause()
    app.handle(Frame(10.7, [p], 100.0))
    assert display.published[-1].macro_holding == ""
    assert display.published[-1].macro_progress == 0.0


def test_posture_fixed_event_logs_and_sets_snapshot_field(tmp_path):
    class _StubHabits:
        today = None

        def __init__(self, responses):
            self._responses = list(responses)
            self.posture = "upright"

        def update(self, state, now, body, paused):
            return self._responses.pop(0) if self._responses else []

        def save(self):
            pass

    display = _CapturingDisplay()
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    habits = _StubHabits([["posture_fixed"]])
    app = DeskPresence(
        settings, PracticeKeyboard(), _FakeHelper(), events.EventLog(settings.event_log),
        display=display, habits=habits,
    )
    app.handle(Frame(42.5, [person()], 100.0))

    assert display.published[-1].posture_fixed_at == 42.5
    lines = [json.loads(line) for line in Path(settings.event_log).read_text(encoding="utf-8").splitlines()]
    assert any(entry["event"] == "posture_fixed" for entry in lines)


def test_user_gaze_forwards_when_seated_and_unpaused_only(tmp_path):
    display = _CapturingDisplay()
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    app = DeskPresence(
        settings, PracticeKeyboard(), _FakeHelper(), events.EventLog(settings.event_log),
        clock=lambda: 10.0, display=display,
    )
    app.expression_detector.last_gaze = (0.25, -0.1)

    app.handle(Frame(10.0, [person()], 100.0))
    assert display.published[-1].user_gaze == (0.25, -0.1)

    app.toggle_pause()
    app.handle(Frame(10.5, [person()], 100.0))
    assert display.published[-1].user_gaze is None

    app.toggle_pause()
    # Stay away past flicker_seconds so smoothed state transitions to AWAY.
    app.handle(Frame(12.0, [], 100.0))
    app.handle(Frame(14.0, [], 100.0))
    assert display.published[-1].state is State.AWAY
    assert display.published[-1].user_gaze is None


def test_observed_look_y_person_area_and_second_person_x_flow_to_display(tmp_path):
    def _make_person(cx: float, nose_y: float, shoulder_y: float, width: float) -> Person:
        pts = [(0.0, 0.0, 0.0)] * 17
        half = width / 2
        pts[0] = (cx, nose_y, 0.9)
        pts[1] = (cx - width * 0.15, nose_y - 0.02, 0.9)
        pts[2] = (cx + width * 0.15, nose_y - 0.02, 0.9)
        pts[3] = (cx - width * 0.25, nose_y - 0.01, 0.9)
        pts[4] = (cx + width * 0.25, nose_y - 0.01, 0.9)
        pts[5] = (cx - half, shoulder_y, 0.9)
        pts[6] = (cx + half, shoulder_y, 0.9)
        return Person(pts)

    display = _CapturingDisplay()
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    app = DeskPresence(
        settings, PracticeKeyboard(), _FakeHelper(), events.EventLog(settings.event_log),
        display=display,
    )
    primary = _make_person(cx=0.30, nose_y=0.38, shoulder_y=0.62, width=0.24)
    secondary = _make_person(cx=0.78, nose_y=0.34, shoulder_y=0.58, width=0.20)
    app.handle(Frame(10.0, [primary, secondary], 100.0))

    snap = display.published[-1]
    assert snap.look_y == 0.38
    assert snap.person_area == primary.area(settings.presence.min_keypoint_score)
    assert snap.second_person_x == 0.78


def test_minimal_fake_body_macros_and_expressions_stay_safe_in_app(tmp_path):
    display = _CapturingDisplay()
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    fake_body = type("_FakeBody", (), {"moving": False, "update": lambda *a: None, "moment": lambda *a: None, "radar_present": lambda *a: None})()
    fake_macros = type("_FakeMacros", (), {"update": lambda *a, **kw: None, "reset": lambda *a: None})()
    fake_expr_detector = type("_FakeExprDet", (), {})()
    app = DeskPresence(
        settings, PracticeKeyboard(), _FakeHelper(), events.EventLog(settings.event_log),
        display=display, body=fake_body,
    )
    app.air_macros = fake_macros  # type: ignore[assignment]
    app.expression_detector = fake_expr_detector  # type: ignore[assignment]
    app.handle(Frame(10.0, [person()], 100.0))
    assert display.published[-1].macro_holding == ""
    assert display.published[-1].macro_progress == 0.0
    assert display.published[-1].user_gaze is None


def test_raised_hand_position_forwards_to_display_snapshot(tmp_path):
    from desk_presence.hands import Hand, HandReading

    class _FakeHands:
        running = True
        why_not = ""
        starts = 1

        def __init__(self, reading):
            self._reading = reading

        def show(self, *a, **kw):
            pass

        def reading(self):
            return self._reading

        def stop(self):
            pass

    display = _CapturingDisplay()
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    raised = Hand(0.25, 0.35, 0.25, 0.5, 0.1, None, 0.0, fingers=4)
    lower = Hand(0.80, 0.90, 0.80, 0.95, 0.1, None, 0.0, fingers=5)
    app = DeskPresence(
        settings, PracticeKeyboard(), _FakeHelper(), events.EventLog(settings.event_log),
        display=display, hands=_FakeHands(HandReading(hands=(lower, raised), fingers=(5, 4))),
    )
    app.handle(Frame(10.0, [person()], 100.0))
    assert display.published[-1].hand_x == pytest.approx(0.25)
    assert display.published[-1].hand_y == pytest.approx(0.35)


def test_love_gesture_triggers_summary_action_and_habit_card(tmp_path):
    from desk_presence.habits import HabitTracker
    from desk_presence.hands import Hand, HandReading

    class _FakeHands:
        running = True
        why_not = ""
        starts = 1

        def show(self, *a, **kw):
            pass

        def reading(self):
            return HandReading(hands=(Hand(0.5, 0.35, 0.5, 0.5, 0.1, "love", 0.95, fingers=3),), fingers=(3,))

        def stop(self):
            pass

    display = _CapturingDisplay()
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    settings.habits.folder = str(tmp_path / "habits")
    app = DeskPresence(
        settings, PracticeKeyboard(), _FakeHelper(), events.EventLog(settings.event_log),
        display=display, hands=_FakeHands(), habits=HabitTracker(settings.habits),
    )
    app.handle(Frame(1.0, [person()], 100.0))
    app.handle(Frame(1.3, [person()], 100.0))
    app.handle(Frame(1.7, [person()], 100.0))  # past 0.6s hold for "love"
    assert display.published[-1].action == "SUMMARY"
    app.handle(Frame(3.0, [person()], 100.0))  # after 1.2s SUMMARY lead-in, card appears
    assert display.published[-1].card is not None
    assert display.published[-1].card.title == "TODAY"


def test_too_blurry_face_sets_hold_still_oled_hint(tmp_path, monkeypatch):
    import numpy as np
    from desk_presence import faces

    class _FakeEngine:
        pass

    display = _CapturingDisplay()
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    fp = faces.Faceprint(vectors=np.ones((1, 4), dtype=np.float32) * 0.5, widths=np.array([0.14], dtype=np.float32))
    app = DeskPresence(
        settings, PracticeKeyboard(), _FakeHelper(), events.EventLog(settings.event_log),
        face_engine=_FakeEngine(), faceprint=fp, display=display,
    )
    app.unlock.note_lock(1.0)
    monkeypatch.setattr(
        faces, "look",
        lambda *a, **kw: (faces.FaceCheck(
            found=True, fits_body=True, too_dark=False, facing_screen=True,
            similarity=0.8, real_score=None, spoof_reason="too_blurry", too_blurry=True,
        ), None),
    )
    f = Frame(2.0, [person()], 100.0)
    f.image = np.zeros((480, 640, 3), dtype=np.uint8)
    app.handle(f)
    assert app.ui.get_face_hint()[0] == "HOLD STILL"
    assert app.unlock.fakes == 0


def test_helper_link_stop_handles_type_error_from_readline_cleanly(monkeypatch):
    import sys
    import types

    entered = threading.Event()
    closed = threading.Event()
    unhandled: list[threading.ExceptHookArgs] = []
    orig_hook = threading.excepthook
    threading.excepthook = lambda args: unhandled.append(args)

    class _FakeSerialException(Exception):
        pass

    class _FakeSerialPort:
        def __init__(self, device, timeout=1, write_timeout=0.1):
            self.device = device

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            self.close()

        def readline(self, size):
            entered.set()
            closed.wait(timeout=2.0)
            raise TypeError("'NoneType' object cannot be interpreted as an integer")

        def close(self):
            closed.set()

    fake_serial = types.ModuleType("serial")
    fake_serial.Serial = _FakeSerialPort
    fake_serial.SerialException = _FakeSerialException
    monkeypatch.setitem(sys.modules, "serial", fake_serial)

    try:
        link = helper_link.HelperLink("/dev/ttyGS0", on_pause=lambda: None)
        link.start()
        assert entered.wait(timeout=2.0), "worker thread did not reach readline()"
        link.stop()
        assert closed.is_set()
        assert link._thread is None
        assert link._port is None
        assert not unhandled, f"Unexpected thread traceback: {unhandled}"
    finally:
        threading.excepthook = orig_hook

