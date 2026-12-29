"""A whole desk in memory: the real Pi program, the real PC helper, and a pretend PC.

For the day the USB-C splitter arrives, this checks that the two programs understand
each other end to end, with nothing faked between them but the cable and Windows:

- The Pi program (DeskPresence) runs with its real HelperLink and its real
  UsbKeyboard, which writes 8-byte keyboard reports to a file standing in for
  /dev/hidg0.
- The PC helper (pc-helper/desk_helper.py) runs its real Helper class. Its Windows
  readings (is the PC locked, is the lock screen showing, when was the keyboard last
  used) come from the pretend PC.
- The pretend PC reads the keyboard reports the way Windows would: Windows+L locks
  it, keys at the lock screen go into the PIN box, and the right PIN unlocks it.
- The cable carries lines both ways, as the USB serial port does.

One clock runs everything, so a test can play out minutes of desk life in a moment.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import numpy as np

from desk_presence import config, protocol
from desk_presence.app import DeskPresence
from desk_presence.events import EventLog
from desk_presence.faces import Faceprint
from desk_presence.helper_link import HelperLink
from desk_presence.keyboard import KEY_BACKSPACE, KEY_ENTER, KEY_L, LEFT_GUI, LEFT_SHIFT, UsbKeyboard
from fake_faces import IMAGE, YOU, FakeEngine
from helpers import frame, person

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "pc-helper"))
import desk_helper  # noqa: E402


def char_for(modifiers: int, key: int) -> str | None:
    """The letter or digit a keyboard report types, as a US/UK layout reads it."""
    if 0x04 <= key <= 0x1D:
        c = chr(ord("a") + key - 0x04)
        return c.upper() if modifiers & LEFT_SHIFT else c
    if 0x1E <= key <= 0x26:
        return chr(ord("1") + key - 0x1E)
    if key == 0x27:
        return "0"
    return None


START = 1_798_000_000.0


class PretendPC:
    """Windows, as far as the Pi and the helper can tell."""

    def __init__(self, keyboard_file: Path, pin: str):
        self.keyboard_file = keyboard_file
        self.pin = pin
        self.read_to = 0
        self.locked = False
        self.lock_screen = False  # the lock screen itself (not an admin prompt)
        self.pin_box = ""
        self.last_input = -3600.0  # when a person or the Pi last pressed a key
        self.keys_from_pi: list[str] = []  # what Windows saw, by name (never the PIN)
        self.ignore_windows_l = 0  # how many more times Windows ignores Windows+L
        self.helper_can_lock = True  # whether Windows locks when the helper asks it to
        self.helper_lock_asks = 0
        self.clock = lambda: 0.0

    def person_types(self) -> None:
        self.last_input = self.clock()

    def lock_by_hand(self) -> None:
        self.locked = self.lock_screen = True

    def lock_for_helper(self) -> bool:
        """LockWorkStation: Windows says yes, and usually locks."""
        self.helper_lock_asks += 1
        if self.helper_can_lock:
            self.lock_by_hand()
        return True

    def unlock_by_hand(self) -> None:
        self.locked = self.lock_screen = False
        self.pin_box = ""
        self.last_input = self.clock()

    def admin_prompt(self, showing: bool) -> None:
        """An "allow changes?" prompt: locked for the helper, but not the lock screen."""
        self.locked = showing
        self.lock_screen = False

    def read_keyboard(self) -> None:
        data = self.keyboard_file.read_bytes()
        new, self.read_to = data[self.read_to:], len(data)
        for i in range(0, len(new) - len(new) % 8, 8):
            modifiers, key = new[i], new[i + 2]
            if not modifiers and not key:
                continue  # every key let go
            self.last_input = self.clock()
            self._press(modifiers, key)

    def _press(self, modifiers: int, key: int) -> None:
        if modifiers & LEFT_GUI and key == KEY_L:
            self.keys_from_pi.append("Windows+L")
            if self.ignore_windows_l > 0:
                self.ignore_windows_l -= 1
            else:
                self.lock_by_hand()
            return
        if not key:
            self.keys_from_pi.append("Ctrl" if modifiers else "?")
            return
        if key == KEY_ENTER:
            self.keys_from_pi.append("Enter")
            if self.lock_screen and self.pin_box == self.pin:
                self.unlock_by_hand()
            return
        if key == KEY_BACKSPACE:
            self.keys_from_pi.append("Backspace")
            self.pin_box = self.pin_box[:-1]
            return
        c = char_for(modifiers, key)
        self.keys_from_pi.append("key")
        if c is None or not self.lock_screen:
            return
        self.pin_box += c
        # Windows signs in by itself once a digits-only PIN is complete.
        if self.pin.isdigit() and self.pin_box == self.pin:
            self.unlock_by_hand()

    def seconds_since_input(self) -> float:
        return max(0.0, self.clock() - self.last_input)


class Dimmer:
    """The helper's dark sheet over the screen."""

    def __init__(self):
        self.showing = False
        self.times_shown = 0

    def show(self) -> None:
        self.showing = True
        self.times_shown += 1

    def hide(self) -> None:
        self.showing = False


