"""Settings, loaded from a TOML file. Every setting has a safe default."""

from __future__ import annotations

import math
import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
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
class CameraSettings:
    # Optional IMX500 dual-stream mode: keeps 640x480 lores for pose/gestures/hands while
    # grabbing a sharper high-res picture only during face unlock. Automatically falls back
    # to single-stream 640x480 if the camera rejects dual-stream.
    dual_stream: bool = False
    # Width and height of the high-resolution main stream when dual_stream is true.
    # 2028x1520 is the IMX500's 2x2 binned native 4:3 mode (keeps full ~30 fps pose rate).
    highres_size: list[int] = field(default_factory=lambda: [2028, 1520])


@dataclass
class LightingSettings:
    # Automatically adjust SSD1306 OLED brightness from the camera's room-light reading.
    auto_contrast: bool = True
    # Lowest OLED contrast in a dark room (0 to 255) and highest in bright daylight (0 to 255).
    min_contrast: int = 8
    max_contrast: int = 220
    # Room brightness (lux) treated as dark (min_contrast) and bright (max_contrast).
    dark_lux: float = 10.0
    bright_lux: float = 400.0
    # Ignore contrast steps smaller than this so the screen never flickers on I2C.
    contrast_deadband: int = 8
    # Minimum seconds between OLED contrast updates.
    update_interval_seconds: float = 2.0
    # Smoothing factor for room light readings (0 < smoothing <= 1; smaller is smoother).
    smoothing: float = 0.2
    # Practice-first lighting ergonomics hints logged in events.jsonl (never interrupts).
    ergonomics_hints: bool = True
    # Below low_light_lux while at your desk -> low_desk_light; above glare_lux -> harsh_glare.
    low_light_lux: float = 35.0
    glare_lux: float = 900.0
    # Below this colour temperature (Kelvin) in indoor light -> warm_night_light.
    warm_night_kelvin: float = 3200.0
    # Lighting condition must persist this many seconds before logging a hint.
    hint_hold_seconds: float = 30.0
    # Wait at least this many seconds before logging the same lighting hint again.
    hint_cooldown_seconds: float = 1800.0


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
    camera: CameraSettings = field(default_factory=CameraSettings)
    lighting: LightingSettings = field(default_factory=LightingSettings)


def _apply(target, values: dict, where: str) -> None:
    known = {f.name: f for f in fields(target)}
    for key, value in values.items():
        if key not in known:
            raise ValueError(f"Unknown setting '{where}{key}'")
        current = getattr(target, key)
        if isinstance(value, dict):
            if not is_dataclass(current):
                raise ValueError(
                    f"Setting '{where}{key}' should be {type(current).__name__}, got table"
                )
            _apply(current, value, f"{where}{key}.")
        else:
            if isinstance(current, float) and isinstance(value, int) and not isinstance(value, bool):
                value = float(value)
            if type(value) is not type(current):
                raise ValueError(
                    f"Setting '{where}{key}' should be {type(current).__name__}, got {value!r}"
                )
            setattr(target, key, value)


def _check_finite(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _validate_camera(cam: CameraSettings) -> None:
    if not isinstance(cam.dual_stream, bool):
        raise ValueError("camera.dual_stream must be a bool")
    size = cam.highres_size
    if not isinstance(size, (list, tuple)) or len(size) != 2:
        raise ValueError("camera.highres_size must be a 2-element list [width, height]")
    w, h = size
    if type(w) is not int or type(h) is not int:
        raise ValueError("camera.highres_size values must be integers")
    if not (640 <= w <= 4056 and 480 <= h <= 3040):
        raise ValueError("camera.highres_size must be between [640, 480] and [4056, 3040]")
    if w % 2 != 0 or h % 2 != 0:
        raise ValueError("camera.highres_size width and height must be even integers")


def _validate_lighting(lt: LightingSettings) -> None:
    if not isinstance(lt.auto_contrast, bool):
        raise ValueError("lighting.auto_contrast must be a bool")
    if not isinstance(lt.ergonomics_hints, bool):
        raise ValueError("lighting.ergonomics_hints must be a bool")
    for name, val in (
        ("lighting.min_contrast", lt.min_contrast),
        ("lighting.max_contrast", lt.max_contrast),
        ("lighting.contrast_deadband", lt.contrast_deadband),
    ):
        if type(val) is not int or not (0 <= val <= 255):
            raise ValueError(f"{name} must be an integer between 0 and 255")
    if lt.min_contrast > lt.max_contrast:
        raise ValueError("lighting.min_contrast must be <= lighting.max_contrast")
    dark_lux = _check_finite(lt.dark_lux, "lighting.dark_lux")
    bright_lux = _check_finite(lt.bright_lux, "lighting.bright_lux")
    if dark_lux < 0.0:
        raise ValueError("lighting.dark_lux must be nonnegative")
    if bright_lux <= dark_lux:
        raise ValueError("lighting.bright_lux must be greater than lighting.dark_lux")
    interval = _check_finite(lt.update_interval_seconds, "lighting.update_interval_seconds")
    if interval < 0.0:
        raise ValueError("lighting.update_interval_seconds must be nonnegative")
    smoothing = _check_finite(lt.smoothing, "lighting.smoothing")
    if not (0.0 < smoothing <= 1.0):
        raise ValueError("lighting.smoothing must be greater than 0 and at most 1")
    low_light = _check_finite(lt.low_light_lux, "lighting.low_light_lux")
    glare = _check_finite(lt.glare_lux, "lighting.glare_lux")
    if low_light < 0.0:
        raise ValueError("lighting.low_light_lux must be nonnegative")
    if glare <= low_light:
        raise ValueError("lighting.glare_lux must be greater than lighting.low_light_lux")
    warm_k = _check_finite(lt.warm_night_kelvin, "lighting.warm_night_kelvin")
    if not (1000.0 <= warm_k <= 10000.0):
        raise ValueError("lighting.warm_night_kelvin must be between 1000 and 10000")
    hold = _check_finite(lt.hint_hold_seconds, "lighting.hint_hold_seconds")
    cooldown = _check_finite(lt.hint_cooldown_seconds, "lighting.hint_cooldown_seconds")
    if hold < 0.0:
        raise ValueError("lighting.hint_hold_seconds must be nonnegative")
    if cooldown < 0.0:
        raise ValueError("lighting.hint_cooldown_seconds must be nonnegative")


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
    _validate_camera(settings.camera)
    _validate_lighting(settings.lighting)
    return settings
