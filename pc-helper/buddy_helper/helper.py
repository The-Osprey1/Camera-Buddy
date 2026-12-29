"""Main Windows PC helper runtime controller talking to the Pi over USB serial."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path

from . import audio, win32
from .hooks import get_hook
from .protocol import (
    CAMERA,
    CRITICAL_SOUNDS,
    DAY_PATTERN,
    FROM_PI,
    MAX_LINE,
    NOTES,
    TO_PI,
    format_focus_start,
    format_vitals,
    parse_from_pi,
    valid_pin,
    validate_focus_command,
)
from .records import (
    SUMMARY_SHOWN_KEY,
    CameraLog,
    _read_habits_raw,
    _write_habits,
    aside,
    last_used,
    read_habits,
    read_summary_shown,
    span,
    summary_note,
)
from .ui import ScreenDimmer, ask_for_pin, show_note

log = logging.getLogger("desk_helper")

STATUS_EVERY = 2.0
VITALS_EVERY = 5.0
WRITE_TIMEOUT = 1.0
LONG_IDLE = 120.0
TIME_EVERY = 60.0
SUMMARY_AT = (17, 30)
SUMMARY_MIN_MINUTES = 30
DIM_MAX = 30.0
WRONG_BEFORE = 3.0
WRONG_AFTER = 5.0
WRONG_UNLOCK = 15.0
WRONG_BACK = 15.0
OWN_KEYS_GAP = 0.5
ASLEEP_GAP = 30.0
PIN_SNOOZE = 8 * 3600.0


class Helper:
    def __init__(
        self,
        port_name: str | None,
        stop: win32.StopSignal | None = None,
        clock=time.time,
        ask_pin=ask_for_pin,
        dimmer=None,
        history: Path | None = None,
        habits: Path | None = None,
        note=None,
        mono_clock=None,
        command_file: Path | None = None,
        call_monitor: win32.CallMonitor | None = None,
        vitals_sampler: win32.PcVitalsSampler | None = None,
    ):
        self.port_name = port_name
        self.stop = stop or win32.StopSignal()
        self.clock = clock
        self.mono_clock = (time.monotonic if clock is time.time else clock) if mono_clock is None else mono_clock
        self.port = None
        self.write_lock = threading.Lock()
        self.locked: bool | None = None
        self.locked_at = 0.0
        self.idle_from: float | None = None
        self.idle_from_mono: float | None = None
        self.ask_pin = ask_pin
        self.pin_box_open = False
        self.pin_snoozed_until = 0.0
        self.camera = CameraLog()
        self.camera_heard_mono: float | None = None
        self.camera_quiet_since: float | None = None
        self.awake_since = self.mono_clock()
        self.last_check: float | None = None
        self.pi_not_reading = False
        self.dimmer = dimmer if dimmer is not None else ScreenDimmer()
        self.dimmed_at: float | None = None
        self.history = history
        self.command_file = command_file
        self.call_monitor = call_monitor if call_monitor is not None else win32.CallMonitor()
        self.vitals_sampler = vitals_sampler if vitals_sampler is not None else win32.PcVitalsSampler()
        self.habits = habits
        self.note = note if note is not None else show_note
        self.summary_shown_for = read_summary_shown(habits) if habits is not None else ""
        self.last_lock_at: float | None = None
        self.readings: list[tuple[float, float]] = []
        self.pi_unlocked_at: float | None = None
        self.grading: dict | None = None

    @property
    def on_call(self) -> bool:
        return self.call_monitor.active

    def _write(self, line: str) -> None:
        with self.write_lock:
            if self.port is not None:
                self.port.write((line + "\n").encode("ascii"))

    def send(self, message: str) -> None:
        assert message in TO_PI
        self._write(message)

    def send_input(self, idle: float | None) -> None:
        if idle is None:
            return
        self._write(f"INPUT {min(int(idle), 999999)}")

    def send_vitals(self, vitals: tuple[int, int, int | None, int | None] | None) -> bool:
        if vitals is None:
            return False
        cpu, ram, gpu, temp = vitals
        self._write(format_vitals(cpu, ram, gpu, temp))
        return True

    def send_call(self, active: bool) -> None:
        self.send("CALL ON" if active else "CALL OFF")

    def send_focus_start(self, minutes: int | None = None) -> bool:
        command = format_focus_start(minutes)
        if command is None:
            return False
        self._write(command)
        return True

    def send_focus_stop(self) -> None:
        self.send("FOCUS STOP")

    def record(self, kind: str, **details) -> None:
        if self.history is None:
            return
        entry = {"at": round(self.clock(), 1), "kind": kind, **details}
        try:
            with open(self.history, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError as e:
            log.warning("Could not write the history: %s", e)

    def send_time(self) -> None:
        self._write("TIME " + time.strftime("%Y%m%d %H%M%S", time.localtime(self.clock())))

    def record_day(self, message: str) -> None:
        m = DAY_PATTERN.fullmatch(message)
        if m is None or self.habits is None:
            return
        day = f"{m[1][:4]}-{m[1][4:6]}-{m[1][6:]}"
        entry = {
            "desk_minutes": int(m[2]),
            "breaks": int(m[3]),
            "upright": None if m[4] == "-" else min(100, int(m[4])),
            "longest_minutes": int(m[5]),
        }
        raw = _read_habits_raw(self.habits)
        days = {
            k: v for k, v in raw.items()
            if isinstance(k, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", k) and isinstance(v, dict)
        }
        if days.get(day) == entry:
            return
        days[day] = entry
        shown = raw.get(SUMMARY_SHOWN_KEY, "")
        if not (isinstance(shown, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", shown)):
            shown = self.summary_shown_for
        _write_habits(self.habits, days, shown)

    def daily_summary(self, now: float) -> None:
        if self.habits is None or self.locked is not False:
            return
        local = time.localtime(now)
        today = time.strftime("%Y-%m-%d", local)
        if self.summary_shown_for == today or (local.tm_hour, local.tm_min) < SUMMARY_AT:
            return
        days = read_habits(self.habits)
        entry = days.get(today)
        if not entry or not isinstance(entry.get("desk_minutes"), int) or entry["desk_minutes"] < SUMMARY_MIN_MINUTES:
            return
        self.summary_shown_for = today
        _write_habits(self.habits, days, today)
        title, text = summary_note(entry)
        log.info("Today's summary: %s", text.replace("\n", " "))
        self.note(title, text)

    def dim(self) -> None:
        if self.locked is False and not self.dimmer.showing:
            self.dimmer.show()
            self.dimmed_at = self.mono_clock()

    def undim(self) -> None:
        if self.dimmer.showing:
            self.dimmer.hide()
        self.dimmed_at = None

    def send_pin(self, pin: str) -> None:
        if not valid_pin(pin):
            return
        self._write(f"PIN {pin}")

    def offer_pin_box(self) -> None:
        if self.pin_box_open or self.locked is not False or self.mono_clock() < self.pin_snoozed_until:
            return
        self.pin_box_open = True

        def run():
            try:
                pin = self.ask_pin()
                if pin is None:
                    self.pin_snoozed_until = self.mono_clock() + PIN_SNOOZE
                    log.info("PIN box: not now (it asks again in %s)", span(PIN_SNOOZE))
                    return
                try:
                    self.send_pin(pin)
                except Exception as e:
                    log.warning("Could not reach the Pi: %s", e)
                else:
                    log.info("Gave your PIN to the Pi")
            except Exception:
                log.exception("The PIN box didn't work")
                self.pin_snoozed_until = self.mono_clock() + PIN_SNOOZE
            finally:
                self.pin_box_open = False

        threading.Thread(target=run, name="pin-box", daemon=True).start()

    def request_pause(self) -> None:
        log.info("Pause switch pressed")
        try:
            self.send("PAUSE")
        except Exception as e:
            log.warning("Could not reach the Pi: %s", e)

    def request_focus_start(self, minutes: int | None = None) -> None:
        command = format_focus_start(minutes)
        if command is None:
            log.warning("Ignoring invalid focus length: %r", minutes)
            return
        log.info("Focus timer start requested (%s)", f"{minutes} min" if minutes is not None else "default")
        try:
            self._write(command)
        except Exception as e:
            log.warning("Could not reach the Pi: %s", e)

    def request_focus_stop(self) -> None:
        log.info("Focus timer stop requested")
        try:
            self.send("FOCUS STOP")
        except Exception as e:
            log.warning("Could not reach the Pi: %s", e)

    def check_call(self, now: float) -> bool:
        call_fn = get_hook("call_in_progress", win32.call_in_progress)
        changed = self.call_monitor.update(bool(call_fn()), now)
        if changed:
            if self.call_monitor.active:
                log.info("On a call (camera or microphone in use); keeping routine sounds quiet")
            else:
                log.info("Call ended")
        return self.call_monitor.active

    def flush_pending_commands(self, write_timeout: type[Exception]) -> None:
        if self.command_file is None or self.pi_not_reading or self.port is None:
            return
        try:
            with open(self.command_file, "rb") as f:
                raw = f.read(256)
        except OSError:
            return
        try:
            self.command_file.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            text = raw.decode("ascii")
        except UnicodeDecodeError:
            return
        for line in text.splitlines():
            cmd = validate_focus_command(line)
            if cmd is not None:
                try:
                    self._write(cmd)
                except write_timeout:
                    pass

    def on_message(self, message: str) -> None:
        now = self.clock()
        mono = self.mono_clock()
        if message in CAMERA:
            if self.camera_quiet_since is not None:
                log.info("The Pi's camera is reporting again after %s", span(mono - self.camera_quiet_since))
                self.camera_quiet_since = None
            self.camera_heard_mono = mono
            self.camera.heard(CAMERA[message], now)
            self.grade_camera(CAMERA[message], mono)
            return
        if message.startswith("DAY "):
            self.record_day(message)
            return
        text, *noise = FROM_PI[message]
        if message in ("BREAK_DUE", "SIT_UP") and self.locked is False:
            self.note(*NOTES[message])
        if message == "NEED_PIN":
            self.offer_pin_box()
            return
        if message == "DIM":
            self.dim()
            return
        if message == "UNDIM":
            self.undim()
            return
        if message == "MEDIA PLAY_PAUSE":
            if self.locked is not False:
                return
            get_hook("press_play_pause", win32.press_play_pause)()
        if message == "LOCK_NOW":
            if self.locked:
                return
            if not get_hook("lock_workstation", win32.lock_workstation)():
                text += ", but Windows refused"
        idle = get_hook("seconds_since_input", win32.seconds_since_input)()
        if message == "LOCKING":
            idle = self.idle_before(mono, idle)
        if message == "UNLOCKING":
            self.pi_unlocked_at = mono
        if message == "LOCK_HELD TYPING":
            self.record("held", input_age=idle)
        if message in ("WOULD_LOCK", "LOCKING"):
            dimmed = self.dimmed_at is not None
            self.undim()
            seen = self.camera.summary(now - 60, now)
            text += aside(
                last_used(idle),
                seen and f"camera in the last minute: {seen}",
                "screen dimmed first" if dimmed else "",
            )
            if self.locked:
                text += ", but the PC was already locked: is the Pi hearing the helper?"
            else:
                self.last_lock_at = mono
                self.finish_grading()
                self.grading = {
                    "at": now,
                    "mono_at": mono,
                    "practice": message == "WOULD_LOCK",
                    "input_age": idle,
                    "dimmed": dimmed,
                    "wrong": idle is not None and idle < WRONG_BEFORE,
                    "left": self.camera.seeing == "nobody",
                }
        log.info(text)
        if noise and (not self.on_call or noise[0] in CRITICAL_SOUNDS):
            get_hook("play", audio.play)(noise[0])

    def idle_before(self, now: float, idle: float | None) -> float | None:
        for at, seconds in reversed(self.readings):
            if at <= now - OWN_KEYS_GAP:
                return seconds + (now - at)
        return idle

    def pc_status(self) -> str:
        if not self.check_pc():
            return "UNLOCKED"
        return "LOCK_SCREEN" if get_hook("lock_screen_showing", win32.lock_screen_showing)() else "LOCKED"

    def check_pc(self) -> bool:
        locked = get_hook("pc_is_locked", win32.pc_is_locked)()
        idle = get_hook("seconds_since_input", win32.seconds_since_input)()
        now = self.clock()
        mono = self.mono_clock()
        if self.last_check is not None and mono - self.last_check > ASLEEP_GAP:
            self.awake_since = mono
            self.call_monitor.reset_pending()
        self.last_check = mono
        self.check_call(mono)
        if idle is not None:
            self.readings = [r for r in self.readings if mono - r[0] <= 5.0] + [(mono, idle)]
        self.camera.tick(now)
        if self.dimmed_at is not None and (
            locked or mono - self.dimmed_at > DIM_MAX or (idle is not None and idle < mono - self.dimmed_at)
        ):
            self.undim()
        self.grade(locked, idle, mono)
        if locked != self.locked:
            if locked:
                log.info("PC locked%s", aside(last_used(idle)))
            elif self.locked:
                log.info("PC unlocked after %s", span(mono - self.locked_at))
            self.locked, self.locked_at = locked, mono
        if locked or idle is None:
            self.idle_from = None
            self.idle_from_mono = None
        elif idle >= LONG_IDLE:
            if self.idle_from is None:
                self.idle_from = now - idle
                self.idle_from_mono = mono - idle
        elif self.idle_from is not None:
            since = time.strftime("%H:%M:%S", time.localtime(self.idle_from))
            seen = self.camera.summary(self.idle_from, now)
            idle_from_mono = self.idle_from_mono if self.idle_from_mono is not None else self.idle_from
            unused = max(0.0, mono - idle - idle_from_mono)
            self.record(
                "spell",
                seconds=round(unused),
                nobody=self.camera.seconds_of("nobody", self.idle_from, now) if self.camera.heard_at else None,
                locked=self.last_lock_at is not None and self.last_lock_at >= idle_from_mono,
            )
            log.info(
                "Keyboard and mouse used again after %s unused%s",
                span(unused),
                aside(f"since {since}", seen and f"camera: {seen}"),
            )
            self.idle_from = None
            self.idle_from_mono = None
        self.check_camera(now, mono)
        return locked

    def grade(self, locked: bool, idle: float | None, now: float) -> None:
        g = self.grading
        if g is None:
            return
        started = g.get("mono_at", g["at"])
        after = now - started
        if g["practice"] and after <= WRONG_AFTER and idle is not None and idle < after - 0.5:
            g["wrong"] = True
        pi_unlocked = self.pi_unlocked_at is not None and self.pi_unlocked_at >= started
        if not g["practice"] and not locked and self.locked and after <= WRONG_UNLOCK and not pi_unlocked:
            g["wrong"] = True
        # If the camera saw you go, it can also still say you're back.
        if after > (WRONG_AFTER if g["practice"] and not g.get("left") else max(WRONG_UNLOCK, WRONG_BACK)):
            self.finish_grading()

    def grade_camera(self, seeing: str, now: float) -> None:
        """The camera saw nobody, so it locked, and here you are again: most likely you
        never left, and it only lost sight of you."""
        g = self.grading
        if g is None or not g.get("left") or "back_after" in g or seeing not in ("sitting", "standing"):
            return
        after = now - g.get("mono_at", g["at"])
        if after <= WRONG_BACK:
            g["wrong"], g["back_after"] = True, round(after, 1)

    def finish_grading(self) -> None:
        g, self.grading = self.grading, None
        if g is not None:
            g.pop("mono_at", None)
            g.pop("left", None)
            at = g.pop("at")
            self.record("lock", **g, when=at)

    def check_camera(self, now: float, mono: float | None = None) -> None:
        if self.camera_heard_mono is None or self.camera_quiet_since is not None:
            return
        if mono is None:
            mono = self.mono_clock()
        since = max(self.camera_heard_mono, self.awake_since)
        if mono - since > 90.0:
            wall_since = now - (mono - since)
            at = time.strftime("%H:%M:%S", time.localtime(wall_since))
            log.info("The Pi's camera has said nothing since %s: is desk presence running on the Pi?", at)
            self.camera_quiet_since = since

    def run_connected(self, name: str) -> None:
        import serial

        with serial.Serial(name, timeout=0.2, write_timeout=WRITE_TIMEOUT) as port:
            with self.write_lock:
                self.port = port
            log.info("Connected to the Pi on %s", name)
            try:
                self.talk(port, serial.SerialTimeoutException)
            finally:
                with self.write_lock:
                    self.port = None

    def talk(self, port, write_timeout: type[Exception]) -> None:
        self.awake_since = self.mono_clock()
        last_sent, last_state, time_sent = 0.0, None, None
        vitals_sent: float | None = None
        last_call_sent_at, last_call_sent_state = float("-inf"), None
        while not self.stop.is_set():
            status = self.pc_status()
            now = time.monotonic()
            if time_sent is None or now - time_sent >= TIME_EVERY:
                time_sent = now
                self.daily_summary(self.clock())
                try:
                    self.send_time()
                except write_timeout:
                    pass
            if status != last_state or now - last_sent >= STATUS_EVERY:
                self.send_status(status, write_timeout)
                if not self.pi_not_reading:
                    try:
                        self.send_input(get_hook("seconds_since_input", win32.seconds_since_input)())
                    except write_timeout:
                        pass
                last_sent, last_state = now, status
            if not self.pi_not_reading:
                if vitals_sent is None or now - vitals_sent >= VITALS_EVERY:
                    vitals_sent = now
                    try:
                        self.send_vitals(self.vitals_sampler.sample())
                    except write_timeout:
                        pass
                now_clock = self.clock()
                on_call = self.on_call
                if on_call != last_call_sent_state:
                    if on_call:
                        try:
                            self.send_call(True)
                        except write_timeout:
                            pass
                        else:
                            last_call_sent_state, last_call_sent_at = True, now_clock
                    elif last_call_sent_state is True:
                        try:
                            self.send_call(False)
                        except write_timeout:
                            pass
                        else:
                            last_call_sent_state, last_call_sent_at = False, now_clock
                    else:
                        last_call_sent_state = False
                elif on_call:
                    if now_clock < last_call_sent_at:
                        last_call_sent_at = now_clock
                    if now_clock - last_call_sent_at >= win32.CALL_REFRESH_EVERY:
                        try:
                            self.send_call(True)
                        except write_timeout:
                            pass
                        else:
                            last_call_sent_at = now_clock
                self.flush_pending_commands(write_timeout)
            line = port.readline(MAX_LINE + 2)
            if line:
                message = parse_from_pi(line)
                if message:
                    self.on_message(message)

    def send_status(self, status: str, write_timeout: type[Exception]) -> None:
        try:
            self.send(status)
        except write_timeout:
            if not self.pi_not_reading:
                log.info("The Pi isn't taking messages: is desk presence running on the Pi?")
                self.pi_not_reading = True
            return
        if self.pi_not_reading:
            log.info("The Pi is taking messages again")
            self.pi_not_reading = False

    def run(self) -> None:
        import serial

        get_hook("watch_hotkey", win32.watch_hotkey)(self.request_pause)
        if not self.stop.is_set():
            win32.watch_focus_hotkeys(self.request_focus_start, self.request_focus_stop)
        waiting_logged = False
        last_problem = None
        try:
            while not self.stop.is_set():
                name = self.port_name or get_hook("find_pi_port", win32.find_pi_port)()
                if name is None:
                    if not waiting_logged:
                        log.info("Waiting for the Pi to be plugged in...")
                        waiting_logged, last_problem = True, None
                    self.stop.wait(3)
                    continue
                waiting_logged = False
                try:
                    self.run_connected(name)
                except (OSError, serial.SerialException) as e:
                    if str(e) != last_problem:
                        log.info("Lost the Pi (%s); will reconnect", e)
                        last_problem = str(e)
                    self.stop.wait(3)
                except Exception as e:
                    if repr(e) != last_problem:
                        log.exception("Something went wrong; starting over")
                        last_problem = repr(e)
                    self.stop.wait(3)
        finally:
            self.finish_grading()
        log.info("Stopped")
