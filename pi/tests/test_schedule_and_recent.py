"""Tests for quiet-hours scheduling, recent-events OLED card, posture wiring, and posture-calibrate CLI."""

from __future__ import annotations

import ast
import sys
import time
import types
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from desk_presence import __main__ as cli_main
from desk_presence import config, display, events, protocol
from desk_presence.app import DeskPresence
from desk_presence.display import RecentCard, Snapshot, card_showing, render_card, render_recent_card
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.pose import Frame
from desk_presence.presence import State
from desk_presence.schedule import QuietSchedule, parse_hhmm
from helpers import person

PI_DIR = Path(__file__).resolve().parents[1] / "desk_presence"


class _FakeHelper:
    def __init__(self, status=protocol.UNLOCKED):
        self.status = status
        self.sent: list[str] = []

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


class _FakeDisplay:
    def __init__(self):
        self.published: list[Snapshot] = []
        self.contrasts: list[int] = []

    def publish(self, snapshot: Snapshot) -> None:
        self.published.append(snapshot)

    def set_contrast(self, level: int) -> None:
        self.contrasts.append(level)


class _FakeHands:
    starts = 1
    running = True
    why_not = ""

    def __init__(self):
        self.calls = 0

    def show(self, image, person=None):
        self.calls += 1

    def reading(self):
        return None


class _FakeExpressions:
    starts = 1
    running = True
    active = True
    why_not = ""

    def __init__(self):
        self.calls = 0

    def show(self, image, box, now):
        self.calls += 1

    def reading(self, now):
        return None


class _FakeObjects:
    starts = 1
    running = True
    active = True
    why_not = ""

    def __init__(self):
        self.calls = 0

    def show(self, image):
        self.calls += 1

    def latest(self):
        return 0, []


class _FakeCards:
    def __init__(self):
        self.calls = 0

    def scan(self, image, now):
        self.calls += 1
        return None

    def reset(self):
        pass


class _FakeHabits:
    def __init__(self, when: datetime | None, notices: list[str] | None = None, *, tier: int = 0):
        self.when = when
        self.notices = list(notices or [])
        self.posture_tier = tier
        self.posture = "slouched" if tier > 0 else "upright"
        self.today = None
        self.last_paused: bool | None = None

    @property
    def posture_warning(self) -> bool:
        return self.posture_tier == 1

    def now_local(self, t: float) -> datetime | None:
        return self.when

    def update(self, state, t, person=None, paused=False):
        self.last_paused = paused
        out = list(self.notices)
        self.notices.clear()
        return out

    def stretch_minutes(self, t: float) -> int:
        return 55

    def yesterday(self):
        return None


# ---- parse_hhmm & QuietSchedule ----


@pytest.mark.parametrize("raw, expected", [
    ("00:00", 0),
    ("00:01", 1),
    ("07:30", 450),
    ("12:00", 720),
    ("23:59", 1439),
])
def test_parse_hhmm_valid(raw, expected):
    assert parse_hhmm(raw) == expected


@pytest.mark.parametrize("raw", [
    "24:00", "12:60", "7:00", "07:5", "07:00:00", " 07:00", "07:00 ", "ab:cd", "", 700, None,
])
def test_parse_hhmm_invalid(raw):
    with pytest.raises(ValueError):
        parse_hhmm(raw)


def test_quiet_schedule_overnight_same_day_and_disabled():
    off = QuietSchedule(config.ScheduleSettings(enabled=False, quiet_start="23:00", quiet_end="07:00"))
    assert off.is_quiet(datetime(2026, 12, 26, 23, 30)) is False

    equal = QuietSchedule(config.ScheduleSettings(enabled=True, quiet_start="23:00", quiet_end="23:00"))
    assert equal.is_quiet(datetime(2026, 12, 26, 23, 0)) is False

    overnight = QuietSchedule(config.ScheduleSettings(enabled=True, quiet_start="23:00", quiet_end="07:00"))
    assert overnight.is_quiet(None) is False
    assert overnight.is_quiet(datetime(2026, 12, 26, 22, 59)) is False
    assert overnight.is_quiet(datetime(2026, 12, 26, 23, 0)) is True
    assert overnight.is_quiet(datetime(2026, 12, 27, 2, 15)) is True
    assert overnight.is_quiet(datetime(2026, 12, 27, 6, 59)) is True
    assert overnight.is_quiet(datetime(2026, 12, 27, 7, 0)) is False
    struct_quiet = time.struct_time((2026, 12, 27, 1, 30, 0, 0, 0, -1))
    struct_awake = time.struct_time((2026, 12, 27, 8, 30, 0, 0, 0, -1))
    assert overnight.is_quiet(struct_quiet) is True
    assert overnight.is_quiet(struct_awake) is False

    same_day = QuietSchedule(config.ScheduleSettings(enabled=True, quiet_start="12:00", quiet_end="13:00"))
    assert same_day.is_quiet(datetime(2026, 12, 26, 11, 59)) is False
    assert same_day.is_quiet(datetime(2026, 12, 26, 12, 0)) is True
    assert same_day.is_quiet(datetime(2026, 12, 26, 12, 59)) is True
    assert same_day.is_quiet(datetime(2026, 12, 26, 13, 0)) is False


