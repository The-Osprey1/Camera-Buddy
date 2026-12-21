"""Pressing media keys on the PC by pretending to be a USB Consumer Control device.

setup/usb-gadget.sh sets up /dev/hidg1 as a standard USB HID Consumer Control
interface (Usage Page 0x0C, Usage 0x01, 2-byte little-endian usage array).
Writing a 2-byte Consumer usage code presses that media key; writing two zero
bytes releases it.

Just like the keyboard, this starts in practice mode: it logs what it would do
and never opens or writes to /dev/hidg1 until practice mode is switched off.
"""

from __future__ import annotations

import logging
import math
import os
import struct
import time

from . import protocol
from .config import MediaSettings

log = logging.getLogger(__name__)

# USB HID Usage Tables (Page 0x0C: Consumer) 16-bit usages.
NO_USAGE = 0x0000
MAX_USAGE = 0x03FF

USAGE_BRIGHTNESS_UP = 0x006F
USAGE_BRIGHTNESS_DOWN = 0x0070
USAGE_NEXT_TRACK = 0x00B5
USAGE_PREV_TRACK = 0x00B6
USAGE_STOP = 0x00B7
USAGE_PLAY_PAUSE = 0x00CD
USAGE_MUTE = 0x00E2
USAGE_VOLUME_UP = 0x00E9
USAGE_VOLUME_DOWN = 0x00EA

USAGES: dict[str, int] = {
    "play_pause": USAGE_PLAY_PAUSE,
    "next_track": USAGE_NEXT_TRACK,
    "prev_track": USAGE_PREV_TRACK,
    "stop": USAGE_STOP,
    "volume_up": USAGE_VOLUME_UP,
    "volume_down": USAGE_VOLUME_DOWN,
    "mute": USAGE_MUTE,
    "brightness_up": USAGE_BRIGHTNESS_UP,
    "brightness_down": USAGE_BRIGHTNESS_DOWN,
}
USAGE_NAMES: dict[int, str] = {code: name for name, code in USAGES.items()}

RELEASE = b"\x00\x00"

# Matches functions/hid.usb1/report_desc in setup/usb-gadget.sh:
#   Usage Page (Consumer 0x0C), Usage (Consumer Control 0x01), Collection (Application),
#   Logical Min (0), Logical Max (0x03FF), Usage Min (0), Usage Max (0x03FF),
#   Report Count (1), Report Size (16), Input (Data, Array, Abs), End Collection.
CONSUMER_REPORT_DESC = bytes([
    0x05, 0x0C,
    0x09, 0x01,
    0xA1, 0x01,
    0x15, 0x00,
    0x26, 0xFF, 0x03,
    0x19, 0x00,
    0x2A, 0xFF, 0x03,
    0x95, 0x01,
    0x75, 0x10,
    0x81, 0x00,
    0xC0,
])


def report(usage: int) -> bytes:
    """Encode a 16-bit Consumer Control usage as a 2-byte little-endian HID report."""
    if isinstance(usage, bool) or not isinstance(usage, int) or not (0 <= usage <= MAX_USAGE):
        raise ValueError(f"Consumer Control usage must be an int in 0..0x{MAX_USAGE:04X}, got {usage!r}")
    return struct.pack("<H", usage)


def _validate_press_args(usage: int, hold_seconds: float) -> bytes:
    if isinstance(usage, bool) or not isinstance(usage, int) or not (1 <= usage <= MAX_USAGE):
        raise ValueError(f"Consumer Control usage must be an int in 1..0x{MAX_USAGE:04X}, got {usage!r}")
    if (
        isinstance(hold_seconds, bool)
        or not isinstance(hold_seconds, (int, float))
        or not math.isfinite(hold_seconds)
        or hold_seconds < 0
    ):
        raise ValueError(f"hold_seconds must be a finite non-negative number, got {hold_seconds!r}")
    return report(usage)


