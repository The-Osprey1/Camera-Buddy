"""Settings, loaded from a TOML file. Every setting has a safe default."""

from __future__ import annotations

import math
import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

_BLE_MAC_RE = re.compile(r"\A[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}\Z")
_BLE_INVALID_MACS = frozenset({"00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"})


def validate_ble_mac(mac: str) -> str:
    """Validate and normalize a Bluetooth MAC address (AA:BB:CC:DD:EE:FF)."""
    if not isinstance(mac, str) or not _BLE_MAC_RE.fullmatch(mac):
        raise ValueError(
            "ble.device_mac must be a Bluetooth MAC address like AA:BB:CC:DD:EE:FF"
        )
    normalized = mac.upper()
    if normalized in _BLE_INVALID_MACS:
        raise ValueError(f"ble.device_mac {normalized!r} is not a valid device address")
    return normalized


@dataclass
class PresenceSettings:
    # A pose keypoint counts only if the model is at least this sure of it (0 to 1).
    min_keypoint_score: float = 0.3
    # How many head and shoulder points must be visible for a body to count.
    min_upper_body_points: int = 3
    # Your body must be gone for this long before the PC locks.
    away_seconds: float = 5.0
    # A body must be seen this long before it counts as "back" (ignores one-frame flickers).
    return_confirm_seconds: float = 0.5
    # Shoulders this far above your usual seated height (as a share of picture height) means "stood up".
    stand_rise: float = 0.15
    # Below this brightness the Pi does nothing at all, because it can't judge. 0 turns the check off.
    min_lux: float = 5.0
    # Typing check: never lock while the keyboard or mouse was used this recently
    # (the PC helper tells the Pi). 0 turns the check off.
    typing_grace_seconds: float = 10.0
    # Dim the screen this long after you leave, as a warning before the lock.
    # Must be less than away_seconds; 0 turns dimming off.
    dim_seconds: float = 3.0
    # At least this long between two locks.
    min_seconds_between_locks: float = 15.0


@dataclass
class SecondPersonSettings:
    # A second body this big compared with yours counts (filters out people far behind you).
    min_size_ratio: float = 0.25
    # It has to stay in view this long.
    seconds: float = 2.0
    # "warn" tells the PC helper; "lock" also locks the PC; "off" ignores it.
    action: str = "warn"
    # At most one warning per this many seconds.
    cooldown_seconds: float = 60.0


@dataclass
class UnlockSettings:
    # "practice" writes down when it would have unlocked and types nothing; "on" types
    # your PIN for real (only once practice_mode is off too); "off" never looks for faces.
    mode: str = "practice"
    # Your enrolled face (numbers only, no photos). desk-face makes it.
    face_file: str = "~/desk-presence/face.npz"
    models_dir: str = "/opt/desk-presence/models"
    # How alike a face must be to yours (0 to 1). Higher is stricter.
    match_threshold: float = 0.45
    # Your face must match on this many checks in a row, spread over at least match_seconds.
    match_frames: int = 5
    match_seconds: float = 0.8
    # Stop looking this long after you sit down, until you next leave and come back.
    give_up_seconds: float = 30.0
    # Only unlock if the Pi itself locked the PC, at most this many hours ago.
    max_hours: float = 4.0
    # The fake-face check: below this score a face counts as a photo or a screen.
    # 0 is the model's own even line; raise it to be stricter. A matching face that
    # looks fake on fake_frames checks turns auto-unlock off until you unlock by hand.
    real_face_threshold: float = 0.0
    fake_frames: int = 3


@dataclass
class DisplaySettings:
    enabled: bool = True
    i2c_bus: int = 1
    address: int = 0x3C
    # Degrees, rather than luma's quarter-turn numbering. 180 suits Camera Buddy,
    # where the screen sits upside down; 0 for one mounted the right way up.
    rotate: int = 180
    # "eyes": animated eyes that follow you, with a caption when something happens.
    # "status": the text status screen. Starting up, camera problems and desk-check
    # always use the status screen.
    style: str = "eyes"
    # If the eyes look away from you rather than at you, set this to true.
    eyes_mirror: bool = False


