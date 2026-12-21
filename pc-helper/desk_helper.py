"""Desk presence PC helper for Windows.

Runs quietly on the PC and talks to the Pi over the same USB cable:
- every 2 seconds (and the moment it changes) it tells the Pi whether the PC is locked,
  so the Pi never presses keys when the PC is already locked;
- Ctrl+Alt+P pauses the Pi for an hour, or resumes it if paused;
- it chirps for messages from the Pi (paused, resumed, someone behind you, locking, unlocking);
- for face unlock, it tells the Pi when the real Windows lock screen is showing (as opposed
  to an admin prompt, where the Pi must never type), and when the Pi asks, it pops up a box
  for your Windows PIN and hands it to the Pi. The PIN isn't saved or logged anywhere: the
  Pi keeps it in memory only.

It writes what happens to helper.log next to this file: the Pi's messages, when the PC was
locked and unlocked, and how long before each lock the keyboard and mouse were last used.
So in practice mode you can tell a right "would have locked" (you had been gone a while)
from a wrong one (you were typing a second before). The Pi also says what its camera sees
(sitting, standing, nobody, too dark), and those lines sum that up too.

It also tells the Pi how long ago the keyboard or mouse was used, so the Pi never locks
while you're typing, even if its camera loses you. When the Pi says you've left, it dims
the screen for a couple of seconds before the lock; any key or mouse move undims it.

It keeps a short history of locks, held locks and long breaks in history.jsonl, and
    py desk_helper.py --scorecard
grades them: how many locks were wrong, how many breaks were missed, and whether it's
ready to leave practice mode.

It only sends and accepts a few fixed messages, so the cable can't be used to run anything.

Needs Python 3.10+ and pyserial. Double-click start-helper.cmd once: it installs pyserial,
adds the helper to your Startup apps (so it runs without a window each time you log in)
and starts it. Double-click it again after an update to restart the helper.
    py desk_helper.py              runs it in this console instead
    py desk_helper.py --uninstall  stops it and takes it out of your Startup apps
    py desk_helper.py --sounds     plays each of Buddy's sounds and says what it means
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import platform
import re
import struct
import subprocess
import sys
import threading
import time
from array import array
from collections import Counter, deque
from itertools import islice
from logging.handlers import RotatingFileHandler
from pathlib import Path

# The Pi shows up with these USB ids (see pi/setup/usb-gadget.sh).
PI_VENDOR_ID = 0x1D6B
PI_PRODUCT_ID = 0x0104

STATUS_EVERY = 2.0
MAX_LINE = 32
# A message the Pi doesn't take within this long is dropped, so the helper never freezes.
WRITE_TIMEOUT = 1.0
# Keyboard and mouse unused for this long, with the PC unlocked, gets a line in the log
# when you're back, so a time you left and nothing locked shows up too.
LONG_IDLE = 120.0

LOG_NAME = "helper.log"
HISTORY_NAME = "history.jsonl"
FOCUS_CMD_NAME = "focus.cmd"
# Windows "On Call" meeting guard timings (seconds): debounce avoids 1-second glitches,
# and periodic refresh ensures the Pi never gets stuck on a stale CALL ON.
CALL_ON_DEBOUNCE = 2.0
CALL_OFF_DEBOUNCE = 3.0
CALL_REFRESH_EVERY = 10.0
# Allowed Pomodoro focus lengths in minutes (must match pi/desk_presence/protocol.py).
FOCUS_MIN_MINUTES = 1
FOCUS_MAX_MINUTES = 240
FOCUS_MINUTES_PATTERN = re.compile(r"[1-9][0-9]{0,2}")
# Read-only Windows registry paths showing whether any local app currently uses webcam or mic.
CONSENT_STORE_PATHS = (
    r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam",
    r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone",
)
# Security and recovery alerts still chirp while you're on a call; routine chirps stay quiet.
CRITICAL_SOUNDS = frozenset({"someone_behind", "face_refused", "unlock_failed"})
# The dimming lifts by itself after this long, whatever happens.
DIM_MAX = 30.0
# A lock counts as wrong if the keyboard or mouse was used this recently before it...
WRONG_BEFORE = 3.0
# ...or, in practice mode, used again this soon after it (you were still there).
WRONG_AFTER = 5.0
# A live lock unlocked again this soon after probably locked you out while you were there.
WRONG_UNLOCK = 15.0
# A break counts as missed if the camera saw nobody this long and nothing locked.
MISSED_NOBODY = 30.0
# Practice mode can end once this many locks were graded, with both rates under GOAL.
READY_LOCKS = 20
GOAL = 0.05
SHORTCUT_NAME = "Desk presence helper.lnk"
# Marks a running helper, and lets a newer copy ask it to stop. The tests use a name of their
# own, so running them never stops the helper you're using.
SIGNAL_NAME = os.environ.get("DESK_HELPER_SIGNAL", "Local\\DeskPresenceHelper")

TO_PI = {"LOCKED", "LOCK_SCREEN", "UNLOCKED", "PAUSE", "CALL ON", "CALL OFF", "FOCUS START", "FOCUS STOP"}
FROM_PI = {
    "PAUSED": ("Desk presence paused", "paused"),
    "RESUMED": ("Desk presence resumed", "resumed"),
    "WARN SECOND_PERSON": ("Someone is standing behind you", "someone_behind"),
    "LOCKING": ("Locking: you walked away", "locking"),
    "WOULD_LOCK": ("Practice mode: would have locked now", "would_lock"),
    "UNLOCKING": ("Unlocking: it recognized you", "unlocking"),
    "WOULD_UNLOCK": ("Practice mode: would have unlocked now (it recognized you)", "would_unlock"),
    "UNLOCK_FAILED": (
        "Face unlock typed your PIN but the PC stayed locked, so the Pi forgot the PIN. "
        "Unlock by hand once, and it asks for your PIN again",
        "unlock_failed",
    ),
    "FACE_REFUSED": (
        "Face unlock refused a face that looked like a photo or a screen. "
        "It's off until you unlock by hand once",
        "face_refused",
    ),
    # No sound: you may simply not be looking at the screen yet.
    "NOT_RECOGNIZED": ("Face unlock didn't recognize you after you sat down",),
    "NEED_PIN": ("The Pi asked for your PIN, for face unlock",),
    "PIN_OK": ("The Pi has your PIN now (kept in its memory only)",),
    # Dim, then lock. Not logged one by one; would-be locks say if the screen was dimmed.
    "DIM": ("",),
    "UNDIM": ("",),
    "LOCK_HELD TYPING": ("The camera saw nobody, but you were using the keyboard or mouse, so no lock",),
    "LOCK_HELD CALL": ("The camera saw nobody, but you were on a call, so no lock",),
    "GESTURE WAVE": ("You waved, and Buddy waved back", "hello"),
    # A hand at your ear: the helper presses the Play/Pause media key.
    "MEDIA PLAY_PAUSE": ("Hand at your ear: pressed Play/Pause", "play_pause"),
}
PIN_PATTERN = re.compile(r"[A-Za-z0-9]{4,20}")
# "Not now" on the PIN box: don't ask again for this long.
PIN_SNOOZE = 8 * 3600.0
PIN_PROMPT = (
    "Face unlock: so the Pi can unlock this PC when it recognizes you, type your Windows PIN "
    "(the one you type at the lock screen).\n\n"
    "The Pi keeps it in its memory only, never on its card, and forgets it when it's unplugged "
    "or restarts. This PC doesn't keep it either."
)
# What the Pi's camera sees, sent when it changes and once a minute. Not logged one by one;
# the lines for would-be locks and long spells of not using the PC sum them up.
CAMERA = {
    "CAMERA SEATED": "sitting",
    "CAMERA STOOD_UP": "standing",
    "CAMERA AWAY": "nobody",
    "CAMERA TOO_DARK": "too dark",
}
# No word from the camera for this long means it has stopped reporting.
CAMERA_QUIET = 90.0
# The helper's own checks stopping for this long means the PC was asleep.
ASLEEP_GAP = 30.0

log = logging.getLogger("desk_helper")


def parse_from_pi(line: bytes) -> str | None:
    """Return the message if it's one we know, otherwise None."""
    if len(line) > MAX_LINE + 2:
        return None
    try:
        message = line.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    return message if message in FROM_PI or message in CAMERA else None


