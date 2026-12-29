"""The version 3 body: pan and tilt motors, the light ring, the touch pad, the speaker
and the radar presence sensor.

The final build puts the motors and the ring on the two-wire bus (I2C bus 1, Pi pins 3
and 5): a PCA9685 servo board at 0x40 (pan on channel 0, tilt on channel 1) and an
Adafruit NeoDriver at 0x60 driving a 20-light WS2813 ring, capped at half brightness.
The speaker is on a USB sound card, the touch pad on GPIO17, and the radar's presence
output on GPIO27. The older wiring (servos on GPIO12/13, ring over SPI) still works with
driver = "pwm" and driver = "spi".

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

from .config import (
    LightRingSettings,
    MotorSettings,
    RadarSettings,
    Settings,
    SpeakerSettings,
    TouchSettings,
)
from .pose import LEFT_EAR, LEFT_EYE, LEFT_SHOULDER, NOSE, RIGHT_EAR, RIGHT_EYE, RIGHT_SHOULDER, Person
from .presence import State

log = logging.getLogger(__name__)

PWM_ROOT = "/sys/class/pwm"
SERVO_PERIOD_NS = 20_000_000  # 50 pulses a second
# Close enough to where the head was aimed to aim again.
ARRIVED_DEGREES = 1.0


# --- the two-wire bus -----------------------------------------------------------------

I2C_SLAVE = 0x0703  # Linux ioctl: talk to this address on the bus


class I2CDevice:
    """One chip on the two-wire bus, through /dev/i2c-N (no extra libraries)."""

    def __init__(self, bus: int, address: int, opener: Callable[[str], int] | None = None):
        self.address = address
        self.path = f"/dev/i2c-{bus}"
        self.fd = (opener or self._open)(self.path, address)

    @staticmethod
    def _open(path: str, address: int) -> int:
        import fcntl

        fd = os.open(path, os.O_RDWR)
        try:
            fcntl.ioctl(fd, I2C_SLAVE, address)
        except OSError:
            os.close(fd)
            raise
        return fd

    def write(self, data: bytes) -> None:
        if os.write(self.fd, bytes(data)) != len(data):
            raise OSError(f"short write to the chip at 0x{self.address:02x}")

    def read(self, n: int) -> bytes:
        return os.read(self.fd, n)

    def close(self) -> None:
        os.close(self.fd)


# --- motors ---------------------------------------------------------------------------

PCA9685_CLOCK_HZ = 25_000_000
PCA9685_MODE1 = 0x00
PCA9685_PRESCALE = 0xFE
PCA9685_LED0 = 0x06  # four registers a channel: on low, on high, off low, off high
SERVO_HZ = 50


class Pca9685:
    """The PCA9685 servo board: 16 channels of 50 pulses a second."""

    def __init__(self, device: I2CDevice, sleep=time.sleep):
        self.dev = device
        prescale = round(PCA9685_CLOCK_HZ / (4096 * SERVO_HZ)) - 1  # 121
        # The rate can only be set while the chip sleeps.
        self.dev.write(bytes([PCA9685_MODE1, 0x10]))
        self.dev.write(bytes([PCA9685_PRESCALE, prescale]))
        self.dev.write(bytes([PCA9685_MODE1, 0x20]))  # awake, registers step on by themselves
        sleep(0.005)  # the oscillator needs 500 microseconds
        self.dev.write(bytes([PCA9685_MODE1, 0xA0]))  # restart the outputs
        self.period_us = 1_000_000 * (prescale + 1) * 4096 / PCA9685_CLOCK_HZ

    def pulse(self, channel: int, us: float) -> None:
        off = max(0, min(4095, round(us * 4096 / self.period_us)))
        self.dev.write(bytes([PCA9685_LED0 + 4 * channel, 0, 0, off & 0xFF, off >> 8]))

    def release(self, channel: int) -> None:
        self.dev.write(bytes([PCA9685_LED0 + 4 * channel, 0, 0, 0, 0x10]))  # fully off

    def close(self) -> None:
        self.dev.close()


class BoardServo:
    """One hobby servo on a channel of the PCA9685 board. Same moves as PwmServo."""

    def __init__(self, board: Pca9685, channel: int, settings: MotorSettings, direction: int):
        self.board, self.channel, self.s, self.direction = board, channel, settings, direction
        self.enabled = False

    def pulse_us(self, degrees: float) -> float:
        lo, hi = self.s.min_pulse_us, self.s.max_pulse_us
        share = (max(-90.0, min(90.0, degrees * self.direction)) + 90.0) / 180.0
        return lo + share * (hi - lo)

    def move(self, degrees: float) -> None:
        self.board.pulse(self.channel, self.pulse_us(degrees))
        self.enabled = True

    def release(self) -> None:
        if self.enabled:
            self.board.release(self.channel)
            self.enabled = False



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


# After you've stood up or been away, you have to sit this long before the head turns to you.
SETTLE_SECONDS = 3.0
# Someone whose shoulders look narrower than this share of yours at the desk is across the
# room. Standing over there, their shoulders are as high in the picture as yours when you
# sit, so the height alone can't tell the two apart.
NEAR_SHARE = 0.6


def shoulder_width(person: Person, min_score: float) -> float | None:
    """How wide your shoulders look, also when one is past the edge of the picture."""
    seen = [person.keypoints[i][0] for i in (LEFT_SHOULDER, RIGHT_SHOULDER) if person.visible(i, min_score)]
    if len(seen) == 2:
        return abs(seen[0] - seen[1])
    head = head_point(person, min_score)
    return 2 * abs(seen[0] - head[0]) if seen and head is not None else None


class SeatWatch:
    """Whether the person in view is the one sitting at the desk, and so may be followed.

    Turning after someone who got up would keep them in the picture, and the PC locks only
    when you leave the picture. So the head holds still from the moment you stand until
    you've sat at your desk again for a moment."""

    def __init__(self, min_score: float, forget_after: float):
        self.min_score = min_score
        self.forget_after = forget_after  # an empty desk this long could be anyone's next
        self.width: float | None = None  # how wide your shoulders look at the desk
        self.got_up = False
        self.seated_since: float | None = None
        self.away_since: float | None = None

    def update(self, now: float, state: State | None, person: Person | None) -> bool:
        if state is State.AWAY:
            if self.away_since is None:
                self.away_since = now
            elif now - self.away_since >= self.forget_after:
                self.width = None
        else:
            self.away_since = None
        if state is not State.SEATED or person is None:
            self.got_up, self.seated_since = True, None
            return False
        if self.seated_since is None:
            self.seated_since = now
        if self.got_up and now - self.seated_since < SETTLE_SECONDS:
            return False
        width = shoulder_width(person, self.min_score)
        if width is None or (self.width is not None and width < NEAR_SHARE * self.width):
            return False
        self.got_up = False
        self.width = width if self.width is None else 0.98 * self.width + 0.02 * width
        return True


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
        self.speed = (0.0, 0.0)  # degrees a second, pan and tilt
        self.last_time: float | None = None
        self.last_seen: float | None = None
        self.still_since: float | None = None
        self.moved = False
        self.seat = SeatWatch(min_score, settings.home_after_seconds)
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
        at_desk = self.seat.update(now, state, person)
        if state in (State.SEATED, State.STOOD_UP):
            self.last_seen = now
        if point is not None and at_desk and s.follow and not paused:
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
        self.moved = self._step(dt)
        if self.moved:
            self.still_since = None
            self._send()
        else:
            if self.still_since is None:
                self.still_since = now
            elif now - self.still_since >= s.release_after_seconds:
                self._release()

    def _ease(self, pos: float, speed: float, target: float, dt: float) -> tuple[float, float]:
        """One step of an eased move: speed up gently, cruise at max_speed, and slow down
        in time to stop on the target. The servos aren't strong enough for sudden starts."""
        s = self.s
        gap = target - pos
        if abs(gap) < 0.05 and abs(speed) <= s.max_accel * max(dt, 0.02):
            return target, 0.0
        wanted = math.copysign(min(s.max_speed, math.sqrt(2 * s.max_accel * abs(gap))), gap)
        change = s.max_accel * dt
        speed += max(-change, min(change, wanted - speed))
        new = pos + speed * dt
        if (target - new) * gap < 0:  # would pass the target: stop on it
            return target, 0.0
        return new, speed

    def _step(self, dt: float) -> bool:
        pan, pan_speed = self._ease(self.pan, self.speed[0], self.target[0], dt)
        tilt, tilt_speed = self._ease(self.tilt, self.speed[1], self.target[1], dt)
        moved = abs(pan - self.pan) > 0.01 or abs(tilt - self.tilt) > 0.01
        self.pan, self.tilt, self.speed = pan, tilt, (pan_speed, tilt_speed)
        return moved

    def move_to(self, pan: float, tilt: float, sleep=time.sleep, tick: float = 0.02,
                timeout: float = 5.0) -> None:
        """Glide to an angle and wait there (desk-body, and going home on stop)."""
        self.target = self._clamp(pan, tilt)
        waited = 0.0
        while waited < timeout:
            if self._step(tick):
                self._send()
            elif self.speed == (0.0, 0.0) and (self.pan, self.tilt) == self.target:
                break
            sleep(tick)
            waited += tick

    def _send(self) -> None:
        if self.servos is not None:
            pan_servo, tilt_servo = self.servos
            pan_servo.move(self.pan)
            tilt_servo.move(self.tilt)

    def _release(self) -> None:
        if self.servos is not None:
            for servo in self.servos:
                servo.release()

    def home(self, sleep=time.sleep) -> None:
        """Glide back to the rest position and let go (on stop)."""
        self.move_to(self.s.pan_home, self.s.tilt_home, sleep=sleep)
        self._release()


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


