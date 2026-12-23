"""The version 3 body: pan and tilt motors, the light ring, the touch pad and the speaker.

Every part is off by default ([motors], [light_ring], [touch], [speaker] in the settings),
so today's Buddy, which has none of them, is unaffected. setup/enable-v3-hardware.sh turns
on the Pi features they need. Each part that can't start (missing overlay, no permission)
is noted once in the log and left off; the rest of Buddy keeps running.

Nothing here uses the network or saves anything. The motors only ever aim the camera at
the person already in the chair; they never search the room.
"""

from __future__ import annotations

import io
import logging
import math
import os
import struct
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Callable

from .config import LightRingSettings, MotorSettings, Settings, SpeakerSettings, TouchSettings
from .pose import LEFT_EAR, LEFT_EYE, NOSE, RIGHT_EAR, RIGHT_EYE, Person
from .presence import State

log = logging.getLogger(__name__)

PWM_ROOT = "/sys/class/pwm"
SERVO_PERIOD_NS = 20_000_000  # 50 pulses a second
# Close enough to where the head was aimed to aim again.
ARRIVED_DEGREES = 1.0


# --- motors ---------------------------------------------------------------------------


def find_pwm_chip(root: str = PWM_ROOT, wanted: int = -1) -> Path | None:
    """The PWM chip with at least two channels (the pwm-2chan overlay), or the one asked for."""
    base = Path(root)
    if wanted >= 0:
        chip = base / f"pwmchip{wanted}"
        return chip if chip.is_dir() else None
    for chip in sorted(base.glob("pwmchip*")):
        try:
            if int((chip / "npwm").read_text().strip()) >= 2:
                return chip
        except (OSError, ValueError):
            continue
    return None


class PwmServo:
    """One hobby servo on a hardware PWM channel, through sysfs."""

    def __init__(self, chip: Path, channel: int, settings: MotorSettings, direction: int):
        self.dir = chip / f"pwm{channel}"
        self.s = settings
        self.direction = direction
        if not self.dir.is_dir():
            (chip / "export").write_text(str(channel))
            for _ in range(50):  # udev may still be setting permissions
                if (self.dir / "period").exists():
                    break
                time.sleep(0.02)
        self._write("period", SERVO_PERIOD_NS)
        self.enabled = False

    def _write(self, name: str, value: int) -> None:
        (self.dir / name).write_text(str(int(value)))

    def pulse_ns(self, degrees: float) -> int:
        lo, hi = self.s.min_pulse_us, self.s.max_pulse_us
        share = (max(-90.0, min(90.0, degrees * self.direction)) + 90.0) / 180.0
        return int((lo + share * (hi - lo)) * 1000)

    def move(self, degrees: float) -> None:
        self._write("duty_cycle", self.pulse_ns(degrees))
        if not self.enabled:
            self._write("enable", 1)
            self.enabled = True

    def release(self) -> None:
        if self.enabled:
            self._write("enable", 0)
            self.enabled = False


def head_point(person: Person, min_score: float) -> tuple[float, float] | None:
    if person.visible(NOSE, min_score):
        return tuple(person.keypoints[NOSE][:2])
    pts = [person.keypoints[i][:2] for i in (LEFT_EYE, RIGHT_EYE, LEFT_EAR, RIGHT_EAR) if person.visible(i, min_score)]
    if not pts:
        return None
    return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)