def valid_pin(pin: str) -> bool:
    return bool(PIN_PATTERN.fullmatch(pin))


def format_focus_start(minutes: int | None = None) -> str | None:
    """Format a validated FOCUS START [min] cable line, or None if invalid."""
    if minutes is None:
        return "FOCUS START"
    if isinstance(minutes, bool) or not isinstance(minutes, int):
        return None
    if not (FOCUS_MIN_MINUTES <= minutes <= FOCUS_MAX_MINUTES):
        return None
    return f"FOCUS START {minutes}"


def validate_focus_command(line: str) -> str | None:
    """Strict allowlist for local/CLI Pomodoro commands (<= MAX_LINE ASCII)."""
    if not isinstance(line, str) or len(line) > MAX_LINE + 2 or not line.isascii():
        return None
    text = line.strip()
    if not text or len(text) > MAX_LINE or "\r" in text or "\n" in text:
        return None
    if text in ("FOCUS START", "FOCUS STOP"):
        return text
    if text.startswith("FOCUS START "):
        raw = text[len("FOCUS START "):]
        if FOCUS_MINUTES_PATTERN.fullmatch(raw):
            minutes = int(raw)
            if FOCUS_MIN_MINUTES <= minutes <= FOCUS_MAX_MINUTES:
                return f"FOCUS START {minutes}"
    return None


def _key_is_active(reg, key) -> bool:
    """True if a ConsentStore app subkey shows active capture (Start > 0 and Stop == 0)."""
    try:
        start, _ = reg.QueryValueEx(key, "LastUsedTimeStart")
        stop, _ = reg.QueryValueEx(key, "LastUsedTimeStop")
    except OSError:
        return False
    return (
        isinstance(start, int) and not isinstance(start, bool) and start > 0
        and isinstance(stop, int) and not isinstance(stop, bool) and stop == 0
    )


def _subkey_names(reg, key) -> list[str]:
    names: list[str] = []
    index = 0
    while True:
        try:
            names.append(reg.EnumKey(key, index))
        except OSError:
            break
        index += 1
    return names


def _consent_store_in_use(reg, paths: tuple[str, ...] = CONSENT_STORE_PATHS) -> bool:
    """Read-only Windows CapabilityAccessManager ConsentStore check (Packaged + NonPackaged).

    Never captures camera/audio, never makes network calls, and never returns or logs app names.
    """
    access = getattr(reg, "KEY_READ", 0x20019)
    root = reg.HKEY_CURRENT_USER
    for store_path in paths:
        try:
            with reg.OpenKey(root, store_path, 0, access) as store:
                for name in _subkey_names(reg, store):
                    try:
                        with reg.OpenKey(store, name, 0, access) as sub:
                            if name.lower() == "nonpackaged":
                                for app_name in _subkey_names(reg, sub):
                                    try:
                                        with reg.OpenKey(sub, app_name, 0, access) as app_key:
                                            if _key_is_active(reg, app_key):
                                                return True
                                    except OSError:
                                        continue
                            elif _key_is_active(reg, sub):
                                return True
                    except OSError:
                        continue
        except OSError:
            continue
    return False


class CallMonitor:
    """Debounces raw webcam/mic-in-use readings so 1-second glitches don't flap CALL ON/OFF."""

    def __init__(self, on_debounce: float = CALL_ON_DEBOUNCE, off_debounce: float = CALL_OFF_DEBOUNCE):
        self.on_debounce = on_debounce
        self.off_debounce = off_debounce
        self.active = False
        self._pending: bool | None = None
        self._pending_since = 0.0

    def reset_pending(self) -> None:
        self._pending = None

    def update(self, raw_active: bool, now: float) -> bool:
        """Feed one raw reading; returns True iff the debounced `active` state changed."""
        if raw_active == self.active:
            self._pending = None
            return False
        if self._pending != raw_active or now < self._pending_since:
            self._pending = raw_active
            self._pending_since = now
            return False
        needed = self.on_debounce if raw_active else self.off_debounce
        if now - self._pending_since >= needed:
            self.active = raw_active
            self._pending = None
            return True
        return False


def span(seconds: float) -> str:
    """A length of time for the log: '8 s', '5 min', '2 h 5 min'."""
    if seconds < 120:
        return f"{seconds:.0f} s"
    minutes = round(seconds / 60)
    if minutes < 120:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60} min"


def last_used(idle: float | None) -> str:
    """'keyboard and mouse last used 8 s ago', or nothing if Windows won't say."""
    return "" if idle is None else f"keyboard and mouse last used {span(idle)} ago"


def aside(*notes: str) -> str:
    """' (a; b)' from whichever notes aren't empty, or nothing."""
    kept = [n for n in notes if n]
    return f" ({'; '.join(kept)})" if kept else ""


class CameraLog:
    """What the Pi's camera saw, second by second, for summing up in the log."""

    KEEP = 6 * 3600  # seconds

    def __init__(self):
        self.seeing: str | None = None  # what it said last
        self.heard_at: float | None = None
        self.changes = 0  # since the last whole second
        self.second: int | None = None
        # (what it saw, how many changes) for each second; None while it wasn't reporting.
        self.seconds: deque[tuple[str | None, int]] = deque(maxlen=self.KEEP)

    def reporting(self, now: float) -> bool:
        return self.heard_at is not None and now - self.heard_at <= CAMERA_QUIET

    def tick(self, now: float) -> None:
        second = int(now)
        if self.second is None or second < self.second:  # first tick, or the clock was set back
            self.second = second
            return
        seeing = self.seeing if self.reporting(now) else None
        for _ in range(min(second - self.second, self.KEEP)):
            self.seconds.append((seeing, self.changes))
            self.changes = 0
        self.second = second

    def heard(self, seeing: str, now: float) -> None:
        self.tick(now)
        if self.seeing is not None and seeing != self.seeing:
            self.changes += 1
        self.seeing, self.heard_at = seeing, now

    def seconds_of(self, seeing: str, since: float, now: float) -> int:
        """How many seconds since then the camera said this."""
        self.tick(now)
        recent = islice(reversed(self.seconds), max(0, int(now) - int(since)))
        return sum(1 for s, _ in recent if s == seeing)

    def summary(self, since: float, now: float) -> str:
        """'sitting 41 s, nobody 19 s, 7 changes' since then, or nothing if the camera never said."""
        if self.heard_at is None:
            return ""
        self.tick(now)
        recent = list(islice(reversed(self.seconds), max(0, int(now) - int(since))))
        if not recent:
            return ""
        parts = []
        for seeing, n in Counter(seeing for seeing, _ in recent).most_common():
            amount = f"{n} s" if len(recent) <= 120 else f"{round(100 * n / len(recent))}%"
            if amount != "0%":
                parts.append(f"{seeing or 'no report'} {amount}")
        changes = sum(c for _, c in recent)
        if changes:
            parts.append(f"{changes} change{'' if changes == 1 else 's'}")
        return ", ".join(parts)