class MediaHid:
    """Safe USB HID Consumer Control sender for /dev/hidg1."""

    def __init__(self, device: str = "/dev/hidg1", practice_mode: bool = True):
        self.device = device
        self.practice_mode = bool(practice_mode)
        self.would_have_sent: list[str] = []

    @property
    def available(self) -> bool:
        """Whether the HID gadget device exists and can be opened for writing."""
        return (
            bool(self.device)
            and os.path.exists(self.device)
            and not os.path.isdir(self.device)
            and os.access(self.device, os.W_OK)
        )

    def record_practice(self, usage: int, event_name: str = "would_media") -> None:
        """Record a practice-mode media action without opening or writing to the device."""
        _validate_press_args(usage, 0.0)
        name = USAGE_NAMES.get(usage, f"0x{usage:04X}")
        self.would_have_sent.append(name)
        log.info("Practice mode: %s (%s, 0x%04X)", event_name, name, usage)

    def press(self, usage: int, hold_seconds: float = 0.02) -> bool:
        """Press and release one Consumer Control usage.

        In practice mode this never touches the HID device and returns False.
        In live mode this writes the 2-byte usage report followed by 0x0000
        (always releasing even if interrupted) and returns True.
        """
        payload = _validate_press_args(usage, hold_seconds)
        if self.practice_mode:
            self.record_practice(usage, event_name="would_media")
            return False

        flags = os.O_WRONLY | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(self.device, flags)
        try:
            pressed = False
            try:
                self._send(fd, payload)
                pressed = True
                if hold_seconds > 0:
                    time.sleep(hold_seconds)
            finally:
                if pressed:
                    # Release even on SIGTERM/Ctrl+C so no media key stays stuck.
                    try:
                        self._send(fd, RELEASE)
                    except OSError:
                        pass
        finally:
            os.close(fd)
        return True

    def try_press(self, usage: int, hold_seconds: float = 0.02) -> bool:
        """Press a media key when available, returning False without crashing if unavailable."""
        _validate_press_args(usage, hold_seconds)
        if self.practice_mode:
            self.record_practice(usage, event_name="would_media")
            return False
        if not self.available:
            log.debug("Media HID device %s is unavailable", self.device)
            return False
        try:
            return self.press(usage, hold_seconds=hold_seconds)
        except OSError as e:
            log.warning("Could not send media key over %s: %s", self.device, e)
            return False

    @staticmethod
    def _send(fd: int, data: bytes, timeout: float = 0.5) -> None:
        deadline = time.monotonic() + timeout
        while True:
            try:
                written = os.write(fd, data)
                if written != len(data):
                    raise OSError(f"short media HID report write ({written}/{len(data)} bytes)")
                return
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise OSError("the PC isn't reading media keys (is the cable plugged in?)")
                time.sleep(0.005)

    def press_name(self, name: str, hold_seconds: float = 0.02) -> bool:
        if name not in USAGES:
            raise ValueError(f"Unknown media key {name!r}")
        return self.press(USAGES[name], hold_seconds=hold_seconds)

    def play_pause(self) -> bool:
        return self.press(USAGE_PLAY_PAUSE)

    def next_track(self) -> bool:
        return self.press(USAGE_NEXT_TRACK)

    def prev_track(self) -> bool:
        return self.press(USAGE_PREV_TRACK)

    def stop(self) -> bool:
        return self.press(USAGE_STOP)

    def volume_up(self) -> bool:
        return self.press(USAGE_VOLUME_UP)

    def volume_down(self) -> bool:
        return self.press(USAGE_VOLUME_DOWN)

    def mute(self) -> bool:
        return self.press(USAGE_MUTE)

    def brightness_up(self) -> bool:
        return self.press(USAGE_BRIGHTNESS_UP)

    def brightness_down(self) -> bool:
        return self.press(USAGE_BRIGHTNESS_DOWN)


