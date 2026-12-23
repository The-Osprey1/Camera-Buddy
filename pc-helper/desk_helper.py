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
    py desk_helper.py --sounds [name]  plays Buddy's sounds (or one cue) and says what each means
    py desk_helper.py --sounds --sound-style chime   audition marimba, chime or soft palettes
"""

from __future__ import annotations

import argparse
import atexit
import json
import logging
import math
import os
import platform
import queue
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
# The Pi's daily habit totals (desk time, breaks, posture), one entry a day.
HABITS_NAME = "habits.json"
# Date string stored inside habits.json so restarting doesn't re-show the daily summary.
SUMMARY_SHOWN_KEY = "_summary_shown"
# The PC's date and time go to the Pi this often (it has no clock of its own to trust).
TIME_EVERY = 60.0
# The day's summary pops up once a day at this time (hour, minute), if you were at the desk.
SUMMARY_AT = (17, 30)
# ...and only if you were at your desk at least this many minutes that day.
SUMMARY_MIN_MINUTES = 30
# How long a note stays up (click it to close it sooner).
NOTE_SECONDS = 20.0
# The dimming lifts by itself after this long, whatever happens.
DIM_MAX = 30.0
# A lock counts as wrong if the keyboard or mouse was used this recently before it...
WRONG_BEFORE = 3.0
# ...or, in practice mode, used again this soon after it (you were still there).
WRONG_AFTER = 5.0
# A live lock unlocked again this soon after probably locked you out while you were there
# (by hand: the Pi unlocking you because it recognized you doesn't count).
WRONG_UNLOCK = 15.0
# The Pi presses Windows+L itself, and Windows counts that as keyboard use. So a live lock
# is graded by the keyboard reading from at least this long before LOCKING arrived.
OWN_KEYS_GAP = 0.5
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
    # A Play/Pause gesture: the helper presses the Play/Pause media key.
    "MEDIA PLAY_PAUSE": ("Gesture: pressed Play/Pause", "play_pause"),
    # Your face while you look at Buddy.
    "FACE WINK": ("You winked at Buddy, and it winked back", "wink"),
    "FACE SMILE": ("You smiled at Buddy, and it grinned back", "smile_back"),
    # Rock, paper, scissors rounds.
    "GAME YOU_WIN": ("Rock, paper, scissors: you won the round", "game_you_win"),
    "GAME BUDDY_WINS": ("Rock, paper, scissors: Buddy won the round", "game_buddy_wins"),
    "GAME DRAW": ("Rock, paper, scissors: a draw", "game_draw"),
    # Habits: Buddy keeps track of your desk time, breaks and posture.
    "BREAK_DUE": ("You've been at your desk a long while without a break: time to stretch your legs", "break_due"),
    "SIT_UP": ("You've been slouching or leaning for a while: sit up tall", "sit_up"),
}
# Gentle notes on the screen for Buddy's nudges: (title, text).
NOTES = {
    "BREAK_DUE": ("Time for a break?", "You've been at your desk a long while. Stand up, stretch, look at something far away for a minute."),
    "SIT_UP": ("Sit up tall", "Buddy has seen you slouching or leaning for a couple of minutes."),
}
# "DAY 20261221 192 4 82 52": the Pi's totals for a day (minutes at the desk, breaks,
# upright percent or -, longest stretch in minutes).
DAY_PATTERN = re.compile(r"DAY (\d{8}) (\d{1,4}) (\d{1,3}) (\d{1,3}|-) (\d{1,4})")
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
    if DAY_PATTERN.fullmatch(message):
        return message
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


# Buddy's voice: warm 48 kHz acoustic-style cues synthesized on the spot (no sound files),
# tuned to A4 = 440 Hz in a comfortable mid-register (C4..A5, plus a low muted double-knock
# for face_refused). Notes mix onto a float buffer with overlapping ring-out, raised-cosine
# (Hann) attacks and releases, time-varying harmonic rolloff, leading/trailing silence padding
# (to avoid Windows audio wake-up chop and close clicks), and per-cue RMS + peak normalization.
#     py desk_helper.py --sounds [name] [--sound-style marimba|chime|soft]
SOUND_RATE = 48000
SOUND_VOLUME = 0.35
SOUND_LEAD_MS = 25
SOUND_TRAIL_MS = 40
SOUND_DEFAULT_STYLE = "marimba"
SOUND_STYLE_ENV = "CAMERA_BUDDY_SOUND_STYLE"
SOUND_QUEUE_MAX = 4

# Style presets: each defines Hann attack/release, decay scale, gentle high-frequency rolloff,
# relative desk volume, and partial tables (freq_mult, amplitude, decay_rate_mult).
# Upper partials decay 2x-4.5x faster than the fundamental for a warm, organic timbre.
SOUND_STYLES = {
    "marimba": {
        "description": "warm wooden marimba",
        "attack_ms": 8.0,
        "release_ms": 22.0,
        "decay_scale": 0.85,
        "rolloff_hz": 1750.0,
        "volume_mult": 1.0,
        "partials": ((1.0, 1.0, 1.0), (2.0, 0.28, 2.3), (3.98, 0.20, 4.2)),
        "knock_partials": ((1.0, 1.0, 1.0), (1.58, 0.22, 3.0), (2.0, 0.34, 2.4)),
    },
    "chime": {
        "description": "soft warm bell chime",
        "attack_ms": 9.0,
        "release_ms": 30.0,
        "decay_scale": 1.45,
        "rolloff_hz": 2200.0,
        "volume_mult": 1.0,
        "partials": ((1.0, 1.0, 1.0), (2.0, 0.46, 1.8), (2.756, 0.09, 3.4), (3.0, 0.22, 2.6)),
        "knock_partials": ((1.0, 1.0, 1.0), (1.50, 0.18, 2.8), (2.0, 0.32, 2.2)),
    },
    "soft": {
        "description": "gentle muted felt tone",
        "attack_ms": 12.0,
        "release_ms": 34.0,
        "decay_scale": 1.15,
        "rolloff_hz": 900.0,
        "volume_mult": 0.90,
        "partials": ((1.0, 1.0, 1.0), (2.0, 0.06, 3.2)),
        "knock_partials": ((1.0, 1.0, 1.0), (2.0, 0.18, 2.8)),
    },
}

_VOICE_DECAY_MS = {
    "tone": 135.0,
    "ring": 195.0,
    "tap": 72.0,
    "knock": 56.0,
}

# Each note is (onset_ms, start_hz, end_hz, duration_ms, voice, gain) in 12-TET (A4 = 440 Hz).
# Overlapping onsets let earlier notes ring out gently beneath later notes.
SOUNDS = {
    # name: (what it means, notes)
    "hello": ("You waved: Buddy waves back", [
        (0, 659.25, 659.25, 140, "tone", 0.95),     # E5
        (85, 587.33, 587.33, 140, "tone", 0.92),    # D5
        (175, 783.99, 783.99, 240, "ring", 1.02),   # G5
    ]),
    "paused": ("Paused (both hands up, or Ctrl+Alt+P)", [
        (0, 440.00, 440.00, 185, "tone", 0.96),     # A4
        (140, 293.66, 293.66, 235, "ring", 1.00),   # D4
    ]),
    "resumed": ("Watching again", [
        (0, 293.66, 293.66, 165, "tone", 0.94),     # D4
        (115, 440.00, 440.00, 240, "ring", 1.00),   # A4
    ]),
    "play_pause": ("Gesture: Play/Pause", [
        (0, 587.33, 587.33, 100, "tap", 1.00),      # D5
        (85, 440.00, 440.00, 120, "tap", 0.95),     # A4
    ]),
    "wink": ("You winked: Buddy winks back", [
        (0, 783.99, 783.99, 95, "tap", 0.95),       # G5
        (70, 659.25, 987.77, 165, "ring", 1.00),    # E5 -> B5
    ]),
    "smile_back": ("You smiled: Buddy grins back", [
        (0, 523.25, 659.25, 130, "tone", 0.95),     # C5 -> E5
        (100, 659.25, 783.99, 210, "ring", 1.02),   # E5 -> G5
    ]),
    "game_you_win": ("Rock, paper, scissors: you won the round", [
        (0, 392.00, 392.00, 110, "tap", 0.95),      # G4
        (75, 493.88, 493.88, 110, "tap", 0.96),     # B4
        (150, 587.33, 587.33, 115, "tap", 0.98),    # D5
        (225, 783.99, 783.99, 220, "ring", 1.02),   # G5
    ]),
    "game_buddy_wins": ("Rock, paper, scissors: Buddy won the round", [
        (0, 440.00, 659.25, 145, "tone", 0.96),     # A4 -> E5
        (125, 659.25, 783.99, 190, "ring", 1.00),   # E5 -> G5
    ]),
    "game_draw": ("Rock, paper, scissors: a draw", [
        (0, 523.25, 523.25, 115, "tap", 0.96),      # C5
        (110, 523.25, 523.25, 145, "tap", 0.96),    # C5
    ]),
    "would_lock": ("Practice: would have locked", [
        (0, 392.00, 392.00, 150, "tone", 0.94),     # G4
        (95, 329.63, 329.63, 195, "ring", 1.00),    # E4
    ]),
    "locking": ("Locking: you walked away", [
        (0, 392.00, 392.00, 155, "tone", 0.94),     # G4
        (100, 329.63, 329.63, 160, "tone", 0.96),   # E4
        (205, 261.63, 261.63, 245, "ring", 1.02),   # C4
    ]),
    "would_unlock": ("Practice: would have unlocked (it knew you)", [
        (0, 523.25, 523.25, 150, "tone", 0.95),     # C5
        (95, 659.25, 659.25, 210, "ring", 1.00),    # E5
    ]),
    "unlocking": ("Unlocking: it knew you", [
        (0, 523.25, 523.25, 165, "tone", 0.92),     # C5
        (85, 659.25, 659.25, 180, "tone", 0.96),    # E5
        (175, 783.99, 783.99, 255, "ring", 1.02),   # G5
    ]),
    "someone_behind": ("Someone is standing behind you", [
        (0, 783.99, 783.99, 105, "tone", 0.95),     # G5
        (55, 880.00, 880.00, 125, "tone", 1.00),    # A5
        (210, 783.99, 783.99, 105, "tone", 0.95),   # G5
        (265, 880.00, 880.00, 155, "tone", 1.00),   # A5
    ]),
    "unlock_failed": ("Face unlock failed: unlock by hand once", [
        (0, 349.23, 349.23, 200, "tone", 0.96),     # F4
        (155, 293.66, 293.66, 270, "ring", 1.00),   # D4
    ]),
    "face_refused": ("Face unlock saw a photo or screen, not you", [
        (0, 246.94, 233.08, 120, "knock", 1.00),    # muted low double-knock (B3 -> G3)
        (135, 207.65, 196.00, 140, "knock", 1.04),
    ]),
    "break_due": ("Time for a break: you've been at your desk a long while", [
        (0, 349.23, 349.23, 180, "ring", 0.94),     # F4
        (125, 523.25, 523.25, 190, "ring", 0.96),   # C5
        (245, 440.00, 440.00, 235, "ring", 1.00),   # A4
    ]),
    "sit_up": ("Sit up tall: slouching or leaning for a while", [
        (0, 392.00, 392.00, 145, "tone", 0.92),     # G4
        (105, 523.25, 523.25, 215, "ring", 1.02),   # C5
    ]),
}


def make_sound(notes, style: str = SOUND_DEFAULT_STYLE) -> bytes:
    """A short 48 kHz 16-bit mono WAV built in memory with smooth envelopes and even loudness."""
    if style not in SOUND_STYLES:
        raise ValueError(f"unknown sound style {style!r}; choose from: {', '.join(SOUND_STYLES)}")
    preset = SOUND_STYLES[style]
    rate = SOUND_RATE
    lead_n = round(rate * SOUND_LEAD_MS / 1000.0)
    trail_n = round(rate * SOUND_TRAIL_MS / 1000.0)

    active_n = 0
    parsed = []
    for onset_ms, start_hz, end_hz, dur_ms, voice, gain in notes:
        if voice not in _VOICE_DECAY_MS:
            raise ValueError(f"unknown note voice {voice!r}")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                   for v in (onset_ms, start_hz, end_hz, dur_ms, gain)):
            raise ValueError("note parameters must be finite numbers")
        if start_hz <= 0 or end_hz <= 0:
            raise ValueError("note frequencies must be positive")
        if onset_ms < 0 or dur_ms < 0 or gain < 0:
            raise ValueError("note onset, duration, and gain must be non-negative")
        start_idx = round(rate * onset_ms / 1000.0)
        n = round(rate * dur_ms / 1000.0)
        if n <= 1:
            continue
        active_n = max(active_n, start_idx + n)
        parsed.append((start_idx, float(start_hz), float(end_hz), n, voice, float(gain)))

    buf = [0.0] * active_n
    two_pi_over_rate = 2.0 * math.pi / rate
    rolloff_hz = preset["rolloff_hz"]
    attack_base = preset["attack_ms"]
    release_base = preset["release_ms"]
    decay_scale = preset["decay_scale"]
    sin = math.sin
    cos = math.cos

    for start_idx, start_hz, end_hz, n, voice, gain in parsed:
        is_knock = voice == "knock"
        raw_partials = preset["knock_partials"] if is_knock else preset["partials"]
        base_decay_ms = _VOICE_DECAY_MS[voice] * (1.0 if is_knock else decay_scale)
        if is_knock:
            attack_ms = 10.2
        elif voice == "tap":
            attack_ms = 8.0
        else:
            attack_ms = attack_base + (1.5 if voice == "ring" else 0.0)
        release_ms = min(release_base, n * 1000.0 / rate * 0.45)

        attack_n = max(1, min(n - 1, round(rate * attack_ms / 1000.0)))
        release_n = max(1, min(n - 1, round(rate * release_ms / 1000.0)))
        pi_over_att = math.pi / attack_n
        pi_over_rel = math.pi / release_n

        mid_hz = math.sqrt(start_hz * end_hz)
        partials = []
        for mult, amp, dmult in raw_partials:
            pf = mid_hz * mult
            if pf >= rate * 0.45:
                continue
            if mult > 1.0:
                amp *= 1.0 / (1.0 + (pf / rolloff_hz) ** 2)
            tau_s = (base_decay_ms / dmult) / 1000.0
            decay_step = math.exp(-1.0 / (rate * tau_s))
            partials.append([mult, decay_step, amp])

        phase = 0.0
        same_freq = abs(end_hz - start_hz) < 1e-6
        const_dp = two_pi_over_rate * start_hz
        ratio = end_hz / start_hz
        inv_denom = 1.0 / (n - 1)
        last = n - 1

        for i in range(n):
            if same_freq:
                phase += const_dp
            else:
                t = i * inv_denom
                u = (1.0 - math.exp(-5.0 * t)) if is_knock else t
                phase += two_pi_over_rate * (start_hz * (ratio ** u))

            win = 1.0
            if i < attack_n:
                win *= 0.5 * (1.0 - cos(pi_over_att * i))
            rem = last - i
            if rem < release_n:
                win *= 0.5 * (1.0 - cos(pi_over_rel * rem))

            val = 0.0
            for p in partials:
                val += p[2] * sin(p[0] * phase)
                p[2] *= p[1]

            buf[start_idx + i] += gain * win * val

    total_n = lead_n + active_n + trail_n
    peak = max((abs(x) for x in buf), default=0.0)
    energy = sum(x * x for x in buf)
    rms = math.sqrt(energy / total_n) if total_n and energy > 0.0 else 0.0
    if rms > 0.0 and peak > 0.0:
        target_rms = SOUND_VOLUME * 0.30 * preset["volume_mult"]
        peak_limit = min(0.85, SOUND_VOLUME * 2.2)
        norm = min(target_rms / rms, peak_limit / peak)
    else:
        norm = 0.0

    scale = 32767.0 * norm
    samples = array("h", [0] * total_n)
    for idx, x in enumerate(buf):
        v = round(x * scale)
        if v > 32767:
            v = 32767
        elif v < -32767:
            v = -32767
        samples[lead_n + idx] = v

    if sys.byteorder == "big":
        samples.byteswap()
    data = samples.tobytes()
    return (
        b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
        + b"data" + struct.pack("<I", len(data)) + data
    )


_sound_cache: dict[tuple[str, str], bytes] = {}
_sound_style: str | None = None
_warned_sound_style_env: str | None = None


def resolve_sound_style(style: str | None = None) -> str:
    """Resolve explicit style, active CLI style, CAMERA_BUDDY_SOUND_STYLE env var, or default."""
    global _warned_sound_style_env
    if style is not None:
        normalized = style.strip().lower()
        if normalized not in SOUND_STYLES:
            raise ValueError(f"unknown sound style {style!r}; choose from: {', '.join(SOUND_STYLES)}")
        return normalized
    if _sound_style is not None:
        return _sound_style
    env_style = os.environ.get(SOUND_STYLE_ENV, "").strip().lower()
    if env_style:
        if env_style in SOUND_STYLES:
            return env_style
        if _warned_sound_style_env != env_style:
            _warned_sound_style_env = env_style
            log.warning(
                "Ignoring unknown %s=%r; using %r (choose from: %s)",
                SOUND_STYLE_ENV, env_style, SOUND_DEFAULT_STYLE, ", ".join(SOUND_STYLES),
            )
    return SOUND_DEFAULT_STYLE


def set_sound_style(style: str | None) -> str:
    """Set the active sound style (or pass None to reset to env/default)."""
    global _sound_style
    _sound_style = None if style is None else resolve_sound_style(style)
    return resolve_sound_style()


def sound(name: str, style: str | None = None) -> bytes:
    resolved = resolve_sound_style(style)
    key = (name, resolved)
    if key not in _sound_cache:
        _sound_cache[key] = make_sound(SOUNDS[name][1], style=resolved)
    return _sound_cache[key]


_SOUND_STOP = object()


def _play_wav_default(wav: bytes) -> None:
    if sys.platform != "win32":
        return
    import winsound

    try:
        winsound.PlaySound(wav, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
    except RuntimeError:  # no sound device
        pass


class SoundPlayer:
    """Single daemon worker with a bounded FIFO queue: preserves sound order, drops stale
    burst overflow without blocking the serial loop, and shuts down cleanly."""

    def __init__(self, backend=_play_wav_default, maxsize: int = SOUND_QUEUE_MAX):
        if isinstance(maxsize, bool) or not isinstance(maxsize, int) or maxsize < 1:
            raise ValueError("maxsize must be at least 1")
        self._backend = backend
        self._queue: queue.Queue = queue.Queue(maxsize=maxsize)
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self._closed = False
        self.dropped = 0

    def _ensure_worker(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._run, name="sound-player", daemon=True)
            self._worker.start()

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is _SOUND_STOP:
                    return
                wav, done = item
                try:
                    self._backend(wav)
                except Exception:
                    log.debug("Sound playback failed", exc_info=True)
                finally:
                    if done is not None:
                        done.set()
            finally:
                self._queue.task_done()

    def enqueue(self, wav: bytes, wait: bool = False) -> bool:
        done = threading.Event() if wait else None
        item = (wav, done)
        with self._lock:
            if self._closed:
                return False
            self._ensure_worker()
            while True:
                try:
                    self._queue.put_nowait(item)
                    break
                except queue.Full:
                    try:
                        stale = self._queue.get_nowait()
                        self._queue.task_done()
                    except queue.Empty:
                        continue
                    if stale is not _SOUND_STOP:
                        self.dropped += 1
                        if stale[1] is not None:
                            stale[1].set()
        if done is not None:
            done.wait()
        return True

    def close(self, timeout: float = 2.0) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            worker = self._worker
            if worker is None or not worker.is_alive():
                return
            while True:
                try:
                    stale = self._queue.get_nowait()
                    self._queue.task_done()
                    if stale is not _SOUND_STOP and stale[1] is not None:
                        stale[1].set()
                except queue.Empty:
                    break
            try:
                self._queue.put_nowait(_SOUND_STOP)
            except queue.Full:
                pass
        worker.join(timeout)


_sound_player = SoundPlayer()


def close_sound_player(timeout: float = 0.5) -> None:
    _sound_player.close(timeout=timeout)


atexit.register(close_sound_player)


def play(name: str, wait: bool = False, style: str | None = None) -> None:
    """Plays one of Buddy's sounds via the FIFO worker, in the background unless wait is set."""
    wav = sound(name, style=style)
    _sound_player.enqueue(wav, wait=wait)


