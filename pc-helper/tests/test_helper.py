import logging
import os
import shutil
import subprocess
import re
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import desk_helper  # noqa: E402

HELPER = Path(__file__).resolve().parents[1] / "desk_helper.py"
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


def test_known_messages_from_pi():
    assert desk_helper.parse_from_pi(b"WARN SECOND_PERSON\n") == "WARN SECOND_PERSON"
    assert desk_helper.parse_from_pi(b"PAUSED\r\n") == "PAUSED"
    assert desk_helper.parse_from_pi(b"CAMERA AWAY\n") == "CAMERA AWAY"


def test_anything_else_is_ignored():
    assert desk_helper.parse_from_pi(b"cmd.exe /c del\n") is None
    assert desk_helper.parse_from_pi(b"\xff\xfe\n") is None
    assert desk_helper.parse_from_pi(b"PAUSED" * 10) is None


def test_messages_match_the_pi():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "pi"))
    from desk_presence import protocol

    assert set(desk_helper.FROM_PI) | set(desk_helper.CAMERA) == protocol.FROM_PI
    assert set(desk_helper.CAMERA) == set(protocol.CAMERA.values())
    assert desk_helper.TO_PI == protocol.FROM_PC


def test_lengths_of_time():
    assert desk_helper.span(8.4) == "8 s"
    assert desk_helper.span(300) == "5 min"
    assert desk_helper.span(7500) == "2 h 5 min"
    assert desk_helper.last_used(None) == ""
    assert desk_helper.last_used(42) == "keyboard and mouse last used 42 s ago"
    assert desk_helper.aside("a", "", "b") == " (a; b)"
    assert desk_helper.aside("") == ""


class FakePC:
    """The PC as the helper sees it: locked or not, and how long since a key or the mouse was used."""

    def __init__(self, monkeypatch):
        self.now = 1_000_000.0
        self.locked = False
        self.idle = 0.0
        self.on_call = False
        monkeypatch.setattr(desk_helper, "pc_is_locked", lambda: self.locked)
        monkeypatch.setattr(desk_helper, "seconds_since_input", lambda: self.idle)
        monkeypatch.setattr(desk_helper, "call_in_progress", lambda: self.on_call)

    def later(self, seconds, used=False):
        self.now += seconds
        self.idle = 0.0 if used else self.idle + seconds


def test_log_shows_what_you_were_doing(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="desk_helper")
    pc = FakePC(monkeypatch)
    helper = desk_helper.Helper(None, stop=threading.Event(), clock=lambda: pc.now)
    helper.check_pc()
    pc.later(8)
    helper.on_message("WOULD_LOCK")
    pc.later(300)
    helper.check_pc()
    pc.later(600, used=True)
    helper.check_pc()
    pc.locked = True
    pc.later(3)
    helper.check_pc()
    helper.on_message("WOULD_LOCK")
    pc.locked = False
    pc.later(720, used=True)
    helper.check_pc()

    said = caplog.messages
    assert said[0] == "Practice mode: would have locked now (keyboard and mouse last used 8 s ago)"
    assert said[1].startswith("Keyboard and mouse used again after 15 min unused (since ")
    assert said[2] == "PC locked (keyboard and mouse last used 3 s ago)"
    assert said[3].endswith("but the PC was already locked: is the Pi hearing the helper?")
    assert said[4] == "PC unlocked after 12 min"
    assert len(said) == 5


def test_short_breaks_and_locked_time_are_not_idle_spells(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="desk_helper")
    pc = FakePC(monkeypatch)
    helper = desk_helper.Helper(None, stop=threading.Event(), clock=lambda: pc.now)
    helper.check_pc()
    pc.later(60)
    helper.check_pc()
    pc.later(1, used=True)
    helper.check_pc()
    pc.locked = True
    pc.later(1)
    helper.check_pc()
    pc.later(3600)
    helper.check_pc()
    pc.locked = False
    pc.later(1, used=True)
    helper.check_pc()
    assert caplog.messages == ["PC locked (keyboard and mouse last used 1 s ago)", "PC unlocked after 60 min"]


