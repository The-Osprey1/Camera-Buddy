"""Settings, loaded from a TOML file. Every setting has a safe default."""

from __future__ import annotations

import math
import re
import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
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
    # The camera often loses you for a frame or two while you sit there. Buddy's face, desk
    # time and face unlock ignore gaps shorter than this. The lock countdown doesn't use it,
    # so it never delays a lock. 0 turns it off.
    flicker_seconds: float = 1.0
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
    # Face model: "auto" uses the optional stronger model (w600k_mbf.onnx, downloaded by
    # setup/get-face-models.sh) when installed and matching your enrolled face, otherwise SFace.
    # Set "sface" or "w600k_mbf" to pick one explicitly.
    face_model: str = "auto"
    # Compare against the best match_top_k enrolled looks (1 = single closest look; 3 blends
    # the closest look with the top 3 so different lighting or angles still match cleanly).
    match_top_k: int = 3
    # Maximum number of diverse enrolled looks kept in face.npz (numbers only).
    max_enrolled_looks: int = 200
    # Ignore faces turned away from the screen so glancing sideways doesn't cause false
    # rejections or pollute enrollment.
    facing_check: bool = True
    # How far sideways your head may turn (0 to 1, nose shift relative to eye spacing).
    max_yaw_ratio: float = 0.35
    # How far your head may tilt sideways, in degrees (0 to 90).
    max_roll_degrees: float = 25.0
    # Vertical head angle range (0 to 1; ~0.5 is straight ahead, lower = looking up,
    # higher = looking down).
    min_pitch_ratio: float = 0.22
    max_pitch_ratio: float = 0.78
    # Stronger offline fake-face check: test both a tight face crop and a wider context
    # crop, and include the optional multi-scale SilentFAS models when installed.
    anti_spoof_multicrop: bool = True
    # Minimum face sharpness while enrolling (skips motion-blurred frames; 0 turns it off).
    min_enroll_sharpness: float = 15.0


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
    # Pictures a second for the eyes (5 to 60). Needs the I2C bus at 400 kHz, which
    # setup turns on; at the Pi's default 100 kHz the screen manages about 10.
    fps: int = 30
    # A small mouth under the eyes that changes with the mood.
    mouth: bool = True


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
    # Longest side in pixels sent to MediaPipe (smaller is faster on a Pi 4).
    hand_input_size: int = 256
    # Only run hand tracking at full speed when body pose shows a raised wrist (or
    # shortly after a hand was seen), cutting idle processor load on the Pi 4.
    hand_pose_gate: bool = True
    # When body pose can't see your wrists (common on Camera Buddy, which looks up):
    # "probe" checks slowly at hand_idle_fps and speeds up as soon as a hand appears;
    # "allow" runs at full hand_fps; "skip" waits for a raised wrist.
    hand_missing_wrist_mode: str = "probe"
    # Pictures a second used to check for raised hands while wrists aren't in pose.
    hand_idle_fps: float = 2.0
    # Keep running at full hand_fps for this long after a hand was last seen.
    hand_gate_grace_seconds: float = 2.0
    # Crop around the last hand box between frames for faster inference, then check
    # the full picture again every hand_roi_refresh_frames (or straight away on a miss).
    hand_roi_enabled: bool = True
    hand_roi_padding: float = 0.5
    hand_roi_refresh_frames: int = 10
    # Number of recent frames used to smooth hand signs and finger counts (1 = off).
    hand_smooth_window: int = 5
    # A hand sign counts once the recognizer is at least this sure of it (0 to 1).
    min_sign_score: float = 0.6
    # An open palm held still this long pauses or resumes (longer than hold_seconds,
    # so raising your hand to wave doesn't pause).
    palm_hold_seconds: float = 1.5
    # Turn single gestures off.
    lock: bool = True
    # A hand at your ear. Off: resting your head on a hand looks the same to the camera, and
    # it went off about every 5 minutes in real use. A peace sign does the same job.
    phone: bool = False
    hands_up: bool = True
    thumbs_up: bool = True
    palm: bool = True
    point: bool = True
    victory: bool = True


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
class AirMacroSettings:
    # Steady held finger-count macros ("air macro pad", see air_macros.py).
    # Uses hand tracking from [gestures].
    enabled: bool = True
    # Practice mode writes down what macro it would run and presses no keys / sends nothing.
    # Live dispatch runs only when BOTH global practice_mode and this setting are false.
    practice_mode: bool = True
    # How long a mapped finger count must be held steadily before firing.
    hold_seconds: float = 1.2
    # Shared refractory cooldown after any macro or built-in gesture fires.
    cooldown_seconds: float = 3.0
    # Brief single-frame flickers or dropouts up to this long don't reset a hold.
    grace_seconds: float = 0.25
    # How far above the bottom of the camera picture (the desk, 0 to 1) the hand must be
    # raised. 0.30 ignores hands resting near the desk or keyboard (y > 0.70).
    min_hand_y_above_desk: float = 0.30
    # Never fire a macro while the PC keyboard or mouse was used this recently. 0 turns it off.
    typing_grace_seconds: float = 2.0
    # Allowlisted action per held finger count ("" = disabled).
    # 1 (point-lock), 2 (peace/play-pause) and 5 (open-palm pause) stay unmapped by default
    # so they never clash with built-in hand gestures.
    zero_fingers: str = ""
    one_finger: str = ""
    two_fingers: str = ""
    three_fingers: str = "mic_mute"
    four_fingers: str = "media_next"
    five_fingers: str = ""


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
class FocusSettings:
    # Master switch for the "On Call" meeting guard and OLED Pomodoro focus timer.
    enabled: bool = True
    # Practice mode first: logs would_hold_lock_call without holding real locks until set to false.
    practice_mode: bool = True
    # Hold brief slouch/dropout auto-locks while the PC helper reports a mic or webcam call is active.
    hold_lock_on_call: bool = True
    # Safety default (false): still lock if you genuinely walk away during a call (after
    # call_dropout_grace_seconds). Set true only if you want calls to hold locks even while away.
    hold_lock_while_away: bool = False
    # How long a brief slouch or camera dropout is held during a call when hold_lock_while_away is false.
    call_dropout_grace_seconds: float = 20.0
    # If the PC helper disconnects or stops refreshing CALL ON for this long, expire "on call" safely.
    call_timeout_seconds: float = 30.0
    # Default Pomodoro work and break lengths, in minutes.
    work_minutes: int = 25
    break_minutes: int = 5