@dataclass
class GestureSettings:
    # Whole-arm gestures (see gestures.py). Waving is always harmless: Buddy waves back.
    enabled: bool = True
    # How long each held pose must be held.
    hold_seconds: float = 1.0
    lock_hold_seconds: float = 2.0
    # Nothing fires for this long after a gesture.
    cooldown_seconds: float = 3.0
    # Wrists and elbows are the camera's least sure points, so they count from this
    # score (the holds and swings above keep a stray guess from firing anything).
    min_arm_score: float = 0.2
    # A point or pose that drops out for up to this long is taken as still there.
    grace_seconds: float = 0.4
    # Also see a wave as a hand moving beside your head, for when the camera reports no
    # wrist. Needs the camera's picture on the Pi while you're in view (never saved).
    motion_wave: bool = True
    # Hand tracking on the Pi's processor (see hands.py): finds your hands and the sign
    # each one makes, so gestures work even when the camera reports no wrist. Needs
    # setup/get-hands.sh; without it, gestures use the body points as before.
    hand_tracking: bool = True
    hand_python: str = "/opt/desk-presence/hands-venv/bin/python"
    hand_model: str = "/opt/desk-presence/models/gesture_recognizer.task"
    # Pictures a second for hand tracking (more is smoother, and uses more processor).
    hand_fps: float = 10.0
    # A hand sign counts once the recognizer is at least this sure of it (0 to 1).
    min_sign_score: float = 0.6
    # An open palm held still this long pauses or resumes (longer than hold_seconds,
    # so raising your hand to wave doesn't pause).
    palm_hold_seconds: float = 1.5
    # Turn single gestures off.
    lock: bool = True
    phone: bool = True
    hands_up: bool = True
    thumbs_up: bool = True
    palm: bool = True
    point: bool = True
    victory: bool = True


@dataclass
class BleSettings:
    # Offline Bluetooth 5.0 phone-nearby check using local BlueZ readings only.
    enabled: bool = False
    # Bluetooth MAC address of your paired phone (e.g. "AA:BB:CC:DD:EE:FF").
    # Run pi/setup/desk-ble-pair once so BlueZ stores the phone's IRK locally.
    device_mac: str = ""
    # Require your phone to be nearby before face unlock types your PIN.
    # Only blocks real unlocks when both practice_mode flags are false.
    require_for_unlock: bool = False
    # Practice mode for the Bluetooth check: log what it would allow or block
    # without blocking face unlock yet.
    practice_mode: bool = True
    # Hysteresis RSSI thresholds in dBm (closer to 0 is stronger/closer):
    # >= enter_rssi counts as near the desk; <= leave_rssi counts as away.
    enter_rssi: int = -68
    leave_rssi: int = -78
    # How often to check BlueZ in the background (seconds).
    poll_seconds: float = 5.0
    # Stationary phones pause BLE adverts when the screen is off: once seen near
    # (or actively Connected), keep treating the phone as near for this long.
    stale_grace_seconds: float = 180.0
    # If Bluetooth is off or missing on the Pi, fall back to face-only unlock
    # instead of locking you out.
    fail_open_if_unavailable: bool = True


@dataclass
class Settings:
    # Practice mode: write down what it would do, press no keys. Leave on for the first week.
    practice_mode: bool = True
    keyboard_device: str = "/dev/hidg0"
    helper_device: str = "/dev/ttyGS0"
    event_log: str = "~/desk-presence/events.jsonl"
    camera_model: str = "/usr/share/imx500-models/imx500_network_higherhrnet_coco.rpk"
    # 180 for a camera mounted upside down (as in Camera Buddy, where the ribbon cable
    # only fits that way), 0 for one mounted the right way up.
    camera_rotate: int = 180
    # How long the pause switch pauses for.
    pause_seconds: float = 3600.0
    # Raspberry Pi pin number (BCM numbering) for an optional pause button. 0 means no button.
    pause_button_pin: int = 0
    presence: PresenceSettings = field(default_factory=PresenceSettings)
    second_person: SecondPersonSettings = field(default_factory=SecondPersonSettings)
    unlock: UnlockSettings = field(default_factory=UnlockSettings)
    display: DisplaySettings = field(default_factory=DisplaySettings)
    gestures: GestureSettings = field(default_factory=GestureSettings)
    ble: BleSettings = field(default_factory=BleSettings)