def wait(helper, pc, seconds, camera=None, used=False):
    """Time passing in 10-second steps, as the helper checks the PC and the Pi says what its camera sees."""
    for _ in range(int(seconds // 10)):
        pc.later(10, used=used)
        helper.check_pc()
        if camera:
            helper.on_message(camera)


def test_would_lock_says_what_the_camera_saw(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="desk_helper")
    pc = FakePC(monkeypatch)
    helper = desk_helper.Helper(None, stop=threading.Event(), clock=lambda: pc.now)
    helper.check_pc()
    helper.on_message("CAMERA SEATED")
    wait(helper, pc, 170, "CAMERA SEATED", used=True)
    pc.later(5, used=True)
    helper.check_pc()
    helper.on_message("CAMERA AWAY")  # while you're typing
    pc.later(5, used=True)
    helper.check_pc()
    helper.on_message("WOULD_LOCK")
    assert caplog.messages == [
        "Practice mode: would have locked now (keyboard and mouse last used 0 s ago; "
        "camera in the last minute: sitting 55 s, nobody 5 s, 1 change)"
    ]


def test_long_spells_say_what_the_camera_saw(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="desk_helper")
    pc = FakePC(monkeypatch)
    helper = desk_helper.Helper(None, stop=threading.Event(), clock=lambda: pc.now)
    helper.check_pc()
    helper.on_message("CAMERA SEATED")
    wait(helper, pc, 600, "CAMERA SEATED")  # watching something
    pc.later(1, used=True)
    helper.check_pc()
    helper.on_message("CAMERA AWAY")
    wait(helper, pc, 150, "CAMERA AWAY")  # gone, and no lock, so it hadn't seen you sit down
    helper.on_message("CAMERA TOO_DARK")
    wait(helper, pc, 50, "CAMERA TOO_DARK")
    pc.later(1, used=True)
    helper.check_pc()
    said = caplog.messages
    assert said[0].startswith("Keyboard and mouse used again after 10 min unused (since ")
    assert said[0].endswith("; camera: sitting 100%)")
    assert said[1].endswith("; camera: nobody 75%, too dark 25%, 2 changes)")
    assert len(said) == 2


def test_a_camera_that_goes_quiet_is_written_down_once(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="desk_helper")
    pc = FakePC(monkeypatch)
    helper = desk_helper.Helper(None, stop=threading.Event(), clock=lambda: pc.now)
    helper.check_pc()
    wait(helper, pc, 600, used=True)  # a Pi that doesn't report its camera (not updated yet): nothing to say
    helper.on_message("CAMERA SEATED")
    wait(helper, pc, 300, used=True)
    helper.on_message("CAMERA SEATED")
    said = caplog.messages
    assert len(said) == 2
    assert said[0].startswith("The Pi's camera has said nothing since ")
    assert said[1] == "The Pi's camera is reporting again after 5 min"


def test_sleep_is_not_a_quiet_camera(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="desk_helper")
    pc = FakePC(monkeypatch)
    helper = desk_helper.Helper(None, stop=threading.Event(), clock=lambda: pc.now)
    helper.check_pc()
    helper.on_message("CAMERA SEATED")
    pc.later(8 * 3600, used=True)  # the PC was asleep, and so was the helper
    helper.check_pc()
    wait(helper, pc, 60, "CAMERA SEATED", used=True)
    assert caplog.messages == []


class FakeTimeout(Exception):
    pass


class FakePort:
    def __init__(self, lines=(), refuse=0, each_line=lambda: None, done=lambda: None):
        self.lines, self.refuse, self.each_line, self.done = list(lines), refuse, each_line, done
        self.written = []

    def write(self, data):
        if self.refuse:
            self.refuse -= 1
            raise FakeTimeout("Write timeout")
        self.written.append(data)

    def readline(self, size):
        if not self.lines:
            self.done()
            return b""
        self.each_line()
        return self.lines.pop(0)


def test_a_pi_that_isnt_reading_is_written_down_not_waited_for(caplog):
    caplog.set_level(logging.INFO, logger="desk_helper")
    helper = desk_helper.Helper(None, stop=threading.Event())
    helper.port = FakePort(refuse=2)
    for _ in range(3):
        helper.send_status("UNLOCKED", FakeTimeout)
    assert caplog.messages == [
        "The Pi isn't taking messages: is desk presence running on the Pi?",
        "The Pi is taking messages again",
    ]
    assert helper.port.written == [b"UNLOCKED\n"]


def test_talking_to_the_pi(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="desk_helper")
    pc = FakePC(monkeypatch)
    stop = threading.Event()
    helper = desk_helper.Helper(None, stop=stop, clock=lambda: pc.now)
    lines = [b"CAMERA SEATED\n", b"cmd.exe /c del\n", b"WOULD_LOCK\n"]
    port = FakePort(lines, each_line=lambda: pc.later(5), done=stop.set)
    helper.port = port
    helper.talk(port, FakeTimeout)
    told = time.strftime("%Y%m%d %H%M%S", time.localtime(pc.now - 15)).encode()
    assert port.written == [b"TIME " + told + b"\n", b"UNLOCKED\n", b"INPUT 0\n"]
    assert caplog.messages == [
        "Practice mode: would have locked now (keyboard and mouse last used 15 s ago; "
        "camera in the last minute: sitting 10 s, no report 5 s)"
    ]


@windows_only
def test_windows_readings():
    assert isinstance(desk_helper.pc_is_locked(), bool)
    idle = desk_helper.seconds_since_input()
    assert idle is None or idle >= 0


@windows_only
def test_one_copy_runs_in_the_background_until_uninstalled(tmp_path):
    # What double-clicking start-helper.cmd does, with a pretend Startup folder and a signal of
    # its own, so a helper you're running on this PC keeps running.
    shutil.copy(HELPER, tmp_path)
    shutil.copytree(HELPER.parent / "buddy_helper", tmp_path / "buddy_helper")
    startup = tmp_path / "Startup"
    link = startup / desk_helper.SHORTCUT_NAME
    env = dict(os.environ, DESK_HELPER_SIGNAL=f"Local\\DeskPresenceHelperTest{os.getpid()}")
    yours = desk_helper.StopSignal()  # the real signal, shared with your helper if it's running

    def call(function):
        code = f"import sys, pathlib, desk_helper; sys.exit(desk_helper.{function}(startup=pathlib.Path(r'{startup}')))"
        done = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=90)
        print(done.stdout, done.stderr)
        return done

    try:
        installed = call("install")
        assert installed.returncode == 0
        # Lost the Pi: your helper has the Pi's port. Connected: the Pi is plugged in and nothing else has it.
        assert any(said in installed.stdout for said in ("Waiting for the Pi", "Lost the Pi", "Connected to the Pi"))
        shortcut = f"(New-Object -ComObject WScript.Shell).CreateShortcut('{link}').TargetPath"
        target = subprocess.run(["powershell.exe", "-NoProfile", "-Command", shortcut], capture_output=True, text=True)
        assert Path(target.stdout.strip()).name.lower() == "pythonw.exe"

        second = subprocess.run([sys.executable, "desk_helper.py"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
        assert second.returncode == 0 and "already running" in second.stdout

        again = call("install")
        assert again.returncode == 0 and "Stopped the copy that was already running" in again.stdout
    finally:
        removed = call("uninstall")
        left_alone = not yours.is_set()
        desk_helper.kernel32.CloseHandle(yours.handle)
    assert left_alone, "the helper running on this PC was asked to stop"
    assert removed.returncode == 0 and "Stopped it." in removed.stdout
    assert not link.exists()
    log = (tmp_path / "helper.log").read_text(encoding="utf-8")
    assert log.count("Helper started") == 2 and log.count("Stopped") == 2


class PinPort:
    def __init__(self):
        self.written = b""

    def write(self, data):
        self.written += data


def test_tells_the_pi_about_the_real_lock_screen(monkeypatch):
    pc = FakePC(monkeypatch)
    screen = {"locked session": False}
    monkeypatch.setattr(desk_helper, "lock_screen_showing", lambda: screen["locked session"])
    helper = desk_helper.Helper(None, stop=threading.Event(), clock=lambda: pc.now)
    assert helper.pc_status() == "UNLOCKED"
    pc.locked = True  # an admin prompt: the screen is taken, the session isn't locked
    assert helper.pc_status() == "LOCKED"
    screen["locked session"] = True
    assert helper.pc_status() == "LOCK_SCREEN"


def test_pin_box_hands_the_pin_to_the_pi_and_logs_no_pin(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="desk_helper")
    pc = FakePC(monkeypatch)
    asked = []

    def ask():
        asked.append(1)
        return "8642"

    helper = desk_helper.Helper(None, stop=threading.Event(), clock=lambda: pc.now, ask_pin=ask)
    helper.port = PinPort()
    helper.check_pc()
    helper.on_message("NEED_PIN")
    for t in threading.enumerate():
        if t.name == "pin-box":
            t.join(5)
    assert asked == [1]
    assert helper.port.written == b"PIN 8642\n"
    helper.on_message("PIN_OK")
    assert "8642" not in caplog.text
    assert caplog.messages == ["Gave your PIN to the Pi", "The Pi has your PIN now (kept in its memory only)"]


def test_pin_box_not_now_waits_and_never_shows_while_locked(monkeypatch):
    pc = FakePC(monkeypatch)
    asked = []

    def ask():
        asked.append(1)
        return None

    helper = desk_helper.Helper(None, stop=threading.Event(), clock=lambda: pc.now, ask_pin=ask)
    helper.port = PinPort()
    pc.locked = True
    helper.check_pc()
    helper.on_message("NEED_PIN")
    assert asked == []
    pc.locked = False
    helper.check_pc()
    helper.offer_pin_box()
    for t in threading.enumerate():
        if t.name == "pin-box":
            t.join(5)
    assert asked == [1] and helper.port.written == b""
    helper.offer_pin_box()
    assert asked == [1]  # "Not now" holds for a while
    pc.later(desk_helper.PIN_SNOOZE + 1)
    helper.offer_pin_box()
    for t in threading.enumerate():
        if t.name == "pin-box":
            t.join(5)
    assert asked == [1, 1]


def test_only_real_pins_are_sent():
    helper = desk_helper.Helper(None, stop=threading.Event())
    helper.port = PinPort()
    for bad in ("12", "12 34", "1234\nPAUSE", "x" * 21, "12;34"):
        helper.send_pin(bad)
    assert helper.port.written == b""


@windows_only
def test_windows_lock_screen_reading():
    assert desk_helper.lock_screen_showing() in (True, False)


class FakeDimmer:
    def __init__(self):
        self.showing = False
        self.shown = 0

    def show(self):
        self.showing = True
        self.shown += 1

    def hide(self):
        self.showing = False


def dim_helper(monkeypatch, tmp_path):
    pc = FakePC(monkeypatch)
    helper = desk_helper.Helper(
        None, stop=threading.Event(), clock=lambda: pc.now, dimmer=FakeDimmer(), history=tmp_path / "history.jsonl"
    )
    helper.check_pc()
    return pc, helper


def test_tells_the_pi_when_the_keyboard_was_used():
    helper = desk_helper.Helper(None, stop=threading.Event())
    helper.port = PinPort()
    helper.send_input(12.7)
    helper.send_input(None)  # Windows won't say: nothing to tell
    helper.send_input(10**9)
    assert helper.port.written == b"INPUT 12\nINPUT 999999\n"
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "pi"))
    from desk_presence import protocol

    assert protocol.parse_input("INPUT 999999") == 999999


def test_dims_until_you_move_the_mouse(monkeypatch, tmp_path):
    pc, helper = dim_helper(monkeypatch, tmp_path)
    pc.later(10)
    helper.on_message("DIM")
    assert helper.dimmer.showing
    pc.later(1)
    helper.check_pc()
    assert helper.dimmer.showing  # nothing touched yet
    pc.later(0.5, used=True)
    helper.check_pc()
    assert not helper.dimmer.showing


def test_dimming_ends_with_the_pi_the_lock_or_a_time_limit(monkeypatch, tmp_path):
    pc, helper = dim_helper(monkeypatch, tmp_path)
    helper.on_message("DIM")
    helper.on_message("UNDIM")
    assert not helper.dimmer.showing
    helper.on_message("DIM")
    helper.on_message("WOULD_LOCK")
    assert not helper.dimmer.showing
    helper.on_message("DIM")
    pc.later(desk_helper.DIM_MAX + 1)
    helper.check_pc()
    assert not helper.dimmer.showing
    pc.locked = True
    helper.check_pc()
    helper.on_message("DIM")  # never over the lock screen
    assert not helper.dimmer.showing


def test_history_grades_locks_and_breaks(monkeypatch, tmp_path):
    pc, helper = dim_helper(monkeypatch, tmp_path)
    helper.on_message("CAMERA SEATED")
    pc.later(60, used=True)
    helper.check_pc()
    helper.on_message("CAMERA AWAY")
    pc.later(12)
    helper.on_message("WOULD_LOCK")  # right: gone 12 s
    wait(helper, pc, 200, "CAMERA AWAY")
    pc.later(1, used=True)
    helper.check_pc()
    helper.on_message("CAMERA SEATED")
    pc.later(1, used=True)
    helper.on_message("WOULD_LOCK")  # wrong: you were typing
    pc.later(10, used=True)
    helper.check_pc()
    helper.on_message("LOCK_HELD TYPING")
    pc.later(1, used=True)
    helper.check_pc()
    helper.on_message("CAMERA AWAY")
    wait(helper, pc, 200, "CAMERA AWAY")  # a break with no lock: missed
    pc.later(1, used=True)
    helper.check_pc()
    entries = desk_helper.read_history(tmp_path / "history.jsonl")
    kinds = [(e["kind"], e.get("wrong", e.get("locked"))) for e in entries]
    assert kinds == [("lock", False), ("spell", True), ("lock", True), ("held", None), ("spell", False)]
    card = desk_helper.scorecard(entries, pc.now)
    assert "Wrong locks    1 of 2 (50%)" in card
    assert "Missed breaks  1 of 2 (50%)" in card
    assert "Ready for real locking: not yet (needs at least 20 locks to judge)" in card


def test_a_would_be_lock_you_answer_straight_away_is_wrong(monkeypatch, tmp_path):
    pc, helper = dim_helper(monkeypatch, tmp_path)
    pc.later(30)
    helper.on_message("WOULD_LOCK")  # you were reading, then...
    pc.later(2, used=True)  # ...touched the mouse straight after the beep
    helper.check_pc()
    pc.later(10)
    helper.check_pc()
    (entry,) = desk_helper.read_history(tmp_path / "history.jsonl")
    assert entry["wrong"] is True


def test_scorecard_says_ready_once_the_numbers_are_good():
    now = 1_000_000.0
    entries = [{"at": now - i * 600, "kind": "lock", "wrong": False, "input_age": 11.0} for i in range(25)]
    card = desk_helper.scorecard(entries, now)
    assert "Ready for real locking: yes" in card
    assert "Time to lock   11.0 s" in card
    assert desk_helper.scorecard([], now).endswith("as the Pi watches your desk.")


@windows_only
def test_the_screen_dimmer_shows_and_hides():
    dimmer = desk_helper.ScreenDimmer()
    dimmer.show()
    import time as t

    t.sleep(1.0)
    dimmer.hide()
    t.sleep(0.3)
    assert not dimmer.broken


def test_hand_at_ear_presses_play_pause(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="desk_helper")
    pc = FakePC(monkeypatch)
    pressed = []
    monkeypatch.setattr(desk_helper, "press_play_pause", lambda: pressed.append(1))
    helper = desk_helper.Helper(None, stop=threading.Event(), clock=lambda: pc.now, dimmer=FakeDimmer())
    helper.check_pc()
    helper.on_message("MEDIA PLAY_PAUSE")
    helper.on_message("GESTURE WAVE")
    assert pressed == [1]
    assert caplog.messages == ["Gesture: pressed Play/Pause", "You waved, and Buddy waved back"]
    assert desk_helper.SOUNDS["play_pause"][0] == "Gesture: Play/Pause"
    pc.locked = True
    helper.check_pc()
    helper.on_message("MEDIA PLAY_PAUSE")
    assert pressed == [1]


def test_every_sound_is_short_distinct_and_used():
    import wave, io

    named = {entry[1] for entry in desk_helper.FROM_PI.values() if len(entry) > 1}
    assert named <= set(desk_helper.SOUNDS)
    assert set(desk_helper.SOUNDS) <= named  # no sound left over
    shapes = set()
    for name in desk_helper.SOUNDS:
        with wave.open(io.BytesIO(desk_helper.sound(name))) as w:
            seconds = w.getnframes() / w.getframerate()
            assert 0.1 < seconds < 0.6, name
            assert (w.getnchannels(), w.getsampwidth()) == (1, 2)
        shapes.add(tuple(desk_helper.SOUNDS[name][1]))
    assert len(shapes) == len(desk_helper.SOUNDS)


def test_play_pause_waits_for_known_unlocked_state(monkeypatch):
    pc = FakePC(monkeypatch)
    pressed = []
    monkeypatch.setattr(desk_helper, "press_play_pause", lambda: pressed.append(1))
    helper = desk_helper.Helper(None, stop=threading.Event(), clock=lambda: pc.now, dimmer=FakeDimmer())
    # Before first check_pc(), lock state is unknown (None): must not press media key.
    helper.on_message("MEDIA PLAY_PAUSE")
    assert pressed == []
    helper.check_pc()
    helper.on_message("MEDIA PLAY_PAUSE")
    assert pressed == [1]


def test_run_flushes_pending_lock_grading_on_stop(tmp_path, monkeypatch):
    import types

    history = tmp_path / "history.jsonl"
    stop = threading.Event()
    stop.set()
    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(SerialException=Exception))
    monkeypatch.setattr(desk_helper, "watch_hotkey", lambda _fn: None)
    helper = desk_helper.Helper(None, stop=stop, clock=lambda: 100.0, history=history)
    helper.grading = {"at": 99.0, "practice": True, "input_age": 12.0, "dimmed": False, "wrong": False}
    helper.run()
    entries = desk_helper.read_history(history)
    assert len(entries) == 1 and entries[0]["kind"] == "lock" and entries[0]["when"] == 99.0