@dataclass
class MediaSettings:
    # Native USB Consumer Control media keys (/dev/hidg1). Set false to turn off completely.
    enabled: bool = True
    # HID gadget device created by setup/usb-gadget.sh for media keys (Play/Pause, volume, etc.).
    device: str = "/dev/hidg1"
    # Prefer native /dev/hidg1 over the PC helper for Play/Pause gestures when available
    # (falls back to the PC helper automatically if /dev/hidg1 is missing or unavailable).
    use_for_gestures: bool = False
    # Automatically pause media when you walk away (same away trigger as auto-lock).
    pause_on_leave: bool = True
    # Practice mode for native media actions: log what it would do and send no media keys.
    # Real auto-pause only fires once BOTH practice_mode and media.practice_mode are false.
    practice_mode: bool = True
    # At least this many seconds between two auto-pause actions.
    min_seconds_between_pauses: float = 15.0
    # Never send a second Play/Pause when you sit back down unless explicitly turned on.
    resume_on_return: bool = False


@dataclass
class GameSettings:
    # Rock, paper, scissors (see games.py): hold up a fist to start, then throw a fist,
    # an open palm or a peace sign on SHOOT. Needs hand tracking.
    enabled: bool = True
    # Hold a raised fist this long to start a game.
    start_hold_seconds: float = 1.5
    # The game ends when one of you has this many wins.
    first_to: int = 3


@dataclass
class ExpressionSettings:
    # Your face, read when you look straight at Buddy (see expressions.py): Buddy smiles
    # back while you look at it, winks when you wink, grins when you smile. Uses the
    # hand tracking Python folder (setup/get-hands.sh) and a small face model; the
    # pictures stay in memory.
    enabled: bool = True
    # Pictures a second of your head (more reacts faster, and uses more processor).
    fps: float = 6.0
    # Longest side in pixels of the head picture handed to the face model.
    input_size: int = 192
    model: str = "/opt/desk-presence/models/face_landmarker.task"
    # How straight you must face Buddy: head turn (0 is straight on, 0.5 side on), and
    # the head's up and down range (about 0.5 is level).
    max_turn: float = 0.14
    min_nod: float = 0.35
    max_nod: float = 0.68
    # Look this long before Buddy smiles at you.
    look_seconds: float = 0.5
    # Hold a wink this long (a blink is quicker, and shuts both eyes).
    wink_seconds: float = 0.2
    # Smile this long for Buddy to grin back.
    smile_seconds: float = 0.6
    # Nothing else fires for this long after a wink or smile.
    cooldown_seconds: float = 2.5
    # Turn single reactions off.
    wink: bool = True
    smile: bool = True
    look_back: bool = True