class PanTilt:
    """Keeps the person in the chair near the middle of the picture, calmly.

    Works in degrees; `servos` is (pan, tilt) objects with move() and release(), or None
    to only work out the angles (tests, and the practice of watching it in the log).
    The picture is the right way up (camera_rotate), so a head right of the middle means
    turn right, and a head above the middle means tilt up."""

    def __init__(self, settings: MotorSettings, min_score: float, servos=None):
        self.s = settings
        self.min_score = min_score
        self.servos = servos
        self.pan = settings.pan_home
        self.tilt = settings.tilt_home
        self.target = (self.pan, self.tilt)
        self.last_time: float | None = None
        self.last_seen: float | None = None
        self.still_since: float | None = None
        self.moved = False
        if servos is not None:
            self._send()

    @property
    def moving(self) -> bool:
        """Whether the head moved this frame (motion-based gestures should ignore it)."""
        return self.moved

    def _clamp(self, pan: float, tilt: float) -> tuple[float, float]:
        s = self.s
        return max(s.pan_min, min(s.pan_max, pan)), max(s.tilt_min, min(s.tilt_max, tilt))

    def update(self, now: float, state: State | None, person: Person | None, paused: bool) -> None:
        s = self.s
        dt = 0.0 if self.last_time is None else max(0.0, min(0.5, now - self.last_time))
        self.last_time = now
        point = head_point(person, self.min_score) if person is not None else None
        if point is not None and state in (State.SEATED, State.STOOD_UP) and s.follow and not paused:
            self.last_seen = now
            dx, dy = point[0] - 0.5, point[1] - 0.5
            pan, tilt = self.target
            # Aim once, then wait to arrive before looking again: the pictures lag the
            # motors, so aiming from every picture on the way would overshoot.
            if abs(dx) > s.deadband and abs(self.pan - pan) < ARRIVED_DEGREES:
                pan = self.pan + dx * s.camera_hfov_degrees
            if s.follow_tilt and abs(dy) > s.deadband and abs(self.tilt - tilt) < ARRIVED_DEGREES:
                tilt = self.tilt - dy * s.camera_vfov_degrees
            self.target = self._clamp(pan, tilt)
        elif state is State.AWAY and (self.last_seen is None or now - self.last_seen >= s.home_after_seconds):
            self.target = (s.pan_home, s.tilt_home)
        step = s.max_speed * dt
        pan = self.pan + max(-step, min(step, self.target[0] - self.pan))
        tilt = self.tilt + max(-step, min(step, self.target[1] - self.tilt))
        self.moved = abs(pan - self.pan) > 0.05 or abs(tilt - self.tilt) > 0.05
        self.pan, self.tilt = pan, tilt
        if self.moved:
            self.still_since = None
            self._send()
        else:
            if self.still_since is None:
                self.still_since = now
            elif now - self.still_since >= s.release_after_seconds:
                self._release()

    def _send(self) -> None:
        if self.servos is not None:
            pan_servo, tilt_servo = self.servos
            pan_servo.move(self.pan)
            tilt_servo.move(self.tilt)

    def _release(self) -> None:
        if self.servos is not None:
            for servo in self.servos:
                servo.release()

    def home(self) -> None:
        """Straight back to the rest position (on stop)."""
        self.pan, self.tilt = self.s.pan_home, self.s.tilt_home
        self.target = (self.pan, self.tilt)
        self._send()


# --- light ring -------------------------------------------------------------------------

SPI_IOC_WR_MAX_SPEED_HZ = 0x40046B04
WS2812_SPI_HZ = 2_400_000  # three SPI bits for each of the ring's bits
RESET_BYTES = bytes(30)  # over 80 microseconds of low


def ws2812_bytes(colors: list[tuple[int, int, int]]) -> bytes:
    """SPI bytes that set a WS2812 ring: each colour bit becomes 110 (one) or 100 (zero),
    in the ring's green, red, blue order."""
    bits = 0
    nbits = 0
    out = bytearray()
    for r, g, b in colors:
        for byte in (g, r, b):
            for i in range(7, -1, -1):
                bits = (bits << 3) | (0b110 if byte >> i & 1 else 0b100)
                nbits += 3
                while nbits >= 8:
                    nbits -= 8
                    out.append((bits >> nbits) & 0xFF)
    if nbits:
        out.append((bits << (8 - nbits)) & 0xFF)
    return bytes(out) + RESET_BYTES


OFF = (0, 0, 0)
TEAL = (0, 160, 140)
AMBER = (255, 140, 0)
RED = (255, 20, 0)
BLUE = (40, 80, 255)
GREEN = (0, 255, 60)
PURPLE = (170, 40, 255)
WHITE = (255, 220, 180)