def test_read_history_tolerates_invalid_utf8(tmp_path):
    history = tmp_path / "history.jsonl"
    history.write_bytes(b'\xff\xfe{"at": 1, "kind": "bad"}\n{"at": 2, "kind": "held"}\n')
    entries = desk_helper.read_history(history)
    assert entries == [{"at": 2, "kind": "held"}]


# --- Windows "On Call" Meeting Guard & Pomodoro CLI/serial tests ---


class FakeRegKey:
    def __init__(self, node):
        self.node = node

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class FakeWinReg:
    """In-memory mock of Windows `winreg` for cross-platform ConsentStore testing."""

    HKEY_CURRENT_USER = object()
    KEY_READ = 0x20019

    def __init__(self, tree: dict):
        self.tree = tree
        self.access_modes: list[int] = []

    def OpenKey(self, key, sub_key, reserved=0, access=KEY_READ):
        self.access_modes.append(access)
        node = self.tree if key is self.HKEY_CURRENT_USER else key.node
        if isinstance(node, Exception):
            raise node
        if sub_key not in node:
            raise FileNotFoundError(sub_key)
        child = node[sub_key]
        if isinstance(child, Exception):
            raise child
        return FakeRegKey(child)

    def EnumKey(self, key, index):
        subkeys = [k for k, v in key.node.items() if isinstance(v, (dict, Exception))]
        if index >= len(subkeys):
            raise OSError("no more items")
        return subkeys[index]

    def QueryValueEx(self, key, name):
        if name not in key.node or isinstance(key.node[name], (dict, Exception)):
            raise FileNotFoundError(name)
        return key.node[name], 11


def test_consent_store_detects_packaged_and_nonpackaged_active_apps():
    cam_path, mic_path = desk_helper.CONSENT_STORE_PATHS

    # Stopped and never-used apps -> False
    idle_reg = FakeWinReg({
        cam_path: {
            "Microsoft.WindowsCamera": {"LastUsedTimeStart": 100, "LastUsedTimeStop": 200},
            "NeverUsed": {"LastUsedTimeStart": 0, "LastUsedTimeStop": 0},
            "NonPackaged": {
                "C:#Apps#Zoom.exe": {"LastUsedTimeStart": 500, "LastUsedTimeStop": 600},
            },
        },
        mic_path: {
            "BrokenTypes": {"LastUsedTimeStart": True, "LastUsedTimeStop": False},
            "StringTypes": {"LastUsedTimeStart": "100", "LastUsedTimeStop": "0"},
        },
    })
    assert desk_helper._consent_store_in_use(idle_reg) is False
    assert idle_reg.access_modes and all(m == FakeWinReg.KEY_READ for m in idle_reg.access_modes)

    # Packaged webcam app active -> True
    cam_active = FakeWinReg({
        cam_path: {"MSTeams": {"LastUsedTimeStart": 1337000, "LastUsedTimeStop": 0}},
    })
    assert desk_helper._consent_store_in_use(cam_active) is True

    # NonPackaged microphone app active (including case-insensitive NonPackaged) -> True
    mic_active = FakeWinReg({
        cam_path: PermissionError("denied"),  # missing/unreadable key skipped gracefully
        mic_path: {
            "UnreadableApp": PermissionError("denied"),
            "nonpackaged": {
                "C:#Program Files#Zoom#Zoom.exe": {"LastUsedTimeStart": 999999, "LastUsedTimeStop": 0},
            },
        },
    })
    assert desk_helper._consent_store_in_use(mic_active) is True

    # Empty / missing ConsentStore -> False without raising
    assert desk_helper._consent_store_in_use(FakeWinReg({})) is False


@windows_only
def test_windows_call_in_progress_smoke():
    assert isinstance(desk_helper.call_in_progress(), bool)