@dataclass
class HabitSettings:
    # Keep a history of desk time, breaks and posture (numbers only, see habits.py),
    # and show daily summaries.
    enabled: bool = True
    folder: str = "~/desk-presence/habits"
    # Days of history to keep (one small file a day). 0 keeps them all.
    keep_days: int = 90
    # The habit day starts at this hour, so a late night counts with the evening before.
    day_starts_hour: int = 4
    # Away at least this long counts as a break; a quicker trip doesn't end your stretch.
    break_minutes: float = 3.0
    # At the desk this long without a break: Buddy says it's time for one. 0 turns it off.
    remind_after_minutes: float = 50.0
    # Then again this often, while you stay.
    remind_again_minutes: float = 15.0
    # Judge posture while you sit (upright, slouched or leaning).
    posture: bool = True
    # Slouched: your head sits this share lower above your shoulders than your upright.
    slouch_drop: float = 0.2
    # Leaning: your shoulders tilt this many degrees or more.
    lean_degrees: float = 12.0
    # Slouched or leaning this long: Buddy nudges you to sit up. 0 turns nudges off.
    posture_nudge_seconds: float = 120.0
    posture_nudge_again_minutes: float = 10.0
    # How long a daily summary stays on the screen.
    summary_seconds: float = 8.0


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
    # While it isn't checking your face it only looks in a short burst this often, for the
    # drink reminder. 0 keeps it looking all the time (about half a processor core more).
    idle_seconds: float = 30.0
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
class WellnessSettings:
    # Eye health (blink rate, 20-20-20 eye-rest coach), yawn/drowsiness alerts, and
    # optional active blink liveness for face unlock (see wellness.py). Reuses the face
    # landmarker numbers already computed by expressions.py (numbers only, no pictures).
    enabled: bool = True
    # Practice mode for wellness actions: logs would_remind_eyes, would_nudge_drowsy and
    # would_block_unlock_no_blink without blocking face unlock or triggering live alerts.
    # Both global practice_mode and this must be false before live actions run.
    practice_mode: bool = True
    # Bilateral blink hysteresis thresholds (0 to 1 blendshape scores) and natural duration.
    blink_close_threshold: float = 0.55
    blink_open_threshold: float = 0.25
    blink_min_seconds: float = 0.08
    blink_max_seconds: float = 0.70
    blink_max_asymmetry: float = 0.35
    # Facing-screen tolerances (wider than expressions' direct look-at-Buddy range so
    # looking at your main monitor counts as screen time).
    screen_max_turn: float = 0.32
    screen_min_nod: float = 0.20
    screen_max_nod: float = 0.82
    screen_max_gaze_away: float = 0.85
    # Rolling blink-rate tracking and low-blink warning (0 turns the check off).
    blink_rate_window_seconds: float = 60.0
    low_blink_rate_per_min: float = 6.0
    low_blink_min_looking_seconds: float = 60.0
    low_blink_cooldown_minutes: float = 10.0
    # 20-20-20 eye-rest coach: every 20 min of continuous screen staring, suggest a 20 s
    # look-away break (auto-resets if you look away or leave for eye_rest_break_seconds).
    # 0 turns 20-20-20 reminders off.
    eye_rest_interval_minutes: float = 20.0
    eye_rest_break_seconds: float = 20.0
    eye_rest_cooldown_minutes: float = 5.0
    # Yawn detection: sustained jawOpen >= yawn_jaw_threshold for >= yawn_min_seconds.
    yawn_jaw_threshold: float = 0.55
    yawn_min_seconds: float = 1.2
    yawn_max_smile: float = 0.70
    yawn_cooldown_seconds: float = 15.0
    # Drowsiness detection: prolonged eyelid droop (PERCLOS), slow closures, repeated yawns.
    # 0 turns an individual drowsiness trigger off.
    drowsy_eye_threshold: float = 0.60
    drowsy_perclos_window_seconds: float = 60.0
    drowsy_perclos_threshold: float = 0.25
    drowsy_slow_closure_seconds: float = 2.0
    drowsy_yawns_count: int = 3
    drowsy_yawns_window_minutes: float = 15.0
    drowsy_cooldown_minutes: float = 15.0
    # Optional active blink liveness for face unlock (off by default so existing unlock
    # behavior never breaks unexpectedly; starts in practice mode when turned on).
    require_blink_liveness: bool = False
    liveness_window_seconds: float = 8.0
    liveness_grace_seconds: float = 1.5
    liveness_log_cooldown_seconds: float = 10.0


@dataclass
class MotorSettings:
    # Version 3 body: pan and tilt servos. Off until the body is built: today's Buddy has no motors.
    enabled: bool = False
    # "pca9685": the servo board on the two-wire bus (the final build: pan on channel 0,
    # tilt on channel 1). "pwm": the Pi's own PWM pins, GPIO12 and GPIO13 (pwm-2chan overlay).
    driver: str = "pca9685"
    # The servo board's bus and address (the Pi's pins 3 and 5 are bus 1).
    i2c_bus: int = 1
    i2c_address: int = 0x40
    # Turn the head left and right so you stay in the middle of the picture. Off: it stays put.
    follow: bool = True
    # Also tilt to follow you up and down. Off by default: Buddy tells sitting from
    # standing by how high your head is in the picture, so following that would hide it.
    follow_tilt: bool = False
    # Servo board channels (0 to 15), or with driver "pwm" the Pi's PWM channels
    # (0 is GPIO12, 1 is GPIO13).
    pan_channel: int = 0
    tilt_channel: int = 1
    # driver "pwm" only: which /sys/class/pwm/pwmchipN to use; -1 finds the one with two channels.
    pwm_chip: int = -1
    # Servo pulse widths in microseconds for -90 and +90 degrees, and the middle.
    min_pulse_us: int = 500
    max_pulse_us: int = 2500
    # Limits, in degrees from straight ahead (the body's model clears these).
    pan_min: float = -80.0
    pan_max: float = 80.0
    tilt_min: float = -10.0
    tilt_max: float = 35.0
    # 1 or -1, if a servo turns the wrong way.
    pan_direction: int = 1
    tilt_direction: int = 1
    # Where the head rests, and how long after you leave it goes back there.
    pan_home: float = 0.0
    tilt_home: float = 10.0
    home_after_seconds: float = 20.0
    # The camera's field of view, to turn an off-centre head into degrees.
    camera_hfov_degrees: float = 66.0
    camera_vfov_degrees: float = 52.0
    # Don't move for a head this close to the middle (share of the picture).
    deadband: float = 0.08
    # Top speed, in degrees a second, so the head moves calmly. At most 120: the
    # servos are only strong enough if a 90 degree turn takes 0.75 s or more.
    max_speed: float = 60.0
    # How quickly a move speeds up and slows down, in degrees a second per second.
    # Every move eases in and out; at most 640 for the same reason. With 120 and a top
    # speed of 60, a 90 degree turn takes 2 s and a 20 degree one about 0.8 s.
    max_accel: float = 120.0
    # Let go of a servo this long after it stops (no buzzing, less power).
    release_after_seconds: float = 0.6