def play_all_sounds(pause: float = 0.7, name: str | None = None, style: str | None = None) -> None:
    resolved = resolve_sound_style(style)
    if name is not None and name != "all":
        if name not in SOUNDS:
            raise KeyError(name)
        targets = [name]
    else:
        targets = list(SOUNDS)
    print(f"Sound style: {resolved} ({SOUND_STYLES[resolved]['description']})")
    for idx, cue in enumerate(targets):
        meaning = SOUNDS[cue][0]
        print(f"{cue:15} {meaning}")
        if style is None:
            play(cue, wait=True)
        else:
            play(cue, wait=True, style=resolved)
        if idx + 1 < len(targets):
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

        def _mark_broken(self) -> None:
            self.broken = True
            self.showing = False

        def show(self) -> None:
            if self.broken:
                return
            self.showing = True
            if not _ui_host.set_dimmer(True, self.ALPHA, self._mark_broken):
                self._mark_broken()

        def hide(self) -> None:
            self.showing = False
            if not self.broken:
                _ui_host.set_dimmer(False, self.ALPHA, self._mark_broken)

    def show_note(title: str, text: str, seconds: float = NOTE_SECONDS) -> None:
        """A small note in the bottom right corner of the screen that never takes the focus.
        Click it to close it; it goes by itself after a while."""
        _ui_host.show_note(title, text, seconds)