def test_call_monitor_debounces_glitches_and_dropouts():
    mon = desk_helper.CallMonitor(on_debounce=2.0, off_debounce=3.0)
    # 1-second glitch does not turn on
    assert mon.update(True, 10.0) is False
    assert mon.update(True, 11.5) is False
    assert mon.update(False, 11.8) is False
    assert mon.active is False

    # Sustained 2s turns on
    assert mon.update(True, 20.0) is False
    assert mon.update(True, 21.9) is False
    assert mon.update(True, 22.0) is True
    assert mon.active is True

    # 1-second dropout does not flap off
    assert mon.update(False, 30.0) is False
    assert mon.update(False, 31.5) is False
    assert mon.update(True, 32.0) is False
    assert mon.active is True

    # Sustained 3s turns off
    assert mon.update(False, 40.0) is False
    assert mon.update(False, 42.9) is False
    assert mon.update(False, 43.0) is True
    assert mon.active is False


def test_helper_sends_call_on_refresh_reconnect_and_call_off(monkeypatch):
    pc = FakePC(monkeypatch)
    stop = threading.Event()
    helper = desk_helper.Helper(None, stop=stop, clock=lambda: pc.now)

    # Drive call state: glitch (ignored), then sustained call on, periodic refresh, then call off
    step = [0]

    def advance():
        step[0] += 1
        if step[0] == 1:
            pc.on_call = True
            pc.later(1.0)  # start debounce
        elif step[0] == 2:
            pc.later(2.5)  # >= 2.0s debounce -> CALL ON
        elif step[0] == 3:
            pc.later(11.0)  # >= 10.0s refresh -> CALL ON again
        elif step[0] == 4:
            pc.on_call = False
            pc.later(1.0)  # start off debounce
        elif step[0] == 5:
            pc.later(3.5)  # >= 3.0s debounce -> CALL OFF

    port = FakePort([b"\n"] * 6, each_line=advance, done=stop.set)
    helper.port = port
    helper.talk(port, FakeTimeout)
    call_lines = [line for line in port.written if line.startswith(b"CALL ")]
    assert call_lines == [b"CALL ON\n", b"CALL ON\n", b"CALL OFF\n"]

    # Reconnect while already on a call: immediately resends CALL ON
    pc.on_call = True
    helper.check_pc()
    pc.later(3.0)
    helper.check_pc()
    assert helper.on_call is True
    stop.clear()
    port2 = FakePort([], done=stop.set)
    helper.port = port2
    helper.talk(port2, FakeTimeout)
    assert b"CALL ON\n" in port2.written


def test_sounds_suppressed_while_on_call_except_critical_alerts(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="desk_helper")
    pc = FakePC(monkeypatch)
    played: list[str] = []
    monkeypatch.setattr(desk_helper, "play", lambda name, wait=False: played.append(name))
    helper = desk_helper.Helper(None, stop=threading.Event(), clock=lambda: pc.now, dimmer=FakeDimmer())

    # Not on a call: routine chirp plays
    helper.check_pc()
    helper.on_message("GESTURE WAVE")
    assert played == ["hello"]

    # Enter call (debounced)
    pc.on_call = True
    helper.check_pc()
    pc.later(3.0)
    helper.check_pc()
    assert helper.on_call is True

    # Routine chirps are quiet while on a call
    played.clear()
    for msg in ("GESTURE WAVE", "WOULD_LOCK", "LOCKING", "PAUSED", "RESUMED", "WOULD_UNLOCK", "UNLOCKING"):
        helper.on_message(msg)
    assert played == []

    # Critical security/recovery alerts still chirp!
    for msg in ("WARN SECOND_PERSON", "FACE_REFUSED", "UNLOCK_FAILED", "LOCK_FAILED"):
        helper.on_message(msg)
    assert played == ["someone_behind", "face_refused", "unlock_failed", "lock_failed"]

    # LOCK_HELD CALL logs cleanly with no sound
    played.clear()
    helper.on_message("LOCK_HELD CALL")
    assert played == []
    assert any("on a call, so no lock" in m for m in caplog.messages)


def test_focus_serial_methods_and_validation():
    helper = desk_helper.Helper(None, stop=threading.Event())
    helper.port = PinPort()
    assert helper.send_focus_start() is True
    assert helper.send_focus_start(25) is True
    helper.send_focus_stop()
    assert helper.port.written == b"FOCUS START\nFOCUS START 25\nFOCUS STOP\n"

    helper.port.written = b""
    for bad in (0, -1, 241, True, False, 25.5, "25"):
        assert helper.send_focus_start(bad) is False  # type: ignore[arg-type]
    assert helper.port.written == b""

    assert desk_helper.validate_focus_command("FOCUS START") == "FOCUS START"
    assert desk_helper.validate_focus_command("FOCUS START 25\r\n") == "FOCUS START 25"
    assert desk_helper.validate_focus_command("FOCUS STOP") == "FOCUS STOP"
    for bad_line in (
        "FOCUS START 0", "FOCUS START 025", "FOCUS START 241", "FOCUS START 25\nPAUSE",
        "PAUSE", "PIN 1234", "cmd.exe", "FOCUS START 25\u00e9", "FOCUS START " + "1" * 40,
    ):
        assert desk_helper.validate_focus_command(bad_line) is None


def test_focus_cli_direct_serial_and_running_helper_handoff(tmp_path, monkeypatch, capsys):
    import types

    written: list[bytes] = []

    class FakeSerial:
        def __init__(self, port, **_kwargs):
            self.port = port

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def write(self, data):
            written.append(data)

    fake_serial_mod = types.SimpleNamespace(Serial=FakeSerial, SerialException=OSError)
    monkeypatch.setitem(sys.modules, "serial", fake_serial_mod)
    monkeypatch.setattr(desk_helper, "helper_is_running", lambda: False)
    monkeypatch.setattr(desk_helper, "find_pi_port", lambda: "COM9")

    assert desk_helper.main(["--focus"]) == 0
    assert desk_helper.main(["--focus", "25"]) == 0
    assert desk_helper.main(["--focus-stop"]) == 0
    assert written == [b"FOCUS START\n", b"FOCUS START 25\n", b"FOCUS STOP\n"]

    # Rejects invalid CLI focus minutes
    for bad in ("0", "025", "241", "abc", "-5"):
        assert desk_helper.main(["--focus", bad]) == 2

    # Mutually exclusive flags rejected by argparse
    with pytest.raises(SystemExit):
        desk_helper.main(["--focus", "25", "--focus-stop"])

    # When background helper is running, CLI hands off via command_file and Helper flushes it
    cmd_file = tmp_path / "focus.cmd"
    monkeypatch.setattr(desk_helper, "helper_is_running", lambda: True)
    assert desk_helper.send_focus_cli("FOCUS START 15", command_file=cmd_file) == 0
    assert cmd_file.read_text(encoding="ascii") == "FOCUS START 15\n"

    # Inject a forbidden line alongside a valid one: only valid focus commands get sent
    cmd_file.write_text("PAUSE\nFOCUS START 15\ncmd.exe\nFOCUS STOP\n", encoding="ascii")
    helper = desk_helper.Helper(None, stop=threading.Event(), command_file=cmd_file)
    helper.port = PinPort()
    helper.flush_pending_commands(FakeTimeout)
    assert helper.port.written == b"FOCUS START 15\nFOCUS STOP\n"
    assert not cmd_file.exists()
    capsys.readouterr()


def test_read_history_skips_bool_and_nonfinite_timestamps(tmp_path):
    history = tmp_path / "history.jsonl"
    history.write_text(
        '{"at": true, "kind": "lock"}\n'
        '{"at": 1e309, "kind": "lock"}\n'
        '{"at": 100.0, "kind": "held"}\n',
        encoding="utf-8",
    )
    assert desk_helper.read_history(history) == [{"at": 100.0, "kind": "held"}]


def test_scorecard_sorts_days_ignores_bad_numbers_and_rejects_zero_days():
    import time

    base = 1_700_000_000.0
    entries = [
        {"at": base + 86400, "kind": "lock", "wrong": False, "input_age": True},
        {"at": base, "kind": "lock", "wrong": False, "input_age": 10.0},
        {"at": base + 86400, "kind": "spell", "locked": False, "nobody": True},
    ]
    text = desk_helper.scorecard(entries, base + 2 * 86400, days=7)
    day1 = time.strftime("%a %b %d", time.localtime(base))
    day2 = time.strftime("%a %b %d", time.localtime(base + 86400))
    assert text.index(day1) < text.index(day2)
    assert "10.0 s on average" in text
    assert "Missed breaks  0 of 2" in text
    with pytest.raises(ValueError):
        desk_helper.scorecard(entries, base, days=0)