class PracticeMediaHid(MediaHid):
    """Practice-only MediaHid: records what it would send and never writes to /dev/hidg1."""

    def __init__(self, device: str = "/dev/hidg1"):
        super().__init__(device=device, practice_mode=True)


class MediaController:
    """Coordinates practice-first auto-pause on leave and optional native gesture media keys."""

    def __init__(self, settings: MediaSettings, hid: MediaHid, *, global_practice_mode: bool = True):
        self.settings = settings
        self.hid = hid
        self._global_practice = bool(global_practice_mode)
        self.last_pause_at: float | None = None
        self.paused_for_absence = False

    @property
    def practice_mode(self) -> bool:
        """Real media HID writes are blocked whenever global, media, or device practice mode is on."""
        return self._global_practice or self.settings.practice_mode or self.hid.practice_mode

    def on_leave(self, now: float, reason: str, events) -> bool:
        """Called once on a walk-away lock trigger. Returns True only if a real HID key was sent."""
        if not self.settings.enabled or not self.settings.pause_on_leave:
            return False
        if self.paused_for_absence:
            return False
        if (
            self.last_pause_at is not None
            and now - self.last_pause_at < self.settings.min_seconds_between_pauses
        ):
            return False

        if self.practice_mode:
            self.hid.record_practice(USAGE_PLAY_PAUSE, event_name="would_pause_media")
            events.write("would_pause_media", reason=reason)
            self.last_pause_at = now
            self.paused_for_absence = True
            return False

        if not self.hid.available:
            events.write("media_pause_skipped", reason="device unavailable", device=self.hid.device)
            log.warning("Could not pause media on leave: %s is unavailable", self.hid.device)
            return False

        try:
            self.hid.play_pause()
        except OSError as e:
            events.write("media_pause_failed", reason=reason, error=str(e))
            log.warning("Could not pause media on leave: %s", e)
            return False

        self.last_pause_at = now
        self.paused_for_absence = True
        events.write("paused_media", reason=reason, transport="hid")
        return True

    def on_return(self, confirmed_seated: bool, events) -> bool:
        """Reset per-absence state when confirmed seated; only resumes if resume_on_return is enabled."""
        if not self.paused_for_absence or not confirmed_seated:
            return False
        self.paused_for_absence = False
        if not self.settings.enabled or not self.settings.resume_on_return:
            return False

        if self.practice_mode:
            self.hid.record_practice(USAGE_PLAY_PAUSE, event_name="would_resume_media")
            events.write("would_resume_media", reason="returned")
            return False

        if not self.hid.available:
            events.write("media_resume_skipped", reason="device unavailable", device=self.hid.device)
            log.warning("Could not resume media on return: %s is unavailable", self.hid.device)
            return False

        try:
            self.hid.play_pause()
        except OSError as e:
            events.write("media_resume_failed", reason="returned", error=str(e))
            log.warning("Could not resume media on return: %s", e)
            return False

        events.write("resumed_media", reason="returned", transport="hid")
        return True

    def gesture_play_pause(self, helper, events) -> bool:
        """Handle Play/Pause gesture: prefer /dev/hidg1 when enabled/available, else fall back to helper.

        Returns True only if a real HID key was written to /dev/hidg1.
        """
        if self.settings.enabled and self.settings.use_for_gestures:
            if self.practice_mode:
                self.hid.record_practice(USAGE_PLAY_PAUSE, event_name="would_media")
                events.write("would_media", action="play_pause", source="gesture")
                helper.send(protocol.MEDIA_PLAY_PAUSE)
                return False
            if self.hid.available:
                try:
                    self.hid.play_pause()
                except OSError as e:
                    events.write("media_failed", action="play_pause", source="gesture", error=str(e))
                    log.warning("Native media Play/Pause failed, falling back to PC helper: %s", e)
                else:
                    events.write("media_sent", action="play_pause", source="gesture", transport="hid")
                    return True
        helper.send(protocol.MEDIA_PLAY_PAUSE)
        return False
