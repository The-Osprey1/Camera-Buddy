"""Memory and habits: a running history of your desk time, breaks and posture.

Buddy adds up, for each day, how long you were at your desk (sitting or standing), how
many breaks you took and how long they were, your longest stretch without one, and how
much of your sitting time looked upright. It keeps one small file of numbers per day in
~/desk-presence/habits/, and shows them as a daily summary on the screen and in the PC
helper. No picture, face or body points are ever kept: only these totals.

A break is time away from the desk of at least `break_minutes`; a quicker trip (to grab
a drink) doesn't end your stretch. Posture is judged from the head and shoulders the
camera already finds: how high your head sits above your shoulders, for the width of
your shoulders, against your own upright height (learned as you sit), and how far your
shoulders tilt. Head sinking toward your shoulders reads as slouching; a big tilt reads
as leaning.

The Pi has no network and no clock battery, so the date and time come from the PC helper
("TIME" on the cable), unless the Pi has set its own clock from the internet. Until one
of them says, totals wait in memory, and are added to the right day once the time is
known (or, with neither, to the Pi's own idea of the date after half an hour).
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import statistics
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

from .config import HabitSettings
from .pose import LEFT_EAR, LEFT_SHOULDER, NOSE, RIGHT_EAR, RIGHT_SHOULDER, Person
from .presence import State

log = logging.getLogger(__name__)

# The camera's picture is 640 x 480, and points are fractions of it, so a step across
# is this much longer than the same fraction down.
WIDTH_PER_HEIGHT = 640 / 480
# Frames further apart than this (the camera stalled, the Pi was busy) count as this long.
MAX_STEP = 2.0
# Save the day's totals this often, so a power cut loses at most this much.
SAVE_EVERY = 60.0
# Without a time from the PC helper for this long, use the Pi's own clock...
PI_CLOCK_AFTER = 1800.0
# ...or straight away once the Pi has set its clock from the internet (systemd-timesyncd
# leaves this file when it has).
SYNCED_FLAG = Path("/run/systemd/timesync/synchronized")
# Away longer than this is the end of a session (overnight, say), not a break.
MAX_BREAK = 4 * 3600.0
# How many posture readings make up "your upright", and the least before judging.
BASELINE_SAMPLES = 600
BASELINE_MIN = 60
# Your upright: this share of recent readings sit lower than it.
BASELINE_PERCENTILE = 0.8
# Upright for this long ends a slouch (so one good frame doesn't reset the nudge).
POSTURE_GRACE = 3.0
# Bounds for plausible head-above-shoulders / shoulder-width ratios.
MIN_VALID_HEIGHT = 0.05
MAX_VALID_HEIGHT = 3.0
# Calibration: minimum valid samples per phase and allowed personalized slouch_drop range.
MIN_CALIBRATION_SAMPLES = 5
CALIBRATED_DROP_MIN = 0.10
CALIBRATED_DROP_MAX = 0.35
CALIBRATED_MIN_RAW_DROP = 0.05
FILE_PATTERN = re.compile(r"(\d{4}-\d{2}-\d{2})\.json")


def _write_json_atomic(path: Path, data: dict) -> None:
    """Write a new copy and swap it in, so a power cut leaves the old or the new file, never half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _valid_height(value: object) -> float | None:
    if (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and MIN_VALID_HEIGHT < value < MAX_VALID_HEIGHT):
        return float(value)
    return None


def _valid_drop(value: object) -> float | None:
    if (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and 0.0 < value < 1.0):
        return float(value)
    return None