else:  # lets the file be imported for tests on other systems

    def show_note(title: str, text: str, seconds: float = NOTE_SECONDS) -> None:
        pass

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


class _UiHost:
    """One lazy daemon thread owning a single hidden Tk root for dimmer, notes, and PIN box."""

    POLL_MS = 50

    def __init__(self, tk_module=None, user32_api=None):
        self._tk_override = tk_module
        self._user32_override = user32_api
        self._tk = None
        self._root = None
        self._queue: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.broken = False
        self._quitting = False
        self._dimmer_win = None
        self._dimmer_hwnd = None
        self._dimmer_shown = False
        self._dimmer_broken = False
        self._note_win = None
        self._note_after = None

    def _get_user32(self):
        if self._user32_override is not None:
            return self._user32_override
        return user32 if sys.platform == "win32" else None

    def post(self, action: str, payload=None) -> bool:
        with self._lock:
            if self.broken:
                return False
            if self._thread is None:
                self._quitting = False
                self._thread = threading.Thread(target=self._run, name="ui-host", daemon=True)
                self._thread.start()
            self._queue.put((action, payload))
            return True

    def set_dimmer(self, want: bool, alpha: float = 0.6, on_error=None) -> bool:
        return self.post("dimmer", (bool(want), alpha, on_error))

    def show_note(self, title: str, text: str, seconds: float = NOTE_SECONDS) -> bool:
        return self.post("note", (title, text, seconds))

    def ask_pin(self) -> str | None:
        done = threading.Event()
        result: dict[str, str | None] = {"pin": None}
        if not self.post("pin", (done, result)):
            return None
        done.wait()
        return result["pin"]

    def _abort_command(self, action: str, payload) -> None:
        if action == "pin" and payload is not None:
            done, _result = payload
            done.set()
        elif action == "dimmer" and payload is not None and len(payload) >= 3 and payload[2] is not None:
            payload[2]()

    def _drain_pending(self, mark_broken: bool) -> None:
        with self._lock:
            if mark_broken:
                self.broken = True
            self._thread = None
            pending = []
            while True:
                try:
                    pending.append(self._queue.get_nowait())
                except queue.Empty:
                    break
        for action, payload in pending:
            self._abort_command(action, payload)

    def _drain_queue(self) -> None:
        while True:
            try:
                action, payload = self._queue.get_nowait()
            except queue.Empty:
                return
            self._dispatch(action, payload)

    def _dispatch(self, action: str, payload) -> None:
        if action == "dimmer":
            want, alpha, on_error = payload
            self._handle_dimmer(want, alpha, on_error)
        elif action == "note":
            title, text, seconds = payload
            self._handle_note(title, text, seconds)
        elif action == "pin":
            done, result = payload
            self._handle_pin(done, result)
        elif action == "quit":
            self._quitting = True
            if self._root is not None:
                self._root.quit()

    def _handle_dimmer(self, want: bool, alpha: float, on_error=None) -> None:
        if self._dimmer_broken:
            if on_error is not None:
                on_error()
            return
        u32 = self._get_user32()
        try:
            if not want:
                if self._dimmer_win is not None and self._dimmer_shown:
                    if u32 is not None and self._dimmer_hwnd is not None:
                        u32.ShowWindow(self._dimmer_hwnd, 0)  # SW_HIDE
                    else:
                        self._dimmer_win.withdraw()
                    self._dimmer_shown = False
                return
            if self._dimmer_win is None:
                tk = self._tk
                win = tk.Toplevel(self._root)
                win.overrideredirect(True)
                win.attributes("-alpha", 0.0)
                win.attributes("-topmost", True)
                win.configure(bg="black")
                if u32 is not None:
                    SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
                    GWL_EXSTYLE, SW_HIDE = -20, 0
                    WS_EX = 0x00080000 | 0x00000020 | 0x00000080 | 0x08000000  # layered, click-through, no taskbar, no focus
                    m = u32.GetSystemMetrics
                    x, y = m(SM_XVIRTUALSCREEN), m(SM_YVIRTUALSCREEN)
                    w, h = m(SM_CXVIRTUALSCREEN), m(SM_CYVIRTUALSCREEN)
                    win.geometry(f"{w}x{h}{x:+d}{y:+d}")
                    tk.Label(
                        win, text="Stepping away? The PC locks in a moment. Move the mouse to stay.",
                        fg="white", bg="black", font=("Segoe UI", 20),
                    ).place(relx=0.5, rely=0.85, anchor="center")
                    win.update()
                    hwnd = u32.GetParent(win.winfo_id()) or win.winfo_id()
                    u32.SetWindowLongW(hwnd, GWL_EXSTYLE, u32.GetWindowLongW(hwnd, GWL_EXSTYLE) | WS_EX)
                    u32.ShowWindow(hwnd, SW_HIDE)
                    self._dimmer_hwnd = hwnd
                else:
                    tk.Label(
                        win, text="Stepping away? The PC locks in a moment. Move the mouse to stay.",
                        fg="white", bg="black", font=("Segoe UI", 20),
                    ).place(relx=0.5, rely=0.85, anchor="center")
                win.attributes("-alpha", alpha)
                self._dimmer_win = win
            if u32 is not None and self._dimmer_hwnd is not None:
                u32.ShowWindow(self._dimmer_hwnd, 4)  # SW_SHOWNOACTIVATE
            else:
                self._dimmer_win.deiconify()
            self._dimmer_win.attributes("-topmost", True)
            self._dimmer_shown = True
        except Exception:
            log.exception("Dimming the screen didn't work, so it's off until the helper restarts")
            self._dimmer_broken = True
            self._dimmer_shown = False
            if self._dimmer_win is not None:
                try:
                    self._dimmer_win.destroy()
                except Exception:
                    pass
                self._dimmer_win = None
                self._dimmer_hwnd = None
            if on_error is not None:
                on_error()

    def _close_note(self) -> None:
        after_id, self._note_after = self._note_after, None
        if after_id is not None and self._root is not None:
            try:
                self._root.after_cancel(after_id)
            except Exception:
                pass
        win, self._note_win = self._note_win, None
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass

    def _handle_note(self, title: str, text: str, seconds: float) -> None:
        self._close_note()
        u32 = self._get_user32()
        try:
            tk = self._tk
            win = tk.Toplevel(self._root)
            win.overrideredirect(True)
            win.attributes("-alpha", 0.0)
            win.attributes("-topmost", True)
            win.configure(bg="#06222e")
            frame = tk.Frame(win, bg="#06222e", padx=18, pady=14)
            frame.pack()
            tk.Label(frame, text=title, fg="#ff2e7e", bg="#06222e", font=("Segoe UI", 13, "bold"),
                     anchor="w", justify="left").pack(fill="x")
            tk.Label(frame, text=text, fg="#dff1f7", bg="#06222e", font=("Segoe UI", 11),
                     anchor="w", justify="left", wraplength=360).pack(fill="x", pady=(4, 0))
            win.update_idletasks()
            w, h = win.winfo_reqwidth(), win.winfo_reqheight()
            sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
            win.geometry(f"{w}x{h}+{sw - w - 24}+{sh - h - 72}")
            win.update()
            if u32 is not None:
                GWL_EXSTYLE, SW_SHOWNOACTIVATE = -20, 4
                WS_EX = 0x00000080 | 0x08000000  # no taskbar button, never takes the focus
                hwnd = u32.GetParent(win.winfo_id()) or win.winfo_id()
                u32.SetWindowLongW(hwnd, GWL_EXSTYLE, u32.GetWindowLongW(hwnd, GWL_EXSTYLE) | WS_EX)
                u32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            win.attributes("-alpha", 1.0)
            for widget in (win, frame, *frame.winfo_children()):
                widget.bind("<Button-1>", lambda _e: self._close_note())
            self._note_win = win
            self._note_after = self._root.after(max(1, int(seconds * 1000)), self._close_note)
        except Exception:
            log.exception("Couldn't show a note")
            self._close_note()

    def _handle_pin(self, done: threading.Event, result: dict[str, str | None]) -> None:
        tk = self._tk
        finished = False
        win = None

        def close(pin: str | None = None) -> None:
            nonlocal finished
            if finished:
                return
            finished = True
            result["pin"] = pin
            if win is not None:
                try:
                    win.grab_release()
                except Exception:
                    pass
                try:
                    win.destroy()
                except Exception:
                    pass
            done.set()

        try:
            win = tk.Toplevel(self._root)
            win.title("Desk presence")
            win.attributes("-topmost", True)
            win.resizable(False, False)
            win.protocol("WM_DELETE_WINDOW", lambda: close(None))
            tk.Label(win, text=PIN_PROMPT, justify="left", wraplength=380).pack(padx=16, pady=(16, 8))
            entry = tk.Entry(win, show="*", width=24)
            entry.pack(padx=16)
            problem = tk.Label(win, text="", fg="#b00020")
            problem.pack(padx=16)

            def give(_event=None) -> None:
                pin = entry.get().strip()
                if not valid_pin(pin):
                    problem.config(text="That isn't a PIN: it's 4 to 20 letters and digits.")
                    return
                close(pin)

            buttons = tk.Frame(win)
            buttons.pack(padx=16, pady=(8, 16), anchor="e")
            tk.Button(buttons, text="Not now", command=lambda: close(None)).pack(side="right", padx=(8, 0))
            tk.Button(buttons, text="Give it to the Pi", command=give, default="active").pack(side="right")
            win.bind("<Return>", give)
            win.bind("<Escape>", lambda _event: close(None))
            win.lift()
            try:
                win.grab_set()
            except Exception:
                pass
            win.after(200, lambda: entry.focus_force() if entry.winfo_exists() else None)
        except Exception:
            log.exception("Couldn't open the PIN box")
            close(None)

    def _run(self) -> None:
        try:
            tk = self._tk_override
            if tk is None:
                import tkinter as tk
            root = tk.Tk()
            root.withdraw()
            self._tk = tk
            self._root = root
        except Exception:
            log.exception("Could not start the helper UI thread")
            self._drain_pending(mark_broken=True)
            return

        def poll() -> None:
            self._drain_queue()
            if self._root is not None and not self._quitting:
                self._root.after(self.POLL_MS, poll)

        crashed = False
        try:
            poll()
            root.mainloop()
        except Exception:
            crashed = True
            log.exception("The helper UI thread stopped unexpectedly")
        finally:
            self._close_note()
            self._dimmer_win = None
            self._dimmer_hwnd = None
            self._dimmer_shown = False
            self._root = None
            self._drain_pending(mark_broken=crashed)


