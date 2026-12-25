"""Fixed USB serial protocol definitions shared conceptually with pi/desk_presence/protocol.py."""

from __future__ import annotations

import re

# The Pi shows up with these USB IDs (see pi/setup/usb-gadget.sh).
PI_VENDOR_ID = 0x1D6B
PI_PRODUCT_ID = 0x0104

MAX_LINE = 32
FOCUS_MIN_MINUTES = 1
FOCUS_MAX_MINUTES = 240
FOCUS_MINUTES_PATTERN = re.compile(r"[1-9][0-9]{0,2}")
DAY_PATTERN = re.compile(r"DAY (\d{8}) (\d{1,4}) (\d{1,3}) (\d{1,3}|-) (\d{1,4})")
PIN_PATTERN = re.compile(r"[A-Za-z0-9]{4,20}")

# Security and recovery alerts still chirp while on a call; routine chirps stay quiet.
CRITICAL_SOUNDS = frozenset({"someone_behind", "face_refused", "unlock_failed"})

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
    "NOT_RECOGNIZED": ("Face unlock didn't recognize you after you sat down",),
    "NEED_PIN": ("The Pi asked for your PIN, for face unlock",),
    "PIN_OK": ("The Pi has your PIN now (kept in its memory only)",),
    "DIM": ("",),
    "UNDIM": ("",),
    "LOCK_HELD TYPING": ("The camera saw nobody, but you were using the keyboard or mouse, so no lock",),
    "LOCK_HELD CALL": ("The camera saw nobody, but you were on a call, so no lock",),
    "GESTURE WAVE": ("You waved, and Buddy waved back", "hello"),
    "MEDIA PLAY_PAUSE": ("Gesture: pressed Play/Pause", "play_pause"),
    "FACE WINK": ("You winked at Buddy, and it winked back", "wink"),
    "FACE SMILE": ("You smiled at Buddy, and it grinned back", "smile_back"),
    "GAME YOU_WIN": ("Rock, paper, scissors: you won the round", "game_you_win"),
    "GAME BUDDY_WINS": ("Rock, paper, scissors: Buddy won the round", "game_buddy_wins"),
    "GAME DRAW": ("Rock, paper, scissors: a draw", "game_draw"),
    "BREAK_DUE": ("You've been at your desk a long while without a break: time to stretch your legs", "break_due"),
    "SIT_UP": ("You've been slouching or leaning for a while: sit up tall", "sit_up"),
}

NOTES = {
    "BREAK_DUE": (
        "Time for a break?",
        "You've been at your desk a long while. Stand up, stretch, look at something far away for a minute.",
    ),
    "SIT_UP": (
        "Sit up tall",
        "Buddy has seen you slouching or leaning for a couple of minutes.",
    ),
}

CAMERA = {
    "CAMERA SEATED": "sitting",
    "CAMERA STOOD_UP": "standing",
    "CAMERA AWAY": "nobody",
    "CAMERA TOO_DARK": "too dark",
}


def parse_from_pi(line: bytes) -> str | None:
    """Return the message if it's on the strict allowlist, otherwise None."""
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
