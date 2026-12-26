"""Tests for the modular `buddy_helper` package and `desk_helper` facade."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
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


def test_status_empty_and_disconnected_without_mutating(tmp_path, monkeypatch, capsys):
    log_path = tmp_path / "helper.log"
    monkeypatch.setattr(desk_helper, "log_file", lambda: log_path)
    monkeypatch.setattr(desk_helper, "helper_is_running", lambda: False)
    monkeypatch.setattr(desk_helper, "find_pi_port", lambda: None)
    monkeypatch.setattr(desk_helper, "call_in_progress", lambda: False)
    monkeypatch.setattr(desk_helper, "_sound_style", None)
    monkeypatch.delenv(audio.SOUND_STYLE_ENV, raising=False)

    assert desk_helper.main(["--status"]) == 0
    out = capsys.readouterr().out
    assert "Camera Buddy PC helper status" in out
    assert "Background helper: not running" in out
    assert "Sound style: marimba" in out
    if sys.platform == "win32":
        assert "Audio cues: enabled" in out
    else:
        assert "Audio cues: unavailable on this OS" in out
    assert "Camera Buddy USB: not connected (waiting for USB data link)" in out
    assert "Latest habits: none yet" in out
    assert "Scorecard (7d): no log yet" in out
    assert not log_path.exists()
    assert not (tmp_path / "habits.json").exists()
    assert not (tmp_path / "history.jsonl").exists()


def test_status_populated_and_does_not_mutate_sound_style(tmp_path, monkeypatch, capsys):
    log_path = tmp_path / "helper.log"
    log_path.write_text("Helper started\n", encoding="utf-8")
    habits_path = tmp_path / "habits.json"
    habits_path.write_text(
        json.dumps({
            "2026-12-21": {"desk_minutes": 90, "breaks": 1, "upright": None, "longest_minutes": 40},
            "2026-12-22": {"desk_minutes": 192, "breaks": 4, "upright": 82, "longest_minutes": 52},
            "_summary_shown": "2026-12-22",
        }),
        encoding="utf-8",
    )
    now = time.time()
    history_path = tmp_path / "history.jsonl"
    history_path.write_text(
        "\n".join([
            json.dumps({"at": now - 600, "kind": "lock", "wrong": False, "input_age": 12.0}),
            json.dumps({"at": now - 300, "kind": "lock", "wrong": True, "input_age": 1.0}),
            json.dumps({"at": now - 120, "kind": "spell", "locked": False, "nobody": 45.0}),
        ]) + "\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(desk_helper, "log_file", lambda: log_path)
    monkeypatch.setattr(desk_helper, "helper_is_running", lambda: True)
    monkeypatch.setattr(desk_helper, "find_pi_port", lambda: "COM7")
    monkeypatch.setattr(desk_helper, "call_in_progress", lambda: True)
    monkeypatch.setattr(desk_helper, "_sound_style", None)
    monkeypatch.setattr(audio, "_sound_style", None)
    monkeypatch.setenv(audio.SOUND_STYLE_ENV, "chime")

    assert desk_helper.main(["--status"]) == 0
    out = capsys.readouterr().out
    assert "Background helper: running" in out
    assert "Sound style: chime" in out
    if sys.platform == "win32":
        assert "routine cues quiet on call" in out
    assert "Camera Buddy USB: COM7" in out
    assert "Latest habits: 2026-12-22 (3h 12m at desk, 4 breaks, longest 52m, 82% upright)" in out
    assert "Wrong locks 1 of 2 (50%)" in out
    assert "Missed breaks 1 of 2 (50%)" in out
    assert "Ready for real locking: not yet" in out

    # Passing --sound-style with --status previews without mutating module state.
    assert desk_helper.main(["--status", "--sound-style", "soft"]) == 0
    out2 = capsys.readouterr().out
    assert "Sound style: soft" in out2
    assert desk_helper._sound_style is None
    assert audio._sound_style is None


def test_status_handles_missing_pyserial_empty_log_and_facade_cli(tmp_path, monkeypatch, capsys):
    log_path = tmp_path / "helper.log"
    log_path.write_text("", encoding="utf-8")

    def raise_import_error():
        raise ImportError("No module named 'serial'")

    monkeypatch.setattr(desk_helper, "log_file", lambda: log_path)
    monkeypatch.setattr(desk_helper, "helper_is_running", lambda: False)
    monkeypatch.setattr(desk_helper, "find_pi_port", raise_import_error)
    monkeypatch.setattr(desk_helper, "call_in_progress", lambda: False)

    assert desk_helper.main(["--status"]) == 0
    out = capsys.readouterr().out
    assert "not connected (waiting for USB data link; pyserial not installed)" in out
    assert "Scorecard (7d): no history entries yet (last 7 days)" in out

    # Verify CLI dispatch through `python desk_helper.py --status` with an isolated signal name.
    env = dict(
        os.environ,
        DESK_HELPER_SIGNAL=f"Local\\DeskPresenceStatusTest{os.getpid()}",
        LOCALAPPDATA=str(tmp_path),
    )
    proc = subprocess.run(
        [sys.executable, str(PC_HELPER / "desk_helper.py"), "--status"],
        cwd=PC_HELPER,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0
    assert "Camera Buddy PC helper status" in proc.stdout
    assert "Background helper: not running" in proc.stdout
    assert not (PC_HELPER / "helper.log").exists()
