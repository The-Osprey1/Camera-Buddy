"""Settings, loaded from a TOML file. Every setting has a safe default."""

from __future__ import annotations

import math
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path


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
class ObjectSettings:
    # Desk object detection on the Pi's own processor (see objects.py): spots a phone,
    # cup, bottle or book on your desk. Needs setup/get-objects.sh; without it, turns
    # off cleanly without stopping presence, gestures or face unlock.
    enabled: bool = True
    # Practice mode for object actions: logs would_block_unlock_phone and
    # would_remind_drink without blocking face unlock or triggering live actions.
    practice_mode: bool = True
    model: str = "/opt/desk-presence/models/object_detection_nanodet_2022nov.onnx"
    # Pictures a second for object detection (keep low, e.g. 1-2, so Pi 4 stays light).
    fps: float = 1.5
    # OpenCV DNN CPU threads inside the object worker subprocess (1 to 8).
    threads: int = 2
    # Minimum confidence (0 to 1) per desk object class.
    phone_threshold: float = 0.45
    cup_threshold: float = 0.40
    bottle_threshold: float = 0.40
    book_threshold: float = 0.40
    # Overlap threshold (0 to 1) for merging duplicate detections (NMS).
    nms_threshold: float = 0.55
    # Multi-frame confirmation: consecutive detections needed before an object counts.
    confirm_frames: int = 2
    # Keep a confirmed object active for this long after a brief drop-out.
    hold_seconds: float = 2.0
    # Phone in view during face unlock: logs would_block_unlock_phone in practice mode,
    # and blocks unlock only when both practice_mode and objects.practice_mode are false.
    block_unlock_on_phone: bool = True
    # Minimum seconds between repeated phone-block log entries.
    phone_log_cooldown_seconds: float = 15.0
    # Seated minutes without seeing a cup or bottle before logging a drink reminder.
    # 0 turns the drink reminder off.
    drink_reminder_minutes: float = 60.0
    # Minimum minutes between repeated drink reminders.
    drink_cooldown_minutes: float = 30.0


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
    objects: ObjectSettings = field(default_factory=ObjectSettings)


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
    _validate_objects(settings.objects)
    return settings


def _require_finite_float(name: str, value: float, *, low: float, high: float, low_open: bool = False) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    if (value <= low if low_open else value < low) or value > high:
        op = ">" if low_open else ">="
        raise ValueError(f"{name} must be {op} {low} and <= {high}, got {value!r}")


def _require_int_range(name: str, value: int, *, low: int, high: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an int, got {value!r}")
    if value < low or value > high:
        raise ValueError(f"{name} must be between {low} and {high}, got {value!r}")


def _validate_objects(o: ObjectSettings) -> None:
    if not isinstance(o.model, str) or not o.model.strip():
        raise ValueError("objects.model must be a non-empty path")
    _require_finite_float("objects.fps", o.fps, low=0.0, high=15.0, low_open=True)
    _require_int_range("objects.threads", o.threads, low=1, high=8)
    _require_finite_float("objects.phone_threshold", o.phone_threshold, low=0.0, high=1.0, low_open=True)
    _require_finite_float("objects.cup_threshold", o.cup_threshold, low=0.0, high=1.0, low_open=True)
    _require_finite_float("objects.bottle_threshold", o.bottle_threshold, low=0.0, high=1.0, low_open=True)
    _require_finite_float("objects.book_threshold", o.book_threshold, low=0.0, high=1.0, low_open=True)
    _require_finite_float("objects.nms_threshold", o.nms_threshold, low=0.0, high=1.0, low_open=True)
    _require_int_range("objects.confirm_frames", o.confirm_frames, low=1, high=30)
    _require_finite_float("objects.hold_seconds", o.hold_seconds, low=0.0, high=60.0)
    _require_finite_float("objects.phone_log_cooldown_seconds", o.phone_log_cooldown_seconds, low=0.0, high=3600.0)
    _require_finite_float("objects.drink_reminder_minutes", o.drink_reminder_minutes, low=0.0, high=1440.0)
    _require_finite_float("objects.drink_cooldown_minutes", o.drink_cooldown_minutes, low=0.0, high=1440.0, low_open=True)
