"""Settings, loaded from a TOML file. Every setting has a safe default."""

from __future__ import annotations

import math
import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path

from ._validation import (
    require_bool,
    require_choice,
    require_float,
    require_int,
    require_nonempty_path,
    validate_ble_mac,
)
from .schedule import parse_hhmm

# Allowlisted actions for finger-count air macros ("" disables that finger count).
# Fixed allowlist only: never arbitrary key names or shell commands.
AIR_MACRO_ACTIONS = (
    "",
    "media_play_pause",
    "media_next",
    "media_prev",
    "volume_up",
    "volume_down",
    "volume_mute",
    "mic_mute",
)


@dataclass
class PresenceSettings:
    min_keypoint_score: float = 0.3
    min_upper_body_points: int = 3
    away_seconds: float = 5.0
    return_confirm_seconds: float = 0.5
    flicker_seconds: float = 1.0
    stand_rise: float = 0.15
    min_lux: float = 5.0
    typing_grace_seconds: float = 10.0
    dim_seconds: float = 3.0
    min_seconds_between_locks: float = 15.0


@dataclass
class SecondPersonSettings:
    min_size_ratio: float = 0.25
    seconds: float = 2.0
    action: str = "warn"
    cooldown_seconds: float = 60.0


@dataclass
class UnlockSettings:
    mode: str = "practice"
    face_file: str = "~/desk-presence/face.npz"
    models_dir: str = "/opt/desk-presence/models"
    match_threshold: float = 0.45
    match_frames: int = 5
    match_seconds: float = 0.8
    give_up_seconds: float = 30.0
    max_hours: float = 4.0
    real_face_threshold: float = 0.0
    fake_frames: int = 3
    face_model: str = "auto"
    match_top_k: int = 3
    max_enrolled_looks: int = 200
    facing_check: bool = True
    max_yaw_ratio: float = 0.45
    max_roll_degrees: float = 25.0
    min_pitch_ratio: float = 0.22
    max_pitch_ratio: float = 0.78
    anti_spoof_multicrop: bool = True
    min_enroll_sharpness: float = 15.0
    min_unlock_sharpness: float = 12.0
    require_offline: bool = True


@dataclass
class DisplaySettings:
    enabled: bool = True
    i2c_bus: int = 1
    address: int = 0x3C
    rotate: int = 180
    style: str = "eyes"
    eyes_mirror: bool = False
    fps: int = 30
    mouth: bool = True


@dataclass
class GestureSettings:
    enabled: bool = True
    hold_seconds: float = 1.0
    lock_hold_seconds: float = 2.0
    cooldown_seconds: float = 3.0
    min_arm_score: float = 0.2
    grace_seconds: float = 0.5
    motion_wave: bool = True
    hand_tracking: bool = True
    hand_python: str = "/opt/desk-presence/hands-venv/bin/python"
    hand_model: str = "/opt/desk-presence/models/gesture_recognizer.task"
    hand_fps: float = 15.0
    hand_input_size: int = 320
    hand_pose_gate: bool = True
    hand_missing_wrist_mode: str = "probe"
    hand_idle_fps: float = 6.0
    hand_gate_grace_seconds: float = 2.0
    hand_roi_enabled: bool = True
    hand_roi_padding: float = 0.5
    hand_roi_refresh_frames: int = 10
    hand_smooth_window: int = 3
    min_sign_score: float = 0.50
    palm_hold_seconds: float = 1.5
    lock: bool = True
    phone: bool = False
    hands_up: bool = True
    thumbs_up: bool = True
    thumbs_down: bool = True
    palm: bool = True
    point: bool = True
    victory: bool = True


@dataclass
class AirMacroSettings:
    enabled: bool = True
    practice_mode: bool = True
    hold_seconds: float = 1.2
    cooldown_seconds: float = 3.0
    grace_seconds: float = 0.45
    min_hand_y_above_desk: float = 0.30
    typing_grace_seconds: float = 2.0
    zero_fingers: str = ""
    one_finger: str = ""
    two_fingers: str = ""
    three_fingers: str = "mic_mute"
    four_fingers: str = "media_next"
    five_fingers: str = ""


@dataclass
class CameraSettings:
    dual_stream: bool = False
    highres_size: list[int] = field(default_factory=lambda: [2028, 1520])
    low_light_isp: bool = True
    low_light_ev_boost: float = 0.75


@dataclass
class LightingSettings:
    auto_contrast: bool = True
    min_contrast: int = 8
    max_contrast: int = 220
    dark_lux: float = 10.0
    bright_lux: float = 400.0
    contrast_deadband: int = 8
    update_interval_seconds: float = 2.0
    smoothing: float = 0.2
    ergonomics_hints: bool = True
    low_light_lux: float = 35.0
    glare_lux: float = 900.0
    warm_night_kelvin: float = 3200.0
    hint_hold_seconds: float = 30.0
    hint_cooldown_seconds: float = 1800.0


@dataclass
class FocusSettings:
    enabled: bool = True
    practice_mode: bool = True
    hold_lock_on_call: bool = True
    hold_lock_while_away: bool = False
    call_dropout_grace_seconds: float = 20.0
    call_timeout_seconds: float = 30.0
    work_minutes: int = 25
    break_minutes: int = 5


@dataclass
class MediaSettings:
    enabled: bool = True
    device: str = "/dev/hidg1"
    use_for_gestures: bool = False
    pause_on_leave: bool = True
    practice_mode: bool = True
    min_seconds_between_pauses: float = 15.0
    resume_on_return: bool = False