def _apply(target, values: dict, where: str) -> None:
    known = {f.name: f for f in fields(target)}
    for key, value in values.items():
        if key not in known:
            raise ValueError(f"Unknown setting '{where}{key}'")
        current = getattr(target, key)
        if isinstance(value, dict):
            _apply(current, value, f"{where}{key}.")
        else:
            if isinstance(current, float) and isinstance(value, int) and not isinstance(value, bool):
                value = float(value)
            if type(value) is not type(current):
                raise ValueError(
                    f"Setting '{where}{key}' should be {type(current).__name__}, got {value!r}"
                )
            setattr(target, key, value)


def load(path: str | Path | None) -> Settings:
    settings = Settings()
    if path is not None:
        with open(path, "rb") as f:
            _apply(settings, tomllib.load(f), "")
    if settings.second_person.action not in ("warn", "lock", "off"):
        raise ValueError("second_person.action must be 'warn', 'lock' or 'off'")
    if settings.unlock.mode not in ("practice", "on", "off"):
        raise ValueError("unlock.mode must be 'practice', 'on' or 'off'")
    if settings.camera_rotate not in (0, 180):
        raise ValueError("camera_rotate must be 0 or 180 degrees")
    if settings.display.i2c_bus < 0:
        raise ValueError("display.i2c_bus must be nonnegative")
    if settings.display.address not in (0x3C, 0x3D):
        raise ValueError("display.address must be 0x3c or 0x3d")
    if settings.display.style not in ("eyes", "status"):
        raise ValueError("display.style must be 'eyes' or 'status'")
    if settings.gestures.hand_fps <= 0:
        raise ValueError("gestures.hand_fps must be more than 0")
    if settings.display.rotate not in (0, 180):
        raise ValueError("display.rotate must be 0 or 180 degrees")
    _validate_ble(settings.ble)
    return settings


def _validate_ble(ble: BleSettings) -> None:
    for name in ("enabled", "require_for_unlock", "practice_mode", "fail_open_if_unavailable"):
        if not isinstance(getattr(ble, name), bool):
            raise ValueError(f"ble.{name} must be a boolean")
    if not isinstance(ble.device_mac, str):
        raise ValueError("ble.device_mac must be a string")
    if ble.device_mac != "":
        ble.device_mac = validate_ble_mac(ble.device_mac)
    for name in ("enter_rssi", "leave_rssi"):
        value = getattr(ble, name)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"ble.{name} must be an integer in dBm")
        if not (-127 <= value <= 0):
            raise ValueError(f"ble.{name} must be between -127 and 0 dBm")
    if ble.leave_rssi >= ble.enter_rssi:
        raise ValueError("ble.leave_rssi must be less than ble.enter_rssi")
    if isinstance(ble.poll_seconds, bool) or not isinstance(ble.poll_seconds, (int, float)):
        raise ValueError("ble.poll_seconds must be a number")
    if not math.isfinite(ble.poll_seconds) or not (0.5 <= ble.poll_seconds <= 300.0):
        raise ValueError("ble.poll_seconds must be finite and between 0.5 and 300 seconds")
    if isinstance(ble.stale_grace_seconds, bool) or not isinstance(ble.stale_grace_seconds, (int, float)):
        raise ValueError("ble.stale_grace_seconds must be a number")
    if not math.isfinite(ble.stale_grace_seconds) or not (0.0 <= ble.stale_grace_seconds <= 3600.0):
        raise ValueError("ble.stale_grace_seconds must be finite and between 0 and 3600 seconds")