# ---- Config validation & backward compatibility ----


def test_schedule_config_backward_compat_and_example(tmp_path):
    legacy = tmp_path / "legacy.toml"
    legacy.write_text("practice_mode = true\n", encoding="utf-8")
    loaded = config.load(legacy)
    assert loaded.schedule.enabled is False
    assert loaded.schedule.quiet_start == "23:00"
    assert loaded.schedule.quiet_end == "07:00"
    assert loaded.schedule.oled_contrast == 4

    example = config.load(Path(__file__).resolve().parents[1] / "config.example.toml")
    assert example.schedule == config.ScheduleSettings()


@pytest.mark.parametrize("toml_text", [
    '[schedule]\nenabled = true\nquiet_start = "25:00"\n',
    '[schedule]\nenabled = true\nquiet_end = "7:00"\n',
    '[schedule]\nenabled = true\noled_contrast = -1\n',
    '[schedule]\nenabled = true\noled_contrast = 256\n',
    '[schedule]\nenabled = true\noled_contrast = true\n',
    '[schedule]\nenabled = "yes"\n',
])
def test_schedule_config_rejects_invalid_values(tmp_path, toml_text):
    path = tmp_path / "bad.toml"
    path.write_text(toml_text, encoding="utf-8")
    with pytest.raises(ValueError):
        config.load(path)


# ---- RecentCard rendering & auto-return ----


def test_recent_card_render_and_auto_return():
    empty = RecentCard(title="RECENT", items=())
    img_empty = render_recent_card(empty, 0.0)
    assert img_empty.size == (128, 64)
    assert img_empty.mode == "1"
    assert any(img_empty.tobytes())

    items = tuple((f"10:0{i}", f"EVENT {i}") for i in range(6))
    card = RecentCard(title="RECENT", items=items)
    img_a = render_recent_card(card, 0.0)
    img_b = render_card(card, 0.0)
    assert img_a.size == (128, 64)
    assert img_a.tobytes() == img_b.tobytes()
    assert img_a.tobytes() != img_empty.tobytes()

    snap = Snapshot(phase="watching", frame_time=10.0, state=State.SEATED, card=card, card_until=20.0)
    assert card_showing(snap, 10.0) is True
    assert card_showing(snap, 19.9) is True
    assert card_showing(snap, 20.0) is False
    assert card_showing(Snapshot(phase="watching", card=card, card_until=20.0, lock_seconds=2.0), 12.0) is False
    assert card_showing(Snapshot(phase="watching", card=card, card_until=20.0, second_person=True), 12.0) is False
    assert card_showing(Snapshot(phase="watching", card=card, card_until=20.0, instruction="WAIT"), 12.0) is False


# ---- App quiet-hours gating, recent events, posture wiring ----


def test_app_quiet_hours_skips_cpu_vision_dims_oled_and_suppresses_nudges(tmp_path):
    settings = config.Settings(
        event_log=str(tmp_path / "events.jsonl"),
        schedule=config.ScheduleSettings(enabled=True, quiet_start="23:00", quiet_end="07:00", oled_contrast=5),
        cards=config.CardSettings(enabled=True),
        expressions=config.ExpressionSettings(enabled=True),
        objects=config.ObjectSettings(enabled=True),
        habits=config.HabitSettings(enabled=True, folder=str(tmp_path / "habits")),
    )
    hands = _FakeHands()
    expr = _FakeExpressions()
    objs = _FakeObjects()
    cards = _FakeCards()
    disp = _FakeDisplay()
    habits = _FakeHabits(datetime(2026, 12, 26, 23, 30), notices=["break_due", "posture_nudge"], tier=3)
    app = DeskPresence(
        settings, PracticeKeyboard(), _FakeHelper(), events.EventLog(settings.event_log),
        display=disp, hands=hands, expressions=expr, objects=objs, card_scanner=cards, habits=habits,
    )
    dummy = np.zeros((32, 32, 3), dtype=np.uint8)
    app.handle(Frame(10.0, [person()], 100.0, dummy))

    assert disp.published[-1].quiet_hours is True
    assert disp.contrasts[-1] == 5
    assert hands.calls == 0
    assert expr.calls == 0
    assert objs.calls == 0
    assert cards.calls == 0
    assert habits.last_paused is True
    assert app.recent_card().items == ()
    assert app.wants_images is False

    # Outside quiet hours, CPU vision resumes and quiet_hours clears.
    habits.when = datetime(2026, 12, 27, 14, 0)
    app.handle(Frame(12.0, [person()], 100.0, dummy))
    assert disp.published[-1].quiet_hours is False
    assert hands.calls > 0
    assert expr.calls > 0
    assert cards.calls > 0
    assert app.wants_images is True