def test_the_pi_is_told_the_date_and_its_day_totals_are_kept(tmp_path, monkeypatch):
    pc = FakePC(monkeypatch)
    helper = desk_helper.Helper(None, clock=lambda: pc.now, habits=tmp_path / "habits.json")
    port = FakePort([], each_line=lambda: None, done=lambda: None)
    helper.port = port
    helper.send_time()
    assert re.fullmatch(rb"TIME \d{8} \d{6}\n", port.written[0])
    assert len(port.written[0]) <= desk_helper.MAX_LINE + 1

    assert desk_helper.parse_from_pi(b"DAY 20261221 192 4 82 52\n") == "DAY 20261221 192 4 82 52"
    assert desk_helper.parse_from_pi(b"DAY 20261221 192 4 - 52\n") == "DAY 20261221 192 4 - 52"
    assert desk_helper.parse_from_pi(b"DAY 2026122 192 4 82 52\n") is None
    assert desk_helper.parse_from_pi(b"DAY 20261221 192 4 82 52; del\n") is None
    helper.on_message("DAY 20261220 300 6 - 70")
    helper.on_message("DAY 20261221 150 3 75 40")
    helper.on_message("DAY 20261221 192 4 82 52")  # later the same day: replaces it
    days = desk_helper.read_habits(tmp_path / "habits.json")
    assert days == {
        "2026-12-20": {"desk_minutes": 300, "breaks": 6, "upright": None, "longest_minutes": 70},
        "2026-12-21": {"desk_minutes": 192, "breaks": 4, "upright": 82, "longest_minutes": 52},
    }
    text = desk_helper.habits_report(days, "2026-12-21", 7)
    assert "Sun Dec 20" in text and "5h 00m" in text and "3h 12m" in text and "82%" in text
    assert "Average 4h 06m at the desk a day, with 5.0 breaks." in text
    assert "Nothing yet" in desk_helper.habits_report({}, "2026-12-21")


def test_break_and_posture_nudges_are_logged_with_a_chirp(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="desk_helper")
    played = []
    monkeypatch.setattr(desk_helper, "play", lambda name, wait=False: played.append(name))
    monkeypatch.setattr(desk_helper, "seconds_since_input", lambda: 1.0)
    helper = desk_helper.Helper(None)
    for message in (b"BREAK_DUE\n", b"SIT_UP\n"):
        helper.on_message(desk_helper.parse_from_pi(message))
    assert played == ["break_due", "sit_up"]
    assert "time to stretch your legs" in caplog.messages[0]
    assert set(played) <= set(desk_helper.SOUNDS)


def test_nudges_show_a_note_only_while_unlocked(monkeypatch):
    monkeypatch.setattr(desk_helper, "play", lambda name, wait=False: None)
    monkeypatch.setattr(desk_helper, "seconds_since_input", lambda: 1.0)
    notes = []
    helper = desk_helper.Helper(None, note=lambda title, text: notes.append(title))
    helper.locked = False
    helper.on_message("BREAK_DUE")
    helper.locked = True
    helper.on_message("SIT_UP")
    assert notes == ["Time for a break?"]


def test_daily_summary_note_once_a_day_after_the_set_time(tmp_path, monkeypatch):
    notes = []
    path = tmp_path / "habits.json"
    when = time.mktime((2026, 12, 21, 17, 0, 0, 0, 0, -1))
    helper = desk_helper.Helper(None, clock=lambda: when, habits=path, note=lambda t, x: notes.append((t, x)))
    helper.locked = False
    helper.on_message("DAY 20261221 192 4 82 52")
    helper.daily_summary(when)  # before 5:30 PM
    assert notes == []
    later = time.mktime((2026, 12, 21, 17, 31, 0, 0, 0, -1))
    helper.daily_summary(later)
    helper.daily_summary(later + 60)
    assert len(notes) == 1
    title, text = notes[0]
    assert title == "Your day at the desk"
    assert text == "At your desk 3h 12m, with 4 breaks.\nLongest stretch without a break: 52m.\nSitting upright 82% of the time."
    # A short day gets no note.
    helper2 = desk_helper.Helper(None, habits=path, note=lambda t, x: notes.append((t, x)))
    helper2.locked = False
    helper2.on_message("DAY 20261222 10 0 - 10")
    helper2.daily_summary(time.mktime((2026, 12, 22, 18, 0, 0, 0, 0, -1)))
    assert len(notes) == 1


def _decode_wav(wav_bytes: bytes):
    import io
    import wave
    import numpy as np

    with wave.open(io.BytesIO(wav_bytes)) as w:
        params = (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes())
        raw = w.readframes(w.getnframes())
    samples = np.frombuffer(raw, dtype="<i2")
    return params, samples


def test_all_sounds_48khz_padding_no_clipping_and_uniform_loudness():
    import math
    import numpy as np

    expected_cues = {
        "hello", "paused", "resumed", "play_pause", "wink", "smile_back",
        "game_you_win", "game_buddy_wins", "game_draw",
        "would_lock", "locking", "would_unlock", "unlocking",
        "someone_behind", "unlock_failed", "lock_failed", "face_refused", "break_due", "sit_up",
    }
    assert set(desk_helper.SOUNDS) == expected_cues
    assert set(desk_helper.SOUND_STYLES) == {"marimba", "chime", "soft"}
    assert desk_helper.SOUND_RATE == 48000

    # No harsh legacy voices anywhere in SOUNDS.
    for name, (_meaning, notes) in desk_helper.SOUNDS.items():
        for note in notes:
            assert note[4] not in ("wobble", "buzz"), name

    wavs_by_style = {}
    for style in desk_helper.SOUND_STYLES:
        whole_rms_dbs = []
        active_rms_dbs = []
        style_wavs = {}
        for name, (_meaning, notes) in desk_helper.SOUNDS.items():
            wav_bytes = desk_helper.sound(name, style=style)
            style_wavs[name] = wav_bytes
            (channels, width, rate, nframes), samples = _decode_wav(wav_bytes)
            assert (channels, width, rate) == (1, 2, 48000), (style, name)
            seconds = nframes / rate
            assert 0.1 < seconds < 0.6, (style, name, seconds)

            # Strict zero start/end samples and >=20 ms leading, >=30 ms trailing silence padding.
            assert samples[0] == 0 and samples[-1] == 0, (style, name)
            nonzero = np.flatnonzero(samples)
            assert len(nonzero) > 0, (style, name)
            lead_ms = int(nonzero[0]) * 1000.0 / rate
            trail_ms = int(nframes - 1 - nonzero[-1]) * 1000.0 / rate
            assert lead_ms >= 20.0, (style, name, lead_ms)
            assert trail_ms >= 30.0, (style, name, trail_ms)

            # Zero clipping (well below full-scale 32767) and negligible DC offset.
            peak = int(np.max(np.abs(samples)))
            assert 1000 < peak < int(32767 * 0.85), (style, name, peak)
            assert abs(float(np.mean(samples))) <= 5.0, (style, name)

            xf = samples.astype(np.float64) / 32767.0
            whole_rms = float(np.sqrt(np.mean(xf ** 2)))
            active = xf[int(nonzero[0]):int(nonzero[-1]) + 1]
            active_rms = float(np.sqrt(np.mean(active ** 2)))
            whole_db = 20.0 * math.log10(whole_rms)
            active_db = 20.0 * math.log10(active_rms)
            assert -24.0 <= whole_db <= -16.0, (style, name, whole_db)
            whole_rms_dbs.append(whole_db)
            active_rms_dbs.append(active_db)

            # Internal loudness smoothness across notes inside multi-note cues (no 12 dB jumps).
            if len(notes) > 1:
                lead_n = round(rate * desk_helper.SOUND_LEAD_MS / 1000.0)
                onset_dbs = []
                for onset_ms, _s, _e, dur_ms, _v, _g in notes:
                    s0 = lead_n + round(rate * onset_ms / 1000.0)
                    s1 = min(len(xf), s0 + round(rate * min(dur_ms, 85) / 1000.0))
                    seg_rms = float(np.sqrt(np.mean(xf[s0:s1] ** 2)))
                    onset_dbs.append(20.0 * math.log10(max(seg_rms, 1e-12)))
                assert max(onset_dbs) - min(onset_dbs) <= 4.0, (style, name, onset_dbs)

        # Even desk volume across all 13 cues (<= 2.5 dB spread).
        assert max(whole_rms_dbs) - min(whole_rms_dbs) <= 2.5, (style, whole_rms_dbs)
        assert max(active_rms_dbs) - min(active_rms_dbs) <= 2.5, (style, active_rms_dbs)
        assert len(set(style_wavs.values())) == len(desk_helper.SOUNDS)
        wavs_by_style[style] = style_wavs

    # All 3 presets must sound distinct for every cue.
    for name in desk_helper.SOUNDS:
        assert len({wavs_by_style[s][name] for s in desk_helper.SOUND_STYLES}) == 3, name