# Buddy's voice: short robot chirps, made on the spot (no sound files), each one different
# so you can tell what happened without looking. A note is (start Hz, end Hz, milliseconds,
# style): "glide" slides smoothly, "blip" is a quick plucked note, "wobble" slides with a
# warble, "buzz" is a rougher tone for "no", and "rest" is a short silence.
#     py desk_helper.py --sounds   plays them all, with what each one means
SOUND_RATE = 22050
SOUND_VOLUME = 0.35
SOUNDS = {
    # name: (what it means, notes)
    "hello": ("You waved: Buddy waves back", [
        (880, 880, 55, "blip"), (0, 0, 25, "rest"), (1175, 1175, 55, "blip"), (0, 0, 30, "rest"),
        (1000, 1650, 170, "wobble"),
    ]),
    "paused": ("Paused (both hands up, or Ctrl+Alt+P)", [
        (900, 640, 120, "glide"), (0, 0, 30, "rest"), (640, 400, 210, "glide"),
    ]),
    "resumed": ("Watching again", [
        (420, 660, 100, "glide"), (0, 0, 25, "rest"), (660, 1080, 150, "glide"),
    ]),
    "play_pause": ("Hand at your ear: Play/Pause", [
        (1319, 1319, 50, "blip"), (0, 0, 35, "rest"), (988, 988, 80, "blip"),
    ]),
    "would_lock": ("Practice: would have locked", [
        (720, 430, 230, "glide"),
    ]),
    "locking": ("Locking: you walked away", [
        (780, 540, 150, "glide"), (0, 0, 40, "rest"), (540, 300, 280, "glide"),
    ]),
    "would_unlock": ("Practice: would have unlocked (it knew you)", [
        (660, 660, 55, "blip"), (880, 880, 55, "blip"), (1320, 1320, 110, "blip"),
    ]),
    "unlocking": ("Unlocking: it knew you", [
        (660, 660, 50, "blip"), (880, 880, 50, "blip"), (1100, 1100, 50, "blip"),
        (1320, 1560, 170, "wobble"),
    ]),
    "someone_behind": ("Someone is standing behind you", [
        (1100, 1300, 100, "wobble"), (0, 0, 45, "rest"), (1100, 1300, 100, "wobble"), (0, 0, 45, "rest"),
        (1300, 900, 170, "wobble"),
    ]),
    "unlock_failed": ("Face unlock failed: unlock by hand once", [
        (560, 330, 450, "wobble"),
    ]),
    "face_refused": ("Face unlock saw a photo or screen, not you", [
        (300, 300, 120, "buzz"), (0, 0, 60, "rest"), (300, 210, 230, "buzz"),
    ]),
}


def make_sound(notes) -> bytes:
    """A short WAV (16-bit, mono) of the notes, built in memory."""
    samples = array("h")
    phase = 0.0
    phase_step = 2 * math.pi / SOUND_RATE
    wobble_step = 2 * math.pi * 11 / SOUND_RATE
    inv_attack = 1.0 / (SOUND_RATE * 0.006)
    scale = 32767 * SOUND_VOLUME * 0.8
    for start, end, ms, style in notes:
        n = int(SOUND_RATE * ms / 1000)
        if style == "rest":
            samples.extend([0] * n)
            continue
        inv_release = 1.0 / (SOUND_RATE * (0.012 if style == "blip" else 0.03))
        ratio = end / start
        denom = max(1, n - 1)
        is_wobble = style == "wobble"
        is_buzz = style == "buzz"
        is_blip = style == "blip"
        for i in range(n):
            t = i / denom
            freq = start * (ratio ** t)  # slides evenly to the ear
            if is_wobble:
                freq *= 1 + 0.06 * math.sin(wobble_step * i)
            phase += phase_step * freq
            if is_buzz:
                wave = sum(math.sin(k * phase) / k for k in (1, 3, 5, 7)) * 0.8
            else:  # a soft, slightly electronic tone
                wave = math.sin(phase) + 0.22 * math.sin(2 * phase) + 0.08 * math.sin(3 * phase)
            level = math.exp(-5.0 * t) if is_blip else 1.0
            level *= min(1.0, i * inv_attack, (n - i) * inv_release)
            samples.append(int(scale * wave * level))
    if sys.byteorder == "big":
        samples.byteswap()
    data = samples.tobytes()
    return (
        b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, SOUND_RATE, SOUND_RATE * 2, 2, 16)
        + b"data" + struct.pack("<I", len(data)) + data
    )


_sound_cache: dict[str, bytes] = {}


def sound(name: str) -> bytes:
    if name not in _sound_cache:
        _sound_cache[name] = make_sound(SOUNDS[name][1])
    return _sound_cache[name]


