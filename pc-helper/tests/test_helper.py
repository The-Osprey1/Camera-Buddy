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
        monkeypatch.setattr(desk_helper, "pc_is_locked", lambda: self.locked)
        monkeypatch.setattr(desk_helper, "seconds_since_input", lambda: self.idle)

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


def test_all_13_sounds_48khz_padding_no_clipping_and_uniform_loudness():
    import math
    import numpy as np

    expected_cues = {
        "hello", "paused", "resumed", "play_pause", "would_lock", "locking",
        "would_unlock", "unlocking", "someone_behind", "unlock_failed",
        "face_refused", "break_due", "sit_up",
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