@dataclass
class GameSettings:
    enabled: bool = True
    start_hold_seconds: float = 1.5
    first_to: int = 3


@dataclass
class ExpressionSettings:
    enabled: bool = True
    fps: float = 10.0
    input_size: int = 192
    model: str = "/opt/desk-presence/models/face_landmarker.task"
    max_turn: float = 0.22
    min_nod: float = 0.28
    max_nod: float = 0.74
    look_seconds: float = 0.25
    wink_seconds: float = 0.22
    smile_seconds: float = 0.35
    cooldown_seconds: float = 1.5
    wink: bool = True
    smile: bool = True
    look_back: bool = True


@dataclass
class HabitSettings:
    enabled: bool = True
    folder: str = "~/desk-presence/habits"
    keep_days: int = 90
    day_starts_hour: int = 4
    break_minutes: float = 3.0
    remind_after_minutes: float = 50.0
    remind_again_minutes: float = 15.0
    posture: bool = True
    slouch_drop: float = 0.2
    lean_degrees: float = 12.0
    posture_nudge_seconds: float = 120.0
    posture_nudge_again_minutes: float = 10.0
    summary_seconds: float = 8.0


@dataclass
class ObjectSettings:
    enabled: bool = True
    practice_mode: bool = True
    model: str = "/opt/desk-presence/models/object_detection_nanodet_2022nov.onnx"
    fps: float = 1.5
    idle_seconds: float = 10.0
    threads: int = 2
    phone_threshold: float = 0.45
    cup_threshold: float = 0.40
    bottle_threshold: float = 0.40
    book_threshold: float = 0.40
    nms_threshold: float = 0.55
    confirm_frames: int = 2
    hold_seconds: float = 2.0
    block_unlock_on_phone: bool = True
    phone_log_cooldown_seconds: float = 15.0
    drink_reminder_minutes: float = 60.0
    drink_cooldown_minutes: float = 30.0


@dataclass
class WellnessSettings:
    enabled: bool = True
    practice_mode: bool = True
    blink_close_threshold: float = 0.55
    blink_open_threshold: float = 0.25
    blink_min_seconds: float = 0.08
    blink_max_seconds: float = 0.70
    blink_max_asymmetry: float = 0.35
    screen_max_turn: float = 0.32
    screen_min_nod: float = 0.20
    screen_max_nod: float = 0.82
    screen_max_gaze_away: float = 0.85
    blink_rate_window_seconds: float = 60.0
    low_blink_rate_per_min: float = 6.0
    low_blink_min_looking_seconds: float = 60.0
    low_blink_cooldown_minutes: float = 10.0
    eye_rest_interval_minutes: float = 20.0
    eye_rest_break_seconds: float = 20.0
    eye_rest_cooldown_minutes: float = 5.0
    yawn_jaw_threshold: float = 0.55
    yawn_min_seconds: float = 1.2
    yawn_max_smile: float = 0.70
    yawn_cooldown_seconds: float = 15.0
    drowsy_eye_threshold: float = 0.60
    drowsy_perclos_window_seconds: float = 60.0
    drowsy_perclos_threshold: float = 0.25
    drowsy_slow_closure_seconds: float = 2.0
    drowsy_yawns_count: int = 3
    drowsy_yawns_window_minutes: float = 15.0
    drowsy_cooldown_minutes: float = 15.0
    require_blink_liveness: bool = False
    liveness_window_seconds: float = 8.0
    liveness_grace_seconds: float = 1.5
    liveness_log_cooldown_seconds: float = 10.0


@dataclass
class MotorSettings:
    enabled: bool = False
    driver: str = "pca9685"
    i2c_bus: int = 1
    i2c_address: int = 0x40
    follow: bool = True
    follow_tilt: bool = False
    pan_channel: int = 0
    tilt_channel: int = 1
    pwm_chip: int = -1
    min_pulse_us: int = 500
    max_pulse_us: int = 2500
    pan_min: float = -80.0
    pan_max: float = 80.0
    tilt_min: float = -10.0
    tilt_max: float = 35.0
    pan_direction: int = 1
    tilt_direction: int = 1
    pan_home: float = 0.0
    tilt_home: float = 10.0
    home_after_seconds: float = 20.0
    camera_hfov_degrees: float = 66.0
    camera_vfov_degrees: float = 52.0
    deadband: float = 0.08
    max_speed: float = 60.0
    max_accel: float = 120.0
    release_after_seconds: float = 0.6


@dataclass
class LightRingSettings:
    enabled: bool = False
    driver: str = "spi"
    i2c_bus: int = 1
    i2c_address: int = 0x60
    device: str = "/dev/spidev0.0"
    count: int = 16
    brightness: float = 0.15
    off_when_away: bool = True


@dataclass
class TouchSettings:
    enabled: bool = False
    pin: int = 17
    hold_seconds: float = 1.5


@dataclass
class RadarSettings:
    enabled: bool = False
    pin: int = 27


@dataclass
class SpeakerSettings:
    enabled: bool = False
    device: str = "default"
    volume: float = 0.4


@dataclass
class WebcamSettings:
    enabled: bool = False
    practice_mode: bool = True
    device: str = "/dev/video2"
    width: int = 1280
    height: int = 720
    fps: int = 30
    min_zoom: float = 1.0
    max_zoom: float = 2.2
    headroom: float = 0.25
    deadband: float = 0.04
    smoothing: float = 0.15
    max_pan_speed: float = 0.6
    max_zoom_speed: float = 0.8
    blank_when_away: bool = True
    blank_when_paused: bool = True