def play_all_sounds(pause: float = 0.7) -> None:
    for name, (meaning, _notes) in SOUNDS.items():
        print(f"{name:15} {meaning}")
        play(name, wait=True)
        time.sleep(pause)


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    user32.SwitchDesktop.argtypes = [wintypes.HANDLE]
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    DESKTOP_SWITCHDESKTOP = 0x0100

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
    kernel32.GetTickCount.restype = wintypes.DWORD
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenEventW.restype = wintypes.HANDLE
    kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    ERROR_ALREADY_EXISTS = 183
    EVENT_MODIFY_STATE = 0x0002
    SYNCHRONIZE = 0x00100000
    WAIT_OBJECT_0 = 0

    def pc_is_locked() -> bool:
        # While the lock screen is up, this program can't switch to the input desktop.
        # Note: an admin ("allow changes?") prompt looks the same, which is fine for
        # locking (the Pi just won't press anything) but matters for unlock later.
        desktop = user32.OpenInputDesktop(0, False, DESKTOP_SWITCHDESKTOP)
        if not desktop:
            return True
        try:
            return not user32.SwitchDesktop(desktop)
        finally:
            user32.CloseDesktop(desktop)

    wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)

    class WTSINFOEX_LEVEL1_W(ctypes.Structure):
        _fields_ = [
            ("SessionId", wintypes.ULONG),
            ("SessionState", ctypes.c_int),
            ("SessionFlags", wintypes.LONG),
            ("WinStationName", wintypes.WCHAR * 33),
            ("UserName", wintypes.WCHAR * 21),
            ("DomainName", wintypes.WCHAR * 18),
            ("LogonTime", wintypes.LARGE_INTEGER),
            ("ConnectTime", wintypes.LARGE_INTEGER),
            ("DisconnectTime", wintypes.LARGE_INTEGER),
            ("LastInputTime", wintypes.LARGE_INTEGER),
            ("CurrentTime", wintypes.LARGE_INTEGER),
            ("IncomingBytes", wintypes.DWORD),
            ("OutgoingBytes", wintypes.DWORD),
            ("IncomingFrames", wintypes.DWORD),
            ("OutgoingFrames", wintypes.DWORD),
            ("IncomingCompressedBytes", wintypes.DWORD),
            ("OutgoingCompressedBytes", wintypes.DWORD),
        ]

    class WTSINFOEXW(ctypes.Structure):
        _fields_ = [("Level", wintypes.DWORD), ("Data", WTSINFOEX_LEVEL1_W)]

    wtsapi32.WTSQuerySessionInformationW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD),
    ]
    wtsapi32.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    WTS_CURRENT_SESSION = 0xFFFFFFFF
    WTS_SESSION_INFO_EX = 25
    WTS_SESSIONSTATE_LOCK = 0

    def lock_screen_showing() -> bool:
        """Whether Windows itself says this session is locked. An admin prompt also takes
        the screen, but leaves the session unlocked, so the Pi never types into one."""
        buffer, size = ctypes.c_void_p(), wintypes.DWORD()
        if not wtsapi32.WTSQuerySessionInformationW(
            None, WTS_CURRENT_SESSION, WTS_SESSION_INFO_EX, ctypes.byref(buffer), ctypes.byref(size)
        ):
            return False
        try:
            if size.value < ctypes.sizeof(WTSINFOEXW):
                return False
            info = ctypes.cast(buffer, ctypes.POINTER(WTSINFOEXW)).contents
            return info.Level == 1 and info.Data.SessionFlags == WTS_SESSIONSTATE_LOCK
        finally:
            wtsapi32.WTSFreeMemory(buffer)

    def seconds_since_input() -> float | None:
        """How long ago the keyboard or mouse was last used, or None if Windows won't say."""
        info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
        if not user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        # Both count milliseconds since Windows started, and wrap around every 49 days.
        return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000

    class StopSignal:
        """Marks this helper as running, and lets a newer copy ask it to stop."""

        def __init__(self):
            ctypes.set_last_error(0)
            self.handle = kernel32.CreateEventW(None, False, False, SIGNAL_NAME)
            self.other_copy_running = bool(self.handle) and ctypes.get_last_error() == ERROR_ALREADY_EXISTS
            self.stopped = False

        def wait(self, seconds: float) -> bool:
            """Waits up to `seconds`; True as soon as a stop has been asked for."""
            if not self.stopped:
                if self.handle:
                    waited = kernel32.WaitForSingleObject(self.handle, int(seconds * 1000))
                    self.stopped = waited == WAIT_OBJECT_0
                else:
                    time.sleep(seconds)
            return self.stopped

        def is_set(self) -> bool:
            return self.wait(0)

    def stop_running_helper(timeout: float = 10.0) -> bool | None:
        """Asks a running helper to stop and waits until it has.

        None: none was running. True: it stopped. False: it didn't stop in time.
        """
        handle = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, SIGNAL_NAME)
        if not handle:
            return None
        kernel32.SetEvent(handle)
        kernel32.CloseHandle(handle)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(0.2)
            # The signal goes away once the helper has closed, and let go of the COM port.
            handle = kernel32.OpenEventW(SYNCHRONIZE, False, SIGNAL_NAME)
            if not handle:
                return True
            kernel32.CloseHandle(handle)
        return False

    def press_play_pause() -> None:
        """The keyboard's Play/Pause media key, which music and video players follow."""
        VK_MEDIA_PLAY_PAUSE, KEYEVENTF_KEYUP = 0xB3, 0x0002
        user32.keybd_event(VK_MEDIA_PLAY_PAUSE, 0, 0, 0)
        user32.keybd_event(VK_MEDIA_PLAY_PAUSE, 0, KEYEVENTF_KEYUP, 0)

    _sound_lock = threading.Lock()

    def play(name: str, wait: bool = False) -> None:
        """Plays one of Buddy's sounds, in the background unless wait is set."""
        import winsound

        def run():
            with _sound_lock:  # one at a time, in order
                try:
                    winsound.PlaySound(sound(name), winsound.SND_MEMORY | winsound.SND_NODEFAULT)
                except RuntimeError:  # no sound device
                    pass

        if wait:
            run()
        else:
            threading.Thread(target=run, daemon=True).start()

    def watch_hotkey(on_press) -> None:
        """Ctrl+Alt+P anywhere in Windows calls on_press."""
        MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x0001, 0x0002, 0x4000
        WM_HOTKEY = 0x0312

        def loop():
            if not user32.RegisterHotKey(None, 1, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("P")):
                log.warning("Ctrl+Alt+P is already used by another program; pause hotkey is off")
                return
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    on_press()

        threading.Thread(target=loop, name="hotkey", daemon=True).start()

    def watch_focus_hotkeys(on_start, on_stop) -> None:
        """Ctrl+Alt+F starts a Pomodoro focus block; Ctrl+Alt+Shift+F stops it."""
        MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x0001, 0x0002, 0x0004, 0x4000
        WM_HOTKEY = 0x0312

        def loop():
            start_ok = bool(user32.RegisterHotKey(None, 2, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("F")))
            if not start_ok:
                log.warning("Ctrl+Alt+F is already used by another program; focus start hotkey is off")
            stop_ok = bool(user32.RegisterHotKey(None, 3, MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, ord("F")))
            if not stop_ok:
                log.warning("Ctrl+Alt+Shift+F is already used by another program; focus stop hotkey is off")
            if not (start_ok or stop_ok):
                return
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    if msg.wParam == 2:
                        on_start()
                    elif msg.wParam == 3:
                        on_stop()

        threading.Thread(target=loop, name="focus-hotkey", daemon=True).start()

    def call_in_progress() -> bool:
        """True if Windows reports any local app currently using the webcam or microphone."""
        import winreg

        return _consent_store_in_use(winreg)

    def helper_is_running() -> bool:
        """True if another copy of the helper is currently running on this PC."""
        handle = kernel32.OpenEventW(SYNCHRONIZE, False, SIGNAL_NAME)
        if not handle:
            return False
        kernel32.CloseHandle(handle)
        return True

    def startup_folder() -> Path:
        """The folder of programs Windows starts when you log in."""
        import winreg

        key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                return Path(os.path.expandvars(winreg.QueryValueEx(k, "Startup")[0]))
        except OSError:
            return Path(os.environ["APPDATA"], "Microsoft", "Windows", "Start Menu", "Programs", "Startup")

    def make_shortcut(link: Path, target: Path, arguments: str, folder: Path) -> None:
        # PowerShell makes the shortcut. The paths go in through the environment, so
        # nothing in them needs quoting.
        command = (
            "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:DP_LINK); "
            "$s.TargetPath = $env:DP_TARGET; $s.Arguments = $env:DP_ARGUMENTS; "
            "$s.WorkingDirectory = $env:DP_FOLDER; $s.Description = 'Desk presence helper'; $s.Save()"
        )
        env = dict(os.environ, DP_LINK=str(link), DP_TARGET=str(target), DP_ARGUMENTS=arguments, DP_FOLDER=str(folder))
        link.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            env=env, check=True, capture_output=True, timeout=60,
        )
        if not link.exists():
            raise OSError("Windows didn't make the shortcut")

    def start_in_background(program: Path, script: Path) -> None:
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        options = dict(
            cwd=script.parent, close_fds=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            # Outside this window's group of programs, so closing the window leaves it running.
            subprocess.Popen([str(program), str(script)], creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
        except OSError:
            subprocess.Popen([str(program), str(script)], creationflags=flags, **options)

    class ScreenDimmer:
        """A see-through dark sheet over every screen. Clicks and keys pass straight through it,
        it never takes the focus, and it goes away with the helper."""

        ALPHA = 0.6

        def __init__(self):
            self.showing = False
            self.broken = False
            self._want = False
            self._thread: threading.Thread | None = None

        def show(self) -> None:
            if self.broken:
                return
            self._want = self.showing = True
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="dimmer", daemon=True)
                self._thread.start()

        def hide(self) -> None:
            self._want = self.showing = False

        def _run(self) -> None:
            try:
                import tkinter as tk

                SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
                GWL_EXSTYLE, SW_HIDE, SW_SHOWNOACTIVATE = -20, 0, 4
                WS_EX = 0x00080000 | 0x00000020 | 0x00000080 | 0x08000000  # layered, click-through, no taskbar, no focus
                m = user32.GetSystemMetrics
                x, y = m(SM_XVIRTUALSCREEN), m(SM_YVIRTUALSCREEN)
                w, h = m(SM_CXVIRTUALSCREEN), m(SM_CYVIRTUALSCREEN)
                root = tk.Tk()
                root.overrideredirect(True)
                root.attributes("-alpha", 0.0)
                root.attributes("-topmost", True)
                root.configure(bg="black")
                root.geometry(f"{w}x{h}{x:+d}{y:+d}")
                tk.Label(
                    root, text="Stepping away? The PC locks in a moment. Move the mouse to stay.",
                    fg="white", bg="black", font=("Segoe UI", 20),
                ).place(relx=0.5, rely=0.85, anchor="center")
                root.update()
                hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
                user32.SetWindowLongW(hwnd, GWL_EXSTYLE, user32.GetWindowLongW(hwnd, GWL_EXSTYLE) | WS_EX)
                user32.ShowWindow(hwnd, SW_HIDE)
                root.attributes("-alpha", self.ALPHA)
                shown = [False]

                def poll():
                    if self._want != shown[0]:
                        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE if self._want else SW_HIDE)
                        if self._want:
                            root.attributes("-topmost", True)
                        shown[0] = self._want
                    root.after(100, poll)

                poll()
                root.mainloop()
            except Exception:
                log.exception("Dimming the screen didn't work, so it's off until the helper restarts")
                self.broken = True
                self.showing = False