@dataclass
class DayStats:
    """One day's totals. Seconds, except where it says minutes."""

    date: str = ""
    desk_seconds: float = 0.0  # at your desk: sitting or standing
    seated_seconds: float = 0.0
    standing_seconds: float = 0.0
    breaks: int = 0
    break_seconds: float = 0.0
    longest_stretch_seconds: float = 0.0  # longest time at the desk without a break
    long_stretches: int = 0  # stretches that went past the break reminder
    reminders: int = 0
    upright_seconds: float = 0.0
    slouched_seconds: float = 0.0
    leaning_seconds: float = 0.0
    posture_nudges: int = 0
    first_at: str = ""  # "HH:MM" you first sat down
    last_at: str = ""  # "HH:MM" you were last at the desk
    # Minutes at the desk in each clock hour, 0 (midnight) to 23.
    hours: list[float] = field(default_factory=lambda: [0.0] * 24)

    @property
    def posture_seconds(self) -> float:
        return self.upright_seconds + self.slouched_seconds + self.leaning_seconds

    @property
    def upright_percent(self) -> int | None:
        """Share of measured sitting time that looked upright, or None if too little was measured."""
        measured = self.posture_seconds
        return round(100 * self.upright_seconds / measured) if measured >= 60 else None

    def add(self, other: "DayStats") -> None:
        """Adds totals counted before the date was known."""
        for name in (
            "desk_seconds", "seated_seconds", "standing_seconds", "break_seconds",
            "upright_seconds", "slouched_seconds", "leaning_seconds",
        ):
            setattr(self, name, getattr(self, name) + getattr(other, name))
        for name in ("breaks", "long_stretches", "reminders", "posture_nudges"):
            setattr(self, name, getattr(self, name) + getattr(other, name))
        self.longest_stretch_seconds = max(self.longest_stretch_seconds, other.longest_stretch_seconds)

    def to_json(self) -> dict:
        d = asdict(self)
        for k, v in d.items():
            if isinstance(v, float):
                d[k] = round(v, 1)
        d["hours"] = [round(h, 1) for h in self.hours]
        return d

    @classmethod
    def from_json(cls, d: dict) -> "DayStats":
        day = cls()
        for k, v in d.items():
            if not hasattr(day, k) or k == "hours":
                continue
            current = getattr(day, k)
            if isinstance(current, str) and isinstance(v, str):
                setattr(day, k, v[:10])
            elif isinstance(current, int) and isinstance(v, int) and not isinstance(v, bool):
                setattr(day, k, max(0, v))
            elif isinstance(current, float) and isinstance(v, (int, float)) and not isinstance(v, bool):
                if math.isfinite(v):
                    setattr(day, k, max(0.0, float(v)))
        hours = d.get("hours")
        if isinstance(hours, list) and len(hours) == 24:
            day.hours = [float(h) if isinstance(h, (int, float)) and math.isfinite(h) else 0.0 for h in hours]
        return day


@dataclass(frozen=True)
class Card:
    """A daily summary for the screen: only numbers and short words."""

    title: str  # "TODAY" or "YESTERDAY" (short: "AT DESK" shares the top line)
    desk_minutes: int
    breaks: int
    longest_minutes: int
    upright: int | None  # percent, or None if not measured
    hours: tuple[int, ...]  # minutes at the desk per hour, in display order (day start first)


def minutes_text(minutes: float) -> str:
    """'3H 12M', or '45M' under an hour."""
    m = max(0, round(minutes))
    return f"{m // 60}H {m % 60:02d}M" if m >= 60 else f"{m}M"


def posture_reading(person: Person, min_score: float) -> tuple[float, float] | None:
    """(head height for shoulder width, shoulder tilt in degrees) for one person, or None
    if the head or a shoulder isn't clear. Numbers only; nothing is kept but totals."""
    kp = person.keypoints
    if not (person.visible(LEFT_SHOULDER, min_score) and person.visible(RIGHT_SHOULDER, min_score)):
        return None
    if person.visible(NOSE, min_score):
        head_y = kp[NOSE][1]
    else:
        ears = [kp[i][1] for i in (LEFT_EAR, RIGHT_EAR) if person.visible(i, min_score)]
        if len(ears) < 2:
            return None
        head_y = sum(ears) / 2 - 0.02  # ears sit a touch below the nose's line on most framings
    (lx, ly, _), (rx, ry, _) = kp[LEFT_SHOULDER], kp[RIGHT_SHOULDER]
    across = abs(lx - rx) * WIDTH_PER_HEIGHT
    if across < 0.05:
        return None  # side on, or shoulders on top of each other: can't judge
    shoulders_y = (ly + ry) / 2
    height = (shoulders_y - head_y) / across
    tilt = math.degrees(math.atan2(abs(ly - ry), across))
    return height, tilt