def test_sounds_stay_in_warm_mid_register_without_piercing_highs():
    import numpy as np

    centroids = {style: {} for style in desk_helper.SOUND_STYLES}
    for style in desk_helper.SOUND_STYLES:
        for name in desk_helper.SOUNDS:
            (_c, _w, rate, _n), samples = _decode_wav(desk_helper.sound(name, style=style))
            nz = np.flatnonzero(samples)
            active = samples[int(nz[0]):int(nz[-1]) + 1].astype(np.float64) / 32767.0
            spec = np.abs(np.fft.rfft(active))
            freqs = np.fft.rfftfreq(len(active), 1.0 / rate)
            power = spec ** 2
            dom_hz = float(freqs[int(np.argmax(spec))])
            centroid = float(np.sum(freqs * power) / max(np.sum(power), 1e-12))
            hi_3k_frac = float(np.sum(power[freqs >= 3000.0]) / max(np.sum(power), 1e-12))

            if name == "face_refused":
                assert 180.0 <= dom_hz <= 260.0, (style, name, dom_hz)
            else:
                assert 250.0 <= dom_hz <= 990.0, (style, name, dom_hz)
            assert hi_3k_frac < 0.01, (style, name, hi_3k_frac)
            centroids[style][name] = centroid

    # Style palette brightness ordering on melodic cues: soft < marimba < chime.
    for name in ("hello", "unlocking", "break_due", "paused"):
        assert centroids["soft"][name] < centroids["marimba"][name] < centroids["chime"][name], name


def test_sound_style_resolution_env_and_validation(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="desk_helper")
    monkeypatch.setattr(desk_helper, "_sound_style", None)
    monkeypatch.setattr(desk_helper, "_warned_sound_style_env", None)
    monkeypatch.delenv(desk_helper.SOUND_STYLE_ENV, raising=False)

    assert desk_helper.resolve_sound_style() == "marimba"
    monkeypatch.setenv(desk_helper.SOUND_STYLE_ENV, " Chime ")
    assert desk_helper.resolve_sound_style() == "chime"
    assert desk_helper.resolve_sound_style("soft") == "soft"

    assert desk_helper.set_sound_style("soft") == "soft"
    assert desk_helper.resolve_sound_style() == "soft"
    assert desk_helper.set_sound_style(None) == "chime"

    # Invalid env var warns once and falls back safely to default.
    monkeypatch.setenv(desk_helper.SOUND_STYLE_ENV, "laser")
    assert desk_helper.resolve_sound_style() == "marimba"
    assert desk_helper.resolve_sound_style() == "marimba"
    assert len(caplog.messages) == 1

    with pytest.raises(ValueError):
        desk_helper.make_sound([], style="laser")
    with pytest.raises(ValueError):
        desk_helper.set_sound_style("laser")
    with pytest.raises(ValueError):
        desk_helper.make_sound([(0, float("nan"), 440.0, 100, "tone", 1.0)])
    with pytest.raises(ValueError):
        desk_helper.make_sound([(0, -100.0, 440.0, 100, "tone", 1.0)])

    # Empty note list still produces a valid silent 48 kHz WAV with lead+trail padding.
    (ch, sw, rate, nframes), samples = _decode_wav(desk_helper.make_sound([]))
    assert (ch, sw, rate) == (1, 2, 48000)
    assert nframes == round(48000 * (desk_helper.SOUND_LEAD_MS + desk_helper.SOUND_TRAIL_MS) / 1000.0)
    assert int(samples.max()) == 0 and int(samples.min()) == 0


def test_sound_player_fifo_single_worker_overflow_and_clean_shutdown():
    played = []
    worker_threads = set()
    first_started = threading.Event()
    release_first = threading.Event()
    burst_done = threading.Event()

    def backend(wav: bytes) -> None:
        worker_threads.add(threading.current_thread())
        played.append(wav)
        if wav == b"fail":
            raise RuntimeError("no audio device")
        if wav == b"block":
            first_started.set()
            release_first.wait(5.0)
        if wav == b"burst-5":
            burst_done.set()

    player = desk_helper.SoundPlayer(backend=backend, maxsize=3)
    try:
        # Strict FIFO order within capacity (3 items <= maxsize=3), surviving backend error.
        assert player.enqueue(b"one")
        assert player.enqueue(b"fail")  # backend error must not kill worker
        assert player.enqueue(b"two", wait=True)
        assert played == [b"one", b"fail", b"two"]
        assert player.dropped == 0
        assert len(worker_threads) == 1
        worker = next(iter(worker_threads))
        assert worker.daemon and worker.name == "sound-player"

        # Bounded overflow drops oldest stale queued cues without blocking caller.
        played.clear()
        assert player.enqueue(b"block")
        assert first_started.wait(2.0)
        t0 = time.monotonic()
        for idx in range(6):
            assert player.enqueue(f"burst-{idx}".encode())
        assert time.monotonic() - t0 < 0.2
        assert player.dropped == 3

        release_first.set()
        assert burst_done.wait(2.0)
        assert played == [b"block", b"burst-3", b"burst-4", b"burst-5"]
        assert len(worker_threads) == 1
    finally:
        release_first.set()
        player.close(timeout=2.0)

    assert not worker.is_alive()
    assert player.enqueue(b"after-close") is False
    player.close()  # idempotent


def test_sound_player_close_unblocks_waiting_caller():
    started = threading.Event()
    release = threading.Event()

    def backend(wav: bytes) -> None:
        if wav == b"hold":
            started.set()
            release.wait(5.0)

    player = desk_helper.SoundPlayer(backend=backend, maxsize=2)
    waiter_done = threading.Event()

    def waiter() -> None:
        player.enqueue(b"queued-waiter", wait=True)
        waiter_done.set()

    try:
        assert player.enqueue(b"hold")
        assert started.wait(2.0)
        t = threading.Thread(target=waiter, daemon=True)
        t.start()
        # Give waiter thread a moment to enqueue behind "hold".
        deadline = time.monotonic() + 2.0
        while player._queue.empty() and time.monotonic() < deadline:
            time.sleep(0.01)
        release.set()
        player.close(timeout=2.0)
        assert waiter_done.wait(2.0)
    finally:
        release.set()
        player.close(timeout=2.0)


def test_sounds_cli_parses_single_cue_all_cues_and_styles(monkeypatch, capsys):
    played = []
    monkeypatch.setattr(desk_helper, "_sound_style", None)
    monkeypatch.delenv(desk_helper.SOUND_STYLE_ENV, raising=False)
    monkeypatch.setattr(desk_helper, "play", lambda name, wait=False, style=None: played.append((name, wait, style)))
    monkeypatch.setattr(desk_helper.time, "sleep", lambda _s: None)

    assert desk_helper.main(["--sounds", "hello", "--sound-style", "chime"]) == 0
    assert played == [("hello", True, "chime")]
    out = capsys.readouterr().out
    assert "Sound style: chime" in out and "hello" in out

    played.clear()
    assert desk_helper.main(["--sounds"]) == 0
    assert [cue for cue, _w, _s in played] == list(desk_helper.SOUNDS)
    assert all(wait for _c, wait, _s in played)

    with pytest.raises(SystemExit) as exc:
        desk_helper.main(["--sounds", "not_a_real_cue"])
    assert exc.value.code == 2

    with pytest.raises(SystemExit) as exc2:
        desk_helper.main(["--sound-style", "dubstep"])
    assert exc2.value.code == 2


def test_daily_summary_persists_across_restarts_and_survives_record_day(tmp_path):
    import json

    path = tmp_path / "habits.json"
    day1 = time.mktime((2026, 12, 21, 17, 45, 0, 0, 0, -1))
    day2 = time.mktime((2026, 12, 22, 17, 45, 0, 0, 0, -1))
    notes = []

    h1 = desk_helper.Helper(None, clock=lambda: day1, habits=path, note=lambda t, x: notes.append((t, x)))
    h1.locked = False
    h1.on_message("DAY 20261221 120 2 80 45")
    h1.daily_summary(day1)
    assert len(notes) == 1

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["_summary_shown"] == "2026-12-21"
    assert "_summary_shown" not in desk_helper.read_habits(path)
    report = desk_helper.habits_report(desk_helper.read_habits(path), "2026-12-21", 7)
    assert "2h 00m" in report

    # Updating today's totals must preserve _summary_shown.
    h1.on_message("DAY 20261221 180 3 85 50")
    assert json.loads(path.read_text(encoding="utf-8"))["_summary_shown"] == "2026-12-21"

    # Restarted helper on the same day must not show the summary again.
    h2 = desk_helper.Helper(None, clock=lambda: day1 + 120, habits=path, note=lambda t, x: notes.append((t, x)))
    h2.locked = False
    assert h2.summary_shown_for == "2026-12-21"
    h2.daily_summary(day1 + 120)
    assert len(notes) == 1

    # Next day after 5:30 PM shows again and updates _summary_shown.
    h2.on_message("DAY 20261222 90 2 75 40")
    h2.daily_summary(day2)
    assert len(notes) == 2
    assert json.loads(path.read_text(encoding="utf-8"))["_summary_shown"] == "2026-12-22"

    # Malformed _summary_shown is ignored safely.
    bad = tmp_path / "bad_habits.json"
    bad.write_text('{"_summary_shown": "not-a-date"}', encoding="utf-8")
    assert desk_helper.read_summary_shown(bad) == ""