@dataclass
class LightRingSettings:
    # Version 3 body: a light ring that shows what Buddy is doing. Off until the ring is fitted.
    enabled: bool = False
    # "spi": the first build, a 16-light WS2812B ring with its data wire straight on Pi
    # pin 19 (GPIO10, the SPI data pin) and its power from the 5 V motor supply (ground
    # shared with the Pi). "neodriver": a ring on an Adafruit NeoDriver on the two-wire bus.
    driver: str = "spi"
    # driver "neodriver" only.
    i2c_bus: int = 1
    i2c_address: int = 0x60
    # driver "spi" only.
    device: str = "/dev/spidev0.0"
    count: int = 16
    # 0 to 1. Never brighter than 0.5 whatever this says: the ring's power supply is
    # sized for half brightness.
    brightness: float = 0.15
    # Dark when nobody is there.
    off_when_away: bool = True


@dataclass
class TouchSettings:
    # Version 3 body: a touch pad (TTP223) on GPIO17. Off until the body is built.
    enabled: bool = False
    pin: int = 17
    # A tap shows today's summary; holding this long pauses or resumes Buddy.
    hold_seconds: float = 1.5


@dataclass
class RadarSettings:
    # Version 3 body: an LD2410C radar presence sensor. It senses a person sitting still,
    # which the camera can miss. Only its presence output is wired: GPIO27 (pin 13).
    # For now Buddy only logs what the radar says next to each lock, so the two can be
    # compared; it never changes when Buddy locks. Off until the body is built.
    enabled: bool = False
    pin: int = 27


@dataclass
class SpeakerSettings:
    # Version 3 body: a speaker. In the final build it's on the Waveshare USB sound card
    # (lower USB 2 port), which Linux treats as an ordinary sound card. Buddy plays its
    # own chirps. Off until the body is built.
    enabled: bool = False
    # Sound device for aplay. "default" works once the Pi's own headphone audio is off
    # (enable-v3-hardware.sh does that), because the USB card is then the only one.
    device: str = "default"
    # 0 to 1.
    volume: float = 0.4


@dataclass
class WebcamSettings:
    # Opt-in AI auto-framing ("Center Stage") USB webcam mode. Off and in practice
    # mode by default; never writes images to disk or makes network calls.
    enabled: bool = False
    # Practice mode computes crop boxes and logs `would_stream_webcam` without opening
    # /dev/video* or sending any pixels. Live streaming also requires top-level practice_mode = false.
    practice_mode: bool = True
    device: str = "/dev/video2"
    width: int = 1280
    height: int = 720
    fps: int = 30
    min_zoom: float = 1.0
    max_zoom: float = 2.2
    # Share of output height reserved above the top of your head (0 to 0.45).
    headroom: float = 0.25
    # Ignore target pan/zoom changes smaller than this so fidgets never wobble the frame.
    deadband: float = 0.04
    # Exponential smoothing strength per 30 fps frame (higher tracks faster, lower is smoother).
    smoothing: float = 0.15
    # Maximum pan speed (fraction of frame per second) and zoom speed (x per second).
    max_pan_speed: float = 0.6
    max_zoom_speed: float = 0.8
    # Send an offline privacy slate ("STEPPED AWAY" / "CAMERA PAUSED") with zero camera pixels.
    blank_when_away: bool = True
    blank_when_paused: bool = True