@dataclass
class CardSettings:
    enabled: bool = False
    practice_mode: bool = True
    scan_fps: float = 1.0
    confirm_frames: int = 2
    cooldown_seconds: float = 10.0


@dataclass
class BleSettings:
    enabled: bool = False
    device_mac: str = ""
    require_for_unlock: bool = False
    practice_mode: bool = True
    enter_rssi: int = -68
    leave_rssi: int = -78
    poll_seconds: float = 5.0
    stale_grace_seconds: float = 180.0
    fail_open_if_unavailable: bool = True


@dataclass
class MindSettings:
    """Buddy's inner life behind the eyes (mind.py). Only affects the OLED."""

    enabled: bool = True
    greet_by_absence: bool = True
    notice_seconds: float = 45.0
    early_minutes: float = 45.0
    doze_after_minutes: float = 3.0
    sleep_after_minutes: float = 20.0
    glance_at_things: bool = True
    forget_seconds: float = 120.0
    slow_blink: bool = True
    daydream_after_minutes: float = 8.0
    quirk_seconds: float = 45.0


@dataclass
class ScheduleSettings:
    """Optional quiet-hours schedule for dimming the OLED and pausing non-essential CPU vision."""

    enabled: bool = False
    quiet_start: str = "23:00"
    quiet_end: str = "07:00"
    oled_contrast: int = 4


@dataclass
class Settings:
    practice_mode: bool = True
    keyboard_device: str = "/dev/hidg0"
    helper_device: str = "/dev/ttyGS0"
    event_log: str = "~/desk-presence/events.jsonl"
    camera_model: str = "/usr/share/imx500-models/imx500_network_higherhrnet_coco.rpk"
    camera_rotate: int = 180
    pause_seconds: float = 3600.0
    pause_button_pin: int = 0
    presence: PresenceSettings = field(default_factory=PresenceSettings)
    second_person: SecondPersonSettings = field(default_factory=SecondPersonSettings)
    unlock: UnlockSettings = field(default_factory=UnlockSettings)
    display: DisplaySettings = field(default_factory=DisplaySettings)
    gestures: GestureSettings = field(default_factory=GestureSettings)
    webcam: WebcamSettings = field(default_factory=WebcamSettings)
    cards: CardSettings = field(default_factory=CardSettings)
    ble: BleSettings = field(default_factory=BleSettings)
    camera: CameraSettings = field(default_factory=CameraSettings)
    lighting: LightingSettings = field(default_factory=LightingSettings)
    air_macros: AirMacroSettings = field(default_factory=AirMacroSettings)
    focus: FocusSettings = field(default_factory=FocusSettings)
    expressions: ExpressionSettings = field(default_factory=ExpressionSettings)
    games: GameSettings = field(default_factory=GameSettings)
    habits: HabitSettings = field(default_factory=HabitSettings)
    objects: ObjectSettings = field(default_factory=ObjectSettings)
    wellness: WellnessSettings = field(default_factory=WellnessSettings)
    motors: MotorSettings = field(default_factory=MotorSettings)
    light_ring: LightRingSettings = field(default_factory=LightRingSettings)
    touch: TouchSettings = field(default_factory=TouchSettings)
    speaker: SpeakerSettings = field(default_factory=SpeakerSettings)
    radar: RadarSettings = field(default_factory=RadarSettings)
    media: MediaSettings = field(default_factory=MediaSettings)
    mind: MindSettings = field(default_factory=MindSettings)
    schedule: ScheduleSettings = field(default_factory=ScheduleSettings)

    def safe_summary(self) -> dict[str, object]:
        """Non-secret operational flags safe for logs and health telemetry."""
        return {
            "practice_mode": self.practice_mode,
            "camera_rotate": self.camera_rotate,
            "dual_stream": self.camera.dual_stream,
            "unlock_mode": self.unlock.mode,
            "face_model": self.unlock.face_model,
            "display_style": self.display.style,
            "hand_tracking": self.gestures.hand_tracking,
            "expressions": self.expressions.enabled,
            "objects": self.objects.enabled,
            "habits": self.habits.enabled,
            "wellness": self.wellness.enabled,
            "air_macros": self.air_macros.enabled,
            "focus": self.focus.enabled,
            "cards": self.cards.enabled,
            "ble": self.ble.enabled,
            "webcam": self.webcam.enabled,
            "media": self.media.enabled,
            "mind": self.mind.enabled,
            "motors": self.motors.enabled,
            "light_ring": self.light_ring.enabled,
            "touch": self.touch.enabled,
            "speaker": self.speaker.enabled,
            "radar": self.radar.enabled,
        }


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
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"Setting '{where}{key}' must be a finite number, got {value!r}")
            setattr(target, key, value)


def _validate_top(s: Settings) -> None:
    require_bool("practice_mode", s.practice_mode)
    require_nonempty_path("keyboard_device", s.keyboard_device)
    require_nonempty_path("helper_device", s.helper_device)
    require_nonempty_path("event_log", s.event_log)
    require_nonempty_path("camera_model", s.camera_model)
    require_choice("camera_rotate", s.camera_rotate, (0, 180))
    require_float("pause_seconds", s.pause_seconds, low=0.0)
    require_int("pause_button_pin", s.pause_button_pin, low=0)