# The ring's power supply is sized for half brightness, whatever the settings say.
MAX_RING_BRIGHTNESS = 0.5


def ring_brightness(settings: LightRingSettings) -> float:
    return max(0.0, min(MAX_RING_BRIGHTNESS, settings.brightness))


class LightRing:
    """A WS2812 ring on GPIO10, sent over SPI (driver = "spi")."""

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
        data = ws2812_bytes(scaled(colors, ring_brightness(self.s)))
        if data != self.last:
            os.write(self.fd, data)
            self.last = data

    def close(self) -> None:
        try:
            self.show([OFF] * self.s.count)
        finally:
            os.close(self.fd)


# Adafruit seesaw (the NeoDriver's chip): the NeoPixel part and its commands.
SEESAW_STATUS = 0x00
SEESAW_SWRST = 0x7F
SEESAW_NEOPIXEL = 0x0E
NEO_PIN, NEO_SPEED, NEO_BUF_LENGTH, NEO_BUF, NEO_SHOW = 0x01, 0x02, 0x03, 0x04, 0x05
NEODRIVER_PIN = 15  # the NeoDriver's output terminal
NEO_CHUNK = 28  # colour bytes per write, inside the chip's 32-byte limit


class NeoDriverRing:
    """The ring on an Adafruit NeoDriver (driver = "neodriver"), on the two-wire bus.
    The WS2813 lights take green, red, blue, like the WS2812."""

    def __init__(self, settings: LightRingSettings, device: I2CDevice | None = None, sleep=time.sleep):
        self.s = settings
        self.dev = device or I2CDevice(settings.i2c_bus, settings.i2c_address)
        self.dev.write(bytes([SEESAW_STATUS, SEESAW_SWRST, 0xFF]))
        sleep(0.01)
        self.dev.write(bytes([SEESAW_NEOPIXEL, NEO_SPEED, 1]))  # 800 kHz
        length = 3 * settings.count
        self.dev.write(bytes([SEESAW_NEOPIXEL, NEO_BUF_LENGTH, length >> 8, length & 0xFF]))
        self.dev.write(bytes([SEESAW_NEOPIXEL, NEO_PIN, NEODRIVER_PIN]))
        self.last: bytes | None = None

    def show(self, colors: list[tuple[int, int, int]]) -> None:
        data = bytes(v for r, g, b in scaled(colors, ring_brightness(self.s)) for v in (g, r, b))
        if data == self.last:
            return
        for start in range(0, len(data), NEO_CHUNK):
            part = data[start:start + NEO_CHUNK]
            self.dev.write(bytes([SEESAW_NEOPIXEL, NEO_BUF, start >> 8, start & 0xFF]) + part)
        self.dev.write(bytes([SEESAW_NEOPIXEL, NEO_SHOW]))
        self.last = data

    def close(self) -> None:
        try:
            self.show([OFF] * self.s.count)
        finally:
            self.dev.close()


