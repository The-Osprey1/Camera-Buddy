"""Quiet-hours schedule helpers (pure stdlib, offline, no network calls)."""

from __future__ import annotations

import re
import time
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .config import ScheduleSettings

_HHMM_RE = re.compile(r"(\d{2}):(\d{2})")


def parse_hhmm(value: str) -> int:
    """Parse strict 'HH:MM' (00:00-23:59) into minutes after midnight."""
    if not isinstance(value, str):
        raise ValueError(f"must be a string in HH:MM format, got {value!r}")
    match = _HHMM_RE.fullmatch(value)
    if match is None:
        raise ValueError(f"must be in strict HH:MM format (00:00-23:59), got {value!r}")
    hour = int(match.group(1))
    minute = int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"must be a valid 24-hour time (00:00-23:59), got {value!r}")
    return hour * 60 + minute


class QuietSchedule:
    """Evaluates whether a local timestamp falls inside a configured quiet window."""

    def __init__(self, settings: ScheduleSettings):
        self.settings = settings
        self._start = parse_hhmm(settings.quiet_start)
        self._end = parse_hhmm(settings.quiet_end)

    def is_quiet(self, when: datetime | time.struct_time | None) -> bool:
        """Return True during the quiet window; supports overnight and same-day ranges."""
        if not self.settings.enabled or self._start == self._end or when is None:
            return False
        if isinstance(when, datetime):
            minutes = when.hour * 60 + when.minute
        elif isinstance(when, time.struct_time):
            minutes = when.tm_hour * 60 + when.tm_min
        else:
            raise TypeError(f"when must be datetime, time.struct_time, or None, got {type(when).__name__}")
        if self._start < self._end:
            return self._start <= minutes < self._end
        return minutes >= self._start or minutes < self._end
