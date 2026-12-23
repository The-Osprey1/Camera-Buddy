"""Tests for USB HID Consumer Control media keys and practice-first auto-pause on leave."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import time
from pathlib import Path

import pytest

from desk_presence import config, protocol
from desk_presence.app import DeskPresence
from desk_presence.events import EventLog
from desk_presence.keyboard import KEY_L, LEFT_GUI, PracticeKeyboard, UsbKeyboard
from desk_presence.media_hid import (
    CONSUMER_REPORT_DESC,
    MAX_USAGE,
    NO_USAGE,
    RELEASE,
    USAGE_BRIGHTNESS_DOWN,
    USAGE_BRIGHTNESS_UP,
    USAGE_MUTE,
    USAGE_NEXT_TRACK,
    USAGE_PLAY_PAUSE,
    USAGE_PREV_TRACK,
    USAGE_STOP,
    USAGE_VOLUME_DOWN,
    USAGE_VOLUME_UP,
    USAGES,
    MediaHid,
    PracticeMediaHid,
    report,
)
from helpers import frame, person
from test_gestures import body, frames
from test_parts import FakeHelper

PI_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PI_DIR.parent
USB_GADGET_SH = PI_DIR / "setup" / "usb-gadget.sh"
UDEV_RULES = PI_DIR / "setup" / "99-desk-presence.rules"
MEDIA_HID_PY = PI_DIR / "desk_presence" / "media_hid.py"


def _parse_hid_descriptor(raw: bytes) -> list[tuple[str, int]]:
    """Decode USB HID 1.11 short items to verify Consumer Control descriptor compliance."""
    names = {
        (0, 8): "input",
        (0, 9): "output",
        (0, 10): "collection",
        (0, 11): "feature",
        (0, 12): "end_collection",
        (1, 0): "usage_page",
        (1, 1): "logical_min",
        (1, 2): "logical_max",
        (1, 7): "report_size",
        (1, 8): "report_id",
        (1, 9): "report_count",
        (2, 0): "usage",
        (2, 1): "usage_min",
        (2, 2): "usage_max",
    }
    signed_items = {"logical_min", "logical_max"}
    size_map = {0: 0, 1: 1, 2: 2, 3: 4}
    out: list[tuple[str, int]] = []
    i = 0
    while i < len(raw):
        prefix = raw[i]
        assert prefix != 0xFE, "unexpected long HID item"
        size = size_map[prefix & 0x03]
        item_type = (prefix >> 2) & 0x03
        tag = (prefix >> 4) & 0x0F
        data = raw[i + 1 : i + 1 + size]
        assert len(data) == size
        name = names.get((item_type, tag), f"t{item_type}_tag{tag}")
        val = int.from_bytes(data, "little", signed=name in signed_items) if size else 0
        out.append((name, val))
        i += 1 + size
    return out


# --- Report encoding & HID descriptor compliance ---


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        (NO_USAGE, b"\x00\x00"),
        (USAGE_PLAY_PAUSE, b"\xcd\x00"),
        (USAGE_NEXT_TRACK, b"\xb5\x00"),
        (USAGE_PREV_TRACK, b"\xb6\x00"),
        (USAGE_STOP, b"\xb7\x00"),
        (USAGE_VOLUME_UP, b"\xe9\x00"),
        (USAGE_VOLUME_DOWN, b"\xea\x00"),
        (USAGE_MUTE, b"\xe2\x00"),
        (USAGE_BRIGHTNESS_UP, b"\x6f\x00"),
        (USAGE_BRIGHTNESS_DOWN, b"\x70\x00"),
        (MAX_USAGE, b"\xff\x03"),
    ],
)
def test_report_encodes_16bit_little_endian_consumer_usages(usage, expected):
    assert report(usage) == expected
    assert len(report(usage)) == 2


@pytest.mark.parametrize("bad", [-1, MAX_USAGE + 1, 0xFFFF, True, False, 1.5, "0xCD", None])
def test_report_rejects_invalid_usages(bad):
    with pytest.raises(ValueError):
        report(bad)


def test_consumer_descriptor_is_valid_and_matches_usb_gadget_script():
    items = _parse_hid_descriptor(CONSUMER_REPORT_DESC)
    assert items == [
        ("usage_page", 0x0C),
        ("usage", 0x01),
        ("collection", 0x01),
        ("logical_min", 0),
        ("logical_max", 0x03FF),
        ("usage_min", 0x0000),
        ("usage_max", 0x03FF),
        ("report_count", 1),
        ("report_size", 16),
        ("input", 0x00),
        ("end_collection", 0),
    ]
    # Verify balanced collections, 2-byte report width, and no off-by-one usage mapping.
    depth = 0
    for name, _ in items:
        if name == "collection":
            depth += 1
        elif name == "end_collection":
            depth -= 1
    assert depth == 0
    assert dict(items)["report_count"] * dict(items)["report_size"] == 16
    assert dict(items)["logical_min"] == dict(items)["usage_min"] == 0
    assert dict(items)["logical_max"] == dict(items)["usage_max"] == MAX_USAGE
    for code in USAGES.values():
        assert 1 <= code <= MAX_USAGE

    # Cross-check the exact byte literal embedded in pi/setup/usb-gadget.sh.
    script_text = USB_GADGET_SH.read_text(encoding="utf-8")
    match = re.search(
        r"printf '((?:\\x[0-9a-fA-F]{2})+)'\s*\\\s*\n\s*> functions/hid\.usb1/report_desc",
        script_text,
    )
    assert match is not None, "could not find hid.usb1 report_desc in usb-gadget.sh"
    script_bytes = bytes(int(h, 16) for h in re.findall(r"\\x([0-9a-fA-F]{2})", match.group(1)))
    assert script_bytes == CONSUMER_REPORT_DESC


def test_usb_gadget_blob_is_lf_only_and_udev_covers_hidg1():
    rules = UDEV_RULES.read_text(encoding="utf-8")
    assert 'KERNEL=="hidg[0-9]*"' in rules
    assert 'GROUP="plugdev"' in rules
    assert 'MODE="0660"' in rules

    if os.name == "nt":
        # Windows CI uses core.autocrlf=true; inspect the committed git blob instead of working tree.
        blob = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "show", "HEAD:pi/setup/usb-gadget.sh"],
            capture_output=True,
        )
        if blob.returncode == 0:
            assert b"\r" not in blob.stdout
        mode = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "ls-files", "-s", "pi/setup/usb-gadget.sh"],
            capture_output=True,
            text=True,
        )
        if mode.returncode == 0 and mode.stdout.strip():
            assert mode.stdout.startswith("100755 ")
    else:
        assert b"\r" not in USB_GADGET_SH.read_bytes()
        assert os.access(USB_GADGET_SH, os.X_OK)


# --- MediaHid safety, release-on-interrupt, availability & practice mode ---


def test_live_media_hid_sends_press_and_release_for_all_usages(tmp_path):
    dev = tmp_path / "hidg1"
    dev.write_bytes(b"")
    hid = MediaHid(str(dev), practice_mode=False)
    assert hid.available is True

    methods = [
        ("play_pause", USAGE_PLAY_PAUSE),
        ("next_track", USAGE_NEXT_TRACK),
        ("prev_track", USAGE_PREV_TRACK),
        ("stop", USAGE_STOP),
        ("volume_up", USAGE_VOLUME_UP),
        ("volume_down", USAGE_VOLUME_DOWN),
        ("mute", USAGE_MUTE),
        ("brightness_up", USAGE_BRIGHTNESS_UP),
        ("brightness_down", USAGE_BRIGHTNESS_DOWN),
    ]
    for method_name, usage in methods:
        dev.write_bytes(b"")
        assert getattr(hid, method_name)() is True
        assert dev.read_bytes() == report(usage) + RELEASE

    dev.write_bytes(b"")
    assert hid.press_name("play_pause", hold_seconds=0) is True
    assert dev.read_bytes() == b"\xcd\x00\x00\x00"


def test_media_hid_always_releases_when_hold_is_interrupted(tmp_path, monkeypatch):
    dev = tmp_path / "hidg1"
    dev.write_bytes(b"")
    sent: list[bytes] = []
    real_send = MediaHid._send

    def recording_send(fd, data, timeout=0.5):
        sent.append(data)
        real_send(fd, data, timeout)

    def interrupt(_seconds):
        raise SystemExit(0)

    monkeypatch.setattr(MediaHid, "_send", staticmethod(recording_send))
    monkeypatch.setattr(time, "sleep", interrupt)
    with pytest.raises(SystemExit):
        MediaHid(str(dev), practice_mode=False).press(USAGE_PLAY_PAUSE)
    assert sent == [b"\xcd\x00", RELEASE]


def test_media_hid_skips_release_if_initial_write_fails(tmp_path, monkeypatch):
    dev = tmp_path / "hidg1"
    dev.write_bytes(b"")
    calls: list[bytes] = []

    def fail_send(_fd, data, _timeout=0.5):
        calls.append(data)
        raise OSError("cable unplugged")

    monkeypatch.setattr(MediaHid, "_send", staticmethod(fail_send))
    with pytest.raises(OSError, match="cable unplugged"):
        MediaHid(str(dev), practice_mode=False).press(USAGE_PLAY_PAUSE)
    assert calls == [b"\xcd\x00"]


def test_media_hid_handles_blocking_retry_timeout_and_short_write(tmp_path, monkeypatch):
    dev = tmp_path / "hidg1"
    dev.write_bytes(b"")
    attempts = [0]
    real_write = os.write

    def flaky_write(fd, data):
        attempts[0] += 1
        if attempts[0] == 1:
            raise BlockingIOError("busy")
        return real_write(fd, data)

    monkeypatch.setattr(os, "write", flaky_write)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    assert MediaHid(str(dev), practice_mode=False).press(USAGE_MUTE, hold_seconds=0) is True
    assert dev.read_bytes() == report(USAGE_MUTE) + RELEASE

    # Timeout raises a clear OSError.
    now = [0.0]

    def fake_monotonic():
        now[0] += 0.2
        return now[0]

    monkeypatch.setattr(os, "write", lambda _fd, _data: (_ for _ in ()).throw(BlockingIOError("busy")))
    monkeypatch.setattr(time, "monotonic", fake_monotonic)
    with pytest.raises(OSError, match="not reading|isn't reading"):
        MediaHid(str(dev), practice_mode=False).press(USAGE_MUTE, hold_seconds=0)

    # Short write raises OSError.
    monkeypatch.setattr(os, "write", lambda _fd, _data: 1)
    with pytest.raises(OSError, match="short media HID report write"):
        MediaHid(str(dev), practice_mode=False).press(USAGE_MUTE, hold_seconds=0)


def test_practice_mode_never_opens_or_writes_hid_device(tmp_path, monkeypatch, caplog):
    dev = tmp_path / "hidg1"
    dev.write_bytes(b"")

    def forbid_open(*_args, **_kwargs):
        raise AssertionError("practice mode must never open the HID device")

    monkeypatch.setattr(os, "open", forbid_open)

    with caplog.at_level("INFO", logger="desk_presence.media_hid"):
        # Default practice_mode is True!
        hid = MediaHid(str(dev))
        assert hid.practice_mode is True
        assert hid.play_pause() is False
        assert hid.try_press(USAGE_MUTE) is False
        assert hid.would_have_sent == ["play_pause", "mute"]

        practice = PracticeMediaHid(str(dev))
        assert practice.volume_up() is False
        assert practice.would_have_sent == ["volume_up"]

    assert dev.read_bytes() == b""
    assert "would_media" in caplog.text


def test_missing_device_and_invalid_arguments_handled_gracefully(tmp_path):
    missing = tmp_path / "does-not-exist"
    hid = MediaHid(str(missing), practice_mode=False)
    assert hid.available is False
    assert hid.try_press(USAGE_PLAY_PAUSE) is False
    with pytest.raises(OSError):
        hid.play_pause()

    # Directories are never treated as writable HID devices.
    assert MediaHid(str(tmp_path), practice_mode=False).available is False

    # Argument validation catches bad usage, hold_seconds, and unknown names.
    with pytest.raises(ValueError):
        hid.press(0)
    with pytest.raises(ValueError):
        hid.press(USAGE_PLAY_PAUSE, hold_seconds=-0.1)
    with pytest.raises(ValueError):
        hid.press(USAGE_PLAY_PAUSE, hold_seconds=float("nan"))
    with pytest.raises(ValueError):
        hid.press(USAGE_PLAY_PAUSE, hold_seconds=float("inf"))
    with pytest.raises(ValueError):
        hid.press(USAGE_PLAY_PAUSE, hold_seconds=True)
    with pytest.raises(ValueError):
        hid.press_name("self_destruct")


# --- [media] config parsing, backward compatibility & validation ---


def test_media_config_defaults_and_backward_compatibility(tmp_path):
    # Older config without any [media] section must still load cleanly with practice defaults.
    old_cfg = tmp_path / "old.toml"
    old_cfg.write_text("practice_mode = false\n[presence]\naway_seconds = 6\n", encoding="utf-8")
    s = config.load(old_cfg)
    assert s.media.enabled is True
    assert s.media.device == "/dev/hidg1"
    assert s.media.use_for_gestures is False
    assert s.media.pause_on_leave is True
    assert s.media.practice_mode is True
    assert s.media.min_seconds_between_pauses == 15.0
    assert s.media.resume_on_return is False

    # Example config parses and preserves practice-first defaults.
    example = config.load(PI_DIR / "config.example.toml")
    assert example.media.enabled is True
    assert example.media.practice_mode is True
    assert example.media.use_for_gestures is False
    assert example.media.pause_on_leave is True
    assert example.media.resume_on_return is False

    # Int value for float setting coerces cleanly.
    custom = tmp_path / "custom.toml"
    custom.write_text(
        "[media]\n"
        "enabled = true\n"
        'device = "/dev/hidg1"\n'
        "use_for_gestures = true\n"
        "pause_on_leave = true\n"
        "practice_mode = false\n"
        "min_seconds_between_pauses = 30\n"
        "resume_on_return = true\n",
        encoding="utf-8",
    )
    loaded = config.load(custom)
    assert loaded.media.min_seconds_between_pauses == 30.0
    assert isinstance(loaded.media.min_seconds_between_pauses, float)
    assert loaded.media.use_for_gestures is True
    assert loaded.media.practice_mode is False
    assert loaded.media.resume_on_return is True


@pytest.mark.parametrize(
    "bad_toml",
    [
        "[media]\nenabled = 1\n",
        "[media]\nuse_for_gestures = 0\n",
        "[media]\npause_on_leave = 'yes'\n",
        "[media]\npractice_mode = 1\n",
        "[media]\nresume_on_return = 'no'\n",
        "[media]\nmin_seconds_between_pauses = true\n",
        "[media]\nmin_seconds_between_pauses = false\n",
        "[media]\nmin_seconds_between_pauses = nan\n",
        "[media]\nmin_seconds_between_pauses = inf\n",
        "[media]\nmin_seconds_between_pauses = -inf\n",
        "[media]\nmin_seconds_between_pauses = -0.5\n",
        '[media]\ndevice = ""\n',
        '[media]\ndevice = "   "\n',
        '[media]\ndevice = "/dev/hidg1\\n"\n',
        "[media]\nunknown_option = true\n",
    ],
)
def test_media_config_strict_validation(tmp_path, bad_toml):
    cfg = tmp_path / "bad.toml"
    cfg.write_text(bad_toml, encoding="utf-8")
    with pytest.raises(ValueError):
        config.load(cfg)


# --- DeskPresence auto-pause on leave & gesture integration ---


def _read_events(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _walk_away(app: DeskPresence, start: float = 0.0) -> float:
    """Sit for 2 s, then walk away for 8 s (triggers away lock at start + 7.0)."""
    for i in range(4):
        app.handle(frame(start + i * 0.5, [person()]))
    for i in range(4, 20):
        app.handle(frame(start + i * 0.5))
    return start + 10.0


def test_auto_pause_on_leave_defaults_to_practice_mode(tmp_path):
    media_dev = tmp_path / "hidg1"
    media_dev.write_bytes(b"")
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    settings.media.device = str(media_dev)
    kb, helper = PracticeKeyboard(), FakeHelper()
    app = DeskPresence(settings, kb, helper, EventLog(settings.event_log), clock=lambda: 50.0)

    _walk_away(app)
    events = [e["event"] for e in _read_events(tmp_path / "events.jsonl")]
    assert events.count("would_pause_media") == 1
    assert "paused_media" not in events
    assert media_dev.read_bytes() == b""
    assert app.media_hid.would_have_sent == ["play_pause"]
    assert app.typed_at == float("-inf")
    assert helper.sent == [protocol.WOULD_LOCK]


@pytest.mark.parametrize(
    ("global_practice", "media_practice"),
    [
        (True, False),
        (False, True),
    ],
)
def test_auto_pause_stays_in_practice_if_either_practice_flag_is_on(
    tmp_path, global_practice, media_practice
):
    media_dev = tmp_path / "hidg1"
    media_dev.write_bytes(b"")
    kb_dev = tmp_path / "hidg0"
    kb_dev.write_bytes(b"")
    settings = config.Settings(
        practice_mode=global_practice,
        keyboard_device=str(kb_dev),
        event_log=str(tmp_path / "events.jsonl"),
    )
    settings.media.device = str(media_dev)
    settings.media.practice_mode = media_practice
    kb = PracticeKeyboard() if global_practice else UsbKeyboard(str(kb_dev))
    app = DeskPresence(settings, kb, FakeHelper(), EventLog(settings.event_log), clock=lambda: 100.0)

    _walk_away(app)
    events = [e["event"] for e in _read_events(tmp_path / "events.jsonl")]
    assert events.count("would_pause_media") == 1
    assert "paused_media" not in events
    assert media_dev.read_bytes() == b""


def test_live_auto_pause_sends_consumer_play_pause_before_lock_and_no_blind_resume(tmp_path):
    kb_dev = tmp_path / "hidg0"
    kb_dev.write_bytes(b"")
    media_dev = tmp_path / "hidg1"
    media_dev.write_bytes(b"")
    order: list[str] = []

    class OrderedKb(UsbKeyboard):
        def lock_pc(self):
            order.append("lock")
            super().lock_pc()

    class OrderedMedia(MediaHid):
        def play_pause(self):
            order.append("media")
            return super().play_pause()

    settings = config.Settings(
        practice_mode=False,
        keyboard_device=str(kb_dev),
        event_log=str(tmp_path / "events.jsonl"),
    )
    settings.media.device = str(media_dev)
    settings.media.practice_mode = False
    now = [100.0]
    helper = FakeHelper()
    helper.pc_locked = False
    app = DeskPresence(
        settings,
        OrderedKb(str(kb_dev)),
        helper,
        EventLog(settings.event_log),
        clock=lambda: now[0],
        media=OrderedMedia(str(media_dev), practice_mode=False),
    )

    t = _walk_away(app)
    assert order == ["media", "lock"]
    assert media_dev.read_bytes() == b"\xcd\x00\x00\x00"
    assert kb_dev.read_bytes() == bytes([LEFT_GUI, 0, KEY_L, 0, 0, 0, 0, 0]) + bytes(8)
    assert app.typed_at == 100.0

    # Return to the desk: default resume_on_return=False must NOT send a second Play/Pause!
    media_dev.write_bytes(b"")
    for i in range(6):
        app.handle(frame(t + i * 0.5, [person()]))
    assert media_dev.read_bytes() == b""
    events = [e["event"] for e in _read_events(tmp_path / "events.jsonl")]
    assert events.count("paused_media") == 1
    assert "resumed_media" not in events
    assert "would_resume_media" not in events

    # Walk away again after cooldown: pauses a second time.
    for i in range(20):
        app.handle(frame(t + 15.0 + i * 0.5))
    assert media_dev.read_bytes() == b"\xcd\x00\x00\x00"
    events = [e["event"] for e in _read_events(tmp_path / "events.jsonl")]
    assert events.count("paused_media") == 2


def test_auto_pause_respects_typing_paused_already_locked_and_second_person(tmp_path):
    # 1. Typing holds the lock -> no auto-pause.
    s1 = config.Settings(event_log=str(tmp_path / "e1.jsonl"))
    h1 = FakeHelper()
    h1.pc_locked = False
    h1.input_age = 0.2
    app1 = DeskPresence(s1, PracticeKeyboard(), h1, EventLog(s1.event_log), clock=lambda: 100.0)
    _walk_away(app1)
    assert "would_pause_media" not in [e["event"] for e in _read_events(tmp_path / "e1.jsonl")]

    # 2. Paused -> no auto-pause.
    s2 = config.Settings(event_log=str(tmp_path / "e2.jsonl"))
    app2 = DeskPresence(s2, PracticeKeyboard(), FakeHelper(), EventLog(s2.event_log), clock=lambda: 0.0)
    app2.toggle_pause()
    _walk_away(app2)
    assert "would_pause_media" not in [e["event"] for e in _read_events(tmp_path / "e2.jsonl")]

    # 3. PC already locked -> no auto-pause.
    s3 = config.Settings(event_log=str(tmp_path / "e3.jsonl"))
    h3 = FakeHelper()
    h3.pc_locked = True
    app3 = DeskPresence(s3, PracticeKeyboard(), h3, EventLog(s3.event_log), clock=lambda: 0.0)
    _walk_away(app3)
    assert "would_pause_media" not in [e["event"] for e in _read_events(tmp_path / "e3.jsonl")]

    # 4. Second-person lock while owner is still seated -> NOT a walk-away, no auto-pause.
    s4 = config.Settings(event_log=str(tmp_path / "e4.jsonl"))
    s4.second_person.action = "lock"
    h4 = FakeHelper()
    h4.pc_locked = False
    app4 = DeskPresence(s4, PracticeKeyboard(), h4, EventLog(s4.event_log), clock=lambda: 0.0)
    for i in range(10):
        app4.handle(frame(i * 0.5, [person(), person(x=0.75, scale=0.8)]))
    e4 = [e["event"] for e in _read_events(tmp_path / "e4.jsonl")]
    assert "would_lock" in e4
    assert "would_pause_media" not in e4


def test_auto_pause_respects_min_seconds_between_pauses_and_opt_out_flags(tmp_path):
    # Cooldown longer than lock cooldown prevents rapid re-pausing.
    s = config.Settings(event_log=str(tmp_path / "cooldown.jsonl"))
    s.media.min_seconds_between_pauses = 60.0
    app = DeskPresence(s, PracticeKeyboard(), FakeHelper(), EventLog(s.event_log), clock=lambda: 0.0)
    _walk_away(app, start=0.0)   # locks & pauses at t=7.0
    _walk_away(app, start=20.0)  # locks at t=27.0 (< 67.0), skips media pause
    events = [e["event"] for e in _read_events(tmp_path / "cooldown.jsonl")]
    assert events.count("would_lock") == 2
    assert events.count("would_pause_media") == 1

    # Opt-out via pause_on_leave=False or enabled=False logs nothing.
    for attr in ("pause_on_leave", "enabled"):
        s_off = config.Settings(event_log=str(tmp_path / f"{attr}.jsonl"))
        setattr(s_off.media, attr, False)
        app_off = DeskPresence(s_off, PracticeKeyboard(), FakeHelper(), EventLog(s_off.event_log), clock=lambda: 0.0)
        _walk_away(app_off)
        assert "would_pause_media" not in [e["event"] for e in _read_events(tmp_path / f"{attr}.jsonl")]


def test_resume_on_return_only_when_explicitly_enabled_and_unlocked(tmp_path):
    kb_dev = tmp_path / "hidg0"
    kb_dev.write_bytes(b"")
    media_dev = tmp_path / "hidg1"
    media_dev.write_bytes(b"")
    settings = config.Settings(
        practice_mode=False,
        keyboard_device=str(kb_dev),
        event_log=str(tmp_path / "resume.jsonl"),
    )
    settings.media.device = str(media_dev)
    settings.media.practice_mode = False
    settings.media.resume_on_return = True

    helper = FakeHelper()
    helper.pc_locked = False
    app = DeskPresence(settings, UsbKeyboard(str(kb_dev)), helper, EventLog(settings.event_log), clock=lambda: 10.0)

    t = _walk_away(app)
    assert media_dev.read_bytes() == b"\xcd\x00\x00\x00"

    # Sitting down while PC is still locked must NOT send resume on the lock screen.
    media_dev.write_bytes(b"")
    helper.pc_locked = True
    for i in range(4):
        app.handle(frame(t + i * 0.5, [person()]))
    assert media_dev.read_bytes() == b""

    # Once PC unlocks while confirmed seated, resume fires exactly once.
    helper.pc_locked = False
    app.handle(frame(t + 2.0, [person()]))
    assert media_dev.read_bytes() == b"\xcd\x00\x00\x00"
    media_dev.write_bytes(b"")
    app.handle(frame(t + 2.5, [person()]))
    assert media_dev.read_bytes() == b""
    events = [e["event"] for e in _read_events(tmp_path / "resume.jsonl")]
    assert events.count("paused_media") == 1
    assert events.count("resumed_media") == 1


def test_live_auto_pause_missing_hidg1_never_crashes_lock(tmp_path):
    kb_dev = tmp_path / "hidg0"
    kb_dev.write_bytes(b"")
    settings = config.Settings(
        practice_mode=False,
        keyboard_device=str(kb_dev),
        event_log=str(tmp_path / "missing.jsonl"),
    )
    settings.media.device = str(tmp_path / "missing-hidg1")
    settings.media.practice_mode = False
    app = DeskPresence(settings, UsbKeyboard(str(kb_dev)), FakeHelper(), EventLog(settings.event_log), clock=lambda: 10.0)

    _walk_away(app)
    # Lock still worked even though /dev/hidg1 was absent!
    assert kb_dev.read_bytes() == bytes([LEFT_GUI, 0, KEY_L, 0, 0, 0, 0, 0]) + bytes(8)
    events = [e["event"] for e in _read_events(tmp_path / "missing.jsonl")]
    assert "locked" in events
    assert "media_pause_skipped" in events


def test_gesture_play_pause_prefers_native_hid_and_falls_back_to_helper(tmp_path, monkeypatch):
    # 1. Live + use_for_gestures=True + available /dev/hidg1 -> uses native HID, no double-send to helper.
    media_dev = tmp_path / "hidg1"
    media_dev.write_bytes(b"")
    s = config.Settings(practice_mode=False, event_log=str(tmp_path / "g1.jsonl"))
    s.gestures.phone = True
    s.media.device = str(media_dev)
    s.media.practice_mode = False
    s.media.use_for_gestures = True
    helper = FakeHelper()
    helper.pc_locked = False
    app = DeskPresence(s, PracticeKeyboard(), helper, EventLog(s.event_log), clock=lambda: 42.0)
    for f in frames([body()], 0, 1.0):
        app.handle(f)
    for f in frames([body(right=(0.58, 0.42))], 1.0, 1.5):
        app.handle(f)
    assert media_dev.read_bytes() == b"\xcd\x00\x00\x00"
    assert protocol.MEDIA_PLAY_PAUSE not in helper.sent
    assert app.typed_at == 42.0
    assert any(e["event"] == "media_sent" and e["transport"] == "hid" for e in _read_events(tmp_path / "g1.jsonl"))

    # 2. Missing /dev/hidg1 -> automatically falls back to helper.send("MEDIA PLAY_PAUSE").
    s2 = config.Settings(practice_mode=False, event_log=str(tmp_path / "g2.jsonl"))
    s2.gestures.phone = True
    s2.media.device = str(tmp_path / "no-hidg1")
    s2.media.practice_mode = False
    s2.media.use_for_gestures = True
    helper2 = FakeHelper()
    helper2.pc_locked = False
    app2 = DeskPresence(s2, PracticeKeyboard(), helper2, EventLog(s2.event_log), clock=lambda: 0.0)
    for f in frames([body()], 0, 1.0):
        app2.handle(f)
    for f in frames([body(right=(0.58, 0.42))], 1.0, 1.5):
        app2.handle(f)
    assert protocol.MEDIA_PLAY_PAUSE in helper2.sent

    # 3. OSError during native write -> logs failure and automatically falls back to helper.
    s3 = config.Settings(practice_mode=False, event_log=str(tmp_path / "g3.jsonl"))
    s3.gestures.phone = True
    s3.media.device = str(media_dev)
    s3.media.practice_mode = False
    s3.media.use_for_gestures = True
    helper3 = FakeHelper()
    helper3.pc_locked = False
    app3 = DeskPresence(s3, PracticeKeyboard(), helper3, EventLog(s3.event_log), clock=lambda: 0.0)
    monkeypatch.setattr(app3.media_hid, "play_pause", lambda: (_ for _ in ()).throw(OSError("unplugged")))
    for f in frames([body()], 0, 1.0):
        app3.handle(f)
    for f in frames([body(right=(0.58, 0.42))], 1.0, 1.5):
        app3.handle(f)
    assert protocol.MEDIA_PLAY_PAUSE in helper3.sent
    assert any(e["event"] == "media_failed" for e in _read_events(tmp_path / "g3.jsonl"))

    # 4. Practice mode + use_for_gestures=True -> NEVER writes /dev/hidg1, logs would_media, falls back to helper.
    media_dev.write_bytes(b"")
    s4 = config.Settings(practice_mode=True, event_log=str(tmp_path / "g4.jsonl"))
    s4.gestures.phone = True
    s4.media.device = str(media_dev)
    s4.media.use_for_gestures = True
    helper4 = FakeHelper()
    helper4.pc_locked = False
    app4 = DeskPresence(s4, PracticeKeyboard(), helper4, EventLog(s4.event_log), clock=lambda: 0.0)
    for f in frames([body()], 0, 1.0):
        app4.handle(f)
    for f in frames([body(right=(0.58, 0.42))], 1.0, 1.5):
        app4.handle(f)
    assert media_dev.read_bytes() == b""
    assert any(e["event"] == "would_media" for e in _read_events(tmp_path / "g4.jsonl"))
    assert protocol.MEDIA_PLAY_PAUSE in helper4.sent


def test_media_hid_has_zero_network_or_image_or_pin_references():
    source = MEDIA_HID_PY.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    forbidden = {"socket", "urllib", "http", "requests", "ftplib", "ssl", "cv2", "PIL"}
    assert imported.isdisjoint(forbidden)
    assert "pin" not in source.lower()