else:  # lets the file be imported for tests on other systems

    class ScreenDimmer:
        def __init__(self):
            self.showing = False

        def show(self) -> None:
            self.showing = True

        def hide(self) -> None:
            self.showing = False

    def pc_is_locked() -> bool:
        return False

    def lock_screen_showing() -> bool:
        return False

    def seconds_since_input() -> float | None:
        return None

    class StopSignal:
        other_copy_running = False

        def __init__(self):
            self.event = threading.Event()

        def wait(self, seconds: float) -> bool:
            return self.event.wait(seconds)

        def is_set(self) -> bool:
            return self.event.is_set()

    def play(name: str, wait: bool = False) -> None:
        sound(name)  # still built, so the tests catch a broken sound

    def press_play_pause() -> None:
        pass

    def watch_hotkey(on_press) -> None:
        pass

    def watch_focus_hotkeys(on_start, on_stop) -> None:
        pass

    def call_in_progress() -> bool:
        return False

    def helper_is_running() -> bool:
        return False


def ask_for_pin() -> str | None:
    """A small box for your Windows PIN. Returns it, or None for "Not now"."""
    import tkinter as tk

    result: dict[str, str] = {}
    root = tk.Tk()
    root.title("Desk presence")
    root.attributes("-topmost", True)
    root.resizable(False, False)
    tk.Label(root, text=PIN_PROMPT, justify="left", wraplength=380).pack(padx=16, pady=(16, 8))
    entry = tk.Entry(root, show="*", width=24)
    entry.pack(padx=16)
    problem = tk.Label(root, text="", fg="#b00020")
    problem.pack(padx=16)

    def give(_event=None):
        pin = entry.get().strip()
        if not valid_pin(pin):
            problem.config(text="That isn't a PIN: it's 4 to 20 letters and digits.")
            return
        result["pin"] = pin
        root.destroy()

    buttons = tk.Frame(root)
    buttons.pack(padx=16, pady=(8, 16), anchor="e")
    tk.Button(buttons, text="Not now", command=root.destroy).pack(side="right", padx=(8, 0))
    tk.Button(buttons, text="Give it to the Pi", command=give, default="active").pack(side="right")
    root.bind("<Return>", give)
    root.bind("<Escape>", lambda _event: root.destroy())
    root.after(200, entry.focus_force)
    root.mainloop()
    return result.get("pin")


def find_pi_port() -> str | None:
    from serial.tools import list_ports

    for port in list_ports.comports():
        if port.vid == PI_VENDOR_ID and port.pid == PI_PRODUCT_ID:
            return port.device
    return None