def make_ring(settings: LightRingSettings, opener=None, i2c_device=None, sleep=time.sleep):
    if settings.driver == "spi":
        return LightRing(settings, opener=opener)
    return NeoDriverRing(settings, device=i2c_device, sleep=sleep)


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


# --- radar ------------------------------------------------------------------------------


class Radar:
    """The LD2410C's presence output: high while it senses someone, moving or still."""

    def __init__(self, settings: RadarSettings, input_factory=None):
        if input_factory is None:
            from gpiozero import DigitalInputDevice

            def input_factory(pin):
                return DigitalInputDevice(pin, pull_up=None, active_state=True)

        self.input = input_factory(settings.pin)

    @property
    def present(self) -> bool:
        return bool(self.input.value)

    def close(self) -> None:
        self.input.close()


# --- all together -------------------------------------------------------------------------


class Body:
    """The parts that are switched on and started. Each one is None if off or failed."""

    def __init__(self, motors: PanTilt | None = None, ring=None,
                 speaker: Speaker | None = None, touch: TouchPad | None = None, ring_settings=None,
                 radar: Radar | None = None):
        self.motors, self.ring, self.speaker, self.touch = motors, ring, speaker, touch
        self.radar = radar
        self.ring_settings = ring_settings or LightRingSettings()
        self.flash: tuple[str, float] | None = None
        self.failed: dict[str, str] = {}

    @property
    def any(self) -> bool:
        return any(p is not None for p in (self.motors, self.ring, self.speaker, self.touch, self.radar))

    def radar_present(self) -> bool | None:
        """What the radar senses right now, or None without one."""
        if self.radar is None:
            return None
        try:
            return self.radar.present
        except Exception as e:  # gpiozero's own errors
            self._fail("radar", e)
            return None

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
                            ("touch", lambda t: t.close()), ("radar", lambda r: r.close())):
            thing = getattr(self, part)
            if thing is not None:
                try:
                    close(thing)
                except Exception as e:  # shutting down: note it and carry on
                    log.debug("Closing %s: %s", part, e)