def _validate_presence(p: PresenceSettings) -> None:
    require_float("presence.min_keypoint_score", p.min_keypoint_score, low=0.0, high=1.0)
    require_int("presence.min_upper_body_points", p.min_upper_body_points, low=1, high=7)
    require_float("presence.away_seconds", p.away_seconds, low=0.0, low_open=True)
    require_float("presence.return_confirm_seconds", p.return_confirm_seconds, low=0.0)
    require_float("presence.flicker_seconds", p.flicker_seconds, low=0.0, high=5.0)
    require_float("presence.stand_rise", p.stand_rise, low=0.0, high=1.0, low_open=True, high_open=True)
    require_float("presence.min_lux", p.min_lux, low=0.0)
    require_float("presence.typing_grace_seconds", p.typing_grace_seconds, low=0.0)
    require_float("presence.dim_seconds", p.dim_seconds, low=0.0)
    if p.dim_seconds >= p.away_seconds:
        raise ValueError("presence.dim_seconds must be less than presence.away_seconds")
    require_float("presence.min_seconds_between_locks", p.min_seconds_between_locks, low=0.0)


def _validate_second_person(s: SecondPersonSettings) -> None:
    require_float("second_person.min_size_ratio", s.min_size_ratio, low=0.0, high=1.0, low_open=True)
    require_float("second_person.seconds", s.seconds, low=0.0)
    require_choice("second_person.action", s.action, ("warn", "lock", "off"))
    require_float("second_person.cooldown_seconds", s.cooldown_seconds, low=0.0)


def _validate_unlock(u: UnlockSettings) -> None:
    require_choice("unlock.mode", u.mode, ("practice", "on", "off"))
    require_nonempty_path("unlock.face_file", u.face_file)
    require_nonempty_path("unlock.models_dir", u.models_dir)
    require_float("unlock.match_threshold", u.match_threshold, low=0.0, high=1.0, low_open=True)
    require_int("unlock.match_frames", u.match_frames, low=1)
    require_float("unlock.match_seconds", u.match_seconds, low=0.0)
    require_float("unlock.give_up_seconds", u.give_up_seconds, low=0.0, low_open=True)
    require_float("unlock.max_hours", u.max_hours, low=0.0, low_open=True)
    require_float("unlock.real_face_threshold", u.real_face_threshold)
    require_int("unlock.fake_frames", u.fake_frames, low=1)
    require_choice("unlock.face_model", u.face_model, ("auto", "sface", "w600k_mbf"))
    require_int("unlock.match_top_k", u.match_top_k, low=1)
    require_int("unlock.max_enrolled_looks", u.max_enrolled_looks, low=20, high=2000)
    require_bool("unlock.facing_check", u.facing_check)
    require_float("unlock.max_yaw_ratio", u.max_yaw_ratio, low=0.0, high=1.0, low_open=True)
    require_float("unlock.max_roll_degrees", u.max_roll_degrees, low=0.0, high=90.0, low_open=True)
    require_float("unlock.min_pitch_ratio", u.min_pitch_ratio, low=0.0, high=1.0)
    require_float("unlock.max_pitch_ratio", u.max_pitch_ratio, low=0.0, high=1.0)
    if u.min_pitch_ratio >= u.max_pitch_ratio:
        raise ValueError("unlock.min_pitch_ratio must be less than unlock.max_pitch_ratio, both in [0, 1]")
    require_bool("unlock.anti_spoof_multicrop", u.anti_spoof_multicrop)
    require_float("unlock.min_enroll_sharpness", u.min_enroll_sharpness, low=0.0)
    require_float("unlock.min_unlock_sharpness", u.min_unlock_sharpness, low=0.0, high=1000.0)
    require_bool("unlock.require_offline", u.require_offline)


def _validate_display(d: DisplaySettings) -> None:
    require_bool("display.enabled", d.enabled)
    require_int("display.i2c_bus", d.i2c_bus, low=0)
    require_choice("display.address", d.address, (0x3C, 0x3D))
    require_choice("display.rotate", d.rotate, (0, 180))
    require_choice("display.style", d.style, ("eyes", "status"))
    require_bool("display.eyes_mirror", d.eyes_mirror)
    require_int("display.fps", d.fps, low=5, high=60)
    require_bool("display.mouth", d.mouth)


def _validate_gestures(g: GestureSettings) -> None:
    for name in (
        "enabled", "motion_wave", "hand_tracking", "hand_pose_gate", "hand_roi_enabled",
        "lock", "phone", "hands_up", "thumbs_up", "palm", "point", "victory",
    ):
        require_bool(f"gestures.{name}", getattr(g, name))
    require_float("gestures.hold_seconds", g.hold_seconds, low=0.0, low_open=True)
    require_float("gestures.lock_hold_seconds", g.lock_hold_seconds, low=0.0, low_open=True)
    require_float("gestures.palm_hold_seconds", g.palm_hold_seconds, low=0.0, low_open=True)
    require_float("gestures.cooldown_seconds", g.cooldown_seconds, low=0.0)
    require_float("gestures.min_arm_score", g.min_arm_score, low=0.0, high=1.0)
    require_float("gestures.grace_seconds", g.grace_seconds, low=0.0)
    require_float("gestures.hand_fps", g.hand_fps, low=0.0, low_open=True)
    require_int("gestures.hand_input_size", g.hand_input_size, low=64, high=1920)
    require_choice("gestures.hand_missing_wrist_mode", g.hand_missing_wrist_mode, ("probe", "allow", "skip"))
    require_float("gestures.hand_idle_fps", g.hand_idle_fps, low=0.0, low_open=True)
    require_float("gestures.hand_gate_grace_seconds", g.hand_gate_grace_seconds, low=0.0)
    require_float("gestures.hand_roi_padding", g.hand_roi_padding, low=0.0, high=3.0)
    require_int("gestures.hand_roi_refresh_frames", g.hand_roi_refresh_frames, low=1)
    require_int("gestures.hand_smooth_window", g.hand_smooth_window, low=1, high=30)
    require_float("gestures.min_sign_score", g.min_sign_score, low=0.0, high=1.0)


