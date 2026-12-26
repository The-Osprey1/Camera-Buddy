"""The Pi's end of the data line to the PC helper (a USB serial port on the same cable)."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Callable

from . import protocol

log = logging.getLogger(__name__)

# The helper sends the lock status every 2 seconds. If it goes quiet for this
# long, the Pi treats the lock status as unknown.
STALE_SECONDS = 10.0
# The helper sends PC vitals every 5 seconds. Expire them after 15 seconds.
VITALS_STALE_SECONDS = 15.0
# The helper refreshes CALL ON while a call is active. If it goes quiet for this
# long (helper stopped or cable unplugged), the Pi clears "on call" safely.
CALL_STALE_SECONDS = 30.0
# A message the PC doesn't take within this long is dropped, so a PC that isn't
# reading (helper not running, PC asleep) can never hold the Pi up.
WRITE_TIMEOUT = 0.1


class HelperLink:
    def __init__(
        self,
        device: str,
        on_pause: Callable[[], None],
        clock=time.monotonic,
        on_pin: Callable[[str], None] | None = None,
        on_call_change: Callable[[bool], None] | None = None,
        on_focus_start: Callable[[int | None], None] | None = None,
        on_focus_stop: Callable[[], None] | None = None,
        call_timeout: float = CALL_STALE_SECONDS,
    ):
        self.device = device
        self.on_pause = on_pause
        self.on_pin = on_pin
        self.on_call_change = on_call_change
        self.on_focus_start = on_focus_start
        self.on_focus_stop = on_focus_stop
        self.call_timeout = call_timeout
        self.clock = clock
        self._status: str | None = None
        self._heard_at: float | None = None
        self._input_age: float | None = None
        self._input_at: float | None = None
        self._call_active = False
        self._call_at: float | None = None
        self._pc_time: tuple[datetime, float] | None = None
        self._pc_vitals: tuple[tuple[int, int, int | None, int | None], float] | None = None
        self._port = None
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def status(self) -> str | None:
        """LOCKED, LOCK_SCREEN or UNLOCKED from the helper, or None if the helper isn't running."""
        with self._lock:
            if self._heard_at is None or self.clock() - self._heard_at > STALE_SECONDS:
                return None
            return self._status

    @property
    def pc_locked(self) -> bool | None:
        """True or False from the helper, or None if the helper isn't running."""
        status = self.status
        return None if status is None else status != protocol.UNLOCKED

    @property
    def input_age(self) -> float | None:
        """Seconds since a person last used the PC's keyboard or mouse, or None if the
        helper doesn't say (an older helper, or none running)."""
        with self._lock:
            if self._input_at is None or self.clock() - self._input_at > STALE_SECONDS:
                return None
            return self._input_age + (self.clock() - self._input_at)

    @property
    def silent_for(self) -> float | None:
        """Seconds since the helper was last heard, or None if it never has been."""
        with self._lock:
            return None if self._heard_at is None else self.clock() - self._heard_at

    @property
    def on_call(self) -> bool:
        """True if the helper reported an active call recently enough not to be stale."""
        with self._lock:
            if not self._call_active or self._call_at is None:
                return False
            return self.clock() - self._call_at <= self.call_timeout

    @property
    def pc_vitals(self) -> tuple[int, int, int | None, int | None] | None:
        """Latest PC vitals (cpu%, ram%, gpu%|None, tempC|None), or None if missing/stale."""
        with self._lock:
            if self._pc_vitals is None:
                return None
            vitals, at = self._pc_vitals
            if self.clock() - at > VITALS_STALE_SECONDS:
                return None
            return vitals

    def local_time(self) -> datetime | None:
        """The PC's local date and time now, or None if the helper hasn't said yet. Counted
        on from the last TIME message with the Pi's steady clock, so it stays right while
        the helper is away."""
        with self._lock:
            if self._pc_time is None:
                return None
            told, at = self._pc_time
            return told + timedelta(seconds=self.clock() - at)

    def handle(self, line: bytes | str) -> None:
        told = protocol.parse_time(line)
        if told is not None:
            with self._lock:
                self._pc_time = (told, self.clock())
            return
        vitals = protocol.parse_vitals(line)
        if vitals is not None:
            with self._lock:
                self._pc_vitals = (vitals, self.clock())
            return
        pin = protocol.parse_pin(line)
        if pin is not None:
            if self.on_pin is not None:
                self.on_pin(pin)
            return
        seconds = protocol.parse_input(line)
        if seconds is not None:
            with self._lock:
                self._input_age, self._input_at = seconds, self.clock()
            return
        focus_minutes = protocol.parse_focus_start(line)
        if focus_minutes is not None:
            if self.on_focus_start is not None:
                self.on_focus_start(focus_minutes)
            return
        message = protocol.parse(line, protocol.FROM_PC)
        if message is None:
            return
        if message == protocol.PAUSE:
            self.on_pause()
            return
        if message == protocol.CALL_ON:
            with self._lock:
                self._call_active = True
                self._call_at = self.clock()
            if self.on_call_change is not None:
                self.on_call_change(True)
            return
        if message == protocol.CALL_OFF:
            with self._lock:
                self._call_active = False
                self._call_at = None
            if self.on_call_change is not None:
                self.on_call_change(False)
            return
        if message == protocol.FOCUS_START:
            if self.on_focus_start is not None:
                self.on_focus_start(None)
            return
        if message == protocol.FOCUS_STOP:
            if self.on_focus_stop is not None:
                self.on_focus_stop()
            return
        with self._lock:
            self._status = message
            self._heard_at = self.clock()

    def send(self, message: str) -> None:
        assert protocol.sendable(message)
        with self._write_lock:
            port = self._port
            if port is None:
                return
            try:
                port.write((message + "\n").encode("ascii"))
            except (OSError, ValueError) as e:  # including pyserial's write timeout or a closed port
                log.debug("Could not send to PC helper: %s", e)

    def start(self) -> None:
        self._stop.clear()
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="helper-link", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the background serial listener cleanly and close any open port."""
        self._stop.set()
        with self._write_lock:
            port, self._port = self._port, None
        if port is not None:
            try:
                port.close()
            except (OSError, ValueError):
                pass
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.5)

    def _run(self) -> None:
        import serial  # pyserial; only needed on the Pi

        while not self._stop.is_set():
            try:
                with serial.Serial(self.device, timeout=1, write_timeout=WRITE_TIMEOUT) as port:
                    with self._write_lock:
                        self._port = port
                    try:
                        log.info("Listening for the PC helper on %s", self.device)
                        while not self._stop.is_set():
                            line = port.readline(protocol.MAX_LINE + 2)
                            if line:
                                self.handle(line)
                    finally:
                        with self._write_lock:
                            if self._port is port:
                                self._port = None
            except (OSError, TypeError, ValueError, serial.SerialException) as e:
                if self._stop.is_set():
                    break
                log.debug("PC helper link not available (%s); retrying", e)
                self._stop.wait(5.0)