@dataclass
class CardSettings:
    # Offline printable desk action cards (see docs/make_desk_cards.py and cards.py).
    # Scans only while you are seated or standing; pictures stay in memory and are never saved.
    enabled: bool = False
    # Practice mode: log `would_card_action` without taking actions. Both this setting and
    # top-level practice_mode must be false before cards perform local actions.
    practice_mode: bool = True
    # Maximum scans per second (keeps Pi processor load tiny).
    scan_fps: float = 1.0
    # Number of matching scans in a row required before a card triggers.
    confirm_frames: int = 2
    # Ignore the same card for this many seconds after it triggers.
    cooldown_seconds: float = 10.0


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
    if not (64 <= settings.gestures.hand_input_size <= 1920):
        raise ValueError("gestures.hand_input_size must be between 64 and 1920")
    if settings.gestures.hand_missing_wrist_mode not in ("probe", "allow", "skip"):
        raise ValueError("gestures.hand_missing_wrist_mode must be 'probe', 'allow' or 'skip'")
    if settings.gestures.hand_idle_fps <= 0:
        raise ValueError("gestures.hand_idle_fps must be more than 0")
    if settings.gestures.hand_gate_grace_seconds < 0:
        raise ValueError("gestures.hand_gate_grace_seconds must be nonnegative")
    if not (0.0 <= settings.gestures.hand_roi_padding <= 3.0):
        raise ValueError("gestures.hand_roi_padding must be between 0 and 3")
    if settings.gestures.hand_roi_refresh_frames < 1:
        raise ValueError("gestures.hand_roi_refresh_frames must be at least 1")
    if not (1 <= settings.gestures.hand_smooth_window <= 30):
        raise ValueError("gestures.hand_smooth_window must be between 1 and 30")
    if not 1 <= settings.games.first_to <= 9:
        raise ValueError("games.first_to must be 1 to 9")
    if not 0.3 <= settings.games.start_hold_seconds <= 10:
        raise ValueError("games.start_hold_seconds must be 0.3 to 10")
    e = settings.expressions
    if not 0 < e.fps <= 30:
        raise ValueError("expressions.fps must be more than 0 and at most 30")
    if not 64 <= e.input_size <= 640:
        raise ValueError("expressions.input_size must be between 64 and 640")
    if not (0 < e.max_turn <= 0.5 and 0 <= e.min_nod < e.max_nod <= 1):
        raise ValueError("expressions.max_turn must be 0 to 0.5, and min_nod below max_nod (0 to 1)")
    if min(e.look_seconds, e.wink_seconds, e.smile_seconds, e.cooldown_seconds) < 0:
        raise ValueError("expressions times must be 0 or more")
    h = settings.habits
    if not 0 <= h.day_starts_hour <= 23:
        raise ValueError("habits.day_starts_hour must be 0 to 23")
    if h.keep_days < 0:
        raise ValueError("habits.keep_days must be 0 or more")
    if h.break_minutes <= 0 or h.remind_after_minutes < 0 or h.remind_again_minutes <= 0:
        raise ValueError("habits.break_minutes and remind_again_minutes must be more than 0")
    if not 0 < h.slouch_drop < 1:
        raise ValueError("habits.slouch_drop must be between 0 and 1")
    if not 0 < h.lean_degrees < 90:
        raise ValueError("habits.lean_degrees must be between 0 and 90")
    if h.posture_nudge_seconds < 0 or h.posture_nudge_again_minutes <= 0 or h.summary_seconds <= 0:
        raise ValueError("habits.posture_nudge_seconds must be 0 or more, and the other times more than 0")
    if not 5 <= settings.display.fps <= 60:
        raise ValueError("display.fps must be between 5 and 60")
    if not 0 <= settings.presence.flicker_seconds <= 5:
        raise ValueError("presence.flicker_seconds must be between 0 and 5")
    if settings.display.rotate not in (0, 180):
        raise ValueError("display.rotate must be 0 or 180 degrees")
    w = settings.webcam
    if not w.device.strip():
        raise ValueError("webcam.device must not be empty")
    if not (160 <= w.width <= 3840) or w.width % 2 != 0:
        raise ValueError("webcam.width must be an even integer between 160 and 3840")
    if not (90 <= w.height <= 2160) or w.height % 2 != 0:
        raise ValueError("webcam.height must be an even integer between 90 and 2160")
    if not (1 <= w.fps <= 60):
        raise ValueError("webcam.fps must be between 1 and 60")
    for name in ("min_zoom", "max_zoom", "headroom", "deadband", "smoothing", "max_pan_speed", "max_zoom_speed"):
        if not math.isfinite(getattr(w, name)):
            raise ValueError(f"webcam.{name} must be a finite number")
    if w.min_zoom < 1.0:
        raise ValueError("webcam.min_zoom must be at least 1.0")
    if w.max_zoom < w.min_zoom or w.max_zoom > 8.0:
        raise ValueError("webcam.max_zoom must be between webcam.min_zoom and 8.0")
    if not (0.0 <= w.headroom <= 0.45):
        raise ValueError("webcam.headroom must be between 0.0 and 0.45")
    if not (0.0 <= w.deadband <= 0.5):
        raise ValueError("webcam.deadband must be between 0.0 and 0.5")
    if not (0.0 < w.smoothing <= 1.0):
        raise ValueError("webcam.smoothing must be more than 0 and at most 1.0")
    if w.max_pan_speed <= 0.0:
        raise ValueError("webcam.max_pan_speed must be more than 0")
    if w.max_zoom_speed <= 0.0:
        raise ValueError("webcam.max_zoom_speed must be more than 0")
    c = settings.cards
    if not isinstance(c.enabled, bool):
        raise ValueError("cards.enabled must be bool")
    if not isinstance(c.practice_mode, bool):
        raise ValueError("cards.practice_mode must be bool")
    if isinstance(c.scan_fps, bool) or not math.isfinite(c.scan_fps) or c.scan_fps <= 0 or c.scan_fps > 30.0:
        raise ValueError("cards.scan_fps must be finite, more than 0, and at most 30")
    if isinstance(c.confirm_frames, bool) or not isinstance(c.confirm_frames, int) or c.confirm_frames < 1 or c.confirm_frames > 20:
        raise ValueError("cards.confirm_frames must be an integer between 1 and 20")
    if (
        isinstance(c.cooldown_seconds, bool)
        or not math.isfinite(c.cooldown_seconds)
        or c.cooldown_seconds < 0
        or c.cooldown_seconds > 3600.0
    ):
        raise ValueError("cards.cooldown_seconds must be finite and between 0 and 3600")
    _validate_ble(settings.ble)
    _validate_camera(settings.camera)
    _validate_lighting(settings.lighting)
    m = settings.air_macros
    if not (0.1 <= m.hold_seconds <= 10.0):
        raise ValueError("air_macros.hold_seconds must be between 0.1 and 10")
    if not (0.0 <= m.cooldown_seconds <= 60.0):
        raise ValueError("air_macros.cooldown_seconds must be between 0 and 60")
    if not (0.0 <= m.grace_seconds <= 2.0):
        raise ValueError("air_macros.grace_seconds must be between 0 and 2")
    if not (0.0 <= m.min_hand_y_above_desk <= 1.0):
        raise ValueError("air_macros.min_hand_y_above_desk must be between 0 and 1")
    if not (0.0 <= m.typing_grace_seconds <= 60.0):
        raise ValueError("air_macros.typing_grace_seconds must be between 0 and 60")
    for field_name in (
        "zero_fingers", "one_finger", "two_fingers",
        "three_fingers", "four_fingers", "five_fingers",
    ):
        action = getattr(m, field_name)
        if action not in AIR_MACRO_ACTIONS:
            raise ValueError(
                f"air_macros.{field_name} must be one of {AIR_MACRO_ACTIONS}, got {action!r}"
            )
    focus = settings.focus
    if not (1 <= focus.work_minutes <= 240):
        raise ValueError("focus.work_minutes must be between 1 and 240")
    if not (0 <= focus.break_minutes <= 120):
        raise ValueError("focus.break_minutes must be between 0 and 120")
    if not (0.0 <= focus.call_dropout_grace_seconds <= 300.0):
        raise ValueError("focus.call_dropout_grace_seconds must be between 0 and 300")
    if not (5.0 <= focus.call_timeout_seconds <= 600.0):
        raise ValueError("focus.call_timeout_seconds must be between 5 and 600")
    if (
        not settings.media.device.strip()
        or any(c in settings.media.device for c in ("\x00", "\n", "\r"))
    ):
        raise ValueError("media.device must be a non-empty device path")
    if (
        not math.isfinite(settings.media.min_seconds_between_pauses)
        or settings.media.min_seconds_between_pauses < 0
    ):
        raise ValueError("media.min_seconds_between_pauses must be a finite non-negative number")
    _check_ranges(settings)
    _check_body(settings)
    return settings