def test_app_recent_events_ring_buffer_and_posture_tiers(tmp_path):
    settings = config.Settings(
        practice_mode=False,
        event_log=str(tmp_path / "events.jsonl"),
        habits=config.HabitSettings(enabled=True, folder=str(tmp_path / "habits")),
    )
    disp = _FakeDisplay()
    habits = _FakeHabits(datetime(2026, 12, 26, 15, 42), tier=1)
    app = DeskPresence(
        settings, PracticeKeyboard(), _FakeHelper(), events.EventLog(settings.event_log),
        display=disp, habits=habits,
    )

    # Tier 1 quiet warning appears on Snapshot without firing an urgent action.
    app.handle(Frame(10.0, [person()], 100.0))
    assert disp.published[-1].posture_warning is True

    # Tier 2 nudge emits "SIT UP" and records "SIT UP".
    habits.posture_tier = 2
    habits.notices = ["posture_nudge"]
    app.handle(Frame(12.0, [person()], 100.0))
    assert disp.published[-1].posture_warning is False
    assert app._display_action[0] == "SIT UP"
    assert app.recent_card().items[0] == ("15:42", "SIT UP")

    # Tier 3 nudge emits "SIT UP URGENT" and records "SIT UP".
    habits.posture_tier = 3
    habits.notices = ["posture_nudge"]
    app.handle(Frame(14.0, [person()], 100.0))
    assert app._display_action[0] == "SIT UP URGENT"

    # Ring buffer records user-facing moments, capped at maxlen=8, card shows newest 4.
    app.press_lock("test", 15.0, False, face_unlock=False)
    app.settings.practice_mode = True
    app.press_lock("practice", 16.0, False, face_unlock=False)
    app._record_recent("UNLOCKED", 17.0)
    app._record_recent("2ND PERSON", 18.0)
    app._record_recent("BREAK DUE", 19.0)
    app._record_recent("FOCUS DONE", 20.0)
    app._record_recent("WAVE", 21.0)
    assert len(app._recent_events) == 8
    card = app.recent_card()
    assert [label for _, label in card.items] == ["WAVE", "FOCUS DONE", "BREAK DUE", "2ND PERSON"]

    app.show_recent_card(30.0)
    shown, start, until = app.ui.get_card()
    assert isinstance(shown, RecentCard)
    assert start == 30.0
    assert until == 40.0


def test_posture_calibrate_cli_dispatch(monkeypatch):
    called: dict = {}

    class _FakeCamera:
        def __init__(self, model, **kwargs):
            called["model"] = model
            called["kwargs"] = kwargs

    fake_cam_mod = types.ModuleType("desk_presence.camera")
    fake_cam_mod.PoseCamera = _FakeCamera
    monkeypatch.setitem(sys.modules, "desk_presence.camera", fake_cam_mod)

    from desk_presence import habits as habits_mod

    def fake_calibrate(habit_settings, camera, *, min_score=0.3, **kwargs):
        called["habit_settings"] = habit_settings
        called["camera"] = camera
        called["min_score"] = min_score
        return 0

    monkeypatch.setattr(habits_mod, "run_posture_calibration", fake_calibrate, raising=False)
    settings = config.Settings()
    with pytest.raises(SystemExit) as exc:
        cli_main.run_camera(settings, "posture-calibrate", _FakeDisplay())
    assert exc.value.code == 0
    assert isinstance(called["camera"], _FakeCamera)
    assert called["habit_settings"] is settings.habits
    assert called["min_score"] == settings.presence.min_keypoint_score


# ---- Static offline & AST audit ----


def test_schedule_and_display_static_audit():
    forbidden = {"socket", "ssl", "http", "urllib", "requests", "ftplib", "smtplib"}
    for name in ("schedule.py", "display.py"):
        src = (PI_DIR / name).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=name, feature_version=(3, 11))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden, f"{name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden, f"{name} imports {node.module}"
        if name == "display.py":
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert alias.name.split(".")[0] not in {"PIL", "luma"}
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert node.module.split(".")[0] not in {"PIL", "luma"}