class PostureJudge:
    """Upright, slouched or leaning, against your own upright head height."""

    def __init__(self, settings: HabitSettings, baseline: float | None = None, slouch_drop: float | None = None):
        self.s = settings
        self.baseline = baseline
        self.slouch_drop = slouch_drop
        self.recent: deque[float] = deque(maxlen=BASELINE_SAMPLES)
        self.last_sample = float("-inf")

    def judge(self, reading: tuple[float, float] | None, now: float) -> str | None:
        if reading is None:
            return None
        height, tilt = reading
        if _valid_height(height) is None:
            return None  # a wild guess by the pose model
        if now - self.last_sample >= 1.0:  # one sample a second makes the baseline
            self.last_sample = now
            self.recent.append(height)
            if len(self.recent) >= BASELINE_MIN:
                ordered = sorted(self.recent)
                target = ordered[int(BASELINE_PERCENTILE * (len(ordered) - 1))]
                # Follow slowly, so a long slouch doesn't become your new upright.
                self.baseline = target if self.baseline is None else self.baseline + 0.02 * (target - self.baseline)
        if self.baseline is None:
            return None
        if tilt >= self.s.lean_degrees:
            return "leaning"
        drop = self.slouch_drop if self.slouch_drop is not None else self.s.slouch_drop
        if height < self.baseline * (1 - drop):
            return "slouched"
        return "upright"


class PostureCalibrator:
    """Collects upright and slouched posture-height numbers from keypoints only.

    Never stores, reads, or touches camera images.
    """

    def __init__(self, min_score: float = 0.3):
        self.min_score = min_score
        self.upright: list[float] = []
        self.slouch: list[float] = []

    def _height(self, person: Person) -> float | None:
        reading = posture_reading(person, self.min_score)
        if reading is None:
            return None
        return _valid_height(reading[0])

    def add_upright(self, person: Person) -> bool:
        height = self._height(person)
        if height is None:
            return False
        self.upright.append(height)
        return True

    def add_slouch(self, person: Person) -> bool:
        height = self._height(person)
        if height is None:
            return False
        self.slouch.append(height)
        return True

    def result(self) -> dict:
        if len(self.upright) < MIN_CALIBRATION_SAMPLES:
            raise ValueError(
                f"Need at least {MIN_CALIBRATION_SAMPLES} valid upright samples, got {len(self.upright)}"
            )
        upright_height = float(statistics.median(self.upright))
        data: dict[str, float] = {"upright_height": round(upright_height, 4)}
        if len(self.slouch) >= MIN_CALIBRATION_SAMPLES:
            slouch_height = float(statistics.median(self.slouch))
            raw_drop = (upright_height - slouch_height) / upright_height
            if raw_drop >= CALIBRATED_MIN_RAW_DROP:
                midpoint_drop = raw_drop * 0.5
                clamped = max(CALIBRATED_DROP_MIN, min(CALIBRATED_DROP_MAX, midpoint_drop))
                data["slouch_drop"] = round(clamped, 4)
        return data


def save_calibrated_baseline(folder: Path, upright_height: float, slouch_drop: float | None = None) -> Path:
    """Atomically write calibrated posture numbers to `<folder>/posture.json`."""
    valid_upright = _valid_height(upright_height)
    if valid_upright is None:
        raise ValueError(f"Invalid upright_height: {upright_height!r}")
    data: dict[str, float] = {"upright_height": round(valid_upright, 4)}
    if slouch_drop is not None:
        valid_drop = _valid_drop(slouch_drop)
        if valid_drop is None:
            raise ValueError(f"Invalid slouch_drop: {slouch_drop!r}")
        data["slouch_drop"] = round(valid_drop, 4)
    path = Path(folder).expanduser() / "posture.json"
    _write_json_atomic(path, data)
    return path


