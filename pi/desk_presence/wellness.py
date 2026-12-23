"""Eye-health coaching, yawn/drowsiness alerts, and active blink liveness.

Uses only the blendshape numbers already produced by MediaPipe's face landmarker in
face_worker.py (zero extra model inference, zero saved pictures, zero network calls).

Four pieces, all starting in practice mode (log only):
1. Bilateral blink counter with hysteresis: counts natural two-eye blinks while rejecting
   1-eye winks, short noise spikes, and sustained eye closures.
2. Blink-rate & 20-20-20 eye-rest coach: tracks rolling blinks per minute while facing the
   screen, warns on sustained low blink rate, and suggests a 20-second look-away break
   every 20 minutes (resets automatically once you look away or leave for 20 seconds).
3. Yawn & drowsiness detection: detects sustained jaw opening (filtering out talking and
   smiling) plus prolonged eyelid droop (PERCLOS) and slow closures.
4. Active blink liveness for face unlock: optional check that a natural bilateral blink
   happened during the current face-unlock window, rejecting static photos and screens.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

from .config import WellnessSettings
from .expressions import FaceReading

# Ignore stream gaps longer than this when measuring short gestures like yawns/closures.
SHORT_GAP_SECONDS = 1.5
# Minimum fraction of the evaluation window needed before flagging low blink rate.
MIN_WINDOW_COVERAGE = 0.85


def _clamp01(value: float) -> float:
    if not math.isfinite(value):
        return 0.0
    return 0.0 if value < 0.0 else 1.0 if value > 1.0 else value


@dataclass(frozen=True)
class WellnessDecision:
    """One event to write to the event log (never presses keyboard keys)."""

    action: str
    details: dict = field(default_factory=dict)


@dataclass(frozen=True)
class WellnessSnapshot:
    """Current numeric wellness readings for diagnostics (no pictures or secrets)."""

    facing_screen: bool
    total_blinks: int
    blinks_per_minute: float | None
    screen_stare_seconds: float
    away_rest_seconds: float
    perclos: float | None
    slow_closure_seconds: float
    yawns_in_window: int
    liveness_ok: bool
    eye_closed: float | None
    jaw_open: float | None


class BlinkCounter:
    """Counts natural bilateral blinks using open -> closed -> open hysteresis.

    Requires seeing both eyes open first, then both eyes closed symmetrically, then both
    eyes open again within [min_seconds, max_seconds]. This filters out 1-eye winks,
    single-frame spikes, static closed-eye photos, and long eye closures.
    """

    def __init__(
        self,
        *,
        close_threshold: float = 0.55,
        open_threshold: float = 0.25,
        min_seconds: float = 0.08,
        max_seconds: float = 0.70,
        max_asymmetry: float = 0.35,
        window_seconds: float = 60.0,
    ):
        self.close_threshold = float(close_threshold)
        self.open_threshold = float(open_threshold)
        self.min_seconds = float(min_seconds)
        self.max_seconds = float(max_seconds)
        self.max_asymmetry = float(max_asymmetry)
        self.window_seconds = float(window_seconds)
        self._state = "unknown"  # "unknown" -> "open" -> "closed" -> "open"
        self._closed_since: float | None = None
        self._last_seen_at: float | None = None
        self._blink_times: deque[float] = deque()
        self.total_blinks = 0
        self.last_blink_at: float | None = None

    def reset_state(self) -> None:
        """Reset in-progress blink transition without clearing historical counts."""
        self._state = "unknown"
        self._closed_since = None

    def prune(self, now: float) -> None:
        cutoff = now - self.window_seconds
        while self._blink_times and self._blink_times[0] < cutoff:
            self._blink_times.popleft()

    def recent_count(self, now: float) -> int:
        self.prune(now)
        return len(self._blink_times)

    def update(
        self,
        blink_left: float,
        blink_right: float,
        now: float,
        *,
        max_gap: float | None = None,
    ) -> bool:
        """Process one bilateral eye-closure reading; returns True if a blink completed."""
        if not (math.isfinite(blink_left) and math.isfinite(blink_right) and math.isfinite(now)):
            self.reset_state()
            return False
        left = _clamp01(blink_left)
        right = _clamp01(blink_right)

        if self._last_seen_at is not None:
            dt = now - self._last_seen_at
            if dt < 0.0:
                return False
            gap_limit = max(1.0, self.max_seconds + 0.5) if max_gap is None else max_gap
            if dt > gap_limit:
                self.reset_state()
        self._last_seen_at = now

        both_open = max(left, right) <= self.open_threshold
        both_closed = (
            min(left, right) >= self.close_threshold
            and abs(left - right) <= self.max_asymmetry
        )
        strong_asymmetry = abs(left - right) > max(self.max_asymmetry, 0.45)

        if both_open:
            completed = False
            if self._state == "closed" and self._closed_since is not None:
                duration = now - self._closed_since
                if self.min_seconds <= duration + 1e-9 and duration <= self.max_seconds + 1e-9:
                    self.total_blinks += 1
                    self.last_blink_at = now
                    self._blink_times.append(now)
                    self.prune(now)
                    completed = True
            self._state = "open"
            self._closed_since = None
            return completed

        if both_closed:
            if self._state == "open":
                self._state = "closed"
                self._closed_since = now
            return False

        if strong_asymmetry and self._state == "closed":
            # Transitioned from both closed into a one-eyed wink rather than reopening cleanly.
            self.reset_state()
        return False


class WellnessMonitor:
    """Tracks eye strain, 20-20-20 breaks, yawns/drowsiness, and active blink liveness."""

    def __init__(self, settings: WellnessSettings):
        self.s = settings
        self.blinks = BlinkCounter(
            close_threshold=settings.blink_close_threshold,
            open_threshold=settings.blink_open_threshold,
            min_seconds=settings.blink_min_seconds,
            max_seconds=settings.blink_max_seconds,
            max_asymmetry=settings.blink_max_asymmetry,
            window_seconds=settings.blink_rate_window_seconds,
        )
        self._last_time: float | None = None

        # Eye-strain & 20-20-20 state.
        self.screen_stare_seconds = 0.0
        self.away_rest_seconds = 0.0
        self._was_facing_screen = False
        self._active_samples: deque[tuple[float, float]] = deque()
        self._screen_blink_times: deque[float] = deque()
        self._last_eye_rest_reminder_at: float | None = None
        self._last_low_blink_at: float | None = None

        # Yawn & drowsiness state.
        self._last_drowsy_reading_at: float | None = None
        self._yawn_since: float | None = None
        self._yawn_peak = 0.0
        self._yawn_fired = False
        self._last_yawn_at = float("-inf")
        self._yawn_times: deque[float] = deque()
        self._perclos_samples: deque[tuple[float, float, bool]] = deque()
        self._slow_closure_since: float | None = None
        self._last_drowsy_at: float | None = None

        # Active blink liveness state (per unlock return attempt).
        self._was_wanting_faces = False
        self._liveness_started_at: float | None = None
        self._liveness_blink_at: float | None = None
        self._liveness_ok_logged = False
        self._liveness_block_logged = False
        self._liveness_unavailable_logged = False
        self._last_liveness_block_log_at = float("-inf")

        # Last observed reading numbers for diagnostics.
        self._last_eye_closed: float | None = None
        self._last_jaw_open: float | None = None

    def is_facing_screen(self, reading: FaceReading) -> bool:
        """Whether the head and gaze are roughly directed toward the desk monitor."""
        if not all(math.isfinite(v) for v in (reading.turn, reading.nod, reading.gaze_away)):
            return False
        return (
            abs(reading.turn - 0.5) <= self.s.screen_max_turn
            and self.s.screen_min_nod <= reading.nod <= self.s.screen_max_nod
            and reading.gaze_away <= self.s.screen_max_gaze_away
        )

    def liveness_ok(self, now: float) -> bool:
        """True if a natural bilateral blink occurred within the current unlock window."""
        if not self._was_wanting_faces or self._liveness_blink_at is None:
            return False
        age = now - self._liveness_blink_at
        return -1e-9 <= age <= self.s.liveness_window_seconds + 1e-9

    def _reset_liveness(self) -> None:
        self._was_wanting_faces = False
        self._liveness_started_at = None
        self._liveness_blink_at = None
        self._liveness_ok_logged = False
        self._liveness_block_logged = False
        self._liveness_unavailable_logged = False

    def _reset_eye_rest(self) -> None:
        self.screen_stare_seconds = 0.0
        self._active_samples.clear()
        self._screen_blink_times.clear()
        self._last_eye_rest_reminder_at = None
        self._last_low_blink_at = None

    def _reset_short_drowsy(self) -> None:
        self._last_drowsy_reading_at = None
        self._yawn_since = None
        self._yawn_peak = 0.0
        self._yawn_fired = False
        self._slow_closure_since = None

    def _prune_screen_windows(self, now: float) -> None:
        cutoff = now - self.s.blink_rate_window_seconds
        while self._active_samples and self._active_samples[0][0] < cutoff:
            self._active_samples.popleft()
        while self._screen_blink_times and self._screen_blink_times[0] < cutoff:
            self._screen_blink_times.popleft()

    def _prune_perclos(self, now: float) -> None:
        cutoff = now - self.s.drowsy_perclos_window_seconds
        while self._perclos_samples and self._perclos_samples[0][0] < cutoff:
            self._perclos_samples.popleft()

    def _prune_yawns(self, now: float) -> None:
        cutoff = now - self.s.drowsy_yawns_window_minutes * 60.0
        while self._yawn_times and self._yawn_times[0] < cutoff:
            self._yawn_times.popleft()

    def _active_looking_seconds(self, now: float) -> float:
        self._prune_screen_windows(now)
        return sum(dt for _, dt in self._active_samples)

    def blinks_per_minute(self, now: float) -> float | None:
        """Rolling blinks/minute while facing the screen, or None until enough data exists."""
        active_s = self._active_looking_seconds(now)
        min_display = min(10.0, self.s.blink_rate_window_seconds)
        if active_s < min_display:
            return None
        return len(self._screen_blink_times) * (60.0 / active_s)

    def _compute_perclos(self, now: float) -> tuple[float | None, float]:
        self._prune_perclos(now)
        total_s = sum(dt for _, dt, _ in self._perclos_samples)
        if total_s <= 0.0:
            return None, 0.0
        closed_s = sum(dt for _, dt, closed in self._perclos_samples if closed)
        return closed_s / total_s, total_s

    def snapshot(self, now: float) -> WellnessSnapshot:
        """Current numeric wellness summary (no images or secrets)."""
        perclos, _ = self._compute_perclos(now)
        self._prune_yawns(now)
        slow_dur = 0.0 if self._slow_closure_since is None else max(0.0, now - self._slow_closure_since)
        return WellnessSnapshot(
            facing_screen=self._was_facing_screen,
            total_blinks=self.blinks.total_blinks,
            blinks_per_minute=self.blinks_per_minute(now),
            screen_stare_seconds=self.screen_stare_seconds,
            away_rest_seconds=self.away_rest_seconds,
            perclos=perclos,
            slow_closure_seconds=slow_dur,
            yawns_in_window=len(self._yawn_times),
            liveness_ok=self.liveness_ok(now),
            eye_closed=self._last_eye_closed,
            jaw_open=self._last_jaw_open,
        )

    def note_unlock_decision(
        self,
        unlock_action: str,
        now: float,
        *,
        global_practice: bool = True,
        sensor_available: bool = True,
    ) -> WellnessDecision | None:
        """Called when UnlockPolicy emits unlock/would_unlock so practice mode never misses
        logging would_block_unlock_no_blink when face matching finishes quickly."""
        if (
            not self.s.enabled
            or not self.s.require_blink_liveness
            or not sensor_available
            or not self._was_wanting_faces
            or not math.isfinite(now)
        ):
            return None
        if self.liveness_ok(now) or self._liveness_block_logged:
            return None
        live = (not global_practice) and (not self.s.practice_mode)
        self._liveness_block_logged = True
        self._last_liveness_block_log_at = now
        waited = max(0.0, now - (self._liveness_started_at or now))
        action = "unlock_blocked_no_blink" if live else "would_block_unlock_no_blink"
        return WellnessDecision(
            action=action,
            details={
                "waited_seconds": round(waited, 2),
                "window_seconds": self.s.liveness_window_seconds,
                "unlock_action": unlock_action,
                "practice": not live,
            },
        )

    def step(
        self,
        obs,
        reading: FaceReading | None,
        *,
        want_faces: bool = False,
        paused: bool = False,
        pc_locked: bool | None = False,
        global_practice: bool = True,
        sensor_available: bool = True,
    ) -> tuple[bool, list[WellnessDecision]]:
        """Process one camera observation and face reading.

        Returns ``(block_unlock, decisions)`` where ``block_unlock`` is True only when
        active blink liveness is enabled in live mode and no natural bilateral blink has
        been observed within the current unlock window.
        """
        decisions: list[WellnessDecision] = []
        if not self.s.enabled:
            return False, decisions

        now = float(obs.time)
        if not math.isfinite(now):
            return False, decisions
        live = (not global_practice) and (not self.s.practice_mode)
        state = obs.state.value  # "seated", "stood_up", "away", "too_dark"

        if self._last_time is not None and now < self._last_time:
            block = (
                live
                and want_faces
                and not paused
                and state == "seated"
                and self.s.require_blink_liveness
                and sensor_available
                and not self.liveness_ok(now)
            )
            return block, decisions
        dt = 0.0 if self._last_time is None else now - self._last_time
        self._last_time = now

        if reading is not None:
            self._last_eye_closed = _clamp01(min(reading.blink_a, reading.blink_b))
            self._last_jaw_open = _clamp01(reading.jaw_open)
        else:
            self._last_eye_closed = None
            self._last_jaw_open = None

        in_seated_session = (state == "seated") and (not paused) and (pc_locked is not True)
        in_liveness_session = want_faces and (not paused) and (state == "seated")
        facing_screen = in_seated_session and (reading is not None) and self.is_facing_screen(reading)

        # 1. Start or reset the per-return active blink liveness window.
        if not in_liveness_session:
            self._reset_liveness()
        elif not self._was_wanting_faces:
            self._was_wanting_faces = True
            self._liveness_started_at = now
            self._liveness_blink_at = None
            self._liveness_ok_logged = False
            self._liveness_block_logged = False
            self._liveness_unavailable_logged = False
            # Require a fresh open -> closed -> open blink inside this unlock attempt.
            self.blinks.reset_state()

        # 2. Update the bilateral blink counter once per step.
        blinked = False
        track_blinks = in_seated_session or (
            in_liveness_session and self.s.require_blink_liveness and sensor_available
        )
        if track_blinks:
            if reading is None:
                self.blinks.reset_state()
            else:
                blinked = self.blinks.update(reading.blink_a, reading.blink_b, now)
                if blinked and facing_screen:
                    self._screen_blink_times.append(now)
                    self._prune_screen_windows(now)
        else:
            self.blinks.reset_state()

        # 3. Active blink liveness evaluation.
        block_unlock = False
        if in_liveness_session and self.s.require_blink_liveness:
            if not sensor_available:
                if not self._liveness_unavailable_logged:
                    self._liveness_unavailable_logged = True
                    decisions.append(
                        WellnessDecision("wellness_liveness_unavailable", {"practice": not live})
                    )
            else:
                if blinked:
                    self._liveness_blink_at = now
                    self._liveness_block_logged = False
                    if not self._liveness_ok_logged:
                        self._liveness_ok_logged = True
                        elapsed = max(0.0, now - (self._liveness_started_at or now))
                        decisions.append(
                            WellnessDecision(
                                "liveness_blink_ok",
                                {"elapsed_seconds": round(elapsed, 2), "practice": not live},
                            )
                        )
                ok = self.liveness_ok(now)
                if not ok and self._liveness_blink_at is not None:
                    self._liveness_ok_logged = False
                block_unlock = live and (not ok)
                waited = max(0.0, now - (self._liveness_started_at or now))
                grace = min(self.s.liveness_grace_seconds, self.s.liveness_window_seconds)
                if (not ok) and waited + 1e-9 >= grace:
                    cooldown_ok = (now - self._last_liveness_block_log_at) + 1e-9 >= self.s.liveness_log_cooldown_seconds
                    if (not self._liveness_block_logged) and cooldown_ok:
                        self._liveness_block_logged = True
                        self._last_liveness_block_log_at = now
                        action = "unlock_blocked_no_blink" if live else "would_block_unlock_no_blink"
                        decisions.append(
                            WellnessDecision(
                                action,
                                {
                                    "waited_seconds": round(waited, 2),
                                    "window_seconds": self.s.liveness_window_seconds,
                                    "practice": not live,
                                },
                            )
                        )

        # While paused, freeze eye-strain and drowsiness timers without emitting reminders.
        if paused:
            self._was_facing_screen = False
            self._reset_short_drowsy()
            return block_unlock, decisions

        # 4. 20-20-20 screen-stare tracking and automatic eye-rest reset.
        if facing_screen:
            self.away_rest_seconds = 0.0
            if dt > self.s.eye_rest_break_seconds:
                self._reset_eye_rest()
            elif self._was_facing_screen and dt > 0.0:
                self.screen_stare_seconds += dt
                self._active_samples.append((now, dt))
            self._was_facing_screen = True
            self._prune_screen_windows(now)

            if self.s.eye_rest_interval_minutes > 0.0:
                interval_s = self.s.eye_rest_interval_minutes * 60.0
                cooldown_s = self.s.eye_rest_cooldown_minutes * 60.0
                if self.screen_stare_seconds + 1e-9 >= interval_s and (
                    self._last_eye_rest_reminder_at is None
                    or (now - self._last_eye_rest_reminder_at) + 1e-9 >= cooldown_s
                ):
                    self._last_eye_rest_reminder_at = now
                    bpm = self.blinks_per_minute(now)
                    details = {
                        "stare_minutes": round(self.screen_stare_seconds / 60.0, 1),
                        "rest_seconds": round(self.s.eye_rest_break_seconds, 1),
                        "practice": not live,
                    }
                    if bpm is not None:
                        details["blinks_per_minute"] = round(bpm, 1)
                    action = "remind_eyes" if live else "would_remind_eyes"
                    decisions.append(WellnessDecision(action, details))

            # 5. Low blink-rate warning while actively facing the screen.
            if self.s.low_blink_rate_per_min > 0.0:
                active_s = self._active_looking_seconds(now)
                required_active = min(
                    self.s.low_blink_min_looking_seconds, self.s.blink_rate_window_seconds
                ) * MIN_WINDOW_COVERAGE
                if (
                    self.screen_stare_seconds + 1e-9 >= self.s.low_blink_min_looking_seconds
                    and active_s + 1e-9 >= required_active
                    and active_s > 0.0
                ):
                    blinks_in_win = len(self._screen_blink_times)
                    bpm = blinks_in_win * (60.0 / active_s)
                    if bpm < self.s.low_blink_rate_per_min:
                        cooldown_s = self.s.low_blink_cooldown_minutes * 60.0
                        if (
                            self._last_low_blink_at is None
                            or (now - self._last_low_blink_at) + 1e-9 >= cooldown_s
                        ):
                            self._last_low_blink_at = now
                            decisions.append(
                                WellnessDecision(
                                    "low_blink_rate",
                                    {
                                        "blinks_per_minute": round(bpm, 1),
                                        "blinks": blinks_in_win,
                                        "window_seconds": round(active_s, 1),
                                        "practice": not live,
                                    },
                                )
                            )
        else:
            self._was_facing_screen = False
            if dt > 0.0:
                self.away_rest_seconds += dt
                if self.away_rest_seconds + 1e-9 >= self.s.eye_rest_break_seconds:
                    self._reset_eye_rest()

        # 6. Yawn and drowsiness detection (PERCLOS + slow eye closure + repeated yawns).
        if not in_seated_session or reading is None:
            self._reset_short_drowsy()
            if state == "away":
                self._perclos_samples.clear()
                self._yawn_times.clear()
            return block_unlock, decisions

        reading_dt = 0.0 if self._last_drowsy_reading_at is None else now - self._last_drowsy_reading_at
        self._last_drowsy_reading_at = now
        if reading_dt > SHORT_GAP_SECONDS:
            self._yawn_since = None
            self._yawn_peak = 0.0
            self._yawn_fired = False
            self._slow_closure_since = None
            reading_dt = 0.0

        # 6a. Yawn detection: sustained jawOpen without a big smile.
        jaw = _clamp01(reading.jaw_open)
        smile = _clamp01(reading.smile)
        if jaw >= self.s.yawn_jaw_threshold and smile <= self.s.yawn_max_smile:
            if self._yawn_since is None:
                self._yawn_since = now
                self._yawn_peak = jaw
                self._yawn_fired = False
            else:
                self._yawn_peak = max(self._yawn_peak, jaw)
            yawn_dur = now - self._yawn_since
            if (
                not self._yawn_fired
                and yawn_dur + 1e-9 >= self.s.yawn_min_seconds
                and (now - self._last_yawn_at) + 1e-9 >= self.s.yawn_cooldown_seconds
            ):
                self._yawn_fired = True
                self._last_yawn_at = now
                self._yawn_times.append(now)
                self._prune_yawns(now)
                decisions.append(
                    WellnessDecision(
                        "yawn_detected",
                        {
                            "duration_seconds": round(yawn_dur, 2),
                            "peak_jaw_open": round(self._yawn_peak, 3),
                            "yawns_in_window": len(self._yawn_times),
                            "practice": not live,
                        },
                    )
                )
        else:
            self._yawn_since = None
            self._yawn_peak = 0.0
            self._yawn_fired = False

        # 6b. Eyelid droop (PERCLOS) and slow bilateral closures.
        eye_closed = _clamp01(min(reading.blink_a, reading.blink_b))
        eyes_droopy = eye_closed >= self.s.drowsy_eye_threshold
        if reading_dt > 0.0:
            self._perclos_samples.append((now, reading_dt, eyes_droopy))
        perclos, perclos_obs_s = self._compute_perclos(now)
        self._prune_yawns(now)

        if eyes_droopy:
            if self._slow_closure_since is None:
                self._slow_closure_since = now
            slow_dur = now - self._slow_closure_since
        else:
            self._slow_closure_since = None
            slow_dur = 0.0

        drowsy_reason: str | None = None
        if self.s.drowsy_slow_closure_seconds > 0.0 and slow_dur + 1e-9 >= self.s.drowsy_slow_closure_seconds:
            drowsy_reason = "slow_eye_closure"
        elif (
            self.s.drowsy_perclos_threshold > 0.0
            and perclos is not None
            and perclos_obs_s + 1e-9 >= min(30.0, self.s.drowsy_perclos_window_seconds * 0.5)
            and perclos + 1e-9 >= self.s.drowsy_perclos_threshold
        ):
            drowsy_reason = "perclos"
        elif self.s.drowsy_yawns_count > 0 and len(self._yawn_times) >= self.s.drowsy_yawns_count:
            drowsy_reason = "repeated_yawns"

        if drowsy_reason is not None:
            cooldown_s = self.s.drowsy_cooldown_minutes * 60.0
            if self._last_drowsy_at is None or (now - self._last_drowsy_at) + 1e-9 >= cooldown_s:
                self._last_drowsy_at = now
                action = "drowsy_nudge" if live else "would_nudge_drowsy"
                decisions.append(
                    WellnessDecision(
                        action,
                        {
                            "reason": drowsy_reason,
                            "perclos": None if perclos is None else round(perclos, 3),
                            "slow_closure_seconds": round(slow_dur, 2),
                            "yawns_in_window": len(self._yawn_times),
                            "practice": not live,
                        },
                    )
                )

        return block_unlock, decisions
