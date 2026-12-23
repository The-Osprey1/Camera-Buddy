"""Tests for Windows "On Call" meeting guard and visual OLED Pomodoro focus mode.

Runs with zero hardware (no camera, OLED, GPIO, or Windows required) on Python 3.11+.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from desk_presence import config, protocol
from desk_presence.app import DeskPresence
from desk_presence.config import FocusSettings, PresenceSettings, SecondPersonSettings, Settings
from desk_presence.display import Snapshot, layout, lines, render, text_width
from desk_presence.events import EventLog, summarize
from desk_presence.eyes import EyeAnimator, Look, choose, draw
from desk_presence.focus import FocusController, validate_settings
from desk_presence.helper_link import HelperLink
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.presence import State
from helpers import frame, person
from test_display import RecordingDisplay
from test_parts import FakeHelper


def _events(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _watching(**changes) -> Snapshot:
    return replace(
        Snapshot(
            phase="watching", frame_time=10.0, state=State.SEATED,
            people=1, upper_points=7, lux=100.0, pc_status="UNLOCKED",
            look_x=0.5, face="FACE PRACTICE READY",
        ),
        **changes,
    )


# --- Protocol & HelperLink tests ---


def test_protocol_allowlists_call_and_focus_messages():
    for msg in (protocol.CALL_ON, protocol.CALL_OFF, protocol.FOCUS_START, protocol.FOCUS_STOP):
        assert msg in protocol.FROM_PC
        assert msg.isascii() and len(msg) <= protocol.MAX_LINE
        assert protocol.parse((msg + "\n").encode("ascii"), protocol.FROM_PC) == msg
        assert protocol.parse((msg + "\r\n").encode("ascii"), protocol.FROM_PC) == msg
    assert protocol.LOCK_HELD_CALL in protocol.FROM_PI
    assert all(m.isascii() and len(m) <= protocol.MAX_LINE for m in protocol.FROM_PC)
    assert all(m.isascii() and len(m) <= protocol.MAX_LINE for m in protocol.FROM_PI)


def test_protocol_parse_focus_start_strict_validation():
    assert protocol.parse_focus_start(b"FOCUS START 1\n") == 1
    assert protocol.parse_focus_start(b"FOCUS START 25\r\n") == 25
    assert protocol.parse_focus_start("FOCUS START 240") == 240
    # Bare "FOCUS START" is a valid fixed command in FROM_PC, not a parameterised minute line
    assert protocol.parse_focus_start(b"FOCUS START\n") is None
    assert protocol.parse(b"FOCUS START\n", protocol.FROM_PC) == protocol.FOCUS_START
    for bad in (
        b"FOCUS START 0\n",
        b"FOCUS START 025\n",
        b"FOCUS START -5\n",
        b"FOCUS START 241\n",
        b"FOCUS START 999\n",
        b"FOCUS START 25.5\n",
        b"FOCUS START nan\n",
        b"FOCUS START inf\n",
        b"FOCUS START 25 extra\n",
        b"FOCUS START 25\nPAUSE\n",
        b"FOCUS START \xff\n",
        "FOCUS START 25" + " " * 30,
        "FOCUS START 25\u00e9",
        "FOCUS START 25\nPAUSE",
        b"CALL ON EXTRA\n",
        b"rm -rf /\n",
    ):
        assert protocol.parse_focus_start(bad) is None, bad
        assert protocol.parse(bad, protocol.FROM_PC) is None, bad


def test_helper_link_handles_call_state_expiry_and_focus_callbacks():
    now = [0.0]
    calls: list[bool] = []
    started: list[int | None] = []
    stopped: list[int] = []
    link = HelperLink(
        "unused",
        on_pause=lambda: None,
        clock=lambda: now[0],
        on_call_change=calls.append,
        on_focus_start=started.append,
        on_focus_stop=lambda: stopped.append(1),
        call_timeout=30.0,
    )
    assert link.on_call is False

    link.handle(b"CALL ON\n")
    assert link.on_call is True
    assert calls == [True]

    now[0] = 20.0
    assert link.on_call is True
    link.handle(b"CALL ON\n")  # refresh resets expiry timer
    now[0] = 45.0
    assert link.on_call is True  # 25 s since refresh <= 30 s
    now[0] = 51.0
    assert link.on_call is False  # expired safely after disconnect

    link.handle(b"CALL ON\n")
    assert link.on_call is True
    link.handle(b"CALL OFF\n")
    assert link.on_call is False
    assert calls == [True, True, True, False]

    link.handle(b"FOCUS START\n")
    link.handle(b"FOCUS START 25\n")
    link.handle(b"FOCUS START 0\n")  # rejected
    link.handle(b"FOCUS START 999\n")  # rejected
    link.handle(b"FOCUS STOP\n")
    link.handle(b"UNKNOWN COMMAND\n")  # ignored safely
    assert started == [None, 25]
    assert stopped == [1]


def test_helper_link_backwards_compatible_without_focus_callbacks():
    now = [0.0]
    link = HelperLink("unused", on_pause=lambda: None, clock=lambda: now[0])
    link.handle(b"CALL ON\n")
    assert link.on_call is True
    link.handle(b"FOCUS START 25\n")
    link.handle(b"FOCUS STOP\n")
    link.handle(b"CALL OFF\n")
    assert link.on_call is False


# --- Config loading & validation tests ---


def test_focus_config_backwards_compatible_and_valid(tmp_path):
    old = tmp_path / "old.toml"
    old.write_text("practice_mode = true\n", encoding="utf-8")
    loaded = config.load(old)
    assert loaded.focus == FocusSettings()
    assert loaded.focus.enabled is True
    assert loaded.focus.practice_mode is True
    assert loaded.focus.hold_lock_on_call is True
    assert loaded.focus.hold_lock_while_away is False
    assert loaded.focus.work_minutes == 25
    assert loaded.focus.break_minutes == 5

    custom = tmp_path / "custom.toml"
    custom.write_text(
        "[focus]\n"
        "enabled = true\n"
        "practice_mode = false\n"
        "hold_lock_on_call = true\n"
        "hold_lock_while_away = true\n"
        "call_dropout_grace_seconds = 0\n"
        "call_timeout_seconds = 45\n"
        "work_minutes = 50\n"
        "break_minutes = 0\n",
        encoding="utf-8",
    )
    f = config.load(custom).focus
    assert f.practice_mode is False
    assert f.hold_lock_while_away is True
    assert f.call_dropout_grace_seconds == 0.0
    assert f.call_timeout_seconds == 45.0
    assert f.work_minutes == 50
    assert f.break_minutes == 0


@pytest.mark.parametrize("snippet", [
    "[focus]\nunknown_key = 1\n",
    "[focus]\nenabled = 1\n",
    "[focus]\npractice_mode = 'yes'\n",
    "[focus]\nhold_lock_on_call = 0\n",
    "[focus]\nhold_lock_while_away = 1\n",
    "[focus]\nwork_minutes = true\n",
    "[focus]\nbreak_minutes = false\n",
    "[focus]\ncall_dropout_grace_seconds = true\n",
    "[focus]\ncall_timeout_seconds = false\n",
    "[focus]\ncall_dropout_grace_seconds = nan\n",
    "[focus]\ncall_dropout_grace_seconds = inf\n",
    "[focus]\ncall_dropout_grace_seconds = -inf\n",
    "[focus]\ncall_timeout_seconds = nan\n",
    "[focus]\ncall_timeout_seconds = inf\n",
    "[presence]\naway_seconds = nan\n",
    "[presence]\naway_seconds = inf\n",
    "[focus]\nwork_minutes = 0\n",
    "[focus]\nwork_minutes = -5\n",
    "[focus]\nwork_minutes = 241\n",
    "[focus]\nbreak_minutes = -1\n",
    "[focus]\nbreak_minutes = 121\n",
    "[focus]\ncall_dropout_grace_seconds = -0.5\n",
    "[focus]\ncall_dropout_grace_seconds = 300.5\n",
    "[focus]\ncall_timeout_seconds = 4.9\n",
    "[focus]\ncall_timeout_seconds = 601.0\n",
])
def test_focus_config_rejects_bad_types_bools_nan_inf_and_ranges(tmp_path, snippet):
    p = tmp_path / "bad.toml"
    p.write_text(snippet, encoding="utf-8")
    with pytest.raises(ValueError):
        config.load(p)


def test_direct_focus_settings_validation():
    for bad in (
        FocusSettings(work_minutes=True),
        FocusSettings(work_minutes=0),
        FocusSettings(break_minutes=-1),
        FocusSettings(call_dropout_grace_seconds=float("nan")),
        FocusSettings(call_timeout_seconds=float("inf")),
        FocusSettings(enabled="yes"),  # type: ignore[arg-type]
    ):
        with pytest.raises(ValueError):
            validate_settings(bad)


# --- FocusController Pomodoro & Call state machine tests ---


def test_pomodoro_full_cycle_and_labels():
    fc = FocusController(FocusSettings(work_minutes=25, break_minutes=5))
    assert fc.status(0.0).phase == "idle"
    assert fc.status(0.0).label == ""
    assert fc.status(0.0).progress is None

    evs = fc.start_focus(100.0)
    assert [(e.kind, e.details["minutes"]) for e in evs] == [("focus_started", 25)]
    st = fc.status(100.0)
    assert st.phase == "focus" and st.label == "FOCUS 25M" and st.progress == pytest.approx(0.0)

    # 7 minutes in -> 18 minutes left
    assert fc.step(100.0 + 7 * 60, paused=False) == []
    st = fc.status(100.0 + 7 * 60)
    assert st.label == "FOCUS 18M"
    assert st.progress == pytest.approx(7 / 25)

    # 30 seconds left -> rounds up to FOCUS 1M (never 0M while active)
    assert fc.step(100.0 + 24 * 60 + 30, paused=False) == []
    assert fc.status(100.0 + 24 * 60 + 30).label == "FOCUS 1M"

    # Focus finishes -> transitions to break
    done = fc.step(100.0 + 25 * 60, paused=False)
    assert [(e.kind, e.details["minutes"]) for e in done] == [("focus_done", 25)]
    st = fc.status(100.0 + 25 * 60)
    assert st.phase == "break" and st.label == "BREAK 5M" and st.progress == pytest.approx(0.0)

    # 1 minute into break -> BREAK 4M
    assert fc.step(100.0 + 26 * 60, paused=False) == []
    assert fc.status(100.0 + 26 * 60).label == "BREAK 4M"

    # Break finishes -> back to idle
    break_done = fc.step(100.0 + 30 * 60, paused=False)
    assert [(e.kind, e.details["minutes"]) for e in break_done] == [("focus_break_done", 5)]
    st = fc.status(100.0 + 30 * 60)
    assert st.phase == "idle" and st.label == "" and st.progress is None


def test_pomodoro_is_pause_aware_and_stoppable():
    fc = FocusController(FocusSettings(work_minutes=10, break_minutes=0))
    fc.start_focus(0.0, minutes=10)
    fc.step(120.0, paused=False)  # 8 min left
    assert fc.status(120.0).label == "FOCUS 8M"

    # Paused for 20 minutes: timer must not lose any time
    for t in (200.0, 600.0, 1320.0):
        assert fc.step(t, paused=True) == []
        assert fc.status(t).label == "FOCUS 8M"
        assert fc.status(t).remaining_seconds == pytest.approx(480.0)

    # Resume: 2 minutes later -> 6 min left
    assert fc.step(1440.0, paused=False) == []
    assert fc.status(1440.0).label == "FOCUS 6M"

    # Stop early
    stopped = fc.stop_focus()
    assert len(stopped) == 1 and stopped[0].kind == "focus_stopped" and stopped[0].details["was"] == "focus"
    assert fc.stop_focus() == []  # stopping when idle is a no-op
    assert fc.status(1450.0).phase == "idle"

    # With break_minutes=0, finishing focus returns directly to idle
    fc.start_focus(1500.0, minutes=1)
    done = fc.step(1560.0, paused=False)
    assert [e.kind for e in done] == ["focus_done"]
    assert fc.status(1560.0).phase == "idle"


def test_focus_controller_call_expiry_and_disabled():
    fc = FocusController(FocusSettings(call_timeout_seconds=15.0))
    assert [e.kind for e in fc.set_call(True, 10.0)] == ["call_started"]
    assert fc.set_call(True, 20.0) == []  # refresh doesn't duplicate call_started
    assert fc.is_on_call(30.0) is True
    expired = fc.step(36.0, paused=False)
    assert [(e.kind, e.details["reason"]) for e in expired] == [("call_ended", "timeout")]
    assert fc.is_on_call(36.0) is False

    # Disabled controller ignores call and focus requests
    off = FocusController(FocusSettings(enabled=False))
    assert off.set_call(True, 0.0) == []
    assert off.start_focus(0.0, 25) == []
    assert off.is_on_call(0.0) is False
    assert off.status(0.0).phase == "idle"


def test_focus_controller_rejects_invalid_runtime_args():
    fc = FocusController()
    for bad in (True, False, 0, -1, 241, 1.5, "25"):
        with pytest.raises(ValueError):
            fc.start_focus(0.0, bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        fc.set_call(1, 0.0)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        fc.set_call(True, float("nan"))


def test_focus_module_uses_stdlib_only():
    pi_dir = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable, "-S", "-c",
            "import desk_presence.focus, sys; "
            "assert 'PIL' not in sys.modules; assert 'numpy' not in sys.modules; "
            "assert 'luma' not in sys.modules; assert 'socket' not in sys.modules",
        ],
        cwd=pi_dir, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


# --- DeskPresence end-to-end call lock guard & Pomodoro integration tests ---


def _build_app(tmp_path: Path, **setting_overrides):
    now = [0.0]
    settings = Settings(event_log=str(tmp_path / "events.jsonl"), **setting_overrides)
    kb = PracticeKeyboard()
    helper = FakeHelper()
    helper.pc_locked = False
    screen = RecordingDisplay()
    app = DeskPresence(settings, kb, helper, EventLog(settings.event_log), clock=lambda: now[0], display=screen)
    return app, kb, helper, screen, now, Path(settings.event_log)


def test_call_lock_guard_practice_mode_logs_would_hold_without_changing_lock(tmp_path):
    app, kb, helper, screen, now, log_path = _build_app(
        tmp_path,
        focus=FocusSettings(practice_mode=True, hold_lock_on_call=True, call_dropout_grace_seconds=20.0),
    )
    # Seat the user, enter a call, then slouch out of frame for 7s (no typing)
    for i in range(4):
        now[0] = i * 0.5
        app.handle(frame(now[0], [person()]))
    app.set_on_call(True, now=1.5)
    assert screen.snapshots[-1].on_call is True

    for i in range(4, 18):
        now[0] = i * 0.5
        app.handle(frame(now[0], []))  # away from t=2.0 -> dims at 5.0, locks at 7.0

    evs = _events(log_path)
    names = [e["event"] for e in evs]
    assert "would_hold_lock_call" in names
    assert "would_lock" in names  # practice call guard did NOT alter locking
    assert "lock_held_call" not in names
    assert kb.would_have_pressed == ["Windows+L"]
    assert protocol.WOULD_LOCK in helper.sent
    assert protocol.LOCK_HELD_CALL not in helper.sent
    assert "would_hold_lock_call" in summarize(str(log_path))


def test_call_lock_guard_live_holds_brief_dropout_then_locks_when_actually_away(tmp_path):
    app, kb, helper, screen, now, log_path = _build_app(
        tmp_path,
        presence=PresenceSettings(away_seconds=5.0, dim_seconds=3.0),
        focus=FocusSettings(
            practice_mode=False,
            hold_lock_on_call=True,
            hold_lock_while_away=False,
            call_dropout_grace_seconds=12.0,
            call_timeout_seconds=60.0,
        ),
    )
    # Seated for 2s, on a call
    for i in range(4):
        now[0] = i * 0.5
        app.handle(frame(now[0], [person()]))
    app.set_on_call(True, now=1.5)

    # Brief slouch / dropout for 8s (t=2.0..10.0 < 12.0s grace): MUST hold lock & not dim!
    for i in range(4, 20):
        now[0] = i * 0.5
        app.handle(frame(now[0], []))
    assert kb.would_have_pressed == []
    assert protocol.DIM not in helper.sent
    assert protocol.WOULD_LOCK not in helper.sent
    assert helper.sent.count(protocol.LOCK_HELD_CALL) == 1  # sent once per absence
    # Countdown must not be stuck at 0.0S while held
    assert all(s.lock_seconds is None for s in screen.snapshots if s.frame_time >= 2.0)

    # Sit back up -> resets hold marker cleanly
    for i in range(20, 24):
        now[0] = i * 0.5
        app.handle(frame(now[0], [person()]))

    # Now genuinely walk away at t=12.0 and stay gone past 12s grace (t=24.0) + 2s dim (t=26.0)
    for i in range(24, 56):
        now[0] = i * 0.5
        app.handle(frame(now[0], []))

    assert helper.sent.count(protocol.LOCK_HELD_CALL) == 2
    assert protocol.DIM in helper.sent
    assert protocol.WOULD_LOCK in helper.sent
    assert kb.would_have_pressed == ["Windows+L"]
    # During dim after grace expired (t=24.0..25.5), OLED countdown reflects dim warning (>0), not stuck at 0
    post_grace = [s.lock_seconds for s in screen.snapshots if 24.0 <= s.frame_time <= 25.5]
    assert any(rem is not None and rem > 1.0 for rem in post_grace)


def test_call_lock_guard_live_hangup_or_timeout_locks_safely(tmp_path):
    app, kb, helper, _screen, now, log_path = _build_app(
        tmp_path,
        presence=PresenceSettings(away_seconds=5.0, dim_seconds=0.0),
        focus=FocusSettings(
            practice_mode=False,
            hold_lock_on_call=True,
            hold_lock_while_away=True,
            call_timeout_seconds=10.0,
        ),
    )
    for i in range(4):
        now[0] = i * 0.5
        app.handle(frame(now[0], [person()]))
    app.set_on_call(True, now=1.5)

    # Walk away at t=2.0; held while CALL ON is fresh (up to t=11.5)
    for i in range(4, 22):  # up to t=10.5
        now[0] = i * 0.5
        app.handle(frame(now[0], []))
    assert kb.would_have_pressed == []

    # Helper disconnects -> CALL ON expires at t=12.0 (> 1.5 + 10.0) -> locks immediately!
    now[0] = 12.0
    app.handle(frame(now[0], []))
    assert kb.would_have_pressed == ["Windows+L"]
    evs = _events(log_path)
    assert any(e["event"] == "call_ended" and e.get("reason") == "timeout" for e in evs)


def test_second_person_alerts_and_locks_are_never_blocked_by_call(tmp_path):
    app, kb, helper, _screen, now, log_path = _build_app(
        tmp_path,
        second_person=SecondPersonSettings(action="lock", seconds=1.0),
        focus=FocusSettings(practice_mode=False, hold_lock_on_call=True, hold_lock_while_away=True),
    )
    app.set_on_call(True, now=0.0)
    for i in range(8):
        now[0] = i * 0.5
        app.handle(frame(now[0], [person(x=0.4), person(x=0.75, scale=0.8)]))
    assert protocol.WARN_SECOND_PERSON in helper.sent
    assert kb.would_have_pressed == ["Windows+L"]
    evs = _events(log_path)
    assert not any(e["event"] in ("would_hold_lock_call", "lock_held_call") for e in evs)


def test_app_pomodoro_updates_oled_and_logs_events(tmp_path):
    app, _kb, _helper, screen, now, log_path = _build_app(
        tmp_path,
        focus=FocusSettings(work_minutes=2, break_minutes=1),
    )
    app.handle(frame(0.0, [person()]))
    now[0] = 1.0
    app.start_focus(now=1.0)
    assert screen.snapshots[-1].focus_label == "FOCUS 2M"
    assert screen.snapshots[-1].focus_progress == pytest.approx(0.0)

    # Halfway through focus
    now[0] = 61.0
    app.handle(frame(61.0, [person()]))
    assert screen.snapshots[-1].focus_label == "FOCUS 1M"
    assert screen.snapshots[-1].focus_progress == pytest.approx(0.5)

    # Focus finishes -> transitions to break and sets transient FOCUS DONE caption
    now[0] = 121.0
    app.handle(frame(121.0, [person()]))
    assert screen.snapshots[-1].action == "FOCUS DONE"
    assert screen.snapshots[-1].focus_label == "BREAK 1M"

    # Break finishes -> idle and BREAK DONE caption
    now[0] = 181.0
    app.handle(frame(181.0, [person()]))
    assert screen.snapshots[-1].action == "BREAK DONE"
    assert screen.snapshots[-1].focus_label == ""
    assert screen.snapshots[-1].focus_progress is None

    kinds = [e["event"] for e in _events(log_path)]
    assert "focus_started" in kinds
    assert "focus_done" in kinds
    assert "focus_break_done" in kinds


def test_concurrent_call_and_focus_updates_serialize_display_publish(tmp_path):
    active = 0
    max_active = 0
    guard = threading.Lock()

    class SerialCheckDisplay:
        def publish(self, _snapshot):
            nonlocal active, max_active
            with guard:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.002)
            with guard:
                active -= 1

    settings = Settings(event_log=str(tmp_path / "events.jsonl"))
    app = DeskPresence(
        settings, PracticeKeyboard(), FakeHelper(), EventLog(settings.event_log),
        clock=lambda: 10.0, display=SerialCheckDisplay(),
    )
    app.handle(frame(0.0, [person()]))
    threads = [
        threading.Thread(target=lambda: [app.set_on_call(i % 2 == 0, now=10.0) for i in range(6)]),
        threading.Thread(target=lambda: [app.start_focus(5, now=10.0) for _ in range(4)]),
        threading.Thread(target=lambda: [app.handle(frame(i * 0.1, [person()])) for i in range(1, 6)]),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert max_active == 1


# --- OLED Eyes & Status display tests ---


def test_eyes_moods_and_priority_for_call_and_pomodoro():
    # Calm ON CALL
    on_call = choose(_watching(on_call=True), 10.0)
    assert (on_call.mood, on_call.caption, on_call.progress) == ("calm", "ON CALL", None)

    # Focused Pomodoro with progress strip
    focus = choose(_watching(focus_label="FOCUS 18M", focus_progress=0.28), 10.0)
    assert focus.mood == "focused" and focus.caption == "FOCUS 18M" and focus.progress == pytest.approx(0.28)

    # Happy Break with progress strip
    brk = choose(_watching(focus_label="BREAK 4M", focus_progress=0.2), 10.0)
    assert brk.mood == "happy" and brk.caption == "BREAK 4M" and brk.progress == pytest.approx(0.2)

    # Combined ON CALL + Pomodoro stays calm and shows progress strip
    both = choose(_watching(on_call=True, focus_label="FOCUS 18M", focus_progress=0.5), 10.0)
    assert both.mood == "calm" and both.caption == "ON CALL / FOCUS 18M" and both.progress == pytest.approx(0.5)

    # Transient actions render clearly
    assert choose(_watching(action="HELD: ON CALL", action_until=20.0), 10.0).caption == "CALL: LOCK HELD"
    assert choose(_watching(action="FOCUS DONE", action_until=20.0), 10.0).caption == "FOCUS DONE!"
    assert choose(_watching(action="BREAK DONE", action_until=20.0), 10.0).caption == "BREAK OVER"

    # Urgent alerts, lock countdowns, pause, and gesture hold bars NEVER get blocked!
    busy = dict(on_call=True, focus_label="FOCUS 18M", focus_progress=0.4)
    assert choose(_watching(second_person=True, **busy), 10.0).caption == "SOMEONE BEHIND YOU"
    assert choose(_watching(lock_seconds=1.5, **busy), 10.0).caption == "TEST LOCK IN 1.5S"
    assert choose(_watching(holding="lock", hold=0.6, **busy), 10.0).caption == "HOLD TO LOCK"
    assert choose(_watching(holding="lock", hold=0.6, **busy), 10.0).progress == pytest.approx(0.6)
    assert choose(_watching(pause_until=130.0, **busy), 10.0).caption == "PAUSED 2 MIN"
    assert choose(_watching(face_result="FACE REFUSED", face_until=20.0, **busy), 10.0).caption == "FACE REFUSED"


def test_oled_screens_and_eyes_render_cleanly_without_truncation():
    samples = [
        _watching(on_call=True),
        _watching(focus_label="FOCUS 25M", focus_progress=0.0),
        _watching(focus_label="FOCUS 240M", focus_progress=0.5),
        _watching(focus_label="BREAK 120M", focus_progress=1.0),
        _watching(on_call=True, focus_label="FOCUS 240M", focus_progress=0.75),
        _watching(on_call=True, focus_label="BREAK 120M", focus_progress=0.25),
        _watching(focus_label="FOCUS 10M", focus_progress=float("nan")),
    ]
    eyes = EyeAnimator()
    for s in samples:
        # Status screen fits without truncation or bottom-row overflow
        view = layout(s, 10.0)
        assert text_width(view.message) <= 120, view.message
        status_img = render(s, 10.0)
        assert status_img.size == (128, 64) and status_img.mode == "1"
        assert status_img.crop((0, 63, 128, 64)).getbbox() is None
        # Eyes screen renders cleanly without crashing (even for NaN progress)
        eyes_img = eyes.render(s, 10.0)
        assert eyes_img.size == (128, 64) and eyes_img.mode == "1"
        assert eyes_img.getbbox() is not None
    # Verify non-finite progress in draw() is ignored safely
    assert draw(Look("focused", caption="FOCUS 10M", progress=float("inf")), 0.0, 0.0).size == (128, 64)
    # Status screen priority check
    assert lines(_watching(on_call=True, focus_label="FOCUS 18M"), 10.0)[4] == "ON CALL / FOCUS 18M"
    assert lines(_watching(on_call=True, second_person=True), 10.0)[4] == "SECOND PERSON IN VIEW"
    assert lines(_watching(on_call=True, lock_seconds=2.0), 10.0)[4] == "WOULD LOCK IN 2.0S"