def test_monotonic_clock_isolates_durations_from_wall_clock_jumps(monkeypatch, tmp_path):
    pc = FakePC(monkeypatch)
    wall = {"now": 1_700_000_000.0}
    mono = {"now": 500.0}
    history = tmp_path / "history.jsonl"
    monkeypatch.setattr(desk_helper, "seconds_since_input", lambda: pc.idle)
    asked = []

    def ask():
        asked.append(1)
        return None

    helper = desk_helper.Helper(
        None, stop=threading.Event(), clock=lambda: wall["now"], mono_clock=lambda: mono["now"],
        dimmer=FakeDimmer(), history=history, ask_pin=ask,
    )
    helper.check_pc()

    # Dimming stays up when wall clock jumps forward by an hour, ends when monotonic exceeds DIM_MAX.
    pc.idle = 10.0
    helper.on_message("DIM")
    assert helper.dimmer.showing
    wall["now"] += 3600.0
    mono["now"] += 5.0
    pc.idle = 15.0
    helper.check_pc()
    assert helper.dimmer.showing
    mono["now"] += desk_helper.DIM_MAX
    pc.idle += desk_helper.DIM_MAX
    helper.check_pc()
    assert not helper.dimmer.showing

    # Grading uses monotonic elapsed time while recording wall-clock timestamps and no mono_at leak.
    lock_wall = wall["now"]
    pc.idle = 20.0
    helper.on_message("WOULD_LOCK")
    wall["now"] += 3600.0  # wall jump must not finish grading early
    mono["now"] += 1.0
    pc.idle = 21.0
    helper.check_pc()
    assert helper.grading is not None
    mono["now"] += desk_helper.WRONG_AFTER + 1.0
    pc.idle += desk_helper.WRONG_AFTER + 1.0
    helper.check_pc()
    assert helper.grading is None
    (entry,) = desk_helper.read_history(history)
    assert entry["when"] == lock_wall
    assert entry["at"] == round(wall["now"], 1)
    assert "mono_at" not in entry
    assert entry["wrong"] is False

    # PIN snooze ignores backward wall-clock jumps.
    helper.offer_pin_box()
    for t in threading.enumerate():
        if t.name == "pin-box":
            t.join(5)
    assert asked == [1]
    wall["now"] += 100_000.0  # huge forward wall jump must not expire monotonic snooze
    helper.offer_pin_box()
    assert asked == [1]
    mono["now"] += desk_helper.PIN_SNOOZE + 1.0
    helper.offer_pin_box()
    for t in threading.enumerate():
        if t.name == "pin-box":
            t.join(5)
    assert asked == [1, 1]


def test_default_mono_clock_uses_time_monotonic_for_real_clock():
    real_helper = desk_helper.Helper(None)
    assert real_helper.mono_clock is time.monotonic
    custom_clock = lambda: 123.0
    test_helper = desk_helper.Helper(None, clock=custom_clock)
    assert test_helper.mono_clock is custom_clock


class _FakeWidget:
    def __init__(self, master=None, **kwargs):
        self.master = master
        self.kwargs = kwargs
        self.children = []
        self.bindings = {}
        self.protocols = {}
        self.destroyed = False
        self.withdrawn = False
        self.shown = False
        self.grabbed = False
        self.released = False
        self.attrs = {}
        self.after_calls = []
        self.cancelled = []
        self.text = kwargs.get("text", "")
        self.value = ""
        self._after_seq = 0
        if master is not None and hasattr(master, "children"):
            master.children.append(self)

    def withdraw(self):
        self.withdrawn = True
        self.shown = False

    def deiconify(self):
        self.withdrawn = False
        self.shown = True

    def overrideredirect(self, _flag):
        pass

    def attributes(self, name, value=None):
        self.attrs[name] = value

    def configure(self, **kwargs):
        self.kwargs.update(kwargs)

    def config(self, **kwargs):
        if "text" in kwargs:
            self.text = kwargs["text"]
        self.kwargs.update(kwargs)

    def title(self, _text):
        pass

    def resizable(self, _w, _h):
        pass

    def geometry(self, spec):
        self.geo = spec

    def place(self, **_kwargs):
        pass

    def pack(self, **_kwargs):
        pass

    def winfo_children(self):
        return list(self.children)

    def winfo_id(self):
        return id(self)

    def winfo_reqwidth(self):
        return 300

    def winfo_reqheight(self):
        return 80

    def winfo_screenwidth(self):
        return 1920

    def winfo_screenheight(self):
        return 1080

    def winfo_exists(self):
        return not self.destroyed

    def update_idletasks(self):
        pass

    def update(self):
        pass

    def lift(self):
        pass

    def grab_set(self):
        self.grabbed = True

    def grab_release(self):
        self.released = True

    def focus_force(self):
        pass

    def get(self):
        return self.value

    def bind(self, event, fn):
        self.bindings[event] = fn

    def protocol(self, name, fn):
        self.protocols[name] = fn

    def after(self, ms, fn):
        self._after_seq += 1
        token = f"after-{self._after_seq}"
        self.after_calls.append((token, ms, fn))
        return token

    def after_cancel(self, token):
        self.cancelled.append(token)

    def destroy(self):
        self.destroyed = True

    def quit(self):
        self.quit_called = True

    def mainloop(self):
        # Run queued after callbacks until quit is called.
        while not getattr(self, "quit_called", False):
            pending = self.after_calls[:]
            self.after_calls.clear()
            if not pending:
                break
            for _token, _ms, fn in pending:
                fn()


class _FakeTk:
    def __init__(self, fail_tk=False):
        self.fail_tk = fail_tk
        self.roots = []
        self.toplevels = []
        self.entries = []
        self.buttons = []
        self.labels = []

    def Tk(self):
        if self.fail_tk:
            raise RuntimeError("no display")
        r = _FakeWidget()
        self.roots.append(r)
        return r

    def Toplevel(self, master=None):
        w = _FakeWidget(master)
        self.toplevels.append(w)
        return w

    def Frame(self, master=None, **kwargs):
        return _FakeWidget(master, **kwargs)

    def Label(self, master=None, **kwargs):
        w = _FakeWidget(master, **kwargs)
        self.labels.append(w)
        return w

    def Entry(self, master=None, **kwargs):
        w = _FakeWidget(master, **kwargs)
        self.entries.append(w)
        return w

    def Button(self, master=None, **kwargs):
        w = _FakeWidget(master, **kwargs)
        self.buttons.append(w)
        return w


class _FakeUser32:
    def __init__(self):
        self.shows = []
        self.styles = {}

    def GetSystemMetrics(self, idx):
        return {76: 0, 77: 0, 78: 1920, 79: 1080}[idx]

    def GetParent(self, hwnd):
        return hwnd

    def GetWindowLongW(self, hwnd, _idx):
        return self.styles.get(hwnd, 0)

    def SetWindowLongW(self, hwnd, _idx, value):
        self.styles[hwnd] = value

    def ShowWindow(self, hwnd, cmd):
        self.shows.append((hwnd, cmd))


def test_ui_host_dispatch_dimmer_notes_and_pin_without_live_tk():
    fake_tk = _FakeTk()
    fake_u32 = _FakeUser32()
    host = desk_helper._UiHost(tk_module=fake_tk, user32_api=fake_u32)
    host._tk = fake_tk
    host._root = fake_tk.Tk()
    host._root.withdraw()
    assert host._root.withdrawn

    # Dimmer reuses a single Toplevel window and toggles SW_SHOWNOACTIVATE / SW_HIDE.
    errors = []
    host._dispatch("dimmer", (True, 0.6, lambda: errors.append(1)))
    assert len(fake_tk.toplevels) == 1
    assert host._dimmer_shown is True
    assert fake_u32.shows[-1][1] == 4  # SW_SHOWNOACTIVATE
    host._dispatch("dimmer", (False, 0.6, lambda: errors.append(1)))
    assert host._dimmer_shown is False
    assert fake_u32.shows[-1][1] == 0  # SW_HIDE
    host._dispatch("dimmer", (True, 0.6, lambda: errors.append(1)))
    assert len(fake_tk.toplevels) == 1 and host._dimmer_shown is True
    assert errors == []

    # A new toast note closes the previous note and cancels its after timer.
    host._dispatch("note", ("First", "One", 10.0))
    first_note = host._note_win
    first_after = host._note_after
    host._dispatch("note", ("Second", "Two", 10.0))
    assert first_note.destroyed is True
    assert first_after in host._root.cancelled
    assert host._note_win is not first_note and not host._note_win.destroyed

    # PIN box rejects invalid input, then resolves Event synchronously with a valid PIN.
    done = threading.Event()
    result = {"pin": None}
    host._dispatch("pin", (done, result))
    pin_win = fake_tk.toplevels[-1]
    entry = fake_tk.entries[-1]
    entry.value = "12"
    pin_win.bindings["<Return>"](None)
    assert not done.is_set()
    entry.value = "8642"
    pin_win.bindings["<Return>"](None)
    assert done.is_set() and result["pin"] == "8642"
    assert pin_win.destroyed and pin_win.released

    # Closing via WM_DELETE_WINDOW resolves Event with None.
    done2 = threading.Event()
    result2 = {"pin": "stale"}
    host._dispatch("pin", (done2, result2))
    pin_win2 = fake_tk.toplevels[-1]
    pin_win2.protocols["WM_DELETE_WINDOW"]()
    assert done2.is_set() and result2["pin"] is None