def _check_body(settings: Settings) -> None:
    m, r = settings.motors, settings.light_ring
    if m.pan_channel == m.tilt_channel or min(m.pan_channel, m.tilt_channel) < 0:
        raise ValueError("motors.pan_channel and tilt_channel must be two different channels, 0 or more")
    if not 300 <= m.min_pulse_us < m.max_pulse_us <= 3000:
        raise ValueError("motors.min_pulse_us must be below max_pulse_us, both 300 to 3000")
    if not -90 <= m.pan_min < m.pan_max <= 90 or not -90 <= m.tilt_min < m.tilt_max <= 90:
        raise ValueError("motors limits must be between -90 and 90 degrees, min below max")
    if not (m.pan_min <= m.pan_home <= m.pan_max and m.tilt_min <= m.tilt_home <= m.tilt_max):
        raise ValueError("motors.pan_home and tilt_home must be within the limits")
    if m.pan_direction not in (1, -1) or m.tilt_direction not in (1, -1):
        raise ValueError("motors.pan_direction and tilt_direction must be 1 or -1")
    if not (0 < m.camera_hfov_degrees < 180 and 0 < m.camera_vfov_degrees < 180):
        raise ValueError("motors camera field of view must be between 0 and 180 degrees")
    if not 0 <= m.deadband < 0.5 or m.max_speed <= 0 or m.home_after_seconds < 0 or m.release_after_seconds < 0:
        raise ValueError("motors.deadband must be 0 to 0.5, max_speed more than 0, and times 0 or more")
    # The servo check: they only hold up if a 90 degree turn takes at least 0.75 s.
    if not 0 < m.max_speed <= 120 or not 0 < m.max_accel <= 640:
        raise ValueError("motors.max_speed must be above 0 and at most 120, max_accel above 0 and at most 640 "
                         "(a 90 degree turn must take 0.75 s or more)")
    if m.driver not in ("pca9685", "pwm"):
        raise ValueError('motors.driver must be "pca9685" or "pwm"')
    if m.driver == "pca9685" and max(m.pan_channel, m.tilt_channel) > 15:
        raise ValueError("motors.pan_channel and tilt_channel must be 0 to 15 on the servo board")
    if not 0 <= m.i2c_bus <= 20 or not 0x03 <= m.i2c_address <= 0x77:
        raise ValueError("motors.i2c_bus must be 0 to 20 and i2c_address 0x03 to 0x77")
    if r.driver not in ("neodriver", "spi"):
        raise ValueError('light_ring.driver must be "neodriver" or "spi"')
    if not 0 <= r.i2c_bus <= 20 or not 0x03 <= r.i2c_address <= 0x77:
        raise ValueError("light_ring.i2c_bus must be 0 to 20 and i2c_address 0x03 to 0x77")
    if not 1 <= r.count <= 64 or not 0 <= r.brightness <= 1:
        raise ValueError("light_ring.count must be 1 to 64 and brightness 0 to 1")
    if not 0 <= settings.radar.pin <= 27 or settings.radar.pin == settings.touch.pin:
        raise ValueError("radar.pin must be a GPIO number 0 to 27, not the touch pad's")
    if not 0 <= settings.touch.pin <= 27 or settings.touch.hold_seconds <= 0:
        raise ValueError("touch.pin must be a GPIO number 0 to 27, and hold_seconds more than 0")
    if not 0 <= settings.speaker.volume <= 1:
        raise ValueError("speaker.volume must be 0 to 1")


