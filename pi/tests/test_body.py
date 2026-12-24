"""The version 3 body: motors, light ring, speaker and touch pad, all off by default."""

from __future__ import annotations

import io
import threading
import wave

import pytest

from desk_presence import body, config
from desk_presence.config import LightRingSettings, MotorSettings, Settings, SpeakerSettings, TouchSettings
from desk_presence.presence import State
from helpers import person

SEATED, AWAY = State.SEATED, State.AWAY


def fake_pwm(tmp_path, channels=2):
    chip = tmp_path / "pwmchip0"
    chip.mkdir()
    (chip / "npwm").write_text(str(channels))
    for i in range(channels):  # as if already exported
        d = chip / f"pwm{i}"
        d.mkdir()
        for name in ("period", "duty_cycle", "enable"):
            (d / name).write_text("0")
    return chip


def read(chip, channel, name):
    return int((chip / f"pwm{channel}" / name).read_text())


class FakeServo:
    def __init__(self):
        self.angles, self.released = [], 0

    def move(self, degrees):
        self.angles.append(round(degrees, 2))

    def release(self):
        self.released += 1


# --- settings -------------------------------------------------------------------------------

def test_every_part_is_off_by_default_and_old_settings_files_still_load(tmp_path):
    s = config.load(None)
    assert not (s.motors.enabled or s.light_ring.enabled or s.touch.enabled or s.speaker.enabled)
    assert not s.motors.follow_tilt  # tilting after you would hide standing up
    built = body.build(s, on_tap=lambda: None, on_hold=lambda: None, pwm_root=str(tmp_path))
    assert not built.any and not built.failed


def test_settings_reject_nonsense(tmp_path):
    bad = tmp_path / "bad.toml"
    for text in ('[motors]\npan_direction = 2', '[motors]\npan_min = 10.0\npan_max = 5.0',
                 '[motors]\npan_channel = 1\ntilt_channel = 1', '[light_ring]\nbrightness = 1.5',
                 '[touch]\npin = 40', '[speaker]\nvolume = 2.0'):
        bad.write_text(text)
        with pytest.raises(ValueError):
            config.load(bad)


# --- motors ---------------------------------------------------------------------------------

def test_servo_pulses_span_the_settings_and_follow_direction(tmp_path):
    chip = fake_pwm(tmp_path)
    m = MotorSettings()
    servo = body.PwmServo(chip, 0, m, direction=1)
    assert read(chip, 0, "period") == 20_000_000
    servo.move(0)
    assert read(chip, 0, "duty_cycle") == 1_500_000 and read(chip, 0, "enable") == 1
    servo.move(90)
    assert read(chip, 0, "duty_cycle") == 2_500_000
    flipped = body.PwmServo(chip, 1, m, direction=-1)
    flipped.move(90)
    assert read(chip, 1, "duty_cycle") == 500_000
    servo.release()
    assert read(chip, 0, "enable") == 0


def test_the_two_channel_pwm_chip_is_found(tmp_path):
    assert body.find_pwm_chip(str(tmp_path)) is None
    chip = fake_pwm(tmp_path)
    assert body.find_pwm_chip(str(tmp_path)) == chip
    assert body.find_pwm_chip(str(tmp_path), wanted=3) is None


def pan_tilt(**kw):
    servos = (FakeServo(), FakeServo())
    return body.PanTilt(MotorSettings(enabled=True, **kw), 0.3, servos), servos


def test_head_turns_calmly_towards_you_and_stops_in_the_middle():
    pt, (pan, _) = pan_tilt()
    you = person(x=0.8)  # right of the middle: 0.3 x 66 degrees = 19.8 degrees to turn
    t = 0.0
    for _ in range(4):  # the first picture only starts the clock
        t += 0.1
        pt.update(t, SEATED, you, paused=False)
    # Aimed once (the pictures lag the motors), not again on the way.
    assert pt.target[0] == pytest.approx(19.8)
    assert pan.angles[-1] == pytest.approx(7.2)  # easing in: 12, 24, 36 degrees a second
    t += 0.1
    pt.update(t, SEATED, person(x=0.55), paused=False)  # inside the deadband now: hold the target
    for _ in range(10):
        t += 0.1
        pt.update(t, SEATED, person(x=0.5), paused=False)
    assert pt.pan == pytest.approx(19.8)