_ui_host = _UiHost()


def ask_for_pin() -> str | None:
    """A small box for your Windows PIN. Returns it, or None for "Not now"."""
    return _ui_host.ask_pin()


def find_pi_port() -> str | None:
    from serial.tools import list_ports

    for port in list_ports.comports():
        if port.vid == PI_VENDOR_ID and port.pid == PI_PRODUCT_ID:
            return port.device
    return None


class Helper:
    def __init__(
        self, port_name: str | None, stop: StopSignal | None = None, clock=time.time, ask_pin=ask_for_pin,
        dimmer=None, history: Path | None = None, habits: Path | None = None, note=None, mono_clock=None,
        command_file: Path | None = None, call_monitor: CallMonitor | None = None,
    ):
        self.port_name = port_name
        self.stop = stop or StopSignal()
        self.clock = clock
        self.mono_clock = (time.monotonic if clock is time.time else clock) if mono_clock is None else mono_clock
        self.port = None
        self.write_lock = threading.Lock()
        self.locked: bool | None = None
        self.locked_at = 0.0
        # When you last used the keyboard or mouse, while they've been unused for LONG_IDLE.
        self.idle_from: float | None = None
        self.idle_from_mono: float | None = None
        self.ask_pin = ask_pin
        self.pin_box_open = False
        self.pin_snoozed_until = 0.0
        self.camera = CameraLog()
        self.camera_heard_mono: float | None = None
        # Since when the camera has said nothing, once that's written down.
        self.camera_quiet_since: float | None = None
        # Since when the Pi could hear the helper (connected, and the PC awake).
        self.awake_since = self.mono_clock()
        self.last_check: float | None = None
        self.pi_not_reading = False
        self.dimmer = dimmer if dimmer is not None else ScreenDimmer()
        self.dimmed_at: float | None = None
        self.history = history
        self.command_file = command_file
        self.call_monitor = call_monitor if call_monitor is not None else CallMonitor()
        self.habits = habits
        self.note = note if note is not None else show_note
        self.summary_shown_for = read_summary_shown(habits) if habits is not None else ""
        self.last_lock_at: float | None = None
        # Recent keyboard and mouse readings, (monotonic when, seconds since input), oldest first.
        self.readings: list[tuple[float, float]] = []
        self.pi_unlocked_at: float | None = None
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

    def send_time(self) -> None:
        """Tells the Pi the PC's local date and time, for its habit history."""
        self._write("TIME " + time.strftime("%Y%m%d %H%M%S", time.localtime(self.clock())))

    def record_day(self, message: str) -> None:
        """Keeps the Pi's totals for a day in habits.json, for `--habits`."""
        m = DAY_PATTERN.fullmatch(message)
        if m is None or self.habits is None:
            return
        day = f"{m[1][:4]}-{m[1][4:6]}-{m[1][6:]}"
        entry = {
            "desk_minutes": int(m[2]), "breaks": int(m[3]),
            "upright": None if m[4] == "-" else min(100, int(m[4])), "longest_minutes": int(m[5]),
        }
        raw = _read_habits_raw(self.habits)
        days = {
            k: v for k, v in raw.items()
            if isinstance(k, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", k) and isinstance(v, dict)
        }
        if days.get(day) == entry:
            return
        days[day] = entry
        shown = raw.get(SUMMARY_SHOWN_KEY, "")
        if not (isinstance(shown, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", shown)):
            shown = self.summary_shown_for
        _write_habits(self.habits, days, shown)

    def daily_summary(self, now: float) -> None:
        """Once a day, at SUMMARY_AT, a note with the day's desk time, breaks and posture."""
        if self.habits is None or self.locked is not False:
            return
        local = time.localtime(now)
        today = time.strftime("%Y-%m-%d", local)
        if self.summary_shown_for == today or (local.tm_hour, local.tm_min) < SUMMARY_AT:
            return
        days = read_habits(self.habits)
        entry = days.get(today)
        if not entry or not isinstance(entry.get("desk_minutes"), int) or entry["desk_minutes"] < SUMMARY_MIN_MINUTES:
            return
        self.summary_shown_for = today
        _write_habits(self.habits, days, today)
        title, text = summary_note(entry)
        log.info("Today's summary: %s", text.replace("\n", " "))
        self.note(title, text)

    def dim(self) -> None:
        if self.locked is False and not self.dimmer.showing:
            self.dimmer.show()
            self.dimmed_at = self.mono_clock()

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
        if self.pin_box_open or self.locked is not False or self.mono_clock() < self.pin_snoozed_until:
            return
        self.pin_box_open = True

        def run():
            try:
                pin = self.ask_pin()
                if pin is None:
                    self.pin_snoozed_until = self.mono_clock() + PIN_SNOOZE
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
                self.pin_snoozed_until = self.mono_clock() + PIN_SNOOZE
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
        mono = self.mono_clock()
        if message in CAMERA:
            if self.camera_quiet_since is not None:
                log.info("The Pi's camera is reporting again after %s", span(mono - self.camera_quiet_since))
                self.camera_quiet_since = None
            self.camera_heard_mono = mono
            self.camera.heard(CAMERA[message], now)
            return
        if message.startswith("DAY "):
            self.record_day(message)
            return
        text, *noise = FROM_PI[message]
        if message in ("BREAK_DUE", "SIT_UP") and self.locked is False:
            self.note(*NOTES[message])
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
        if message == "LOCKING":
            idle = self.idle_before(mono, idle)
        if message == "UNLOCKING":
            self.pi_unlocked_at = mono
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
                self.last_lock_at = mono
                self.finish_grading()
                self.grading = {
                    "at": now, "mono_at": mono, "practice": message == "WOULD_LOCK", "input_age": idle, "dimmed": dimmed,
                    "wrong": idle is not None and idle < WRONG_BEFORE,
                }
        log.info(text)
        if noise and (not self.on_call or noise[0] in CRITICAL_SOUNDS):
            play(noise[0])

    def idle_before(self, now: float, idle: float | None) -> float | None:
        """Seconds since input as it stood OWN_KEYS_GAP ago, before the Pi's own keys."""
        for at, seconds in reversed(self.readings):
            if at <= now - OWN_KEYS_GAP:
                return seconds + (now - at)
        return idle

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
        mono = self.mono_clock()
        if self.last_check is not None and mono - self.last_check > ASLEEP_GAP:
            self.awake_since = mono  # the PC was asleep, so the Pi couldn't hear the helper
            self.call_monitor.reset_pending()
        self.last_check = mono
        self.check_call(mono)
        if idle is not None:
            self.readings = [r for r in self.readings if mono - r[0] <= 5.0] + [(mono, idle)]
        self.camera.tick(now)
        if self.dimmed_at is not None and (
            locked or mono - self.dimmed_at > DIM_MAX or (idle is not None and idle < mono - self.dimmed_at)
        ):
            self.undim()  # you touched the keyboard or mouse, it locked, or it's been too long
        self.grade(locked, idle, mono)
        if locked != self.locked:
            if locked:
                log.info("PC locked%s", aside(last_used(idle)))
            elif self.locked:
                log.info("PC unlocked after %s", span(mono - self.locked_at))
            self.locked, self.locked_at = locked, mono
        if locked or idle is None:
            self.idle_from = None
            self.idle_from_mono = None
        elif idle >= LONG_IDLE:
            if self.idle_from is None:
                self.idle_from = now - idle
                self.idle_from_mono = mono - idle
        elif self.idle_from is not None:
            since = time.strftime("%H:%M:%S", time.localtime(self.idle_from))
            seen = self.camera.summary(self.idle_from, now)
            idle_from_mono = self.idle_from_mono if self.idle_from_mono is not None else self.idle_from
            unused = max(0.0, mono - idle - idle_from_mono)
            self.record(
                "spell", seconds=round(unused),
                nobody=self.camera.seconds_of("nobody", self.idle_from, now) if self.camera.heard_at else None,
                locked=self.last_lock_at is not None and self.last_lock_at >= idle_from_mono,
            )
            log.info(
                "Keyboard and mouse used again after %s unused%s",
                span(unused),
                aside(f"since {since}", seen and f"camera: {seen}"),
            )
            self.idle_from = None
            self.idle_from_mono = None
        self.check_camera(now, mono)
        return locked

    def grade(self, locked: bool, idle: float | None, now: float) -> None:
        """Marks the lock being graded wrong if you were plainly still there, and records it when it's clear."""
        g = self.grading
        if g is None:
            return
        started = g.get("mono_at", g["at"])
        after = now - started
        if g["practice"] and after <= WRONG_AFTER and idle is not None and idle < after - 0.5:
            g["wrong"] = True  # you used the PC again straight after a would-be lock
        pi_unlocked = self.pi_unlocked_at is not None and self.pi_unlocked_at >= started
        if not g["practice"] and not locked and self.locked and after <= WRONG_UNLOCK and not pi_unlocked:
            g["wrong"] = True  # unlocked again by hand straight away
        if after > (WRONG_AFTER if g["practice"] else WRONG_UNLOCK):
            self.finish_grading()

    def finish_grading(self) -> None:
        g, self.grading = self.grading, None
        if g is not None:
            g.pop("mono_at", None)
            at = g.pop("at")
            self.record("lock", **g, when=at)

    def check_camera(self, now: float, mono: float | None = None) -> None:
        """Writes down, once, that the Pi's camera has stopped reporting."""
        if self.camera_heard_mono is None or self.camera_quiet_since is not None:
            return
        if mono is None:
            mono = self.mono_clock()
        since = max(self.camera_heard_mono, self.awake_since)
        if mono - since > CAMERA_QUIET:
            wall_since = now - (mono - since)
            at = time.strftime("%H:%M:%S", time.localtime(wall_since))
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
        self.awake_since = self.mono_clock()
        last_sent, last_state, time_sent = 0.0, None, None
        last_call_sent_at, last_call_sent_state = float("-inf"), None
        while not self.stop.is_set():
            status = self.pc_status()
            now = time.monotonic()
            if time_sent is None or now - time_sent >= TIME_EVERY:
                time_sent = now
                self.daily_summary(self.clock())
                try:
                    self.send_time()
                except write_timeout:
                    pass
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


def _is_finite_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def read_history(path: Path) -> list[dict]:
    entries = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(entry, dict) and _is_finite_number(entry.get("at")):
                    entries.append(entry)
    except OSError:
        pass
    return entries


def _read_habits_raw(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_habits(path: Path) -> dict:
    """{"2026-12-21": {"desk_minutes": ..., ...}} from habits.json, or {} if there's none."""
    data = _read_habits_raw(path)
    return {
        k: v for k, v in data.items()
        if isinstance(k, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", k) and isinstance(v, dict)
    }


def read_summary_shown(path: Path) -> str:
    """Last date string for which the daily summary note was shown, or ''."""
    value = _read_habits_raw(path).get(SUMMARY_SHOWN_KEY, "")
    return value if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else ""


def _write_habits(path: Path, days: dict, summary_shown: str = "") -> bool:
    payload: dict = dict(sorted(days.items())[-400:])
    if summary_shown:
        payload[SUMMARY_SHOWN_KEY] = summary_shown
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=1)
        os.replace(tmp, path)
        return True
    except OSError as e:
        log.warning("Could not write the habit history: %s", e)
        return False


def hours_minutes(minutes: int) -> str:
    return f"{minutes // 60}h {minutes % 60:02d}m" if minutes >= 60 else f"{minutes}m"


def summary_note(entry: dict) -> tuple[str, str]:
    """The title and text of the daily summary note."""
    breaks = entry.get("breaks", 0)
    lines = [
        f"At your desk {hours_minutes(entry.get('desk_minutes', 0))}, "
        f"with {breaks} break{'' if breaks == 1 else 's'}.",
        f"Longest stretch without a break: {hours_minutes(entry.get('longest_minutes', 0))}.",
    ]
    upright = entry.get("upright")
    if isinstance(upright, int):
        lines.append(f"Sitting upright {upright}% of the time.")
    return "Your day at the desk", "\n".join(lines)


def habits_report(days_kept: dict, today: str, days: int = 7) -> str:
    """The last few days of desk time, breaks and posture, from the Pi's totals."""
    out = [f"Desk habits, last {days} days (from Buddy on the Pi)", ""]
    from datetime import date, timedelta

    end = date.fromisoformat(today)
    rows = []
    for back in range(days - 1, -1, -1):
        day = (end - timedelta(days=back)).isoformat()
        if day in days_kept:
            rows.append((day, days_kept[day]))
    if not rows:
        return "\n".join(out + ["Nothing yet: Buddy sends its totals every few minutes while you're at your desk."])

    def num(entry, key):
        value = entry.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0

    most = max(num(e, "desk_minutes") for _, e in rows) or 1
    out.append(f"{'':<12}{'at desk':>9}{'breaks':>8}{'longest':>9}{'upright':>9}")
    for day, e in rows:
        name = date.fromisoformat(day).strftime("%a %b %d")
        upright = e.get("upright")
        upright = f"{upright}%" if isinstance(upright, int) and not isinstance(upright, bool) else "-"
        desk = num(e, "desk_minutes")
        bar = "#" * round(20 * desk / most)
        out.append(
            f"{name:<12}{hours_minutes(desk):>9}{num(e, 'breaks'):>8}"
            f"{hours_minutes(num(e, 'longest_minutes')):>9}{upright:>9}  {bar}"
        )
    total = sum(num(e, "desk_minutes") for _, e in rows)
    breaks = sum(num(e, "breaks") for _, e in rows)
    out += [
        "",
        f"Average {hours_minutes(round(total / len(rows)))} at the desk a day, "
        f"with {breaks / len(rows):.1f} breaks.",
        "Longest: the longest time at the desk without a break of 3 minutes or more.",
        "Upright: the share of your sitting time with good posture, if the camera could judge it.",
        "More detail, hour by hour, on the Pi: python3 -m desk_presence habits",
    ]
    return "\n".join(out)


def percent(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole else "-"


def scorecard(entries: list[dict], now: float, days: int = 7) -> str:
    """Grades the last few days of locks and breaks against the goals for leaving practice mode."""
    if days < 1:
        raise ValueError("days must be at least 1")
    since = now - days * 86400
    rows: dict[str, Counter] = {}
    to_lock: list[float] = []
    recent = sorted(
        (e for e in entries if _is_finite_number(e.get("at")) and e["at"] >= since),
        key=lambda e: e["at"],
    )
    for e in recent:
        day = time.strftime("%a %b %d", time.localtime(e["at"]))
        c = rows.setdefault(day, Counter())
        if e.get("kind") == "lock":
            c["locks"] += 1
            if e.get("wrong"):
                c["wrong"] += 1
            elif _is_finite_number(e.get("input_age")) and e["input_age"] >= 0:
                to_lock.append(e["input_age"])
        elif e.get("kind") == "held":
            c["held"] += 1
        elif e.get("kind") == "spell" and not e.get("locked"):
            if _is_finite_number(e.get("nobody")) and e["nobody"] >= MISSED_NOBODY:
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Desk presence PC helper")
    parser.add_argument("--port", help="COM port of the Pi, for example COM5 (found automatically if left out)")
    parser.add_argument("--install", action="store_true", help="start it in the background now and at every login")
    parser.add_argument("--uninstall", action="store_true", help="stop it, and stop it starting at login")
    parser.add_argument(
        "--sounds", nargs="?", const="all", metavar="NAME",
        help="play all of Buddy's sounds (or one named sound), with what each means",
    )
    parser.add_argument(
        "--sound-style", choices=tuple(SOUND_STYLES), default=None,
        help=f"sound style ({', '.join(SOUND_STYLES)}; default: {SOUND_DEFAULT_STYLE}, or {SOUND_STYLE_ENV})",
    )
    parser.add_argument("--scorecard", nargs="?", type=int, const=7, metavar="DAYS",
                        help="grade the locks and breaks of the last few days (7 if not given)")
    focus_group = parser.add_mutually_exclusive_group()
    focus_group.add_argument(
        "--focus", nargs="?", const=_DEFAULT_FOCUS, default=None, metavar="MIN",
        help=f"start a Pomodoro focus timer on the Pi ({FOCUS_MIN_MINUTES}-{FOCUS_MAX_MINUTES} minutes, or Pi default)",
    )
    focus_group.add_argument("--focus-stop", action="store_true", help="stop the Pomodoro focus timer on the Pi")
    parser.add_argument("--habits", "--summary", nargs="?", type=int, const=7, metavar="DAYS",
                        help="your desk time, breaks and posture over the last few days (7 if not given)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.sounds is not None:
        if args.sounds != "all" and args.sounds not in SOUNDS:
            parser.error(f"unknown sound {args.sounds!r}; choose from: {', '.join(SOUNDS)}")
        play_all_sounds(name=None if args.sounds == "all" else args.sounds, style=args.sound_style)
        return 0
    if args.sound_style is not None:
        set_sound_style(args.sound_style)
    if args.scorecard is not None:
        if args.scorecard < 1:
            parser.error("--scorecard DAYS must be at least 1")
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
    if args.habits is not None:
        days = read_habits(log_file().with_name(HABITS_NAME))
        print(habits_report(days, time.strftime("%Y-%m-%d"), max(1, args.habits)))
        return 0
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
            args.port, stop, history=base.with_name(HISTORY_NAME), habits=base.with_name(HABITS_NAME),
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