def _check_ranges(settings: Settings) -> None:
    p, s, u, g = settings.presence, settings.second_person, settings.unlock, settings.gestures
    if settings.pause_seconds < 0:
        raise ValueError("pause_seconds must be nonnegative")
    if settings.pause_button_pin < 0:
        raise ValueError("pause_button_pin must be nonnegative")
    if not 0.0 <= p.min_keypoint_score <= 1.0:
        raise ValueError("presence.min_keypoint_score must be between 0 and 1")
    if not 1 <= p.min_upper_body_points <= 7:
        raise ValueError("presence.min_upper_body_points must be between 1 and 7")
    if p.away_seconds <= 0:
        raise ValueError("presence.away_seconds must be more than 0")
    if p.return_confirm_seconds < 0:
        raise ValueError("presence.return_confirm_seconds must be nonnegative")
    if not 0.0 < p.stand_rise < 1.0:
        raise ValueError("presence.stand_rise must be between 0 and 1")
    if p.min_lux < 0:
        raise ValueError("presence.min_lux must be nonnegative")
    if p.typing_grace_seconds < 0:
        raise ValueError("presence.typing_grace_seconds must be nonnegative")
    if p.dim_seconds < 0:
        raise ValueError("presence.dim_seconds must be nonnegative")
    if p.dim_seconds >= p.away_seconds:
        raise ValueError("presence.dim_seconds must be less than presence.away_seconds")
    if p.min_seconds_between_locks < 0:
        raise ValueError("presence.min_seconds_between_locks must be nonnegative")
    if not 0.0 < s.min_size_ratio <= 1.0:
        raise ValueError("second_person.min_size_ratio must be greater than 0 and at most 1")
    if s.seconds < 0:
        raise ValueError("second_person.seconds must be nonnegative")
    if s.cooldown_seconds < 0:
        raise ValueError("second_person.cooldown_seconds must be nonnegative")
    if not 0.0 < u.match_threshold <= 1.0:
        raise ValueError("unlock.match_threshold must be greater than 0 and at most 1")
    if u.match_frames < 1:
        raise ValueError("unlock.match_frames must be at least 1")
    if u.match_seconds < 0:
        raise ValueError("unlock.match_seconds must be nonnegative")
    if u.give_up_seconds <= 0:
        raise ValueError("unlock.give_up_seconds must be more than 0")
    if u.max_hours <= 0:
        raise ValueError("unlock.max_hours must be more than 0")
    if u.fake_frames < 1:
        raise ValueError("unlock.fake_frames must be at least 1")
    if u.face_model not in ("auto", "sface", "w600k_mbf"):
        raise ValueError("unlock.face_model must be 'auto', 'sface' or 'w600k_mbf'")
    if u.match_top_k < 1:
        raise ValueError("unlock.match_top_k must be at least 1")
    if not (20 <= u.max_enrolled_looks <= 2000):
        raise ValueError("unlock.max_enrolled_looks must be between 20 and 2000")
    if not (0.0 < u.max_yaw_ratio <= 1.0):
        raise ValueError("unlock.max_yaw_ratio must be between 0 and 1")
    if not (0.0 < u.max_roll_degrees <= 90.0):
        raise ValueError("unlock.max_roll_degrees must be between 0 and 90")
    if not (0.0 <= u.min_pitch_ratio < u.max_pitch_ratio <= 1.0):
        raise ValueError("unlock.min_pitch_ratio must be less than unlock.max_pitch_ratio, both in [0, 1]")
    if u.min_enroll_sharpness < 0:
        raise ValueError("unlock.min_enroll_sharpness must be nonnegative")
    if g.hold_seconds <= 0:
        raise ValueError("gestures.hold_seconds must be more than 0")
    if g.lock_hold_seconds <= 0:
        raise ValueError("gestures.lock_hold_seconds must be more than 0")
    if g.palm_hold_seconds <= 0:
        raise ValueError("gestures.palm_hold_seconds must be more than 0")
    if g.cooldown_seconds < 0:
        raise ValueError("gestures.cooldown_seconds must be nonnegative")
    if g.grace_seconds < 0:
        raise ValueError("gestures.grace_seconds must be nonnegative")
    if not 0.0 <= g.min_arm_score <= 1.0:
        raise ValueError("gestures.min_arm_score must be between 0 and 1")
    if not 0.0 <= g.min_sign_score <= 1.0:
        raise ValueError("gestures.min_sign_score must be between 0 and 1")
    _validate_objects(settings.objects)
    _validate_wellness(settings.wellness)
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
    _require_finite_float("objects.idle_seconds", o.idle_seconds, low=0.0, high=3600.0)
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