def _validate_camera(cam: CameraSettings) -> None:
    require_bool("camera.dual_stream", cam.dual_stream)
    require_bool("camera.low_light_isp", cam.low_light_isp)
    require_float("camera.low_light_ev_boost", cam.low_light_ev_boost, low=0.0, high=2.0)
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
    require_bool("lighting.auto_contrast", lt.auto_contrast)
    require_bool("lighting.ergonomics_hints", lt.ergonomics_hints)
    for name in ("min_contrast", "max_contrast", "contrast_deadband"):
        require_int(f"lighting.{name}", getattr(lt, name), low=0, high=255)
    if lt.min_contrast > lt.max_contrast:
        raise ValueError("lighting.min_contrast must be <= lighting.max_contrast")
    dark_lux = require_float("lighting.dark_lux", lt.dark_lux, low=0.0)
    bright_lux = require_float("lighting.bright_lux", lt.bright_lux)
    if bright_lux <= dark_lux:
        raise ValueError("lighting.bright_lux must be greater than lighting.dark_lux")
    require_float("lighting.update_interval_seconds", lt.update_interval_seconds, low=0.0)
    require_float("lighting.smoothing", lt.smoothing, low=0.0, high=1.0, low_open=True)
    low_light = require_float("lighting.low_light_lux", lt.low_light_lux, low=0.0)
    glare = require_float("lighting.glare_lux", lt.glare_lux)
    if glare <= low_light:
        raise ValueError("lighting.glare_lux must be greater than lighting.low_light_lux")
    require_float("lighting.warm_night_kelvin", lt.warm_night_kelvin, low=1000.0, high=10000.0)
    require_float("lighting.hint_hold_seconds", lt.hint_hold_seconds, low=0.0)
    require_float("lighting.hint_cooldown_seconds", lt.hint_cooldown_seconds, low=0.0)


def _validate_air_macros(m: AirMacroSettings) -> None:
    require_bool("air_macros.enabled", m.enabled)
    require_bool("air_macros.practice_mode", m.practice_mode)
    require_float("air_macros.hold_seconds", m.hold_seconds, low=0.1, high=10.0)
    require_float("air_macros.cooldown_seconds", m.cooldown_seconds, low=0.0, high=60.0)
    require_float("air_macros.grace_seconds", m.grace_seconds, low=0.0, high=2.0)
    require_float("air_macros.min_hand_y_above_desk", m.min_hand_y_above_desk, low=0.0, high=1.0)
    require_float("air_macros.typing_grace_seconds", m.typing_grace_seconds, low=0.0, high=60.0)
    for field_name in (
        "zero_fingers", "one_finger", "two_fingers",
        "three_fingers", "four_fingers", "five_fingers",
    ):
        require_choice(f"air_macros.{field_name}", getattr(m, field_name), AIR_MACRO_ACTIONS)


def _validate_focus(focus: FocusSettings) -> None:
    for name in ("enabled", "practice_mode", "hold_lock_on_call", "hold_lock_while_away"):
        require_bool(f"focus.{name}", getattr(focus, name))
    require_int("focus.work_minutes", focus.work_minutes, low=1, high=240)
    require_int("focus.break_minutes", focus.break_minutes, low=0, high=120)
    require_float("focus.call_dropout_grace_seconds", focus.call_dropout_grace_seconds, low=0.0, high=300.0)
    require_float("focus.call_timeout_seconds", focus.call_timeout_seconds, low=5.0, high=600.0)


def _validate_media(media: MediaSettings) -> None:
    for name in ("enabled", "use_for_gestures", "pause_on_leave", "practice_mode", "resume_on_return"):
        require_bool(f"media.{name}", getattr(media, name))
    require_nonempty_path("media.device", media.device)
    require_float("media.min_seconds_between_pauses", media.min_seconds_between_pauses, low=0.0)


def _validate_games(games: GameSettings) -> None:
    require_bool("games.enabled", games.enabled)
    require_int("games.first_to", games.first_to, low=1, high=9)
    require_float("games.start_hold_seconds", games.start_hold_seconds, low=0.3, high=10.0)


def _validate_expressions(e: ExpressionSettings) -> None:
    for name in ("enabled", "wink", "smile", "look_back"):
        require_bool(f"expressions.{name}", getattr(e, name))
    require_float("expressions.fps", e.fps, low=0.0, high=30.0, low_open=True)
    require_int("expressions.input_size", e.input_size, low=64, high=640)
    require_float("expressions.max_turn", e.max_turn, low=0.0, high=0.5, low_open=True)
    require_float("expressions.min_nod", e.min_nod, low=0.0, high=1.0)
    require_float("expressions.max_nod", e.max_nod, low=0.0, high=1.0)
    if e.min_nod >= e.max_nod:
        raise ValueError("expressions.max_turn must be 0 to 0.5, and min_nod below max_nod (0 to 1)")
    for name in ("look_seconds", "wink_seconds", "smile_seconds", "cooldown_seconds"):
        require_float(f"expressions.{name}", getattr(e, name), low=0.0)