def run_posture_calibration(
    settings: HabitSettings,
    camera,
    *,
    upright_seconds: float = 20.0,
    slouch_seconds: float = 15.0,
    min_score: float = 0.3,
    out=print,
) -> int:
    """Run an offline two-phase posture calibration using pose keypoints only."""
    calibrator = PostureCalibrator(min_score=min_score)
    phase = "upright"
    phase_start: float | None = None
    out(f"Posture calibration: sit upright for {upright_seconds:.0f}s (keypoints only; no images saved).")
    for frame in camera.frames(wants_images=lambda: False):
        if phase_start is None:
            phase_start = frame.time
        person = max(frame.people, key=lambda p: p.area(min_score)) if frame.people else None
        elapsed = frame.time - phase_start
        if phase == "upright":
            if person is not None:
                calibrator.add_upright(person)
            if elapsed >= upright_seconds:
                if slouch_seconds > 0:
                    phase = "slouch"
                    phase_start = frame.time
                    out(f"Captured {len(calibrator.upright)} upright samples. "
                        f"Now slouch comfortably for {slouch_seconds:.0f}s.")
                else:
                    break
        else:
            if person is not None:
                calibrator.add_slouch(person)
            if elapsed >= slouch_seconds:
                break

    if len(calibrator.upright) < MIN_CALIBRATION_SAMPLES:
        out(f"Calibration failed: only {len(calibrator.upright)} valid upright samples "
            f"(need {MIN_CALIBRATION_SAMPLES}).")
        return 1

    res = calibrator.result()
    path = save_calibrated_baseline(
        Path(settings.folder).expanduser(),
        res["upright_height"],
        res.get("slouch_drop"),
    )
    if "slouch_drop" in res:
        out(f"Saved calibrated posture baseline to {path} "
            f"(upright_height={res['upright_height']:.4f}, slouch_drop={res['slouch_drop']:.4f}, "
            f"upright={len(calibrator.upright)}, slouch={len(calibrator.slouch)}).")
    else:
        out(f"Saved calibrated posture baseline to {path} "
            f"(upright_height={res['upright_height']:.4f}, slouch_drop=default {settings.slouch_drop:.2f}, "
            f"upright={len(calibrator.upright)}, slouch={len(calibrator.slouch)}).")
    return 0