def make_servos(m: MotorSettings, pwm_root: str = PWM_ROOT, i2c_device=None, sleep=time.sleep):
    """The pan and tilt servos for the chosen driver. Raises OSError if they aren't there."""
    if m.driver == "pwm":
        chip = find_pwm_chip(pwm_root, m.pwm_chip)
        if chip is None:
            raise OSError("no two-channel PWM chip; run setup/enable-v3-hardware.sh and restart")
        return (PwmServo(chip, m.pan_channel, m, m.pan_direction),
                PwmServo(chip, m.tilt_channel, m, m.tilt_direction))
    board = Pca9685(i2c_device or I2CDevice(m.i2c_bus, m.i2c_address), sleep=sleep)
    return (BoardServo(board, m.pan_channel, m, m.pan_direction),
            BoardServo(board, m.tilt_channel, m, m.tilt_direction))


def build(settings: Settings, on_tap: Callable[[], None], on_hold: Callable[[], None],
          pwm_root: str = PWM_ROOT, i2c_opener=None, input_factory=None) -> Body:
    """Starts each switched-on part. One that can't start is noted and left off."""
    body = Body(ring_settings=settings.light_ring)
    m, r = settings.motors, settings.light_ring

    def i2c(bus, address):
        return I2CDevice(bus, address, opener=i2c_opener) if i2c_opener else None

    if m.enabled:
        try:
            servos = make_servos(m, pwm_root, i2c_device=i2c(m.i2c_bus, m.i2c_address))
            body.motors = PanTilt(m, settings.presence.min_keypoint_score, servos)
        except OSError as e:
            body.failed["motors"] = str(e)
    if r.enabled:
        try:
            body.ring = make_ring(r, i2c_device=i2c(r.i2c_bus, r.i2c_address))
        except OSError as e:
            body.failed["ring"] = str(e)
    if settings.radar.enabled:
        try:
            body.radar = Radar(settings.radar, input_factory=input_factory)
        except Exception as e:  # gpiozero's own errors for a busy or missing pin
            body.failed["radar"] = str(e)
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