def _validate_habits(h: HabitSettings) -> None:
    require_bool("habits.enabled", h.enabled)
    require_bool("habits.posture", h.posture)
    require_int("habits.day_starts_hour", h.day_starts_hour, low=0, high=23)
    require_int("habits.keep_days", h.keep_days, low=0)
    require_float("habits.break_minutes", h.break_minutes, low=0.0, low_open=True)
    require_float("habits.remind_after_minutes", h.remind_after_minutes, low=0.0)
    require_float("habits.remind_again_minutes", h.remind_again_minutes, low=0.0, low_open=True)
    require_float("habits.slouch_drop", h.slouch_drop, low=0.0, high=1.0, low_open=True, high_open=True)
    require_float("habits.lean_degrees", h.lean_degrees, low=0.0, high=90.0, low_open=True, high_open=True)
    require_float("habits.posture_nudge_seconds", h.posture_nudge_seconds, low=0.0)
    require_float("habits.posture_nudge_again_minutes", h.posture_nudge_again_minutes, low=0.0, low_open=True)
    require_float("habits.summary_seconds", h.summary_seconds, low=0.0, low_open=True)


def _validate_objects(o: ObjectSettings) -> None:
    require_bool("objects.enabled", o.enabled)
    require_bool("objects.practice_mode", o.practice_mode)
    require_bool("objects.block_unlock_on_phone", o.block_unlock_on_phone)
    require_nonempty_path("objects.model", o.model)
    require_float("objects.fps", o.fps, low=0.0, high=15.0, low_open=True)
    require_float("objects.idle_seconds", o.idle_seconds, low=0.0, high=3600.0)
    require_int("objects.threads", o.threads, low=1, high=8)
    for name in ("phone_threshold", "cup_threshold", "bottle_threshold", "book_threshold", "nms_threshold"):
        require_float(f"objects.{name}", getattr(o, name), low=0.0, high=1.0, low_open=True)
    require_int("objects.confirm_frames", o.confirm_frames, low=1, high=30)
    require_float("objects.hold_seconds", o.hold_seconds, low=0.0, high=60.0)
    require_float("objects.phone_log_cooldown_seconds", o.phone_log_cooldown_seconds, low=0.0, high=3600.0)
    require_float("objects.drink_reminder_minutes", o.drink_reminder_minutes, low=0.0, high=1440.0)
    require_float("objects.drink_cooldown_minutes", o.drink_cooldown_minutes, low=0.0, high=1440.0, low_open=True)


def _validate_wellness(w: WellnessSettings) -> None:
    require_bool("wellness.enabled", w.enabled)
    require_bool("wellness.practice_mode", w.practice_mode)
    require_bool("wellness.require_blink_liveness", w.require_blink_liveness)
    require_float("wellness.blink_open_threshold", w.blink_open_threshold, low=0.0, high=1.0)
    require_float("wellness.blink_close_threshold", w.blink_close_threshold, low=0.0, high=1.0, low_open=True)
    if w.blink_open_threshold >= w.blink_close_threshold:
        raise ValueError("wellness.blink_open_threshold must be less than wellness.blink_close_threshold")
    require_float("wellness.blink_min_seconds", w.blink_min_seconds, low=0.0, high=5.0)
    require_float("wellness.blink_max_seconds", w.blink_max_seconds, low=0.0, high=10.0, low_open=True)
    if w.blink_min_seconds >= w.blink_max_seconds:
        raise ValueError("wellness.blink_min_seconds must be less than wellness.blink_max_seconds")
    require_float("wellness.blink_max_asymmetry", w.blink_max_asymmetry, low=0.0, high=1.0, low_open=True)
    require_float("wellness.screen_max_turn", w.screen_max_turn, low=0.0, high=0.5, low_open=True)
    require_float("wellness.screen_min_nod", w.screen_min_nod, low=0.0, high=1.0)
    require_float("wellness.screen_max_nod", w.screen_max_nod, low=0.0, high=1.0)
    if w.screen_min_nod >= w.screen_max_nod:
        raise ValueError("wellness.screen_min_nod must be less than wellness.screen_max_nod")
    require_float("wellness.screen_max_gaze_away", w.screen_max_gaze_away, low=0.0, high=1.0, low_open=True)
    require_float("wellness.blink_rate_window_seconds", w.blink_rate_window_seconds, low=10.0, high=600.0)
    require_float("wellness.low_blink_rate_per_min", w.low_blink_rate_per_min, low=0.0, high=60.0)
    require_float("wellness.low_blink_min_looking_seconds", w.low_blink_min_looking_seconds, low=5.0, high=600.0)
    require_float("wellness.low_blink_cooldown_minutes", w.low_blink_cooldown_minutes, low=0.0, high=1440.0, low_open=True)
    require_float("wellness.eye_rest_interval_minutes", w.eye_rest_interval_minutes, low=0.0, high=1440.0)
    require_float("wellness.eye_rest_break_seconds", w.eye_rest_break_seconds, low=0.0, high=600.0, low_open=True)
    require_float("wellness.eye_rest_cooldown_minutes", w.eye_rest_cooldown_minutes, low=0.0, high=1440.0, low_open=True)
    require_float("wellness.yawn_jaw_threshold", w.yawn_jaw_threshold, low=0.0, high=1.0, low_open=True)
    require_float("wellness.yawn_min_seconds", w.yawn_min_seconds, low=0.0, high=30.0, low_open=True)
    require_float("wellness.yawn_max_smile", w.yawn_max_smile, low=0.0, high=1.0, low_open=True)
    require_float("wellness.yawn_cooldown_seconds", w.yawn_cooldown_seconds, low=0.0, high=3600.0)
    require_float("wellness.drowsy_eye_threshold", w.drowsy_eye_threshold, low=0.0, high=1.0, low_open=True)
    require_float("wellness.drowsy_perclos_window_seconds", w.drowsy_perclos_window_seconds, low=10.0, high=600.0)
    require_float("wellness.drowsy_perclos_threshold", w.drowsy_perclos_threshold, low=0.0, high=1.0)
    require_float("wellness.drowsy_slow_closure_seconds", w.drowsy_slow_closure_seconds, low=0.0, high=60.0)
    require_int("wellness.drowsy_yawns_count", w.drowsy_yawns_count, low=0, high=50)
    require_float("wellness.drowsy_yawns_window_minutes", w.drowsy_yawns_window_minutes, low=0.0, high=1440.0, low_open=True)
    require_float("wellness.drowsy_cooldown_minutes", w.drowsy_cooldown_minutes, low=0.0, high=1440.0, low_open=True)
    require_float("wellness.liveness_window_seconds", w.liveness_window_seconds, low=0.0, high=120.0, low_open=True)
    require_float("wellness.liveness_grace_seconds", w.liveness_grace_seconds, low=0.0, high=60.0)
    require_float("wellness.liveness_log_cooldown_seconds", w.liveness_log_cooldown_seconds, low=0.0, high=3600.0)


