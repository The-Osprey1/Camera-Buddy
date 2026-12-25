"""Tests for the modular `buddy_helper` package and `desk_helper` facade."""

from __future__ import annotations

import json
import sys
from pathlib import Path

PC_HELPER = Path(__file__).resolve().parents[1]
PI_DIR = Path(__file__).resolve().parents[2] / "pi"
if str(PC_HELPER) not in sys.path:
    sys.path.insert(0, str(PC_HELPER))
if str(PI_DIR) not in sys.path:
    sys.path.insert(0, str(PI_DIR))

import desk_helper  # noqa: E402
from buddy_helper import audio, cli, helper, hooks, protocol, records, ui, win32  # noqa: E402
from desk_presence import protocol as pi_protocol  # noqa: E402


def test_buddy_helper_submodules_and_protocol_parity():
    assert set(protocol.FROM_PI) | set(protocol.CAMERA) == pi_protocol.FROM_PI
    assert set(protocol.CAMERA) == set(pi_protocol.CAMERA.values())
    assert protocol.TO_PI == pi_protocol.FROM_PC
    assert protocol.MAX_LINE == pi_protocol.MAX_LINE
    assert protocol.FOCUS_MIN_MINUTES == pi_protocol.FOCUS_MIN_MINUTES
    assert protocol.FOCUS_MAX_MINUTES == pi_protocol.FOCUS_MAX_MINUTES
    assert all(
        hasattr(desk_helper, sym)
        for sym in ("Helper", "CallMonitor", "CameraLog", "SoundPlayer", "ScreenDimmer", "main")
    )
    # Confirm submodule references are wired cleanly through facade
    assert desk_helper.Helper is helper.Helper
    assert desk_helper.CallMonitor is win32.CallMonitor
    assert desk_helper.CameraLog is records.CameraLog
    assert desk_helper.SoundPlayer is audio.SoundPlayer
    assert desk_helper.ScreenDimmer is ui.ScreenDimmer
    assert desk_helper.main is cli.main
    assert callable(hooks.get_hook)


def test_atomic_habits_write_creates_parent_and_cleans_tmp(tmp_path):
    target = tmp_path / "nested" / "habits.json"
    assert records._write_habits(target, {"2026-12-24": {"desk_minutes": 120}}, "2026-12-24") is True
    assert not target.with_name(target.name + ".tmp").exists()
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["2026-12-24"]["desk_minutes"] == 120
    assert data["_summary_shown"] == "2026-12-24"