class Helper:
    def __init__(
        self, port_name: str | None, stop: StopSignal | None = None, clock=time.time, ask_pin=ask_for_pin,
        dimmer=None, history: Path | None = None, command_file: Path | None = None,
        call_monitor: CallMonitor | None = None,
    ):
        self.port_name = port_name
        self.stop = stop or StopSignal()
        self.clock = clock
        self.port = None
        self.write_lock = threading.Lock()
        self.locked: bool | None = None
        self.locked_at = 0.0
        # When you last used the keyboard or mouse, while they've been unused for LONG_IDLE.
        self.idle_from: float | None = None
        self.ask_pin = ask_pin
        self.pin_box_open = False
        self.pin_snoozed_until = 0.0
        self.camera = CameraLog()
        # Since when the camera has said nothing, once that's written down.
        self.camera_quiet_since: float | None = None
        # Since when the Pi could hear the helper (connected, and the PC awake).
        self.awake_since = clock()
        self.last_check: float | None = None
        self.pi_not_reading = False
        self.dimmer = dimmer if dimmer is not None else ScreenDimmer()
        self.dimmed_at: float | None = None
        self.history = history
        self.command_file = command_file
        self.call_monitor = call_monitor if call_monitor is not None else CallMonitor()
        self.last_lock_at: float | None = None
        # A lock waiting to be graded, once it's clear whether you were still there.
        self.grading: dict | None = None

    @property
    def on_call(self) -> bool:
        """True while the debounced local mic/webcam check says you're on a call."""
        return self.call_monitor.active

    def _write(self, line: str) -> None:
        with self.write_lock:
            if self.port is not None:
                self.port.write((line + "\n").encode("ascii"))

    def send(self, message: str) -> None:
        assert message in TO_PI
        self._write(message)

    def send_input(self, idle: float | None) -> None:
        """Tells the Pi how long ago the keyboard or mouse was used, so it never locks while you type."""
        if idle is None:
            return
        self._write(f"INPUT {min(int(idle), 999999)}")

    def send_call(self, active: bool) -> None:
        """Tells the Pi whether a call is currently active on this PC."""
        self.send("CALL ON" if active else "CALL OFF")

    def send_focus_start(self, minutes: int | None = None) -> bool:
        """Starts a Pomodoro focus session on the Pi (default or 1..240 minutes)."""
        command = format_focus_start(minutes)
        if command is None:
            return False
        self._write(command)
        return True

    def send_focus_stop(self) -> None:
        """Stops any active Pomodoro focus or break timer on the Pi."""
        self.send("FOCUS STOP")

    def record(self, kind: str, **details) -> None:
        """Adds one line to history.jsonl, for the scorecard."""
        if self.history is None:
            return
        entry = {"at": round(self.clock(), 1), "kind": kind, **details}
        try:
            with open(self.history, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError as e:
            log.warning("Could not write the history: %s", e)

    def dim(self) -> None:
        if self.locked is False and not self.dimmer.showing:
            self.dimmer.show()
            self.dimmed_at = self.clock()

    def undim(self) -> None:
        if self.dimmer.showing:
            self.dimmer.hide()
        self.dimmed_at = None

    def send_pin(self, pin: str) -> None:
        if not valid_pin(pin):
            return
        self._write(f"PIN {pin}")

    def offer_pin_box(self) -> None:
        """Shows the PIN box, unless one is open, you said "Not now" lately, or the PC is locked."""
        if self.pin_box_open or self.locked is not False or self.clock() < self.pin_snoozed_until:
            return
        self.pin_box_open = True

        def run():
            try:
                pin = self.ask_pin()
                if pin is None:
                    self.pin_snoozed_until = self.clock() + PIN_SNOOZE
                    log.info("PIN box: not now (it asks again in %s)", span(PIN_SNOOZE))
                    return
                try:
                    self.send_pin(pin)
                except Exception as e:  # cable pulled mid-write
                    log.warning("Could not reach the Pi: %s", e)
                else:
                    log.info("Gave your PIN to the Pi")
            except Exception:
                log.exception("The PIN box didn't work")
                self.pin_snoozed_until = self.clock() + PIN_SNOOZE
            finally:
                self.pin_box_open = False

        threading.Thread(target=run, name="pin-box", daemon=True).start()

    def request_pause(self) -> None:
        log.info("Pause switch pressed")
        try:
            self.send("PAUSE")
        except Exception as e:  # cable pulled mid-write
            log.warning("Could not reach the Pi: %s", e)

    def request_focus_start(self, minutes: int | None = None) -> None:
        command = format_focus_start(minutes)
        if command is None:
            log.warning("Ignoring invalid focus length: %r", minutes)
            return
        log.info("Focus timer start requested (%s)", f"{minutes} min" if minutes is not None else "default")
        try:
            self._write(command)
        except Exception as e:  # cable pulled mid-write
            log.warning("Could not reach the Pi: %s", e)

    def request_focus_stop(self) -> None:
        log.info("Focus timer stop requested")
        try:
            self.send("FOCUS STOP")
        except Exception as e:  # cable pulled mid-write
            log.warning("Could not reach the Pi: %s", e)

    def check_call(self, now: float) -> bool:
        """Updates debounced call state from the local mic/webcam check."""
        changed = self.call_monitor.update(bool(call_in_progress()), now)
        if changed:
            if self.call_monitor.active:
                log.info("On a call (camera or microphone in use); keeping routine sounds quiet")
            else:
                log.info("Call ended")
        return self.call_monitor.active

    def flush_pending_commands(self, write_timeout: type[Exception]) -> None:
        """Forwards any validated CLI focus command written for this running helper."""
        if self.command_file is None or self.pi_not_reading or self.port is None:
            return
        try:
            with open(self.command_file, "rb") as f:
                raw = f.read(256)
        except OSError:
            return
        try:
            self.command_file.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            text = raw.decode("ascii")
        except UnicodeDecodeError:
            return
        for line in text.splitlines():
            cmd = validate_focus_command(line)
            if cmd is not None:
                try:
                    self._write(cmd)
                except write_timeout:
                    pass

    def on_message(self, message: str) -> None:
        now = self.clock()
        if message in CAMERA:
            if self.camera_quiet_since is not None:
                log.info("The Pi's camera is reporting again after %s", span(now - self.camera_quiet_since))
                self.camera_quiet_since = None
            self.camera.heard(CAMERA[message], now)
            return
        text, *noise = FROM_PI[message]
        if message == "NEED_PIN":
            self.offer_pin_box()
            return
        if message == "DIM":
            self.dim()
            return
        if message == "UNDIM":
            self.undim()
            return
        if message == "MEDIA PLAY_PAUSE":
            if self.locked is not False:
                return  # only press once confirmed unlocked
            press_play_pause()
        idle = seconds_since_input()
        if message == "LOCK_HELD TYPING":
            self.record("held", input_age=idle)
        if message in ("WOULD_LOCK", "LOCKING"):
            dimmed = self.dimmed_at is not None
            self.undim()
            seen = self.camera.summary(now - 60, now)
            text += aside(
                last_used(idle), seen and f"camera in the last minute: {seen}", "screen dimmed first" if dimmed else ""
            )
            if self.locked:
                # The Pi never locks a PC it knows is locked.
                text += ", but the PC was already locked: is the Pi hearing the helper?"
            else:
                self.last_lock_at = now
                self.finish_grading()
                self.grading = {
                    "at": now, "practice": message == "WOULD_LOCK", "input_age": idle, "dimmed": dimmed,
                    "wrong": idle is not None and idle < WRONG_BEFORE,
                }
        log.info(text)
        if noise and (not self.on_call or noise[0] in CRITICAL_SOUNDS):
            play(noise[0])

    def pc_status(self) -> str:
        """LOCK_SCREEN, LOCKED (an admin prompt, say) or UNLOCKED, for the Pi."""
        if not self.check_pc():
            return "UNLOCKED"
        return "LOCK_SCREEN" if lock_screen_showing() else "LOCKED"

    def check_pc(self) -> bool:
        """Whether the PC is locked. Writes down locks, unlocks and long spells of not using it."""
        locked = pc_is_locked()
        idle = seconds_since_input()
        now = self.clock()
        if self.last_check is not None and now - self.last_check > ASLEEP_GAP:
            self.awake_since = now  # the PC was asleep, so the Pi couldn't hear the helper
            self.call_monitor.reset_pending()
        self.last_check = now
        self.check_call(now)
        self.camera.tick(now)
        if self.dimmed_at is not None and (
            locked or now - self.dimmed_at > DIM_MAX or (idle is not None and idle < now - self.dimmed_at)
        ):
            self.undim()  # you touched the keyboard or mouse, it locked, or it's been too long
        self.grade(locked, idle, now)
        if locked != self.locked:
            if locked:
                log.info("PC locked%s", aside(last_used(idle)))
            elif self.locked:
                log.info("PC unlocked after %s", span(now - self.locked_at))
            self.locked, self.locked_at = locked, now
        if locked or idle is None:
            self.idle_from = None
        elif idle >= LONG_IDLE:
            if self.idle_from is None:
                self.idle_from = now - idle
        elif self.idle_from is not None:
            since = time.strftime("%H:%M:%S", time.localtime(self.idle_from))
            seen = self.camera.summary(self.idle_from, now)
            unused = max(0.0, now - idle - self.idle_from)
            self.record(
                "spell", seconds=round(unused),
                nobody=self.camera.seconds_of("nobody", self.idle_from, now) if self.camera.heard_at else None,
                locked=self.last_lock_at is not None and self.last_lock_at >= self.idle_from,
            )
            log.info(
                "Keyboard and mouse used again after %s unused%s",
                span(unused),
                aside(f"since {since}", seen and f"camera: {seen}"),
            )
            self.idle_from = None
        self.check_camera(now)
        return locked

    def grade(self, locked: bool, idle: float | None, now: float) -> None:
        """Marks the lock being graded wrong if you were plainly still there, and records it when it's clear."""
        g = self.grading
        if g is None:
            return
        after = now - g["at"]
        if g["practice"] and after <= WRONG_AFTER and idle is not None and idle < after - 0.5:
            g["wrong"] = True  # you used the PC again straight after a would-be lock
        if not g["practice"] and not locked and self.locked and after <= WRONG_UNLOCK:
            g["wrong"] = True  # unlocked again straight away
        if after > (WRONG_AFTER if g["practice"] else WRONG_UNLOCK):
            self.finish_grading()

    def finish_grading(self) -> None:
        g, self.grading = self.grading, None
        if g is not None:
            at = g.pop("at")
            self.record("lock", **g, when=at)

    def check_camera(self, now: float) -> None:
        """Writes down, once, that the Pi's camera has stopped reporting."""
        if self.camera.heard_at is None or self.camera_quiet_since is not None:
            return
        since = max(self.camera.heard_at, self.awake_since)
        if now - since > CAMERA_QUIET:
            at = time.strftime("%H:%M:%S", time.localtime(since))
            log.info("The Pi's camera has said nothing since %s: is desk presence running on the Pi?", at)
            self.camera_quiet_since = since

    def run_connected(self, name: str) -> None:
        import serial

        with serial.Serial(name, timeout=0.2, write_timeout=WRITE_TIMEOUT) as port:
            with self.write_lock:
                self.port = port
            log.info("Connected to the Pi on %s", name)
            try:
                self.talk(port, serial.SerialTimeoutException)
            finally:
                with self.write_lock:
                    self.port = None

    def talk(self, port, write_timeout: type[Exception]) -> None:
        """Tells the Pi whether the PC is locked and handles what it says, until stopped."""
        self.awake_since = self.clock()
        last_sent, last_state = 0.0, None
        last_call_sent_at, last_call_sent_state = float("-inf"), None
        while not self.stop.is_set():
            status = self.pc_status()
            now = time.monotonic()
            if status != last_state or now - last_sent >= STATUS_EVERY:
                self.send_status(status, write_timeout)
                if not self.pi_not_reading:
                    try:
                        self.send_input(seconds_since_input())
                    except write_timeout:
                        pass
                last_sent, last_state = now, status
            if not self.pi_not_reading:
                now_clock = self.clock()
                on_call = self.on_call
                if on_call != last_call_sent_state:
                    if on_call:
                        try:
                            self.send_call(True)
                        except write_timeout:
                            pass
                        else:
                            last_call_sent_state, last_call_sent_at = True, now_clock
                    elif last_call_sent_state is True:
                        try:
                            self.send_call(False)
                        except write_timeout:
                            pass
                        else:
                            last_call_sent_state, last_call_sent_at = False, now_clock
                    else:
                        last_call_sent_state = False
                elif on_call:
                    if now_clock < last_call_sent_at:
                        last_call_sent_at = now_clock
                    if now_clock - last_call_sent_at >= CALL_REFRESH_EVERY:
                        try:
                            self.send_call(True)
                        except write_timeout:
                            pass
                        else:
                            last_call_sent_at = now_clock
                self.flush_pending_commands(write_timeout)
            line = port.readline(MAX_LINE + 2)
            if line:
                message = parse_from_pi(line)
                if message:
                    self.on_message(message)

    def send_status(self, status: str, write_timeout: type[Exception]) -> None:
        try:
            self.send(status)
        except write_timeout:
            if not self.pi_not_reading:
                log.info("The Pi isn't taking messages: is desk presence running on the Pi?")
                self.pi_not_reading = True
            return
        if self.pi_not_reading:
            log.info("The Pi is taking messages again")
            self.pi_not_reading = False

    def run(self) -> None:
        import serial

        watch_hotkey(self.request_pause)
        if not self.stop.is_set():
            watch_focus_hotkeys(self.request_focus_start, self.request_focus_stop)
        waiting_logged = False
        last_problem = None
        try:
            while not self.stop.is_set():
                name = self.port_name or find_pi_port()
                if name is None:
                    if not waiting_logged:
                        log.info("Waiting for the Pi to be plugged in...")
                        waiting_logged, last_problem = True, None
                    self.stop.wait(3)
                    continue
                waiting_logged = False
                try:
                    self.run_connected(name)
                except (OSError, serial.SerialException) as e:
                    if str(e) != last_problem:  # once, not every 3 seconds
                        log.info("Lost the Pi (%s); will reconnect", e)
                        last_problem = str(e)
                    self.stop.wait(3)
                except Exception as e:
                    if repr(e) != last_problem:
                        log.exception("Something went wrong; starting over")
                        last_problem = repr(e)
                    self.stop.wait(3)
        finally:
            self.finish_grading()
        log.info("Stopped")


def read_history(path: Path) -> list[dict]:
    entries = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(entry, dict) and isinstance(entry.get("at"), (int, float)):
                    entries.append(entry)
    except OSError:
        pass
    return entries


def percent(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole else "-"


def scorecard(entries: list[dict], now: float, days: int = 7) -> str:
    """Grades the last few days of locks and breaks against the goals for leaving practice mode."""
    since = now - days * 86400
    rows: dict[str, Counter] = {}
    to_lock: list[float] = []
    for e in entries:
        if e["at"] < since:
            continue
        day = time.strftime("%a %b %d", time.localtime(e["at"]))
        c = rows.setdefault(day, Counter())
        if e.get("kind") == "lock":
            c["locks"] += 1
            if e.get("wrong"):
                c["wrong"] += 1
            elif isinstance(e.get("input_age"), (int, float)):
                to_lock.append(e["input_age"])
        elif e.get("kind") == "held":
            c["held"] += 1
        elif e.get("kind") == "spell" and not e.get("locked"):
            if isinstance(e.get("nobody"), (int, float)) and e["nobody"] >= MISSED_NOBODY:
                c["missed"] += 1
    total = sum(rows.values(), Counter())
    out = [f"Desk presence scorecard, last {days} days", ""]
    if not rows:
        return "\n".join(out + ["Nothing yet: the history fills in as the Pi watches your desk."])
    out.append(f"{'':<12}{'locks':>7}{'wrong':>7}{'held':>7}{'missed':>8}")
    for day, c in list(rows.items()) + [("Total", total)]:
        out.append(f"{day:<12}{c['locks']:>7}{c['wrong']:>7}{c['held']:>7}{c['missed']:>8}")
    right = total["locks"] - total["wrong"]
    breaks = right + total["missed"]
    wrong_ok = total["locks"] > 0 and total["wrong"] / total["locks"] < GOAL
    missed_ok = breaks > 0 and total["missed"] / breaks < GOAL
    out += [
        "",
        f"Wrong locks    {total['wrong']} of {total['locks']} ({percent(total['wrong'], total['locks'])})"
        f"   goal under {GOAL:.0%}  {'OK' if wrong_ok else 'not yet'}",
        f"Missed breaks  {total['missed']} of {breaks} ({percent(total['missed'], breaks)})"
        f"   goal under {GOAL:.0%}  {'OK' if missed_ok else 'not yet'}",
        f"Held locks     {total['held']} (the camera lost you while you were typing)",
    ]
    if to_lock:
        out.append(f"Time to lock   {sum(to_lock) / len(to_lock):.1f} s on average after your last key or mouse move")
    ready = wrong_ok and missed_ok and total["locks"] >= READY_LOCKS
    need = "" if total["locks"] >= READY_LOCKS else f" (needs at least {READY_LOCKS} locks to judge)"
    out.append(f"Ready for real locking: {'yes' if ready else 'not yet'}{need}")
    out += [
        "",
        "Wrong: you used the keyboard or mouse within 3 s before it, or straight after it.",
        "Missed: a break of 2 min or more where the camera saw nobody for 30 s and nothing locked.",
    ]
    return "\n".join(out)


def log_file() -> Path:
    """helper.log next to this file, or in %LOCALAPPDATA%\\DeskPresence if this folder is read-only."""
    here = Path(__file__).resolve().with_name(LOG_NAME)
    try:
        with open(here, "a", encoding="utf-8"):
            return here
    except OSError:
        folder = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "DeskPresence"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / LOG_NAME


def windowless_python() -> Path:
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    return pythonw if pythonw.exists() else Path(sys.executable)


def follow(path: Path, start: int, timeout: float) -> str:
    """Shows what a helper that just started writes to the log, until it says how it's doing."""
    outcomes = ("Connected to the Pi", "Waiting for the Pi", "Lost the Pi", "stopped because of an error")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.5)
        try:
            with open(path, "rb") as f:
                f.seek(start)
                chunk = f.read()
        except OSError:
            continue
        chunk = chunk[: chunk.rfind(b"\n") + 1]  # whole lines only
        start += len(chunk)
        for line in chunk.decode("utf-8", "replace").splitlines():
            print("    " + line)
            for outcome in outcomes:
                if outcome in line:
                    return outcome
    return ""


def install(startup: Path | None = None) -> int:
    """Adds the helper to Startup apps and starts it in the background, in place of a running copy."""
    if sys.platform != "win32":
        print("The helper only runs on Windows.")
        return 1
    try:
        import serial  # noqa: F401
    except ImportError:
        print("Error: 'pyserial' is not installed. Please install it with: pip install pyserial")
        return 1
    script = Path(__file__).resolve()
    program = windowless_python()
    try:
        make_shortcut((startup or startup_folder()) / SHORTCUT_NAME, program, f'"{script}"', script.parent)
        print("Added the helper to your Startup apps, so it starts by itself (without a window) when you log in.")
    except (OSError, subprocess.SubprocessError) as e:
        print(f"Couldn't add the helper to your Startup apps ({e}).")
        print("After you next log in, double-click start-helper.cmd again.")
    stopped = stop_running_helper()
    if stopped is False:
        print("The helper that was already running didn't stop. Restart the PC, and it starts by itself.")
        return 1
    if stopped:
        print("Stopped the copy that was already running.")
    path = log_file()
    start = path.stat().st_size
    start_in_background(program, script)
    print("Started it. It says:")
    said = follow(path, start, timeout=20)
    if said == "Connected to the Pi":
        print("All set: it hears the Pi. You can close this window.")
        print("It chirps when the Pi would have locked the PC, and keeps a log in helper.log in this folder.")
    elif said == "Waiting for the Pi":
        print("It's running, and it connects by itself once the Pi is plugged in. You can close this window.")
    elif said == "Lost the Pi":
        print("It's running but can't talk to the Pi yet (see the line above). It keeps trying.")
    else:
        print("It didn't start properly, so here it is in this window instead, to show why:")
        return 1
    return 0


def uninstall(startup: Path | None = None) -> int:
    """Stops the helper and takes it out of Startup apps."""
    if sys.platform != "win32":
        print("The helper only runs on Windows.")
        return 1
    link = (startup or startup_folder()) / SHORTCUT_NAME
    stopped = stop_running_helper()
    if link.exists():
        link.unlink()
        print("Took the helper out of your Startup apps.")
    if stopped is False:
        print("It didn't stop. Restarting the PC will stop it.")
        return 1
    print("Stopped it." if stopped else "It wasn't running.")
    return 0


def send_focus_cli(
    command: str, port_name: str | None = None, command_file: Path | None = None
) -> int:
    """Sends a validated FOCUS START [min] / FOCUS STOP line to the Pi or the running helper."""
    validated = validate_focus_command(command)
    if validated is None:
        print(f"Invalid focus command: {command!r} (minutes must be 1 to {FOCUS_MAX_MINUTES}).")
        return 2
    if port_name is None and helper_is_running():
        target_file = command_file or log_file().with_name(FOCUS_CMD_NAME)
        tmp_file = target_file.with_name(target_file.name + ".tmp")
        try:
            tmp_file.write_text(validated + "\n", encoding="ascii")
            os.replace(tmp_file, target_file)
        except OSError as e:
            try:
                tmp_file.unlink(missing_ok=True)
            except OSError:
                pass
            print(f"Could not pass the focus command to the running helper: {e}")
            return 1
        print(f"Sent to the running helper: {validated}")
        return 0
    try:
        import serial
    except ImportError:
        print("Error: 'pyserial' is not installed. Please install it with: pip install pyserial")
        return 1
    target_port = port_name or find_pi_port()
    if target_port is None:
        print("Could not find the Pi's USB port (use --port COMx if it uses another port).")
        return 1
    try:
        with serial.Serial(target_port, timeout=0.5, write_timeout=WRITE_TIMEOUT) as port:
            port.write((validated + "\n").encode("ascii"))
    except (OSError, serial.SerialException) as e:
        print(f"Could not send focus command on {target_port}: {e}")
        return 1
    print(f"Sent to the Pi on {target_port}: {validated}")
    return 0


_DEFAULT_FOCUS = object()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Desk presence PC helper")
    parser.add_argument("--port", help="COM port of the Pi, for example COM5 (found automatically if left out)")
    parser.add_argument("--install", action="store_true", help="start it in the background now and at every login")
    parser.add_argument("--uninstall", action="store_true", help="stop it, and stop it starting at login")
    parser.add_argument("--sounds", action="store_true", help="play each of Buddy's sounds, with what it means")
    parser.add_argument("--scorecard", nargs="?", type=int, const=7, metavar="DAYS",
                        help="grade the locks and breaks of the last few days (7 if not given)")
    focus_group = parser.add_mutually_exclusive_group()
    focus_group.add_argument(
        "--focus", nargs="?", const=_DEFAULT_FOCUS, default=None, metavar="MIN",
        help=f"start a Pomodoro focus timer on the Pi ({FOCUS_MIN_MINUTES}-{FOCUS_MAX_MINUTES} minutes, or Pi default)",
    )
    focus_group.add_argument("--focus-stop", action="store_true", help="stop the Pomodoro focus timer on the Pi")
    args = parser.parse_args(argv)
    if args.sounds:
        play_all_sounds()
        return 0
    if args.scorecard is not None:
        print(scorecard(read_history(log_file().with_name(HISTORY_NAME)), time.time(), args.scorecard))
        return 0
    if args.focus is not None:
        if args.focus is _DEFAULT_FOCUS:
            command = "FOCUS START"
        else:
            if not FOCUS_MINUTES_PATTERN.fullmatch(args.focus):
                print(f"Focus minutes must be a whole number from {FOCUS_MIN_MINUTES} to {FOCUS_MAX_MINUTES}.")
                return 2
            command = format_focus_start(int(args.focus))
            if command is None:
                print(f"Focus minutes must be a whole number from {FOCUS_MIN_MINUTES} to {FOCUS_MAX_MINUTES}.")
                return 2
        return send_focus_cli(command, port_name=args.port)
    if args.focus_stop:
        return send_focus_cli("FOCUS STOP", port_name=args.port)
    if args.install:
        return install()
    if args.uninstall:
        return uninstall()

    handlers: list[logging.Handler] = [
        RotatingFileHandler(log_file(), maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    ]
    if sys.stdout is not None:  # pythonw has no console
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S", handlers=handlers)

    stop = StopSignal()
    if stop.other_copy_running:
        log.info("The helper is already running, so this copy is closing")
        return 0
    log.info("Helper started (Python %s at %s)", platform.python_version(), sys.executable)
    try:
        base = log_file()
        Helper(
            args.port, stop, history=base.with_name(HISTORY_NAME),
            command_file=base.with_name(FOCUS_CMD_NAME),
        ).run()
    except KeyboardInterrupt:
        log.info("Stopped")
    except Exception:
        log.exception("The helper stopped because of an error")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