def ring_colors(
    count: int,
    now: float,
    state: State | None,
    paused: bool,
    flash: tuple[str, float] | None,
    countdown: float | None,
    off_when_away: bool = True,
) -> list[tuple[int, int, int]]:
    """What the ring shows, before brightness. `flash` is (kind, until) for a moment worth
    showing: lock, would_lock, unlock, refused, wave, smile, break. `countdown` is 0 to 1
    of the way to a lock while Buddy waits to see if you're really gone."""
    if flash is not None and now < flash[1]:
        kind = flash[0]
        color = {
            "lock": RED, "would_lock": PURPLE, "unlock": GREEN, "refused": RED,
            "wave": WHITE, "smile": AMBER, "break": BLUE,
        }.get(kind, WHITE)
        if kind in ("wave", "smile"):  # a light running round the ring
            lit = int(now * 24) % count
            return [color if (i - lit) % count < 3 else OFF for i in range(count)]
        on = int(now * 6) % 2 == 0 if kind in ("lock", "refused") else True
        return [color if on else OFF] * count
    if countdown is not None:
        lit = max(1, math.ceil(countdown * count))
        return [RED if i < lit else OFF for i in range(count)]
    if paused:
        level = 0.25 + 0.2 * (1 + math.sin(now * 1.2))
        return [tuple(int(c * level) for c in BLUE)] * count
    if state is State.SEATED:
        level = 0.55 + 0.1 * math.sin(now * 0.8)  # breathing slowly
        return [tuple(int(c * level) for c in TEAL)] * count
    if state is State.STOOD_UP:
        return [AMBER] * count
    if state is State.TOO_DARK or (state is State.AWAY and off_when_away) or state is None:
        return [OFF] * count
    return [tuple(c // 8 for c in TEAL)] * count


def scaled(colors: list[tuple[int, int, int]], brightness: float) -> list[tuple[int, int, int]]:
    k = max(0.0, min(1.0, brightness))
    return [tuple(int(round(c * k)) for c in rgb) for rgb in colors]


class LightRing:
    def __init__(self, settings: LightRingSettings, opener: Callable[[str], int] | None = None):
        self.s = settings
        self.fd = (opener or self._open)(settings.device)
        self.last: bytes | None = None

    @staticmethod
    def _open(device: str) -> int:
        import fcntl

        fd = os.open(device, os.O_WRONLY)
        fcntl.ioctl(fd, SPI_IOC_WR_MAX_SPEED_HZ, struct.pack("I", WS2812_SPI_HZ))
        return fd

    def show(self, colors: list[tuple[int, int, int]]) -> None:
        data = ws2812_bytes(scaled(colors, self.s.brightness))
        if data != self.last:
            os.write(self.fd, data)
            self.last = data

    def close(self) -> None:
        try:
            self.show([OFF] * self.s.count)
        finally:
            os.close(self.fd)


# --- speaker ------------------------------------------------------------------------------

# Short chirps, as (frequency in Hz, seconds) notes. Made here, never recorded.
CHIRPS = {
    "hello": [(660, 0.07), (990, 0.09)],
    "wave": [(880, 0.06), (1320, 0.06), (1760, 0.08)],
    "would_lock": [(880, 0.08), (660, 0.1)],
    "lock": [(660, 0.1), (440, 0.14)],
    "unlock": [(523, 0.07), (659, 0.07), (784, 0.11)],
    "refused": [(300, 0.18)],
    "smile": [(784, 0.06), (988, 0.06), (1175, 0.1)],
    "break": [(523, 0.12), (523, 0.12)],
    "pause": [(440, 0.08), (330, 0.12)],
}
RATE = 22050


def chirp_wav(notes: list[tuple[float, float]], volume: float) -> bytes:
    """A small mono WAV of the notes, with soft starts and ends (no clicks)."""
    frames = bytearray()
    for freq, seconds in notes:
        n = int(RATE * seconds)
        fade = max(1, int(RATE * 0.008))
        for i in range(n):
            env = min(1.0, i / fade, (n - i) / fade)
            frames += struct.pack("<h", int(32767 * volume * env * math.sin(2 * math.pi * freq * i / RATE)))
        frames += bytes(int(RATE * 0.015) * 2)  # a breath between notes
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(bytes(frames))
    return buf.getvalue()


class Speaker:
    """Plays chirps through aplay, one at a time, never blocking Buddy."""

    def __init__(self, settings: SpeakerSettings, runner=subprocess.run):
        self.s = settings
        self.runner = runner
        self._busy = threading.Lock()
        self._cache: dict[str, bytes] = {}

    def play(self, name: str) -> bool:
        notes = CHIRPS.get(name)
        if notes is None or not self._busy.acquire(blocking=False):
            return False  # unknown, or another chirp is still playing: skip, don't queue
        data = self._cache.get(name)
        if data is None:
            data = self._cache[name] = chirp_wav(notes, self.s.volume)
        threading.Thread(target=self._play, args=(data,), daemon=True).start()
        return True

    def _play(self, data: bytes) -> None:
        try:
            self.runner(["aplay", "-q", "-D", self.s.device, "-"], input=data, timeout=5,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        except (OSError, subprocess.SubprocessError) as e:
            log.debug("Speaker: %s", e)
        finally:
            self._busy.release()


# --- touch pad ----------------------------------------------------------------------------


class TouchPad:
    """A tap, or a hold for `hold_seconds`. The pad (TTP223) drives its pin high while touched."""

    def __init__(self, settings: TouchSettings, on_tap: Callable[[], None], on_hold: Callable[[], None],
                 button_factory=None):
        if button_factory is None:
            from gpiozero import Button

            def button_factory(pin, hold_time):
                return Button(pin, pull_up=None, active_state=True, hold_time=hold_time, bounce_time=0.05)

        self.held = False
        self.button = button_factory(settings.pin, settings.hold_seconds)
        self.button.when_pressed = self._pressed
        self.button.when_held = self._held
        self.button.when_released = self._released
        self.on_tap, self.on_hold = on_tap, on_hold

    def _pressed(self) -> None:
        self.held = False

    def _held(self) -> None:
        self.held = True
        self.on_hold()

    def _released(self) -> None:
        if not self.held:
            self.on_tap()

    def close(self) -> None:
        self.button.close()


# --- all together -------------------------------------------------------------------------


class Body:
    """The parts that are switched on and started. Each one is None if off or failed."""

    def __init__(self, motors: PanTilt | None = None, ring: LightRing | None = None,
                 speaker: Speaker | None = None, touch: TouchPad | None = None, ring_settings=None):
        self.motors, self.ring, self.speaker, self.touch = motors, ring, speaker, touch
        self.ring_settings = ring_settings or LightRingSettings()
        self.flash: tuple[str, float] | None = None
        self.failed: dict[str, str] = {}

    @property
    def any(self) -> bool:
        return any(p is not None for p in (self.motors, self.ring, self.speaker, self.touch))

    @property
    def moving(self) -> bool:
        return self.motors is not None and self.motors.moving

    def moment(self, kind: str, now: float, seconds: float = 1.5) -> None:
        """Something worth a light and a chirp: lock, would_lock, unlock, refused, wave,
        smile, break, pause, hello."""
        if kind != "hello" and kind != "pause":
            self.flash = (kind, now + seconds)
        if self.speaker is not None:
            self.speaker.play(kind)

    def update(self, now: float, state: State | None, person: Person | None, paused: bool,
               countdown: float | None = None) -> None:
        if self.motors is not None:
            try:
                self.motors.update(now, state, person, paused)
            except OSError as e:
                self._fail("motors", e)
        if self.ring is not None:
            colors = ring_colors(self.ring_settings.count, now, state, paused, self.flash, countdown,
                                 self.ring_settings.off_when_away)
            try:
                self.ring.show(colors)
            except OSError as e:
                self._fail("ring", e)

    def _fail(self, part: str, error: Exception) -> None:
        log.warning("Version 3 %s stopped: %s", part, error)
        self.failed[part] = str(error)
        setattr(self, part, None)

    def close(self) -> None:
        for part, close in (("motors", lambda m: m.home()), ("ring", lambda r: r.close()),
                            ("touch", lambda t: t.close())):
            thing = getattr(self, part)
            if thing is not None:
                try:
                    close(thing)
                except Exception as e:  # shutting down: note it and carry on
                    log.debug("Closing %s: %s", part, e)


def build(settings: Settings, on_tap: Callable[[], None], on_hold: Callable[[], None],
          pwm_root: str = PWM_ROOT) -> Body:
    """Starts each switched-on part. One that can't start is noted and left off."""
    body = Body(ring_settings=settings.light_ring)
    m = settings.motors
    if m.enabled:
        try:
            chip = find_pwm_chip(pwm_root, m.pwm_chip)
            if chip is None:
                raise OSError("no two-channel PWM chip; run setup/enable-v3-hardware.sh and restart")
            servos = (PwmServo(chip, m.pan_channel, m, m.pan_direction),
                      PwmServo(chip, m.tilt_channel, m, m.tilt_direction))
            body.motors = PanTilt(m, settings.presence.min_keypoint_score, servos)
        except OSError as e:
            body.failed["motors"] = str(e)
    if settings.light_ring.enabled:
        try:
            body.ring = LightRing(settings.light_ring)
        except OSError as e:
            body.failed["ring"] = str(e)
    if settings.speaker.enabled:
        body.speaker = Speaker(settings.speaker)
    if settings.touch.enabled:
        try:
            body.touch = TouchPad(settings.touch, on_tap, on_hold)
        except Exception as e:  # gpiozero raises its own errors for a busy or missing pin
            body.failed["touch"] = str(e)
    for part, why in body.failed.items():
        log.warning("Version 3 %s is off: %s", part, why)
    return body


# --- desk-body: try each part -------------------------------------------------------------


def try_parts(settings: Settings, say=print, ask=input, sleep=time.sleep, pwm_root: str = PWM_ROOT,
              ring_opener=None, runner=subprocess.run, button_factory=None) -> int:
    """Tries every version 3 part, whether or not it's switched on yet, and says what to
    set. Uses no camera and changes no settings."""
    say("DESK BODY: tries the version 3 motors, light ring, speaker and touch pad.\n")
    results: list[tuple[str, str]] = []
    m = settings.motors

    chip = find_pwm_chip(pwm_root, m.pwm_chip)
    if chip is None:
        results.append(("Motors", "NOT FOUND: run sudo /opt/desk-presence/setup/enable-v3-hardware.sh and restart"))
    else:
        try:
            pan = PwmServo(chip, m.pan_channel, m, m.pan_direction)
            tilt = PwmServo(chip, m.tilt_channel, m, m.tilt_direction)
            say("Turning the head: home, then to its left, then to its right, then home.")
            for angle in (m.pan_home, max(m.pan_min, -30.0), min(m.pan_max, 30.0), m.pan_home):
                pan.move(angle)
                tilt.move(m.tilt_home)
                sleep(0.8)
            say("Tilting: up, then home.")
            tilt.move(min(m.tilt_max, m.tilt_home + 15.0))
            sleep(0.8)
            tilt.move(m.tilt_home)
            sleep(0.8)
            pan.release()
            tilt.release()
            answer = ask("Did it turn to its own left first, then right, and tilt up? [y/n] ").strip().lower()
            if answer.startswith("y"):
                results.append(("Motors", "OK: set enabled = true under [motors]"))
            else:
                results.append(("Motors", "CHECK: if a servo turned the wrong way, set pan_direction or "
                                          "tilt_direction = -1 under [motors]; if one didn't move, check its wires"))
        except OSError as e:
            results.append(("Motors", f"PROBLEM: {e}"))

    try:
        ring = LightRing(settings.light_ring, opener=ring_opener)
        n = settings.light_ring.count
        say("Lighting the ring: red, green, blue, then a light running round.")
        for color in (RED, GREEN, BLUE):
            ring.show([color] * n)
            sleep(0.7)
        for i in range(n * 2):
            ring.show([WHITE if j == i % n else OFF for j in range(n)])
            sleep(0.05)
        ring.close()
        answer = ask("Did the ring show red, green, then blue? [y/n] ").strip().lower()
        results.append(("Light ring", "OK: set enabled = true under [light_ring]" if answer.startswith("y") else
                        "CHECK: wrong colours mean a different LED type; nothing lit means check the "
                        "level shifter, 5 V and the data wire on pin 19"))
    except OSError as e:
        results.append(("Light ring", f"NOT FOUND ({e}): run enable-v3-hardware.sh and restart"))

    speaker = Speaker(settings.speaker, runner=runner)
    say("Playing a chirp.")
    speaker.play("hello")
    sleep(0.6)
    answer = ask("Did you hear a chirp? [y/n] ").strip().lower()
    results.append(("Speaker", "OK: set enabled = true under [speaker]" if answer.startswith("y") else
                    "CHECK: run enable-v3-hardware.sh and restart; then aplay -l should list the sound card"))

    try:
        touched = threading.Event()
        pad = TouchPad(settings.touch, on_tap=touched.set, on_hold=touched.set, button_factory=button_factory)
        say(f"Touch the pad now (GPIO{settings.touch.pin}); waiting 10 seconds...")
        ok = touched.wait(10)
        pad.close()
        results.append(("Touch pad", "OK: set enabled = true under [touch]" if ok else
                        "NOTHING: check the pad's wires (signal to pin 11, 3.3 V, ground)"))
    except Exception as e:  # gpiozero's own errors for a missing or busy pin
        results.append(("Touch pad", f"PROBLEM: {e}"))

    say("\nSUMMARY")
    for name, text in results:
        say(f"  {name:11} {text}")
    say("\nThen: sudo systemctl restart desk-presence")
    return 0
