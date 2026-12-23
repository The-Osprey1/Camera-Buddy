"""Visual Pomodoro focus timer and "On Call" meeting guard state machine.

Pure Python standard library with zero hardware, network, or disk side effects.
Keeps only timers and booleans in memory — never images, app names, or credentials.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field

from . import protocol
from .config import FocusSettings


@dataclass(frozen=True)
class FocusEvent:
    """One loggable transition from the focus timer or call-state tracker."""

    kind: str
    details: dict = field(default_factory=dict)


@dataclass(frozen=True)
class FocusStatus:
    """Read-only, OLED-safe snapshot of the current focus timer and call state."""

    phase: str  # "idle", "focus", or "break"
    remaining_seconds: float
    progress: float | None  # 0.0..1.0 while active, None when idle
    label: str  # "", "FOCUS 18M", or "BREAK 4M"
    on_call: bool


def _check_bool(value, name: str) -> None:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a bool, got {value!r}")


def _check_int_range(value, name: str, lo: int, hi: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an int, got {value!r}")
    if not (lo <= value <= hi):
        raise ValueError(f"{name} must be between {lo} and {hi}, got {value!r}")


def _check_float_range(value, name: str, lo: float, hi: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number, got {value!r}")
    if not math.isfinite(value) or not (lo <= value <= hi):
        raise ValueError(f"{name} must be a finite number between {lo} and {hi}, got {value!r}")


def validate_settings(settings: FocusSettings) -> FocusSettings:
    """Verify FocusSettings types and bounds (even if constructed directly in Python)."""
    _check_bool(settings.enabled, "focus.enabled")
    _check_bool(settings.practice_mode, "focus.practice_mode")
    _check_bool(settings.hold_lock_on_call, "focus.hold_lock_on_call")
    _check_bool(settings.hold_lock_while_away, "focus.hold_lock_while_away")
    _check_float_range(settings.call_dropout_grace_seconds, "focus.call_dropout_grace_seconds", 0.0, 300.0)
    _check_float_range(settings.call_timeout_seconds, "focus.call_timeout_seconds", 5.0, 600.0)
    _check_int_range(settings.work_minutes, "focus.work_minutes", protocol.FOCUS_MIN_MINUTES, protocol.FOCUS_MAX_MINUTES)
    _check_int_range(settings.break_minutes, "focus.break_minutes", 0, 120)
    return settings


class FocusController:
    """Thread-safe Pomodoro timer (idle -> focus -> break -> idle) and call-state tracker."""

    def __init__(self, settings: FocusSettings | None = None):
        self.settings = validate_settings(settings if settings is not None else FocusSettings())
        self._lock = threading.Lock()
        self._call_active = False
        self._call_at: float | None = None
        self._held_call_this_absence = False
        self._phase = "idle"
        self._duration_seconds = 0.0
        self._remaining_seconds = 0.0
        self._last_tick: float | None = None

    def _on_call_locked(self, now: float) -> bool:
        if not self.settings.enabled or not self._call_active or self._call_at is None:
            return False
        age = now - self._call_at
        return age <= self.settings.call_timeout_seconds

    def is_on_call(self, now: float) -> bool:
        """True if the PC helper reported an active call recently enough not to be stale."""
        with self._lock:
            return self._on_call_locked(now)

    def set_call(self, active: bool, now: float) -> list[FocusEvent]:
        """Record CALL ON or CALL OFF from the PC helper. Safe to call from another thread."""
        if not isinstance(active, bool):
            raise ValueError(f"active must be a bool, got {active!r}")
        if not math.isfinite(now):
            raise ValueError(f"now must be finite, got {now!r}")
        with self._lock:
            if not self.settings.enabled:
                self._call_active = False
                self._call_at = None
                return []
            if active:
                was_active = self._on_call_locked(now)
                self._call_active = True
                self._call_at = now
                if not was_active:
                    return [FocusEvent("call_started", {"practice": self.settings.practice_mode})]
                return []
            was_active = self._on_call_locked(now)
            self._call_active = False
            self._call_at = None
            if was_active:
                return [FocusEvent("call_ended", {"reason": "ended"})]
            return []

    def start_focus(self, now: float, minutes: int | None = None) -> list[FocusEvent]:
        """Start (or restart) a Pomodoro focus block. Pause-aware once running."""
        if not math.isfinite(now):
            raise ValueError(f"now must be finite, got {now!r}")
        if minutes is None:
            chosen = self.settings.work_minutes
        else:
            _check_int_range(minutes, "minutes", protocol.FOCUS_MIN_MINUTES, protocol.FOCUS_MAX_MINUTES)
            chosen = minutes
        with self._lock:
            if not self.settings.enabled:
                return []
            self._phase = "focus"
            self._duration_seconds = float(chosen) * 60.0
            self._remaining_seconds = self._duration_seconds
            self._last_tick = now
            return [FocusEvent("focus_started", {"minutes": chosen, "practice": self.settings.practice_mode})]

    def stop_focus(self) -> list[FocusEvent]:
        """Stop an active focus or break timer and return cleanly to idle."""
        with self._lock:
            if self._phase == "idle":
                return []
            was = self._phase
            self._phase = "idle"
            self._duration_seconds = 0.0
            self._remaining_seconds = 0.0
            self._last_tick = None
            return [FocusEvent("focus_stopped", {"was": was, "practice": self.settings.practice_mode})]

    def step(self, now: float, paused: bool = False) -> list[FocusEvent]:
        """Advance the timer by elapsed time (held steady while paused) and expire stale calls."""
        if not math.isfinite(now):
            return []
        events: list[FocusEvent] = []
        with self._lock:
            if not self.settings.enabled:
                return events
            if (
                self._call_active
                and self._call_at is not None
                and now - self._call_at > self.settings.call_timeout_seconds
            ):
                self._call_active = False
                self._call_at = None
                events.append(FocusEvent("call_ended", {"reason": "timeout"}))

            if self._phase in ("focus", "break"):
                if self._last_tick is None:
                    dt = 0.0
                else:
                    dt = max(0.0, now - self._last_tick)
                self._last_tick = now
                if not paused and dt > 0.0:
                    self._remaining_seconds = max(0.0, self._remaining_seconds - dt)
                    if self._remaining_seconds <= 0.0:
                        done_minutes = round(self._duration_seconds / 60.0)
                        if self._phase == "focus":
                            events.append(
                                FocusEvent("focus_done", {"minutes": done_minutes, "practice": self.settings.practice_mode})
                            )
                            if self.settings.break_minutes > 0:
                                self._phase = "break"
                                self._duration_seconds = float(self.settings.break_minutes) * 60.0
                                self._remaining_seconds = self._duration_seconds
                            else:
                                self._phase = "idle"
                                self._duration_seconds = 0.0
                                self._remaining_seconds = 0.0
                                self._last_tick = None
                        else:
                            events.append(
                                FocusEvent(
                                    "focus_break_done",
                                    {"minutes": done_minutes, "practice": self.settings.practice_mode},
                                )
                            )
                            self._phase = "idle"
                            self._duration_seconds = 0.0
                            self._remaining_seconds = 0.0
                            self._last_tick = None
        return events

    def status(self, now: float) -> FocusStatus:
        """Current OLED-safe summary (label, progress strip 0..1, and call state)."""
        with self._lock:
            on_call = self._on_call_locked(now)
            if not self.settings.enabled or self._phase == "idle" or self._duration_seconds <= 0.0:
                return FocusStatus("idle", 0.0, None, "", on_call)
            remaining = max(0.0, self._remaining_seconds)
            minutes = max(1, math.ceil(remaining / 60.0))
            prefix = "FOCUS" if self._phase == "focus" else "BREAK"
            progress = max(0.0, min(1.0, 1.0 - remaining / self._duration_seconds))
            return FocusStatus(self._phase, remaining, progress, f"{prefix} {minutes}M", on_call)

    def _can_hold_locked(self, now: float, away_for: float | None) -> bool:
        if (
            not self.settings.enabled
            or not self.settings.hold_lock_on_call
            or away_for is None
            or not math.isfinite(away_for)
            or away_for < 0.0
            or not self._on_call_locked(now)
        ):
            return False
        if self.settings.hold_lock_while_away:
            return True
        return away_for < self.settings.call_dropout_grace_seconds

    def should_hold_lock_live(self, now: float, away_for: float | None) -> bool:
        """True when live call-guard mode should hold an absence auto-lock right now."""
        with self._lock:
            return not self.settings.practice_mode and self._can_hold_locked(now, away_for)

    def should_log_would_hold(self, now: float, away_for: float | None) -> bool:
        """True when practice mode should log would_hold_lock_call for an absence lock."""
        with self._lock:
            return self.settings.practice_mode and self._can_hold_locked(now, away_for)

    def claim_absence_hold(self) -> bool:
        """Return True once per absence when a live call hold fires, to avoid log/OLED spam."""
        with self._lock:
            if self._held_call_this_absence:
                return False
            self._held_call_this_absence = True
            return True

    def reset_absence_hold(self) -> None:
        """Clear the per-absence hold marker once the person is confirmed back (or dark)."""
        with self._lock:
            self._held_call_this_absence = False
