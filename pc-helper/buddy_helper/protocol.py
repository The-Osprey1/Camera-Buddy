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
VITALS_PREFIX = "VITALS "
VITALS_PATTERN = re.compile(
    r"VITALS (0|[1-9][0-9]{0,2}) (0|[1-9][0-9]{0,2}) (0|[1-9][0-9]{0,2}|-) (0|[1-9][0-9]{0,2}|-)"
)
VITALS_MIN_TEMP = 0
VITALS_MAX_TEMP = 150
DAY_PATTERN = re.compile(r"DAY (\d{8}) (\d{1,4}) (\d{1,3}) (\d{1,3}|-) (\d{1,4})")
PIN_PATTERN = re.compile(r"[A-Za-z0-9]{4,20}")

# Security and recovery alerts still chirp while on a call; routine chirps stay quiet.
CRITICAL_SOUNDS = frozenset({"someone_behind", "face_refused", "unlock_failed", "lock_failed"})

TO_PI = {"LOCKED", "LOCK_SCREEN", "UNLOCKED", "PAUSE", "CALL ON", "CALL OFF", "FOCUS START", "FOCUS STOP"}
FROM_PI = {
    "PAUSED": ("Desk presence paused", "paused"),
    "RESUMED": ("Desk presence resumed", "resumed"),
    "WARN SECOND_PERSON": ("Someone is standing behind you", "someone_behind"),
    "LOCKING": ("Locking: you walked away", "locking"),
    "LOCK_NOW": ("The Pi's Windows+L didn't lock the PC, so it asked this helper to",),
    "LOCK_FAILED": ("You walked away, but the PC won't lock. Buddy keeps trying", "lock_failed"),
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


def _decode_ascii_line(line: bytes | str) -> str | None:
    if isinstance(line, bytes):
        if len(line) > MAX_LINE + 2:
            return None
        try:
            line = line.decode("ascii")
        except UnicodeDecodeError:
            return None
    elif isinstance(line, str):
        if len(line) > MAX_LINE + 2 or not line.isascii():
            return None
    else:
        return None
    text = line.strip()
    if len(text) > MAX_LINE or "\r" in text or "\n" in text:
        return None
    return text


def _clamp_int(value: int, low: int, high: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an int")
    return max(low, min(high, value))


def format_vitals(
    cpu: int,
    ram: int,
    gpu: int | None = None,
    temp: int | None = None,
) -> str:
    """Format a validated VITALS line, clamping integer readings into protocol bounds."""
    c = _clamp_int(cpu, 0, 100, "cpu")
    r = _clamp_int(ram, 0, 100, "ram")
    g = "-" if gpu is None else str(_clamp_int(gpu, 0, 100, "gpu"))
    t = "-" if temp is None else str(_clamp_int(temp, VITALS_MIN_TEMP, VITALS_MAX_TEMP, "temp"))
    return f"{VITALS_PREFIX}{c} {r} {g} {t}"


def parse_vitals(line: bytes | str) -> tuple[int, int, int | None, int | None] | None:
    """Parse "VITALS <cpu> <ram> <gpu|-> <temp|->" or return None if invalid."""
    text = _decode_ascii_line(line)
    if text is None or not text.startswith(VITALS_PREFIX):
        return None
    match = VITALS_PATTERN.fullmatch(text)
    if match is None:
        return None
    raw_cpu, raw_ram, raw_gpu, raw_temp = match.groups()
    cpu = int(raw_cpu)
    ram = int(raw_ram)
    if not (0 <= cpu <= 100 and 0 <= ram <= 100):
        return None
    gpu = None if raw_gpu == "-" else int(raw_gpu)
    if gpu is not None and not (0 <= gpu <= 100):
        return None
    temp = None if raw_temp == "-" else int(raw_temp)
    if temp is not None and not (VITALS_MIN_TEMP <= temp <= VITALS_MAX_TEMP):
        return None
    return (cpu, ram, gpu, temp)