def test_every_move_eases_in_and_out_and_a_quarter_turn_takes_long_enough():
    """The servo check: the servos only cope if a 90 degree turn takes 0.75 s or more and
    starts and stops gently."""
    for kw in ({}, {"max_speed": 120.0, "max_accel": 640.0}):  # the defaults, and the fastest allowed
        pt, (pan, _) = pan_tilt(pan_min=-90.0, pan_max=90.0, pan_home=-45.0, **kw)
        pt.target = (45.0, pt.tilt)
        t, speeds, last = 0.0, [], pt.pan
        while pt.pan != 45.0 and t < 10:
            pt._step(0.02)
            t += 0.02
            speeds.append((pt.pan - last) / 0.02)
            last = pt.pan
        assert t >= 0.75
        assert speeds[0] <= pt.s.max_accel * 0.02 + 1e-6  # no sudden start
        assert speeds[-1] < speeds[len(speeds) // 2] or len(speeds) < 3  # slowing at the end
        assert max(speeds) <= pt.s.max_speed + 1e-6
        assert all(abs(b - a) <= pt.s.max_accel * 0.02 + 1e-6 for a, b in zip(speeds, speeds[1:-1]))


@pytest.mark.parametrize("text", ["[motors]\nmax_speed = 200.0\n", "[motors]\nmax_accel = 1000.0\n"])
def test_settings_cannot_make_the_servos_move_too_fast(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text)
    with pytest.raises(ValueError):
        config.load(path)


def test_going_home_glides_and_then_lets_go():
    pt, (pan, tilt) = pan_tilt()
    pt.pan, pt.target = 40.0, (40.0, pt.tilt)
    pan.angles.clear()  # forget the start-up position
    pt.home(sleep=lambda s: None)
    assert pt.pan == MotorSettings().pan_home
    steps = [b - a for a, b in zip([40.0] + pan.angles, pan.angles)]
    assert len(steps) > 20 and max(abs(x) for x in steps) < 2.0  # many small steps, no jump
    assert pan.released and tilt.released


def test_head_never_passes_its_limits_and_does_not_tilt_unless_asked():
    pt, _ = pan_tilt(pan_max=40.0)
    t = 0.0
    for _ in range(40):
        t += 0.1
        pt.update(t, SEATED, person(x=0.99, shoulder_y=0.95), paused=False)
    assert pt.target[0] <= 40.0
    assert pt.tilt == MotorSettings().tilt_home


def test_tilt_follows_when_switched_on():
    pt, _ = pan_tilt(follow_tilt=True)
    pt.update(0.1, SEATED, person(shoulder_y=0.4), paused=False)  # head at 0.2: above the middle
    assert pt.target[1] > MotorSettings().tilt_home


def test_paused_or_away_holds_still_then_goes_home_and_lets_go():
    pt, (pan, tilt) = pan_tilt(home_after_seconds=5.0)
    pt.pan = 30.0
    pt.target = (30.0, pt.target[1])
    pt.last_seen = 0.0
    pt.update(1.0, SEATED, person(x=0.9), paused=True)
    assert pt.target[0] == 30.0  # paused: no following
    pt.update(2.0, AWAY, None, paused=False)
    assert pt.target[0] == 30.0  # not gone long enough
    t = 5.0
    while t < 8.0:
        pt.update(t, AWAY, None, paused=False)
        t += 0.1
    assert pt.pan == 0.0
    assert pan.released and tilt.released  # still for a moment: no buzzing


def test_motion_waves_are_ignored_while_the_head_turns():
    pt, _ = pan_tilt()
    b = body.Body(motors=pt)
    b.update(0.1, SEATED, person(x=0.9), paused=False)
    b.update(0.2, SEATED, person(x=0.9), paused=False)
    assert b.moving


# --- light ring -----------------------------------------------------------------------------

def test_ring_bytes_follow_the_ws2812_timing():
    data = body.ws2812_bytes([(255, 0, 0)])  # green 0, red 255, blue 0
    bits = "".join(f"{b:08b}" for b in data[:9])
    zero, one = "100", "110"
    assert bits == zero * 8 + one * 8 + zero * 8
    assert data[9:] == body.RESET_BYTES


def test_ring_shows_state_moments_and_the_lock_countdown():
    n = 16
    assert body.ring_colors(n, 0.0, AWAY, False, None, None) == [body.OFF] * n
    seated = body.ring_colors(n, 0.0, SEATED, False, None, None)
    assert seated[0] != body.OFF and len(set(seated)) == 1
    half = body.ring_colors(n, 0.0, SEATED, False, None, 0.5)
    assert half[:8] == [body.RED] * 8 and half[8:] == [body.OFF] * 8
    assert body.ring_colors(n, 1.0, SEATED, False, ("unlock", 2.0), None) == [body.GREEN] * n
    assert body.GREEN not in body.ring_colors(n, 3.0, SEATED, False, ("unlock", 2.0), None)


def test_ring_writes_only_changes_and_dims(tmp_path):
    out = tmp_path / "spi"
    out.write_bytes(b"")
    ring = body.LightRing(LightRingSettings(enabled=True, count=2, brightness=0.5),
                          opener=lambda dev: __import__("os").open(out, __import__("os").O_WRONLY | __import__("os").O_APPEND))
    ring.show([(200, 100, 0)] * 2)
    ring.show([(200, 100, 0)] * 2)
    assert out.read_bytes() == body.ws2812_bytes([(100, 50, 0)] * 2)
    ring.close()
    assert out.read_bytes().endswith(body.ws2812_bytes([body.OFF] * 2))


# --- speaker --------------------------------------------------------------------------------

def test_chirps_are_made_here_and_played_one_at_a_time():
    data = body.chirp_wav(body.CHIRPS["hello"], 0.4)
    with wave.open(io.BytesIO(data)) as w:
        assert w.getframerate() == body.RATE and w.getnchannels() == 1 and w.getnframes() > 0
    started, release = threading.Event(), threading.Event()
    calls = []

    def runner(cmd, input, **kw):
        calls.append(cmd)
        started.set()
        release.wait(2)

    sp = body.Speaker(SpeakerSettings(enabled=True), runner=runner)
    assert sp.play("hello")
    started.wait(2)
    assert not sp.play("wave")  # still playing: skipped, not queued
    release.set()
    assert not sp.play("no such chirp")
    assert calls[0][:2] == ["aplay", "-q"]


# --- touch pad ------------------------------------------------------------------------------

class FakeButton:
    def __init__(self, pin, hold_time):
        self.pin, self.hold_time = pin, hold_time
        self.closed = False

    def close(self):
        self.closed = True


def test_a_tap_and_a_hold_do_different_things():
    taps, holds = [], []
    pad = body.TouchPad(TouchSettings(enabled=True), on_tap=lambda: taps.append(1),
                        on_hold=lambda: holds.append(1), button_factory=FakeButton)
    b = pad.button
    assert b.pin == 17 and b.hold_time == 1.5
    b.when_pressed(); b.when_released()
    b.when_pressed(); b.when_held(); b.when_released()
    assert taps == [1] and holds == [1]


# --- all together ---------------------------------------------------------------------------

def test_a_part_that_fails_is_noted_and_the_rest_carry_on(tmp_path):
    s = Settings()
    s.motors.enabled = True
    s.motors.driver = "pwm"
    built = body.build(s, lambda: None, lambda: None, pwm_root=str(tmp_path))
    assert built.motors is None and "PWM" in built.failed["motors"]

    class Broken:
        moving = False

        def update(self, *a):
            raise OSError("servo wire off")

    b = body.Body(motors=Broken())
    b.update(0.0, SEATED, None, False)
    assert b.motors is None and b.failed == {"motors": "servo wire off"}


def test_desk_body_tries_each_part_and_says_what_to_switch_on(tmp_path):
    chip = fake_pwm(tmp_path)
    spi = tmp_path / "spi"
    spi.write_bytes(b"")
    import os

    said = []

    class Pressing(FakeButton):
        def __init__(self, pin, hold_time):
            super().__init__(pin, hold_time)

        def __setattr__(self, name, value):
            super().__setattr__(name, value)
            if name == "when_released":
                threading.Timer(0.01, value).start()  # someone touches the pad

    s = Settings()
    s.motors.driver = "pwm"
    s.light_ring.driver = "spi"
    s.light_ring.count = 16
    code = body.try_parts(
        s, say=said.append, ask=lambda q: "y", sleep=lambda s: None, pwm_root=str(tmp_path),
        ring_opener=lambda d: os.open(spi, os.O_WRONLY | os.O_APPEND), runner=lambda *a, **k: None,
        button_factory=Pressing, input_factory=lambda pin: FakeRadarPin([True, False]),
    )
    text = "\n".join(said)
    assert code == 0
    for part in ("Motors", "Light ring", "Speaker", "Touch pad", "Radar"):
        assert f"{part:11} OK" in text
    assert read(chip, 0, "enable") == 0  # let go afterwards
    assert spi.read_bytes().endswith(body.ws2812_bytes([body.OFF] * 16))


def test_buddys_body_shows_the_practice_week_lock_countdown_and_unlock(tmp_path, monkeypatch):
    from virtual_desk import VirtualDesk

    desk = VirtualDesk(tmp_path, monkeypatch)
    moments, countdowns = [], []

    class Recording(body.Body):
        def moment(self, kind, now, seconds=1.5):
            moments.append(kind)

        def update(self, now, state, person, paused, countdown=None):
            countdowns.append(countdown)

    desk.app.body = Recording()
    desk.sit(3)
    desk.leave(8)
    desk.sit(6)
    assert moments == ["would_lock", "unlock"]
    shown = [c for c in countdowns if c is not None]
    assert shown and shown[0] < 0.5 and max(shown) <= 1.0
    assert desk.pc.keys_from_pi == []  # still practice: the body changes nothing there


def test_touched_sets_hello_and_today_card_and_does_not_deadlock_with_display_lock(tmp_path, monkeypatch):
    from desk_presence.config import HabitSettings
    from desk_presence.habits import HabitTracker
    from virtual_desk import VirtualDesk

    desk = VirtualDesk(tmp_path, monkeypatch)
    desk.app.habits = HabitTracker(HabitSettings(enabled=True, folder=str(tmp_path / "habits")))
    moments = []

    class Recording(body.Body):
        def moment(self, kind, now, seconds=1.5):
            moments.append(kind)

    desk.app.body = Recording()

    # Holding _display_lock while TouchPad's callback thread calls touched() must never deadlock.
    finished = threading.Event()
    errors = []

    def call_touched():
        try:
            desk.app.touched()
        except Exception as e:  # pragma: no cover - asserted empty below
            errors.append(e)
        finally:
            finished.set()

    with desk.app._display_lock:
        t = threading.Thread(target=call_touched)
        t.start()
        assert finished.wait(2.0), "touched() deadlocked while _display_lock was held"
        t.join(timeout=2.0)

    assert not errors
    assert desk.app._display_action[0] == "HELLO"
    assert desk.app._card[0] is not None and desk.app._card[0].title == "TODAY"
    assert moments == ["hello"]


def test_touched_is_thread_safe_under_concurrent_display_reports(tmp_path, monkeypatch):
    from desk_presence.config import HabitSettings
    from desk_presence.display import RESULT_SECONDS
    from desk_presence.habits import HabitTracker
    from desk_presence.presence import Observation
    from helpers import frame
    from virtual_desk import VirtualDesk

    desk = VirtualDesk(tmp_path, monkeypatch)
    desk.app.habits = HabitTracker(HabitSettings(enabled=True, folder=str(tmp_path / "habits")))

    class FakeDisplay:
        def __init__(self):
            self.snapshots = []

        def publish(self, snapshot):
            self.snapshots.append(snapshot)

    display = FakeDisplay()
    desk.app.display = display
    errors = []
    stop = threading.Event()
    reported = threading.Event()

    def tap_loop():
        try:
            reported.wait(timeout=2.0)
            for _ in range(150):
                desk.app.touched()
                desk.app.show_card("TODAY", desk.app.clock() + RESULT_SECONDS)
        except Exception as e:  # pragma: no cover
            errors.append(e)

    def display_loop():
        try:
            obs = Observation(time=0.0, state=SEATED)
            f = frame(0.0, [person()])
            while not stop.is_set():
                desk.app.report_display(f, obs, paused=False)
                reported.set()
        except Exception as e:  # pragma: no cover
            errors.append(e)

    taps = [threading.Thread(target=tap_loop), threading.Thread(target=tap_loop)]
    disp = threading.Thread(target=display_loop)
    disp.start()
    for t in taps:
        t.start()
    for t in taps:
        t.join(timeout=5.0)
        assert not t.is_alive()
    stop.set()
    disp.join(timeout=5.0)
    assert not disp.is_alive()

    assert not errors
    assert desk.app._display_action[0] == "HELLO"
    assert desk.app._card[0] is not None and desk.app._card[0].title == "TODAY"
    assert display.snapshots


# --- the final build: servo board, NeoDriver ring, radar ---------------------------------


class FakeBus:
    """Records every write to each address on a pretend /dev/i2c-1."""

    def __init__(self, missing=()):
        self.writes: dict[int, list[bytes]] = {}
        self.missing = set(missing)

    def opener(self, path, address):
        assert path == "/dev/i2c-1"
        if address in self.missing:
            raise OSError(121, "Remote I/O error")
        self.writes.setdefault(address, [])
        return address  # the "file" is just the address

    def install(self, monkeypatch):
        monkeypatch.setattr(body.os, "write", lambda fd, data: self.writes[fd].append(bytes(data)) or len(data))
        monkeypatch.setattr(body.os, "close", lambda fd: None)


class FakeRadarPin:
    def __init__(self, values):
        self.values = list(values)
        self.closed = False

    @property
    def value(self):
        return self.values.pop(0) if len(self.values) > 1 else self.values[0]

    def close(self):
        self.closed = True


def test_the_final_build_is_the_default_wiring():
    s = Settings()
    assert (s.motors.driver, s.motors.i2c_address, s.motors.pan_channel, s.motors.tilt_channel) == ("pca9685", 0x40, 0, 1)
    # First build: a 16-light WS2812B ring with its data wire straight on pin 19 (GPIO10).
    assert (s.light_ring.driver, s.light_ring.device, s.light_ring.count) == ("spi", "/dev/spidev0.0", 16)
    assert (s.radar.enabled, s.radar.pin) == (False, 27)
    assert not (s.motors.enabled or s.light_ring.enabled or s.radar.enabled)


def test_servo_board_runs_at_50_hz_and_maps_degrees_to_pulses(monkeypatch):
    bus = FakeBus()
    bus.install(monkeypatch)
    m = MotorSettings()
    pan, tilt = body.make_servos(m, i2c_device=body.I2CDevice(1, 0x40, opener=bus.opener), sleep=lambda s: None)
    w = bus.writes[0x40]
    assert w[:2] == [bytes([0x00, 0x10]), bytes([0xFE, 121])]  # asleep, then 50 a second
    assert w[-1] == bytes([0x00, 0xA0])
    board = pan.board
    assert abs(board.period_us - 20_000) < 100
    pan.move(0.0)  # 1500 microseconds on channel 0
    on_off = bus.writes[0x40][-1]
    assert on_off[0] == 0x06
    assert abs((on_off[3] | on_off[4] << 8) * board.period_us / 4096 - 1500) < 6
    tilt.move(90.0)  # 2500 on channel 1
    reg = bus.writes[0x40][-1]
    assert reg[0] == 0x0A and abs((reg[3] | reg[4] << 8) * board.period_us / 4096 - 2500) < 6
    tilt.release()
    assert bus.writes[0x40][-1] == bytes([0x0A, 0, 0, 0, 0x10])  # fully off: no buzzing


def test_neodriver_ring_sends_green_red_blue_in_chunks_at_most_half_bright(monkeypatch):
    bus = FakeBus()
    bus.install(monkeypatch)
    r = LightRingSettings(driver="neodriver", count=20, brightness=1.0)  # asks for full: gets half
    ring = body.NeoDriverRing(r, device=body.I2CDevice(1, 0x60, opener=bus.opener), sleep=lambda s: None)
    setup = bus.writes[0x60]
    assert setup[0] == bytes([0x00, 0x7F, 0xFF])
    assert bytes([0x0E, 0x03, 0, 60]) in setup  # 20 lights x 3 colours
    assert bytes([0x0E, 0x01, 15]) in setup
    bus.writes[0x60].clear()
    ring.show([(200, 100, 50)] * 20)
    w = bus.writes[0x60]
    assert w[-1] == bytes([0x0E, 0x05])
    data = b"".join(x[4:] for x in w[:-1])
    assert all(len(x) <= 32 for x in w)
    assert data == bytes([50, 100, 25]) * 20  # green, red, blue at half
    assert [x[2] << 8 | x[3] for x in w[:-1]] == [0, 28, 56]
    ring.show([(200, 100, 50)] * 20)
    assert len(bus.writes[0x60]) == len(w)  # nothing new to send


def test_a_missing_board_leaves_that_part_off_and_the_radar_on(monkeypatch):
    bus = FakeBus(missing={0x40, 0x60})
    bus.install(monkeypatch)
    s = Settings()
    s.motors.enabled = s.light_ring.enabled = s.radar.enabled = True
    s.light_ring.driver = "neodriver"
    pin = FakeRadarPin([True])
    built = body.build(s, lambda: None, lambda: None, i2c_opener=bus.opener, input_factory=lambda p: pin)
    assert built.motors is None and built.ring is None
    assert set(built.failed) == {"motors", "ring"}
    assert built.any and built.radar_present() is True
    built.close()
    assert pin.closed


@pytest.mark.parametrize("text", [
    "[radar]\npin = 17\n",  # the touch pad's pin
    '[motors]\ndriver = "gpio"\n',
    "[motors]\npan_channel = 16\n",
    '[light_ring]\ndriver = "usb"\n',
])
def test_body_settings_are_checked(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text)
    with pytest.raises(ValueError):
        config.load(path)


def test_the_radar_only_watches_each_lock_and_never_stops_one(tmp_path, monkeypatch):
    from virtual_desk import VirtualDesk

    desk = VirtualDesk(tmp_path, monkeypatch)
    desk.app.body = body.Body(radar=body.Radar(Settings().radar, input_factory=lambda p: FakeRadarPin([True])))
    desk.sit(3)
    desk.leave(8)  # the camera sees nobody; the radar still senses someone
    locks = [e for e in desk.events() if e["event"] == "would_lock"]
    assert locks and locks[0]["radar_present"] is True


def test_desk_body_ring_tries_only_the_ring_including_white_at_half_brightness(tmp_path):
    import os

    spi = tmp_path / "spi"
    spi.write_bytes(b"")
    said, asked = [], []
    code = body.try_parts(
        Settings(), say=said.append, ask=lambda q: asked.append(q) or "y", sleep=lambda s: None,
        ring_opener=lambda d: os.open(spi, os.O_WRONLY | os.O_APPEND), only="ring",
    )
    text = "\n".join(said)
    assert code == 0 and "Light ring  OK" in text
    assert "Motors" not in text and "Speaker" not in text  # only the ring
    sent = spi.read_bytes()
    assert body.ws2812_bytes([(128, 110, 90)] * 16) in sent  # white at the 0.5 cap
    assert sent.endswith(body.ws2812_bytes([body.OFF] * 16))  # dark afterwards
    assert len(asked) == 2  # colours, then steadiness


def test_a_flickering_ring_gets_the_wiring_tips(tmp_path):
    import os

    spi = tmp_path / "spi"
    spi.write_bytes(b"")
    answers = iter(["y", "n"])  # right colours, but it flickered
    name, text = body.try_ring(Settings().light_ring, say=lambda s: None, ask=lambda q: next(answers),
                               sleep=lambda s: None, ring_opener=lambda d: os.open(spi, os.O_WRONLY | os.O_APPEND))
    assert name == "Light ring" and "level shifter" in text and "330 ohm" in text
