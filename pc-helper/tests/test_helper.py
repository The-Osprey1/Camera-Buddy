import logging
import os
import shutil
import subprocess
import sys
import threading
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
    assert port.written == [b"UNLOCKED\n", b"INPUT 0\n"]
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
    assert caplog.messages == ["Hand at your ear: pressed Play/Pause", "You waved, and Buddy waved back"]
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
    for msg in ("WARN SECOND_PERSON", "FACE_REFUSED", "UNLOCK_FAILED"):
        helper.on_message(msg)
    assert played == ["someone_behind", "face_refused", "unlock_failed"]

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