FLICKER_TIPS = (
    "flicker or random colours with the ring wired straight to pin 19 usually mean the 3.3 V "
    "data is too weak for the ring: keep the data wire short (under 10 cm), share ground "
    "between the ring supply and the Pi, add a 330 ohm resistor in the data wire, and if it "
    "still flickers add a 74AHCT125 level shifter (or one 1N4001 diode in the ring's 5 V, "
    "so the ring runs at about 4.3 V)"
)


def try_ring(r: LightRingSettings, say=print, ask=input, sleep=time.sleep, ring_opener=None,
             i2c_device=None) -> tuple[str, str]:
    """Lights the ring on its own so flicker or wrong colours show up before the robot is
    closed: red, green, blue, white at the brightest Buddy ever uses, then a running light."""
    try:
        ring = make_ring(r, opener=ring_opener, i2c_device=i2c_device, sleep=sleep)
    except OSError as e:
        where = "the NeoDriver (0x%02x)" % r.i2c_address if r.driver == "neodriver" else "SPI"
        return "Light ring", f"NOT FOUND ({e}): check {where}, run enable-v3-hardware.sh and restart"
    n = r.count
    try:
        say(f"Lighting the ring ({n} lights): red, green, blue, then white for 5 seconds, "
            "then a light running round. Watch for flicker or wrong colours.")
        for color in (RED, GREEN, BLUE):
            ring.show([color] * n)
            sleep(1.0)
        full = LightRingSettings(**{**r.__dict__, "brightness": MAX_RING_BRIGHTNESS})
        ring.s = full  # white at the brightest Buddy allows: the hardest test for the power
        ring.show([WHITE] * n)
        sleep(5.0)
        ring.s = r
        for i in range(n * 3):
            ring.show([WHITE if j == i % n else OFF for j in range(n)])
            sleep(0.05)
    finally:
        ring.close()
    colours = ask("Did the ring show red, green, then blue, in that order? [y/n] ").strip().lower()
    steady = ask("Was every light steady, with no flicker or stray colours? [y/n] ").strip().lower()
    if colours.startswith("y") and steady.startswith("y"):
        return "Light ring", "OK: set enabled = true under [light_ring]"
    if not colours.startswith("y"):
        return "Light ring", ("CHECK: red and green swapped means an RGB ring rather than WS2812B "
                              "(green, red, blue); nothing lit means check 5 V, ground shared with "
                              "the Pi, and the data wire on pin 19 into the ring's DIN (not DOUT)")
    return "Light ring", "CHECK: " + FLICKER_TIPS