def _validate_webcam(w: WebcamSettings) -> None:
    require_bool("webcam.enabled", w.enabled)
    require_bool("webcam.practice_mode", w.practice_mode)
    require_bool("webcam.blank_when_away", w.blank_when_away)
    require_bool("webcam.blank_when_paused", w.blank_when_paused)
    require_nonempty_path("webcam.device", w.device)
    require_int("webcam.width", w.width, low=160, high=3840)
    if w.width % 2 != 0:
        raise ValueError("webcam.width must be an even integer between 160 and 3840")
    require_int("webcam.height", w.height, low=90, high=2160)
    if w.height % 2 != 0:
        raise ValueError("webcam.height must be an even integer between 90 and 2160")
    require_int("webcam.fps", w.fps, low=1, high=60)
    require_float("webcam.min_zoom", w.min_zoom, low=1.0)
    require_float("webcam.max_zoom", w.max_zoom, low=w.min_zoom, high=8.0)
    require_float("webcam.headroom", w.headroom, low=0.0, high=0.45)
    require_float("webcam.deadband", w.deadband, low=0.0, high=0.5)
    require_float("webcam.smoothing", w.smoothing, low=0.0, high=1.0, low_open=True)
    require_float("webcam.max_pan_speed", w.max_pan_speed, low=0.0, low_open=True)
    require_float("webcam.max_zoom_speed", w.max_zoom_speed, low=0.0, low_open=True)


def _validate_cards(c: CardSettings) -> None:
    require_bool("cards.enabled", c.enabled)
    require_bool("cards.practice_mode", c.practice_mode)
    require_float("cards.scan_fps", c.scan_fps, low=0.0, high=30.0, low_open=True)
    require_int("cards.confirm_frames", c.confirm_frames, low=1, high=20)
    require_float("cards.cooldown_seconds", c.cooldown_seconds, low=0.0, high=3600.0)


def _validate_ble(ble: BleSettings) -> None:
    for name in ("enabled", "require_for_unlock", "practice_mode", "fail_open_if_unavailable"):
        require_bool(f"ble.{name}", getattr(ble, name))
    if not isinstance(ble.device_mac, str):
        raise ValueError("ble.device_mac must be a string")
    if ble.device_mac != "":
        ble.device_mac = validate_ble_mac(ble.device_mac)
    require_int("ble.enter_rssi", ble.enter_rssi, low=-127, high=0)
    require_int("ble.leave_rssi", ble.leave_rssi, low=-127, high=0)
    if ble.leave_rssi >= ble.enter_rssi:
        raise ValueError("ble.leave_rssi must be less than ble.enter_rssi")
    require_float("ble.poll_seconds", ble.poll_seconds, low=0.5, high=300.0)
    require_float("ble.stale_grace_seconds", ble.stale_grace_seconds, low=0.0, high=3600.0)


