"""The few fixed messages the Pi and the PC helper send each other over the USB cable.

Anything not on these lists is ignored, so the cable can't be used to run anything.
One message per line, plain text. The only parameterised lines are the PIN (letters and
digits), the keyboard/mouse idle seconds, and the optional Pomodoro focus length in minutes.
"""

from __future__ import annotations

import re

# PC helper -> Pi. LOCK_SCREEN means the Windows lock screen itself is showing.
# LOCKED means the PC can't be used right now for another reason too, such as an
# admin ("allow changes?") prompt, where a PIN must never be typed.
LOCKED = "LOCKED"
LOCK_SCREEN = "LOCK_SCREEN"
UNLOCKED = "UNLOCKED"
PAUSE = "PAUSE"
CALL_ON = "CALL ON"
CALL_OFF = "CALL OFF"
FOCUS_START = "FOCUS START"
FOCUS_STOP = "FOCUS STOP"
FROM_PC = {LOCKED, LOCK_SCREEN, UNLOCKED, PAUSE, CALL_ON, CALL_OFF, FOCUS_START, FOCUS_STOP}
# "INPUT 12": seconds since a person last used the PC's keyboard or mouse, sent with
# the lock status. Whole seconds, capped at 999999.
INPUT_PREFIX = "INPUT "
INPUT_PATTERN = re.compile(r"[0-9]{1,6}")
# "FOCUS START 25": start a Pomodoro focus session for that many minutes (1 to 240).
# Plain "FOCUS START" uses the Pi's configured work_minutes.
FOCUS_START_PREFIX = "FOCUS START "
FOCUS_MIN_MINUTES = 1
FOCUS_MAX_MINUTES = 240
FOCUS_MINUTES_PATTERN = re.compile(r"[1-9][0-9]{0,2}")
# "TIME 20261221 135302": the PC's local date and time, sent every minute. The Pi has no
# network and no clock battery, so its habit history takes the date from this.
TIME_PREFIX = "TIME "
TIME_PATTERN = re.compile(r"(\d{4})(\d{2})(\d{2}) (\d{2})(\d{2})(\d{2})")
# "PIN 1234": your Windows PIN, typed into the helper's prompt. The Pi keeps it in memory only.
PIN_PREFIX = "PIN "
PIN_PATTERN = re.compile(r"[A-Za-z0-9]{4,20}")

# Pi -> PC helper
PAUSED = "PAUSED"
RESUMED = "RESUMED"
WARN_SECOND_PERSON = "WARN SECOND_PERSON"
LOCKING = "LOCKING"
WOULD_LOCK = "WOULD_LOCK"
UNLOCKING = "UNLOCKING"
WOULD_UNLOCK = "WOULD_UNLOCK"
UNLOCK_FAILED = "UNLOCK_FAILED"
FACE_REFUSED = "FACE_REFUSED"
NOT_RECOGNIZED = "NOT_RECOGNIZED"
NEED_PIN = "NEED_PIN"
PIN_OK = "PIN_OK"
# Dim, then lock: a warning that the PC is about to lock, and its end.
DIM = "DIM"
UNDIM = "UNDIM"
# The camera saw nobody, but the keyboard or mouse was in use (or you were on a call), so no lock.
LOCK_HELD = "LOCK_HELD TYPING"
LOCK_HELD_CALL = "LOCK_HELD CALL"
# Gestures: you waved (Buddy waves back), and a hand at your ear (play or pause music).
GESTURE_WAVE = "GESTURE WAVE"
MEDIA_PLAY_PAUSE = "MEDIA PLAY_PAUSE"
# Your face while you look at Buddy: you winked (Buddy winks back), or smiled (it grins).
FACE_WINK = "FACE WINK"
FACE_SMILE = "FACE SMILE"
# Rock, paper, scissors: a round you won, Buddy won, or a draw.
GAME_YOU_WIN = "GAME YOU_WIN"
GAME_BUDDY_WINS = "GAME BUDDY_WINS"
GAME_DRAW = "GAME DRAW"
# Habits: at the desk too long without a break, and slouched or leaning for a while.
BREAK_DUE = "BREAK_DUE"
SIT_UP = "SIT_UP"
# "DAY 20261221 192 4 82 52": today's totals (minutes at the desk, breaks, upright percent
# or "-", longest stretch in minutes), every few minutes, for the helper's daily summaries.
DAY_PATTERN = re.compile(r"DAY \d{8} \d{1,4} \d{1,3} (\d{1,3}|-) \d{1,4}")
# What the camera sees (by presence.State value), for the helper's log.
CAMERA = {
    "seated": "CAMERA SEATED",
    "stood_up": "CAMERA STOOD_UP",
    "away": "CAMERA AWAY",
    "too_dark": "CAMERA TOO_DARK",
}
FROM_PI = {
    PAUSED, RESUMED, WARN_SECOND_PERSON, LOCKING, WOULD_LOCK,
    UNLOCKING, WOULD_UNLOCK, UNLOCK_FAILED, FACE_REFUSED, NOT_RECOGNIZED, NEED_PIN, PIN_OK,
    DIM, UNDIM, LOCK_HELD, LOCK_HELD_CALL, GESTURE_WAVE, MEDIA_PLAY_PAUSE, FACE_WINK, FACE_SMILE,
    GAME_YOU_WIN, GAME_BUDDY_WINS, GAME_DRAW, BREAK_DUE, SIT_UP, *CAMERA.values(),
}


def sendable(message: str) -> bool:
    """A fixed Pi -> PC message, or a well-formed DAY line."""
    return message in FROM_PI or (len(message) <= MAX_LINE and DAY_PATTERN.fullmatch(message) is not None)

MAX_LINE = 32


def _decode(line: bytes | str) -> str | None:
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


def parse(line: bytes | str, allowed: set[str]) -> str | None:
    message = _decode(line)
    return message if message in allowed else None


def parse_pin(line: bytes | str) -> str | None:
    """The PIN from a "PIN 1234" line, or None if the line isn't one."""
    text = _decode(line)
    if text is None or not text.startswith(PIN_PREFIX):
        return None
    pin = text[len(PIN_PREFIX):]
    return pin if PIN_PATTERN.fullmatch(pin) else None


def parse_input(line: bytes | str) -> float | None:
    """The seconds from an "INPUT 12" line, or None if the line isn't one."""
    text = _decode(line)
    if text is None or not text.startswith(INPUT_PREFIX):
        return None
    seconds = text[len(INPUT_PREFIX):]
    return float(seconds) if INPUT_PATTERN.fullmatch(seconds) else None


def parse_focus_start(line: bytes | str) -> int | None:
    """Minutes from a "FOCUS START 25" line (1 to 240), or None if the line isn't a valid one."""
    text = _decode(line)
    if text is None or not text.startswith(FOCUS_START_PREFIX):
        return None
    raw = text[len(FOCUS_START_PREFIX):]
    if not FOCUS_MINUTES_PATTERN.fullmatch(raw):
        return None
    minutes = int(raw)
    return minutes if FOCUS_MIN_MINUTES <= minutes <= FOCUS_MAX_MINUTES else None


def parse_time(line: bytes | str):
    """The PC's local time from a "TIME 20261221 135302" line, as a datetime, or None."""
    from datetime import datetime

    text = _decode(line)
    if text is None or not text.startswith(TIME_PREFIX):
        return None
    match = TIME_PATTERN.fullmatch(text[len(TIME_PREFIX):])
    if match is None:
        return None
    try:
        return datetime(*(int(g) for g in match.groups()))
    except ValueError:
        return None