def try_parts(settings: Settings, say=print, ask=input, sleep=time.sleep, pwm_root: str = PWM_ROOT,
              ring_opener=None, runner=subprocess.run, button_factory=None, i2c_opener=None,
              input_factory=None, only: str | None = None) -> int:
    """Tries every version 3 part, whether or not it's switched on yet, and says what to
    set. Uses no camera and changes no settings."""
    m, r = settings.motors, settings.light_ring

    def i2c(bus, address):
        return I2CDevice(bus, address, opener=i2c_opener) if i2c_opener else None

    if only == "ring":
        say("DESK BODY: tries the light ring on its own.\n")
        name, text = try_ring(r, say, ask, sleep, ring_opener, i2c(r.i2c_bus, r.i2c_address))
        say(f"\n  {name:11} {text}")
        return 0
    say("DESK BODY: tries the version 3 motors, light ring, speaker, touch pad and radar.\n")
    results: list[tuple[str, str]] = []

    try:
        pan, tilt = make_servos(m, pwm_root, i2c_device=i2c(m.i2c_bus, m.i2c_address), sleep=sleep)
    except OSError as e:
        where = ("the servo board (0x%02x on bus %d)" % (m.i2c_address, m.i2c_bus)
                 if m.driver == "pca9685" else "the PWM pins")
        results.append(("Motors", f"NOT FOUND ({e}): check {where}, then run "
                                  "sudo /opt/desk-presence/setup/enable-v3-hardware.sh and restart"))
    else:
        try:
            head = PanTilt(m, settings.presence.min_keypoint_score, (pan, tilt))
            say("Turning the head: home, then to its left, then to its right, then home.")
            for angle in (m.pan_home, max(m.pan_min, -30.0), min(m.pan_max, 30.0), m.pan_home):
                head.move_to(angle, m.tilt_home, sleep=sleep)
                sleep(0.3)
            say("Tilting: up, then home.")
            head.move_to(m.pan_home, min(m.tilt_max, m.tilt_home + 15.0), sleep=sleep)
            sleep(0.3)
            head.home(sleep=sleep)
            answer = ask("Did it turn to its own left first, then right, and tilt up? [y/n] ").strip().lower()
            if answer.startswith("y"):
                results.append(("Motors", "OK: set enabled = true under [motors]"))
            else:
                results.append(("Motors", "CHECK: if a servo turned the wrong way, set pan_direction or "
                                          "tilt_direction = -1 under [motors]; if one didn't move, check "
                                          "its plug (pan on channel 0, tilt on channel 1) and the servo power"))
        except OSError as e:
            results.append(("Motors", f"PROBLEM: {e}"))

    results.append(try_ring(r, say, ask, sleep, ring_opener, i2c(r.i2c_bus, r.i2c_address)))

    speaker = Speaker(settings.speaker, runner=runner)
    say("Playing a chirp.")
    speaker.play("hello")
    sleep(0.6)
    answer = ask("Did you hear a chirp? [y/n] ").strip().lower()
    results.append(("Speaker", "OK: set enabled = true under [speaker]" if answer.startswith("y") else
                    "CHECK: aplay -l should list the USB sound card; if it lists the Pi's own audio too, "
                    "run enable-v3-hardware.sh and restart"))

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

    try:
        radar = Radar(settings.radar, input_factory=input_factory)
        say(f"Radar (GPIO{settings.radar.pin}): stay in your seat for 5 seconds...")
        sleep(5)
        seated = radar.present
        say("Now step well away from the desk; checking again in 15 seconds...")
        sleep(15)
        away = radar.present
        radar.close()
        if seated and not away:
            results.append(("Radar", "OK: set enabled = true under [radar]"))
        elif seated and away:
            results.append(("Radar", "CHECK: it still sensed someone after you left. Its range may reach "
                                     "past the desk; it can be shortened with the maker's phone app"))
        else:
            results.append(("Radar", "NOTHING: check its wires (presence output to pin 13, 5 V, ground)"))
    except Exception as e:  # gpiozero's own errors for a missing or busy pin
        results.append(("Radar", f"PROBLEM: {e}"))

    say("\nSUMMARY")
    for name, text in results:
        say(f"  {name:11} {text}")
    say("\nThen: sudo systemctl restart desk-presence")
    return 0