class Wire:
    """One direction of the USB serial cable: whole lines, read by the other end when
    it next looks (as with the real serial port, the writer never waits for the reader)."""

    def __init__(self, deliver):
        self.deliver = deliver
        self.lines: list[str] = []  # everything ever sent, for the tests
        self._waiting: list[str] = []
        self._lock = threading.Lock()

    def write(self, data: bytes) -> int:
        lines = data.decode("ascii").splitlines()
        with self._lock:
            self.lines.extend(lines)
            self._waiting.extend(lines)
        return len(data)

    def flush(self) -> None:
        """The other end reads what has arrived."""
        with self._lock:
            waiting, self._waiting = self._waiting, []
        for line in waiting:
            self.deliver(line.encode("ascii") + b"\n")


class VirtualDesk:
    def __init__(self, tmp_path: Path, monkeypatch, pin: str = "2468", typed_pin: str | None = None, **settings):
        # A real date (December 2026): Windows can't turn times before 1970 into a clock time.
        self.now = START
        self.tmp = tmp_path
        self.keyboard_file = tmp_path / "hidg0"
        self.keyboard_file.write_bytes(b"")
        self.pc = PretendPC(self.keyboard_file, pin)
        self.pc.clock = self.clock
        self.pc.last_input = START - 3600

        # The helper, with Windows replaced by the pretend PC.
        for name, value in {
            "pc_is_locked": lambda: self.pc.locked,
            "lock_screen_showing": lambda: self.pc.lock_screen,
            "seconds_since_input": self.pc.seconds_since_input,
            "play": lambda name, wait=False: None,
            "press_play_pause": lambda: None,
            "lock_workstation": self.pc.lock_for_helper,
        }.items():
            monkeypatch.setattr(desk_helper, name, value, raising=False)
        self.pin_asked = 0

        def ask_pin():
            self.pin_asked += 1
            return typed_pin if typed_pin is not None else pin

        self.notes: list[tuple[str, str]] = []
        self.helper = desk_helper.Helper(
            None, clock=self.clock, ask_pin=ask_pin, dimmer=Dimmer(),
            history=tmp_path / "history.jsonl", habits=tmp_path / "habits.json",
            note=lambda title, text, *a: self.notes.append((title, text)),
        )

        # The Pi, with its real link and keyboard.
        s = config.Settings(
            event_log=str(tmp_path / "events.jsonl"), keyboard_device=str(self.keyboard_file), **settings,
        )
        self.settings = s
        self.engine = FakeEngine()
        faceprint = Faceprint(np.stack([YOU]), np.array([0.12], dtype=np.float32))
        holder: dict = {}
        self.link = HelperLink(
            "virtual", on_pause=lambda: holder["app"].toggle_pause(), clock=self.clock,
            on_pin=lambda p: holder["app"].receive_pin(p),
        )
        keyboard = UsbKeyboard(str(self.keyboard_file))
        self.app = DeskPresence(
            s, keyboard if not s.practice_mode else _practice(keyboard), self.link, EventLog(s.event_log),
            clock=self.clock, face_engine=self.engine, faceprint=faceprint, sleep=self.sleep,
        )
        holder["app"] = self.app

        # The cable.
        self.to_pi = Wire(self.link.handle)
        self.to_pc = Wire(self._to_helper)
        self.link._port = self.to_pc
        self.helper.port = self.to_pi

    def clock(self) -> float:
        return self.now

    def _to_helper(self, line: bytes) -> None:
        message = desk_helper.parse_from_pi(line)
        if message:
            self.helper.on_message(message)

    def _wait_for_pin_box(self) -> None:
        """The helper's PIN box answers at once here (it runs on its own thread)."""
        deadline = time.monotonic() + 5
        while self.helper.pin_box_open and time.monotonic() < deadline:
            time.sleep(0.002)

    def pump(self) -> None:
        """What happens between camera pictures: Windows reads the keyboard, the helper
        reads Windows and tells the Pi."""
        self.pc.read_keyboard()
        self.to_pc.flush()
        self._wait_for_pin_box()
        status = self.helper.pc_status()
        self.helper.send_status(status, TimeoutError)
        self.helper.send_input(desk_helper.seconds_since_input())
        self.to_pi.flush()

    def sleep(self, seconds: float) -> None:
        """The Pi waiting (while it types your PIN, say): time passes and the PC answers."""
        self.now = round(self.now + seconds, 3)
        self.pump()

    def run(self, seconds: float, people=(), step: float = 0.1, typing: bool = False) -> None:
        """Plays `seconds` of camera pictures showing `people`."""
        end = self.now + seconds
        while self.now < end - 1e-9:
            if typing:
                self.pc.person_types()
            self.pump()
            f = frame(self.now, people)
            if self.app.wants_images:
                f.image = IMAGE
            self.app.handle(f)
            self.pump()
            self.now = round(self.now + step, 3)

    def sit(self, seconds: float, **kw) -> None:
        self.run(seconds, [person()], **kw)

    def leave(self, seconds: float, **kw) -> None:
        self.run(seconds, [], **kw)

    def pi_said(self) -> list[str]:
        return [m for m in self.to_pc.lines if m not in protocol.CAMERA.values() and not m.startswith("DAY ")]

    def events(self) -> list[dict]:
        import json

        path = Path(self.settings.event_log)
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def history(self) -> list[dict]:
        import json

        self.helper.finish_grading()
        path = self.tmp / "history.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _practice(_keyboard):
    from desk_presence.keyboard import PracticeKeyboard

    return PracticeKeyboard()