def _validate_body(settings: Settings) -> None:
    m, r = settings.motors, settings.light_ring
    require_bool("motors.enabled", m.enabled)
    require_bool("motors.follow", m.follow)
    require_bool("motors.follow_tilt", m.follow_tilt)
    if m.pan_channel == m.tilt_channel or min(m.pan_channel, m.tilt_channel) < 0:
        raise ValueError("motors.pan_channel and tilt_channel must be two different channels, 0 or more")
    require_int("motors.min_pulse_us", m.min_pulse_us, low=300, high=3000)
    require_int("motors.max_pulse_us", m.max_pulse_us, low=300, high=3000)
    if m.min_pulse_us >= m.max_pulse_us:
        raise ValueError("motors.min_pulse_us must be below max_pulse_us, both 300 to 3000")
    require_float("motors.pan_min", m.pan_min, low=-90.0, high=90.0)
    require_float("motors.pan_max", m.pan_max, low=-90.0, high=90.0)
    require_float("motors.tilt_min", m.tilt_min, low=-90.0, high=90.0)
    require_float("motors.tilt_max", m.tilt_max, low=-90.0, high=90.0)
    if m.pan_min >= m.pan_max or m.tilt_min >= m.tilt_max:
        raise ValueError("motors limits must be between -90 and 90 degrees, min below max")
    if not (m.pan_min <= m.pan_home <= m.pan_max and m.tilt_min <= m.tilt_home <= m.tilt_max):
        raise ValueError("motors.pan_home and tilt_home must be within the limits")
    require_choice("motors.pan_direction", m.pan_direction, (1, -1))
    require_choice("motors.tilt_direction", m.tilt_direction, (1, -1))
    require_float("motors.camera_hfov_degrees", m.camera_hfov_degrees, low=0.0, high=180.0, low_open=True, high_open=True)
    require_float("motors.camera_vfov_degrees", m.camera_vfov_degrees, low=0.0, high=180.0, low_open=True, high_open=True)
    require_float("motors.deadband", m.deadband, low=0.0, high=0.5, high_open=True)
    require_float("motors.home_after_seconds", m.home_after_seconds, low=0.0)
    require_float("motors.release_after_seconds", m.release_after_seconds, low=0.0)
    # Servo durability check: a 90 degree turn must take 0.75 s or more.
    require_float("motors.max_speed", m.max_speed, low=0.0, high=120.0, low_open=True)
    require_float("motors.max_accel", m.max_accel, low=0.0, high=640.0, low_open=True)
    require_choice("motors.driver", m.driver, ("pca9685", "pwm"))
    if m.driver == "pca9685" and max(m.pan_channel, m.tilt_channel) > 15:
        raise ValueError("motors.pan_channel and tilt_channel must be 0 to 15 on the servo board")
    require_int("motors.i2c_bus", m.i2c_bus, low=0, high=20)
    require_int("motors.i2c_address", m.i2c_address, low=0x03, high=0x77)

    require_bool("light_ring.enabled", r.enabled)
    require_bool("light_ring.off_when_away", r.off_when_away)
    require_choice("light_ring.driver", r.driver, ("neodriver", "spi"))
    require_int("light_ring.i2c_bus", r.i2c_bus, low=0, high=20)
    require_int("light_ring.i2c_address", r.i2c_address, low=0x03, high=0x77)
    require_int("light_ring.count", r.count, low=1, high=64)
    require_float("light_ring.brightness", r.brightness, low=0.0, high=1.0)

    require_bool("radar.enabled", settings.radar.enabled)
    require_int("radar.pin", settings.radar.pin, low=0, high=27)
    require_bool("touch.enabled", settings.touch.enabled)
    require_int("touch.pin", settings.touch.pin, low=0, high=27)
    require_float("touch.hold_seconds", settings.touch.hold_seconds, low=0.0, low_open=True)
    if settings.radar.pin == settings.touch.pin:
        raise ValueError("radar.pin must be a GPIO number 0 to 27, not the touch pad's")

    require_bool("speaker.enabled", settings.speaker.enabled)
    require_float("speaker.volume", settings.speaker.volume, low=0.0, high=1.0)


def _validate_mind(m: MindSettings) -> None:
    for name in ("enabled", "greet_by_absence", "glance_at_things", "slow_blink"):
        require_bool(f"mind.{name}", getattr(m, name))
    require_float("mind.notice_seconds", m.notice_seconds, low=0.0, high=3600.0)
    require_float("mind.early_minutes", m.early_minutes, low=5.0, high=600.0)
    require_float("mind.doze_after_minutes", m.doze_after_minutes, low=0.0, high=600.0)
    require_float("mind.sleep_after_minutes", m.sleep_after_minutes, low=0.0, high=1440.0)
    if 0 < m.sleep_after_minutes < m.doze_after_minutes:
        raise ValueError("mind.sleep_after_minutes must not be less than mind.doze_after_minutes")
    require_float("mind.forget_seconds", m.forget_seconds, low=5.0, high=86400.0)
    require_float("mind.daydream_after_minutes", m.daydream_after_minutes, low=0.0, high=600.0)
    require_float("mind.quirk_seconds", m.quirk_seconds, low=0.0, high=3600.0)
    if 0 < m.quirk_seconds < 5.0:
        raise ValueError("mind.quirk_seconds must be 0 (off) or at least 5")


def _validate_schedule(sch: ScheduleSettings) -> None:
    require_bool("schedule.enabled", sch.enabled)
    try:
        parse_hhmm(sch.quiet_start)
    except ValueError as e:
        raise ValueError(f"schedule.quiet_start {e}") from e
    try:
        parse_hhmm(sch.quiet_end)
    except ValueError as e:
        raise ValueError(f"schedule.quiet_end {e}") from e
    require_int("schedule.oled_contrast", sch.oled_contrast, low=0, high=255)


def validate(settings: Settings) -> Settings:
    """Validate every section of a Settings instance."""
    _validate_top(settings)
    _validate_presence(settings.presence)
    _validate_second_person(settings.second_person)
    _validate_unlock(settings.unlock)
    _validate_display(settings.display)
    _validate_gestures(settings.gestures)
    _validate_camera(settings.camera)
    _validate_lighting(settings.lighting)
    _validate_air_macros(settings.air_macros)
    _validate_focus(settings.focus)
    _validate_media(settings.media)
    _validate_games(settings.games)
    _validate_expressions(settings.expressions)
    _validate_habits(settings.habits)
    _validate_objects(settings.objects)
    _validate_wellness(settings.wellness)
    _validate_webcam(settings.webcam)
    _validate_cards(settings.cards)
    _validate_ble(settings.ble)
    _validate_body(settings)
    _validate_mind(settings.mind)
    _validate_schedule(settings.schedule)
    return settings


def load(path: str | Path | None) -> Settings:
    settings = Settings()
    if path is not None:
        with open(path, "rb") as f:
            _apply(settings, tomllib.load(f), "")
    return validate(settings)