def _require_bool(name: str, value: object) -> None:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a bool, got {value!r}")


def _validate_wellness(w: WellnessSettings) -> None:
    _require_bool("wellness.enabled", w.enabled)
    _require_bool("wellness.practice_mode", w.practice_mode)
    _require_bool("wellness.require_blink_liveness", w.require_blink_liveness)
    _require_finite_float("wellness.blink_open_threshold", w.blink_open_threshold, low=0.0, high=1.0)
    _require_finite_float("wellness.blink_close_threshold", w.blink_close_threshold, low=0.0, high=1.0, low_open=True)
    if w.blink_open_threshold >= w.blink_close_threshold:
        raise ValueError("wellness.blink_open_threshold must be less than wellness.blink_close_threshold")
    _require_finite_float("wellness.blink_min_seconds", w.blink_min_seconds, low=0.0, high=5.0)
    _require_finite_float("wellness.blink_max_seconds", w.blink_max_seconds, low=0.0, high=10.0, low_open=True)
    if w.blink_min_seconds >= w.blink_max_seconds:
        raise ValueError("wellness.blink_min_seconds must be less than wellness.blink_max_seconds")
    _require_finite_float("wellness.blink_max_asymmetry", w.blink_max_asymmetry, low=0.0, high=1.0, low_open=True)
    _require_finite_float("wellness.screen_max_turn", w.screen_max_turn, low=0.0, high=0.5, low_open=True)
    _require_finite_float("wellness.screen_min_nod", w.screen_min_nod, low=0.0, high=1.0)
    _require_finite_float("wellness.screen_max_nod", w.screen_max_nod, low=0.0, high=1.0)
    if w.screen_min_nod >= w.screen_max_nod:
        raise ValueError("wellness.screen_min_nod must be less than wellness.screen_max_nod")
    _require_finite_float("wellness.screen_max_gaze_away", w.screen_max_gaze_away, low=0.0, high=1.0, low_open=True)
    _require_finite_float("wellness.blink_rate_window_seconds", w.blink_rate_window_seconds, low=10.0, high=600.0)
    _require_finite_float("wellness.low_blink_rate_per_min", w.low_blink_rate_per_min, low=0.0, high=60.0)
    _require_finite_float("wellness.low_blink_min_looking_seconds", w.low_blink_min_looking_seconds, low=5.0, high=600.0)
    _require_finite_float("wellness.low_blink_cooldown_minutes", w.low_blink_cooldown_minutes, low=0.0, high=1440.0, low_open=True)
    _require_finite_float("wellness.eye_rest_interval_minutes", w.eye_rest_interval_minutes, low=0.0, high=1440.0)
    _require_finite_float("wellness.eye_rest_break_seconds", w.eye_rest_break_seconds, low=0.0, high=600.0, low_open=True)
    _require_finite_float("wellness.eye_rest_cooldown_minutes", w.eye_rest_cooldown_minutes, low=0.0, high=1440.0, low_open=True)
    _require_finite_float("wellness.yawn_jaw_threshold", w.yawn_jaw_threshold, low=0.0, high=1.0, low_open=True)
    _require_finite_float("wellness.yawn_min_seconds", w.yawn_min_seconds, low=0.0, high=30.0, low_open=True)
    _require_finite_float("wellness.yawn_max_smile", w.yawn_max_smile, low=0.0, high=1.0, low_open=True)
    _require_finite_float("wellness.yawn_cooldown_seconds", w.yawn_cooldown_seconds, low=0.0, high=3600.0)
    _require_finite_float("wellness.drowsy_eye_threshold", w.drowsy_eye_threshold, low=0.0, high=1.0, low_open=True)
    _require_finite_float("wellness.drowsy_perclos_window_seconds", w.drowsy_perclos_window_seconds, low=10.0, high=600.0)
    _require_finite_float("wellness.drowsy_perclos_threshold", w.drowsy_perclos_threshold, low=0.0, high=1.0)
    _require_finite_float("wellness.drowsy_slow_closure_seconds", w.drowsy_slow_closure_seconds, low=0.0, high=60.0)
    _require_int_range("wellness.drowsy_yawns_count", w.drowsy_yawns_count, low=0, high=50)
    _require_finite_float("wellness.drowsy_yawns_window_minutes", w.drowsy_yawns_window_minutes, low=0.0, high=1440.0, low_open=True)
    _require_finite_float("wellness.drowsy_cooldown_minutes", w.drowsy_cooldown_minutes, low=0.0, high=1440.0, low_open=True)
    _require_finite_float("wellness.liveness_window_seconds", w.liveness_window_seconds, low=0.0, high=120.0, low_open=True)
    _require_finite_float("wellness.liveness_grace_seconds", w.liveness_grace_seconds, low=0.0, high=60.0)
    _require_finite_float("wellness.liveness_log_cooldown_seconds", w.liveness_log_cooldown_seconds, low=0.0, high=3600.0)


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