def test_ui_host_runs_on_single_daemon_thread_and_handles_init_failure():
    # Normal FIFO run + clean quit.
    fake_tk = _FakeTk()
    host = desk_helper._UiHost(tk_module=fake_tk, user32_api=_FakeUser32())
    assert host.show_note("Hi", "There", 5.0) is True
    thread = host._thread
    assert thread is not None and thread.daemon is True
    assert host.post("quit") is True
    thread.join(5)
    assert not thread.is_alive()
    assert len(fake_tk.roots) == 1 and fake_tk.roots[0].withdrawn
    assert len(fake_tk.toplevels) == 1

    # Init failure marks host broken, unblocks ask_pin() with None, and notifies dimmer error hook.
    broken_host = desk_helper._UiHost(tk_module=_FakeTk(fail_tk=True), user32_api=_FakeUser32())
    dimmer_errors = []
    assert broken_host.set_dimmer(True, 0.6, lambda: dimmer_errors.append(1)) is True
    assert broken_host.ask_pin() is None
    assert broken_host.broken is True
    assert dimmer_errors == [1]
    assert broken_host.show_note("Nope", "Broken") is False


def test_format_and_parse_vitals_protocol_matches_pi():
    from buddy_helper import protocol as helper_protocol

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "pi"))
    from desk_presence import protocol as pi_protocol

    assert helper_protocol.VITALS_PREFIX == pi_protocol.VITALS_PREFIX == "VITALS "
    assert helper_protocol.VITALS_PATTERN.pattern == pi_protocol.VITALS_PATTERN.pattern

    assert helper_protocol.format_vitals(42, 61) == "VITALS 42 61 - -"
    assert helper_protocol.format_vitals(120, -5, 140, 200) == "VITALS 100 0 100 150"
    assert helper_protocol.format_vitals(10, 20, -3, -9) == "VITALS 10 20 0 0"
    assert helper_protocol.parse_vitals(b"VITALS 42 61 - -\n") == (42, 61, None, None)
    assert helper_protocol.parse_vitals("VITALS 0 100 55 150") == (0, 100, 55, 150)

    for bad in (
        b"VITALS 101 50 - -\n",
        b"VITALS 50 101 - -\n",
        b"VITALS 50 50 101 -\n",
        b"VITALS 50 50 - 151\n",
        b"VITALS 05 50 - -\n",
        b"VITALS 50 50 - -; cmd\n",
        b"VITALS 50 50 - -\r\nPAUSE",
        "VITALS 50 50 - - \u00e9",
        b"VITALS 50 50 - -" + b" " * 30,
    ):
        assert helper_protocol.parse_vitals(bad) is None
        assert pi_protocol.parse_vitals(bad) is None

    for bad_arg in (True, False, 12.5, "12"):
        with pytest.raises(ValueError):
            helper_protocol.format_vitals(bad_arg, 50)  # type: ignore[arg-type]


def test_pc_vitals_sampler_edge_handling():
    from buddy_helper import win32

    # First sample captures baseline and returns None; second computes CPU% delta (kernel includes idle).
    times_seq = iter([
        (1000, 2000, 500),  # baseline
        (1500, 2800, 700),  # d_idle=500, d_kernel=800, d_user=200 -> total=1000, busy=500 -> 50%
        (1500, 2800, 700),  # zero delta -> None
        (1400, 2700, 600),  # negative delta (counter reset) -> None
        (1600, 3000, 700),  # d_idle=200, d_kernel=300, d_user=100 -> total=400, busy=200 -> 50%
    ])
    mem_seq = iter([64, 150])  # second clamped to 100
    sampler = win32.PcVitalsSampler(
        times_reader=lambda: next(times_seq),
        memory_reader=lambda: next(mem_seq),
    )
    assert sampler.sample() is None
    assert sampler.sample() == (50, 64, None, None)
    assert sampler.sample() is None
    assert sampler.sample() is None
    assert sampler.sample() == (50, 100, None, None)

    # Erroring / invalid readers return None cleanly without raising.
    def boom():
        raise OSError("kernel error")

    assert win32.PcVitalsSampler(times_reader=boom, memory_reader=lambda: 50).sample() is None
    bad_mem = win32.PcVitalsSampler(
        times_reader=lambda: (0, 100, 0),
        memory_reader=boom,
    )
    assert bad_mem.sample() is None
    assert bad_mem.sample() is None

    bool_mem = win32.PcVitalsSampler(
        times_reader=lambda: (0, 100, 0),
        memory_reader=lambda: True,
    )
    assert bool_mem.sample() is None
    assert bool_mem.sample() is None

    # Live Windows smoke test: baseline returns None, then a second reading shortly after yields valid tuple or None.
    if sys.platform == "win32":
        live = win32.PcVitalsSampler()
        assert live.sample() is None
        time.sleep(0.05)
        reading = live.sample()
        if reading is not None:
            cpu, ram, gpu, temp = reading
            assert 0 <= cpu <= 100 and 0 <= ram <= 100 and gpu is None and temp is None


def test_helper_emits_vitals_periodically(monkeypatch):
    from buddy_helper import helper as helper_mod

    pc = FakePC(monkeypatch)
    mono = [100.0]
    monkeypatch.setattr(helper_mod.time, "monotonic", lambda: mono[0])

    samples = [
        None,                 # t=100.0 (baseline)
        (33, 58, None, None), # t=105.0
        (44, 60, None, None), # t=110.0 (write timeout tolerated)
        (55, 62, None, None), # t=115.0
    ]

    class FakeSampler:
        def __init__(self):
            self.calls = 0

        def sample(self):
            val = samples[self.calls]
            self.calls += 1
            return val

    stop = threading.Event()
    sampler = FakeSampler()
    helper = desk_helper.Helper(None, stop=stop, clock=lambda: pc.now, vitals_sampler=sampler)

    steps = [102.0, 105.0, 108.0, 110.0, 115.0]
    idx = [0]

    def advance():
        if idx[0] < len(steps):
            mono[0] = steps[idx[0]]
            idx[0] += 1

    port = FakePort([b"\n"] * 5, each_line=advance, done=stop.set)
    helper.port = port
    helper.talk(port, FakeTimeout)

    vitals_lines = [line for line in port.written if line.startswith(b"VITALS ")]
    assert vitals_lines == [
        b"VITALS 33 58 - -\n",
        b"VITALS 44 60 - -\n",
        b"VITALS 55 62 - -\n",
    ]
    assert sampler.calls == 4

    # When Pi isn't reading, vitals emission is skipped without raising.
    helper.pi_not_reading = True
    assert helper.send_vitals(None) is False
    stop.clear()
    port2 = FakePort([], refuse=2, done=stop.set)
    helper.port = port2
    helper.talk(port2, FakeTimeout)
    assert [line for line in port2.written if line.startswith(b"VITALS ")] == []
    assert sampler.calls == 4

    # A write timeout while sending vitals is tolerated without crashing talk().
    helper.pi_not_reading = False
    samples.append((66, 64, None, None))
    stop.clear()
    port3 = FakePort([], done=stop.set)

    def write_vitals_timeout(data):
        if data.startswith(b"VITALS "):
            raise FakeTimeout("Write timeout")
        port3.written.append(data)

    port3.write = write_vitals_timeout
    helper.port = port3
    helper.talk(port3, FakeTimeout)
    assert sampler.calls == 5


# --- the helper as the lock's backup ---


def test_lock_now_locks_an_open_pc_and_leaves_a_locked_one_alone(monkeypatch):
    pc = FakePC(monkeypatch)
    asked = []
    monkeypatch.setattr(desk_helper, "lock_workstation", lambda: asked.append(1) or True)
    helper = desk_helper.Helper(None, stop=threading.Event(), clock=lambda: pc.now, dimmer=FakeDimmer())
    helper.check_pc()
    helper.on_message("LOCK_NOW")
    assert asked == [1]
    pc.locked = True
    helper.check_pc()
    helper.on_message("LOCK_NOW")
    assert asked == [1]


def test_lock_now_says_when_windows_refuses(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="desk_helper")
    pc = FakePC(monkeypatch)
    monkeypatch.setattr(desk_helper, "lock_workstation", lambda: False)
    helper = desk_helper.Helper(None, stop=threading.Event(), clock=lambda: pc.now, dimmer=FakeDimmer())
    helper.check_pc()
    helper.on_message("LOCK_NOW")
    assert caplog.messages[-1].endswith("but Windows refused")