class HabitTracker:
    """Adds up each frame's state into the day's totals and saves them.

    update() returns what happened this frame, for the app to show or send:
    "new_day" (first time at the desk today, with yesterday's totals ready),
    "back_from_break", "break_due", "posture_nudge" and "posture_fixed".
    """

    def __init__(
        self,
        settings: HabitSettings,
        wall: Callable[[], datetime | None] = lambda: None,
        pi_clock: Callable[[], datetime] = datetime.now,
        min_score: float = 0.3,
        clock_synced: Callable[[], bool] = SYNCED_FLAG.exists,
    ):
        self.s = settings
        self.wall = wall
        self.pi_clock = pi_clock
        self.clock_synced = clock_synced
        self.min_score = min_score
        self.folder = Path(settings.folder).expanduser()
        self.today: DayStats | None = None
        self.pending = DayStats()  # counted before the date was known
        self.started: float | None = None
        self.last_t: float | None = None
        self.last_save = float("-inf")
        self.dirty = False
        self.at_desk_since: float | None = None  # this stretch began (short trips included)
        self.away_since: float | None = None
        self.was_at_desk = False
        self.last_remind = float("-inf")
        self.stretch_counted_long = False
        self.slouch_since: float | None = None
        self.upright_since: float | None = None
        self.last_nudge = float("-inf")
        self._posture_nudged = False
        self.posture_tier: int = 0
        self._slouch_nudges: int = 0
        self.greeted_day = ""
        self._calibrated_slouch_drop: float | None = None
        baseline = self._load_baseline()
        self.judge = PostureJudge(settings, baseline, slouch_drop=self._calibrated_slouch_drop)
        self.posture: str | None = None
        self.last_height_pct: float = 100.0
        self.last_tilt_deg: float = 0.0
        self._weekly_cache: tuple[str, bool, tuple[float, ...], float, float, int] | None = None

    @property
    def posture_warning(self) -> bool:
        return self.posture_tier == 1

    # ----- the date -----

    def now_local(self, t: float) -> datetime | None:
        known = self.wall()
        if known is not None:
            return known
        if (self.started is not None and t - self.started >= PI_CLOCK_AFTER) or self.clock_synced():
            return self.pi_clock()
        return None

    def day_of(self, when: datetime) -> str:
        """The habit day: a late night past midnight counts with the evening before."""
        return (when - timedelta(hours=self.s.day_starts_hour)).date().isoformat()

    # ----- files -----

    def path_for(self, day: str) -> Path:
        return self.folder / f"{day}.json"

    def load_day(self, day: str) -> DayStats | None:
        try:
            with open(self.path_for(day), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        stats = DayStats.from_json(data)
        stats.date = day
        return stats

    def _load_baseline(self) -> float | None:
        state = self.folder / "posture.json"
        try:
            with open(state, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            self._calibrated_slouch_drop = None
            return None
        if not isinstance(data, dict):
            self._calibrated_slouch_drop = None
            return None
        self._calibrated_slouch_drop = _valid_drop(data.get("slouch_drop"))
        return _valid_height(data.get("upright_height"))

    def _write(self, path: Path, data: dict) -> None:
        _write_json_atomic(path, data)

    def save(self) -> None:
        if not self.s.enabled or self.today is None or not self.dirty:
            return
        try:
            self._write(self.path_for(self.today.date), self.today.to_json())
            if self.judge.baseline is not None:
                posture_data: dict[str, float] = {"upright_height": round(self.judge.baseline, 4)}
                if self.judge.slouch_drop is not None:
                    posture_data["slouch_drop"] = round(self.judge.slouch_drop, 4)
                self._write(self.folder / "posture.json", posture_data)
            self.dirty = False
            self._weekly_cache = None
        except OSError as e:
            log.warning("Could not save the habit history: %s", e)

    def prune(self, today: str) -> None:
        if self.s.keep_days <= 0:
            return
        oldest = (date.fromisoformat(today) - timedelta(days=self.s.keep_days)).isoformat()
        for name in self.days():
            if name < oldest:
                try:
                    self.path_for(name).unlink()
                except OSError:
                    pass

    def days(self) -> list[str]:
        """Dates with a saved file, oldest first."""
        try:
            names = [FILE_PATTERN.fullmatch(p.name) for p in self.folder.iterdir()]
        except OSError:
            return []
        return sorted(m[1] for m in names if m)

    def _open_day(self, day: str) -> None:
        if self.today is not None:
            self.save()
        self.today = self.load_day(day) or DayStats(date=day)
        self.today.add(self.pending)
        self.pending = DayStats()
        self.dirty = True
        self._weekly_cache = None
        self.prune(day)

    # ----- each frame -----

    def update(self, state: State, t: float, person: Person | None = None, paused: bool = False) -> list[str]:
        if not self.s.enabled:
            return []
        if self.started is None:
            self.started = t
        passed = 0.0 if self.last_t is None else max(0.0, t - self.last_t)
        dt = min(MAX_STEP, passed)
        self.last_t = t
        happened: list[str] = []

        now = self.now_local(t)
        if now is not None:
            day = self.day_of(now)
            if self.today is None or self.today.date != day:
                self._open_day(day)
        stats = self.today if now is not None else self.pending

        at_desk = state in (State.SEATED, State.STOOD_UP)
        if state is State.TOO_DARK:
            # Can't tell: count nothing. The stretch at the desk stands still too, or an
            # evening with the lights off would end in "take a break" when they come on.
            if self.at_desk_since is not None:
                self.at_desk_since += passed
        elif at_desk:
            if not self.was_at_desk:
                happened += self._arrived(t, stats, now)
            self.was_at_desk = True
            stats.desk_seconds += dt
            if state is State.SEATED:
                stats.seated_seconds += dt
            else:
                stats.standing_seconds += dt
            if now is not None:
                stats.hours[now.hour] += dt / 60
                stamp = now.strftime("%H:%M")
                if not stats.first_at:
                    stats.first_at = stamp
                stats.last_at = stamp
            stretch = t - self.at_desk_since if self.at_desk_since is not None else 0.0
            stats.longest_stretch_seconds = max(stats.longest_stretch_seconds, stretch)
            happened += self._remind(t, stretch, stats, paused)
        else:  # away
            if self.was_at_desk:
                self.away_since = t
            self.was_at_desk = False

        happened += self._posture(state, t, person, dt, stats, paused)
        self.dirty = self.dirty or dt > 0
        if t - self.last_save >= SAVE_EVERY:
            self.last_save = t
            self.save()
        return happened

    def _arrived(self, t: float, stats: DayStats, now: datetime | None) -> list[str]:
        happened = []
        away = None if self.away_since is None else t - self.away_since
        self.away_since = None
        if away is None or away >= MAX_BREAK:
            self.at_desk_since = t  # a new session
        elif away >= self.s.break_minutes * 60:
            stats.breaks += 1
            stats.break_seconds += away
            self.at_desk_since = t
            happened.append("back_from_break")
        if self.at_desk_since == t:
            self.stretch_counted_long = False
            self.last_remind = float("-inf")
        if now is not None and self.greeted_day != stats.date:
            self.greeted_day = stats.date
            if stats.desk_seconds < 60:  # really the first time today, not a restart
                happened.append("new_day")
        return happened

    def _remind(self, t: float, stretch: float, stats: DayStats, paused: bool) -> list[str]:
        limit = self.s.remind_after_minutes * 60
        if limit <= 0 or stretch < limit:
            return []
        if not self.stretch_counted_long:
            self.stretch_counted_long = True
            stats.long_stretches += 1
        if paused or t - self.last_remind < self.s.remind_again_minutes * 60:
            return []
        self.last_remind = t
        stats.reminders += 1
        return ["break_due"]

    def _posture(self, state, t, person, dt, stats, paused) -> list[str]:
        if not self.s.posture or state is not State.SEATED or person is None:
            self.posture = None
            self.slouch_since = None
            self.upright_since = None
            if not self.s.posture or state is not State.SEATED:
                self._posture_nudged = False
                self.posture_tier = 0
                self._slouch_nudges = 0
            return []
        reading = posture_reading(person, self.min_score)
        self.posture = self.judge.judge(reading, t)
        if reading is not None and self.judge.baseline is not None and self.judge.baseline > 0:
            height, tilt = reading
            if _valid_height(height) is not None and math.isfinite(tilt):
                pct = (height / self.judge.baseline) * 100.0
                self.last_height_pct = max(0.0, min(150.0, pct))
                self.last_tilt_deg = max(0.0, tilt)
        if self.posture is None:
            return []
        setattr(stats, f"{self.posture}_seconds", getattr(stats, f"{self.posture}_seconds") + dt)
        if self.posture == "upright":
            if self.upright_since is None:
                self.upright_since = t
            if t - self.upright_since >= POSTURE_GRACE:
                self.slouch_since = None
                self.posture_tier = 0
                self._slouch_nudges = 0
                if self._posture_nudged:
                    self._posture_nudged = False
                    return ["posture_fixed"]
            return []
        self.upright_since = None
        if self.slouch_since is None:
            self.slouch_since = t
        wait = self.s.posture_nudge_seconds
        if wait > 0 and not paused:
            elapsed = t - self.slouch_since
            if elapsed >= wait and t - self.last_nudge >= self.s.posture_nudge_again_minutes * 60:
                self.last_nudge = t
                self.slouch_since = t
                self._posture_nudged = True
                self._slouch_nudges += 1
                self.posture_tier = 2 if self._slouch_nudges == 1 else 3
                stats.posture_nudges += 1
                return ["posture_nudge"]
            if self._slouch_nudges == 0 and elapsed >= max(15.0, wait * 0.5):
                self.posture_tier = 1
        return []

    # ----- summaries -----

    def stretch_minutes(self, t: float) -> int:
        if not self.was_at_desk or self.at_desk_since is None:
            return 0
        return round((t - self.at_desk_since) / 60)

    def current(self) -> DayStats:
        """Today so far (or what's counted while the date isn't known yet)."""
        return self.today if self.today is not None else self.pending

    def yesterday(self) -> DayStats | None:
        if self.today is None:
            return None
        before = (date.fromisoformat(self.today.date) - timedelta(days=1)).isoformat()
        stats = self.load_day(before)
        return stats if stats is not None and stats.desk_seconds >= 60 else None

    def weekly_summary(self, today_str: str | None = None) -> tuple[tuple[float, ...], int | None, int]:
        """Last 7 calendar days mapped to Mon..Sun (minutes), weekly weighted upright %, and streak.

        Uses live ``self.current()`` for today so today's bar, upright %, and streak update
        in real time while historical days stay cached in memory (invalidated on ``save()``
        or day change).
        """
        if today_str is not None:
            anchor_str = today_str
            use_live_today = self.today is not None and self.today.date == anchor_str
        elif self.today is not None and self.today.date:
            anchor_str = self.today.date
            use_live_today = True
        else:
            saved = self.days()
            if not saved:
                cur = self.current()
                return (0.0,) * 7, cur.upright_percent, 0
            anchor_str = saved[-1]
            use_live_today = False

        try:
            anchor = date.fromisoformat(anchor_str)
        except ValueError:
            return (0.0,) * 7, None, 0

        cache = self._weekly_cache
        if cache is None or cache[0] != anchor_str or cache[1] != use_live_today:
            mins = [0.0] * 7
            upright_s = 0.0
            posture_s = 0.0
            loaded_by_date: dict[str, DayStats | None] = {}
            start_offset = 1 if use_live_today else 0
            for offset in range(start_offset, 7):
                d = anchor - timedelta(days=offset)
                d_str = d.isoformat()
                st = self.load_day(d_str)
                loaded_by_date[d_str] = st
                if st is not None:
                    mins[d.weekday()] = st.desk_seconds / 60.0
                    upright_s += st.upright_seconds
                    posture_s += st.posture_seconds

            saved_set = set(self.days())
            streak = 0
            offset = 1 if use_live_today else 0
            while True:
                d_str = (anchor - timedelta(days=offset)).isoformat()
                if d_str not in saved_set:
                    break
                if d_str in loaded_by_date:
                    st = loaded_by_date[d_str]
                else:
                    st = self.load_day(d_str)
                if st is None or st.desk_seconds < 60:
                    break
                streak += 1
                offset += 1

            cache = (anchor_str, use_live_today, tuple(mins), upright_s, posture_s, streak)
            self._weekly_cache = cache

        _, _, hist_mins, hist_upright_s, hist_posture_s, hist_streak = cache
        if use_live_today:
            cur = self.current()
            mins_out = list(hist_mins)
            mins_out[anchor.weekday()] = cur.desk_seconds / 60.0
            total_upright = hist_upright_s + cur.upright_seconds
            total_posture = hist_posture_s + cur.posture_seconds
            streak_out = (1 + hist_streak) if cur.desk_seconds >= 60 else 0
            week_mins = tuple(mins_out)
        else:
            week_mins = hist_mins
            total_upright = hist_upright_s
            total_posture = hist_posture_s
            streak_out = hist_streak

        week_upright = round(100 * total_upright / total_posture) if total_posture >= 60 else None
        return week_mins, week_upright, streak_out

    def card(self, title: str, stats: DayStats | None = None) -> Card:
        stats = stats if stats is not None else self.current()
        start = self.s.day_starts_hour
        hours = tuple(round(stats.hours[(start + i) % 24]) for i in range(24))
        return Card(
            title=title, desk_minutes=round(stats.desk_seconds / 60), breaks=stats.breaks,
            longest_minutes=round(stats.longest_stretch_seconds / 60), upright=stats.upright_percent,
            hours=hours,
        )


def day_line(stats: DayStats) -> str:
    """One line for the cable: "DAY 20261221 192 4 82 52" (desk minutes, breaks,
    upright percent or -, longest stretch minutes)."""
    upright = stats.upright_percent
    return (
        f"DAY {stats.date.replace('-', '')} {min(9999, round(stats.desk_seconds / 60))} "
        f"{min(999, stats.breaks)} {'-' if upright is None else upright} "
        f"{min(9999, round(stats.longest_stretch_seconds / 60))}"
    )


def bar(value: float, most: float, width: int = 20) -> str:
    filled = 0 if most <= 0 else round(width * min(1.0, value / most))
    return "#" * filled + "." * (width - filled)


def report(settings: HabitSettings, days: int = 7, today: str | None = None) -> str:
    """The last few days of desk time, breaks and posture, as text (`desk_presence habits`)."""
    tracker = HabitTracker(settings)
    saved = tracker.days()
    if not saved:
        return (f"No habit history yet in {tracker.folder}. It fills in while Buddy watches your desk "
                "(and the PC helper is running, so the Pi knows the date).")
    last = today or saved[-1]
    first = (date.fromisoformat(last) - timedelta(days=days - 1)).isoformat()
    rows = [d for d in saved if first <= d <= last]
    out = [f"Desk habits, last {days} days (numbers only; no pictures are kept)", ""]
    out.append(f"{'':<12}{'at desk':>9}{'breaks':>8}{'longest':>9}{'upright':>9}  first-last")
    loaded = [s for s in (tracker.load_day(d) for d in rows) if s is not None]
    for s in loaded:
        weekday = date.fromisoformat(s.date).strftime("%a %b %d")
        upright = "-" if s.upright_percent is None else f"{s.upright_percent}%"
        hours = f"{s.first_at}-{s.last_at}" if s.first_at else ""
        out.append(
            f"{weekday:<12}{minutes_text(s.desk_seconds / 60):>9}{s.breaks:>8}"
            f"{minutes_text(s.longest_stretch_seconds / 60):>9}{upright:>9}  {hours}"
        )
    if loaded:
        s = loaded[-1]
        most = max(max(s.hours), 1.0)
        out += ["", f"{date.fromisoformat(s.date).strftime('%A %B %d')}, hour by hour (minutes at the desk):"]
        start = settings.day_starts_hour
        for i in range(24):
            h = (start + i) % 24
            if s.hours[h] >= 0.5:
                out.append(f"  {h:02d}:00  {bar(s.hours[h], most)} {round(s.hours[h])}")
        nudges = f". Posture nudges: {s.posture_nudges}" if s.posture_nudges else ""
        out.append(f"  Break reminders: {s.reminders}. Stretches past "
                   f"{round(settings.remind_after_minutes)} min: {s.long_stretches}{nudges}")
        if s.posture_seconds:
            total = s.posture_seconds
            out.append(
                f"  Posture while sitting: upright {round(100 * s.upright_seconds / total)}%, "
                f"slouched {round(100 * s.slouched_seconds / total)}%, leaning {round(100 * s.leaning_seconds / total)}%"
            )
    out += ["", f"Files: {tracker.folder} (one per day, kept {settings.keep_days} days)"]
    return "\n".join(out)
