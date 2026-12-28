"""Unit & integration tests for the 11-screen modular OLED pack and gesture carousel."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from desk_presence import config, display, gestures, oled_screens
from desk_presence.app import DeskPresence
from desk_presence.config import GestureSettings, Settings
from desk_presence.display import DisplaySettings, RecentCard, Snapshot
from desk_presence.events import EventLog
from desk_presence.hands import Hand
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.oled_screens import ALL_SCREENS, ScreenCard, ScreenData, render_screen, sample_data
from desk_presence.pose import Frame
from test_gestures import body, frames
from test_parts import FakeHelper


def test_all_screens_render_non_blank_128x64_across_times():
    assert len(ALL_SCREENS) == 11
    for kind in ALL_SCREENS:
        data = sample_data(kind)
        for t in (0.0, 1.5, 5.2):
            img = render_screen(kind, data, now=t)
            assert img.mode == "1"
            assert img.size == (128, 64)
            assert img.getbbox() is not None, f"{kind} rendered blank at t={t}"


def test_screen_card_dispatch_and_recent_card():
    card = ScreenCard("pomodoro", sample_data("pomodoro"))
    img = display.render_card(card, 1.0)
    assert img.mode == "1" and img.size == (128, 64) and img.getbbox() is not None

    # Disconnected PC vitals renders link-wait fallback cleanly.
    wait_img = render_screen("pc_vitals", ScreenData(pc_connected=False), now=0.0)
    assert wait_img.getbbox() is not None

    # Eye-rest breathing variant renders cleanly.
    rest_img = render_screen("breathe", ScreenData(breathe_is_eye_rest=True, eye_rest_remaining_s=12), now=2.0)
    assert rest_img.getbbox() is not None

    # Unknown kind falls back to clock cleanly.
    fallback = render_screen("nonexistent_screen", None, now=0.0)
    assert fallback.size == (128, 64) and fallback.getbbox() is not None


def test_screens_tolerate_bad_edge_inputs():
    bad = ScreenData(
        date_label="",
        hour=999,
        minute=-5,
        stretch_minutes=-10,
        stretch_limit_minutes=0,
        focus_remaining_seconds=-3,
        focus_total_seconds=0,
        week_minutes=(float("nan"), float("inf"), -20.0),
        week_upright_pct=None,
        posture_tilt_deg=float("nan"),
        posture_height_pct=float("inf"),
        lux=float("nan"),
        colour_temp_k=float("inf"),
        blinks_per_min=float("nan"),
        hand_fps=float("inf"),
        hand_score=float("nan"),
        pi_cpu_pct=float("nan"),
        pi_temp_c=float("inf"),
        pc_connected=True,
        pc_cpu_pct=float("nan"),
        pc_gpu_pct=float("inf"),
        media_track="",
        media_volume=-10,
    )
    for kind in ALL_SCREENS:
        img = render_screen(kind, bad, now=float("nan"))
        assert img.size == (128, 64) and img.getbbox() is not None


def test_oled_screens_ast_and_import_hygiene():
    path = Path(__file__).resolve().parents[1] / "desk_presence" / "oled_screens.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 11))
    forbidden_net = {"urllib", "http", "socket", "requests", "ftplib", "smtplib", "ssl", "aiohttp", "httpx"}
    top_gui = {"PIL", "luma"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden_net
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in forbidden_net
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in top_gui
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in top_gui


def test_thumbs_down_gesture_cycles_screens_and_auto_returns(tmp_path):
    assert "thumbs_down" in gestures.SIGN_POSES
    assert GestureSettings().thumbs_down is True

    class FakeHands:
        def __init__(self):
            self.now = []
            self.running = True
            self.starts = 1
            self.why_not = ""

        def show(self, image, now=None, person=None):
            pass

        def hands(self, now=None):
            return self.now

        def stop(self):
            pass

    settings = Settings(event_log=str(tmp_path / "events.jsonl"))
    helper = FakeHelper()
    helper.pc_locked = False
    tracker = FakeHands()
    app = DeskPresence(
        settings, PracticeKeyboard(), helper, EventLog(settings.event_log),
        clock=lambda: 0.0, hands=tracker,
    )
    for f in frames([body()], 0.0, 0.5):
        app.handle(f)

    first = app.cycle_screen(10.0, seconds=5.0)
    second = app.cycle_screen(11.0, seconds=5.0)
    assert first == ALL_SCREENS[0]
    assert second == ALL_SCREENS[1]
    card, _start, until = app._card
    assert isinstance(card, ScreenCard) and card.kind == ALL_SCREENS[1]
    assert until == pytest.approx(16.0)
    assert display.card_showing(Snapshot(phase="watching", card=card, card_until=until), 15.0)
    assert not display.card_showing(Snapshot(phase="watching", card=card, card_until=until), 16.5)

    # Trigger via held thumbs_down hand sign
    app._screen_index = 0
    tracker.now = [Hand(0.75, 0.35, 0.75, 0.40, 0.08, "thumbs_down", 0.9)]
    for f in frames([body()], 20.0, 1.0):
        app.handle(f)
    card_after, _, _ = app._card
    assert isinstance(card_after, ScreenCard) and card_after.kind == ALL_SCREENS[0]


def test_oled_showcase_runs_with_fake_backend(capsys):
    shown = []
    closed = []

    class FakeDevice:
        def __init__(self, _settings):
            pass

        def show(self, img):
            shown.append(img.size)

        def close(self, clear=True):
            closed.append(clear)

    t = [0.0]

    def fake_sleep(dt):
        t[0] += dt

    rc = display.oled_showcase(
        DisplaySettings(enabled=True),
        screens=["clock", "hud", "recent"],
        seconds_per_screen=0.25,
        loops=1,
        fps=10,
        backend=FakeDevice,
        sleep=fake_sleep,
        clock=lambda: t[0],
    )
    assert rc == 0
    assert closed == [True]
    assert shown and all(sz == (128, 64) for sz in shown)
    out = capsys.readouterr().out
    assert "clock" in out and "hud" in out and "recent" in out


def test_build_screen_data_live_telemetry_and_pc_vitals(tmp_path, monkeypatch):
    import json
    from datetime import datetime

    from desk_presence import linux_runtime
    from desk_presence.habits import HabitTracker
    from desk_presence.presence import Observation, State

    samples = iter([37.5, 48.0])

    class FakeCpuSampler:
        def sample(self):
            return next(samples)

    temp_calls = [0]

    def fake_temp():
        temp_calls[0] += 1
        return 58.2

    monkeypatch.setattr(linux_runtime, "CpuPercentSampler", FakeCpuSampler, raising=False)
    monkeypatch.setattr(linux_runtime, "read_cpu_temp_c", fake_temp)

    settings = Settings(event_log=str(tmp_path / "events.jsonl"))
    settings.habits.folder = str(tmp_path / "habits")
    (tmp_path / "habits").mkdir()
    (tmp_path / "habits" / "2026-12-20.json").write_text(json.dumps({
        "desk_seconds": 3600, "upright_seconds": 90, "slouched_seconds": 10,
    }))
    habits = HabitTracker(settings.habits, wall=lambda: datetime(2026, 12, 21, 12, 0))
    for i in range(1, 121):
        habits.update(State.SEATED, float(i))
    habits.last_height_pct = 86.5
    habits.last_tilt_deg = 7.2
    habits.posture = "upright"

    helper = FakeHelper()
    helper.status = "UNLOCKED"
    helper.pc_vitals = (42, 68, 73, 61)
    app = DeskPresence(
        settings, PracticeKeyboard(), helper, EventLog(settings.event_log),
        clock=lambda: 120.0, habits=habits,
    )
    obs = Observation(State.SEATED, 120.0)
    f = Frame(120.0, [], image=None, lux=180.0, colour_temperature=4200.0)
    app.handle_lighting(f, obs)
    app.wellness_monitor.screen_stare_seconds = 300.0
    monkeypatch.setattr(app.wellness_monitor, "blinks_per_minute", lambda _now: 14.5)

    data = app._build_screen_data(120.0)
    assert data.week_minutes[6] == pytest.approx(60.0)
    assert data.week_minutes[0] == pytest.approx(2.0, abs=0.05)
    assert data.week_upright_pct == 90
    assert data.streak_days == 2
    assert data.posture_height_pct == pytest.approx(86.5)
    assert data.posture_tilt_deg == pytest.approx(7.2)
    assert data.lux == pytest.approx(180.0)
    assert data.colour_temp_k == pytest.approx(4200.0)
    assert data.blinks_per_min == pytest.approx(14.5)
    assert data.eye_rest_in_min == 15
    assert data.pi_cpu_pct == pytest.approx(37.5)
    assert data.pi_temp_c == pytest.approx(58.2)
    assert data.pi_throttled is False
    assert data.pc_connected is True
    assert data.pc_cpu_pct == pytest.approx(42.0)
    assert data.pc_ram_pct == pytest.approx(68.0)
    assert data.pc_gpu_pct == pytest.approx(73.0)
    assert data.pc_temp_c == pytest.approx(61.0)
    assert data.pet_level == 3
    assert data.pet_posture == 90
    assert 0 <= data.pet_focus <= 100
    assert 0 <= data.pet_breaks <= 100
    assert temp_calls[0] == 1

    # Cache holds within 2.0s and refreshes at >= 2.0s.
    helper.pc_vitals = (50, 70, None, None)
    cached = app._build_screen_data(121.0)
    assert cached.pi_cpu_pct == pytest.approx(37.5)
    assert temp_calls[0] == 1
    assert cached.pc_gpu_pct == 0.0
    assert cached.pc_temp_c == 0.0

    refreshed = app._build_screen_data(122.5)
    assert refreshed.pi_cpu_pct == pytest.approx(48.0)
    assert temp_calls[0] == 2


def test_eye_rest_due_shows_contextual_breathe_card(tmp_path, monkeypatch):
    from desk_presence.presence import Observation, State
    from desk_presence.wellness import WellnessDecision

    class FakeExpressions:
        running = True
        active = True
        starts = 1
        why_not = ""

        def show(self, image, box, now):
            pass

        def reading(self, now):
            return None

        def stop(self):
            pass

    settings = Settings(event_log=str(tmp_path / "events.jsonl"))
    helper = FakeHelper()
    app = DeskPresence(
        settings, PracticeKeyboard(), helper, EventLog(settings.event_log),
        clock=lambda: 50.0, expressions=FakeExpressions(),
    )
    monkeypatch.setattr(
        app.wellness_monitor,
        "step",
        lambda *a, **kw: (False, [WellnessDecision("eye_rest_due", {"stare_minutes": 20.0})]),
    )
    obs = Observation(State.SEATED, 50.0)
    app.handle_expressions(Frame(50.0, [body()], None), obs, paused=False, pc_locked=False)

    action, _ = app._display_action
    assert action == "REST EYES 20S"
    card, start, until = app._card
    assert isinstance(card, ScreenCard)
    assert card.kind == "breathe"
    assert card.data is not None
    assert card.data.breathe_is_eye_rest is True
    assert card.data.eye_rest_remaining_s == 20
    assert start == pytest.approx(50.0)
    assert until == pytest.approx(70.0)
    events = (tmp_path / "events.jsonl").read_text(encoding="utf-8")
    assert "eye_rest_due" in events
