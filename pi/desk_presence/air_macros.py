"""Steady held finger-count "air macro pad", built on PR #29's hand tracking.

Consumes smoothed HandReading updates (0-5 fingers, hand height, and built-in sign scores)
and triggers only on deliberate, clearly raised, still finger counts:
- Ignores hands resting near the desk or keyboard (`min_hand_y_above_desk`).
- Never fires while actively typing (`typing_grace_seconds`), paused, or when the PC is locked.
- Yields to built-in hand gestures (point-lock, peace play/pause, open-palm pause, thumbs up,
  two-hand poses, waves) and shares a refractory cooldown after any gesture or macro fires.
- Accepts only a fixed allowlist of safe media/audio actions (never arbitrary key injection).
- Practice-mode first: logs `would_macro` and sends nothing until both global `practice_mode`
  and `[air_macros] practice_mode` are false.

Pure standard library (no camera, MediaPipe, network, or disk I/O).
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Callable, Iterable

from .config import AIR_MACRO_ACTIONS, AirMacroSettings

if TYPE_CHECKING:
    from .hands import Hand, HandReading

log = logging.getLogger(__name__)

ALLOWED_ACTIONS: tuple[str, ...] = AIR_MACRO_ACTIONS
LIVE_ACTIONS: frozenset[str] = frozenset(action for action in ALLOWED_ACTIONS if action)

# Built-in MediaPipe hand signs that own dedicated gestures in gestures.py.
CONFLICTING_SIGNS: frozenset[str] = frozenset({"thumbs_up", "palm", "point", "victory"})

# Maximum normalized frame drift allowed while holding a finger count (blocks waves/reaches).
DEFAULT_MAX_MOVEMENT = 0.18

# Short uppercase OLED-safe captions for each allowlisted action.
ACTION_LABELS: dict[str, str] = {
    "media_play_pause": "PLAY/PAUSE",
    "media_next": "NEXT TRACK",
    "media_prev": "PREV TRACK",
    "volume_up": "VOL UP",
    "volume_down": "VOL DOWN",
    "volume_mute": "MUTE AUDIO",
    "mic_mute": "MIC MUTE",
}

_FINGER_FIELDS: tuple[tuple[int, str], ...] = (
    (0, "zero_fingers"),
    (1, "one_finger"),
    (2, "two_fingers"),
    (3, "three_fingers"),
    (4, "four_fingers"),
    (5, "five_fingers"),
)


@dataclass(frozen=True)
class MacroProgress:
    """Live hold progress for UI or diagnostic hold bars."""

    fingers: int
    action: str
    progress: float  # 0.0 to 1.0
    held_seconds: float
    hold_seconds: float


@dataclass(frozen=True)
class MacroTrigger:
    """A completed steady finger-count hold."""

    fingers: int
    action: str
    held_seconds: float
    at: float
    practice: bool


@dataclass(frozen=True)
class MacroDispatchResult:
    """Outcome of handling a completed MacroTrigger."""

    trigger: MacroTrigger
    status: str  # "would_macro", "macro", "macro_no_sink", or "macro_failed"
    transport: str = ""
    error: str = ""


def _is_real_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def validate_settings(settings: AirMacroSettings) -> None:
    """Strict validation of AirMacroSettings (safe for both TOML load and direct construction)."""
    if not isinstance(settings, AirMacroSettings):
        raise ValueError("settings must be an AirMacroSettings instance")
    if not isinstance(settings.enabled, bool):
        raise ValueError("air_macros.enabled must be a bool")
    if not isinstance(settings.practice_mode, bool):
        raise ValueError("air_macros.practice_mode must be a bool")
    if not _is_real_number(settings.hold_seconds) or not (0.1 <= settings.hold_seconds <= 10.0):
        raise ValueError("air_macros.hold_seconds must be a finite number between 0.1 and 10")
    if not _is_real_number(settings.cooldown_seconds) or not (0.0 <= settings.cooldown_seconds <= 60.0):
        raise ValueError("air_macros.cooldown_seconds must be a finite number between 0 and 60")
    if not _is_real_number(settings.grace_seconds) or not (0.0 <= settings.grace_seconds <= 2.0):
        raise ValueError("air_macros.grace_seconds must be a finite number between 0 and 2")
    if not _is_real_number(settings.min_hand_y_above_desk) or not (0.0 <= settings.min_hand_y_above_desk <= 1.0):
        raise ValueError("air_macros.min_hand_y_above_desk must be a finite number between 0 and 1")
    if not _is_real_number(settings.typing_grace_seconds) or not (0.0 <= settings.typing_grace_seconds <= 60.0):
        raise ValueError("air_macros.typing_grace_seconds must be a finite number between 0 and 60")
    for _count, field_name in _FINGER_FIELDS:
        action = getattr(settings, field_name)
        if not isinstance(action, str) or action not in ALLOWED_ACTIONS:
            raise ValueError(
                f"air_macros.{field_name} must be one of {ALLOWED_ACTIONS}, got {action!r}"
            )


def action_map_from(settings: AirMacroSettings) -> dict[int, str]:
    """Return active {finger_count: action} mappings (excluding disabled '' entries)."""
    validate_settings(settings)
    mapping: dict[int, str] = {}
    for count, field_name in _FINGER_FIELDS:
        action = getattr(settings, field_name)
        if action:
            mapping[count] = action
    return mapping


def hold_caption(prog: MacroProgress) -> str:
    """Short uppercase OLED caption for an in-progress air macro hold."""
    label = ACTION_LABELS.get(prog.action, "MACRO")
    caption = f"HOLD {prog.fingers}F: {label}"
    if len(caption) > 20:
        return f"{prog.fingers}F: {label}"
    return caption


def action_caption(result: MacroDispatchResult) -> str:
    """Short uppercase caption for the OLED status strip."""
    label = ACTION_LABELS.get(result.trigger.action, "MACRO")
    if result.status == "would_macro":
        return f"TEST: {label}"
    if result.status == "macro":
        return label
    if result.status == "macro_no_sink":
        return "MACRO NO SINK"
    return "MACRO FAILED"


def format_progress_bar(prog: MacroProgress, width: int = 10) -> str:
    """Render an ASCII hold bar such as `[######....] 60% 3f->mic_mute`."""
    bar_width = max(1, int(width))
    clamped = min(1.0, max(0.0, prog.progress))
    filled = round(clamped * bar_width)
    bar = "#" * filled + "." * (bar_width - filled)
    return f"[{bar}] {round(clamped * 100):3d}% {prog.fingers}f->{prog.action}"


class AirMacroDetector:
    """Steady held finger-count detector with desk-height, typing, gesture, and cooldown guards."""

    def __init__(
        self,
        settings: AirMacroSettings | None = None,
        *,
        global_practice_mode: bool = True,
        min_sign_score: float = 0.6,
        blocked_signs: Iterable[str] | None = None,
        max_movement: float = DEFAULT_MAX_MOVEMENT,
    ) -> None:
        cfg = AirMacroSettings() if settings is None else settings
        validate_settings(cfg)
        if not isinstance(global_practice_mode, bool):
            raise ValueError("global_practice_mode must be a bool")
        if not _is_real_number(min_sign_score) or not (0.0 <= min_sign_score <= 1.0):
            raise ValueError("min_sign_score must be a finite number between 0 and 1")
        if not _is_real_number(max_movement) or not (0.0 < max_movement <= 2.0):
            raise ValueError("max_movement must be a finite number in (0, 2]")

        self.s = cfg
        self.global_practice_mode = global_practice_mode
        self.min_sign_score = float(min_sign_score)
        self.blocked_signs: frozenset[str] = (
            CONFLICTING_SIGNS if blocked_signs is None else frozenset(blocked_signs)
        )
        self.max_movement = float(max_movement)
        self._action_map: dict[int, str] = action_map_from(cfg)

        self._candidate: int | None = None
        self._hold_since: float = 0.0
        self._last_match_at: float = float("-inf")
        self._positions: list[tuple[float, float]] = []
        self._fired_fingers: int | None = None
        self._fired_last_seen: float = float("-inf")
        self._quiet_until: float = float("-inf")
        self._last_now: float = float("-inf")

    @property
    def action_map(self) -> dict[int, str]:
        """Copy of the active {fingers: action} map."""
        return dict(self._action_map)

    @property
    def effective_practice_mode(self) -> bool:
        """True unless BOTH global practice_mode and [air_macros] practice_mode are false."""
        return bool(self.global_practice_mode or self.s.practice_mode)

    @property
    def quiet_until(self) -> float:
        return self._quiet_until

    def is_typing(self, input_age: float | None) -> bool:
        """True when keyboard/mouse activity is within typing_grace_seconds."""
        grace = self.s.typing_grace_seconds
        if grace <= 0.0 or input_age is None or not _is_real_number(input_age):
            return False
        return max(0.0, float(input_age)) < grace

    def cooling_down(self, now: float) -> bool:
        """True while the shared refractory cooldown is still active."""
        if not _is_real_number(now):
            return False
        return float(now) + 1e-9 < self._quiet_until

    def note_cooldown(self, now: float, seconds: float | None = None) -> None:
        """Enter (or extend) refractory cooldown and clear any hold in progress."""
        if not _is_real_number(now):
            return
        duration = self.s.cooldown_seconds if seconds is None else seconds
        if not _is_real_number(duration) or duration < 0.0:
            return
        self._quiet_until = max(self._quiet_until, float(now) + float(duration))
        self._reset_hold()

    def reset(self) -> None:
        """Clear any in-progress hold and re-arm state (preserves active cooldown)."""
        self._reset_hold()
        self._fired_fingers = None
        self._fired_last_seen = float("-inf")

    def _reset_hold(self) -> None:
        self._candidate = None
        self._hold_since = 0.0
        self._last_match_at = float("-inf")
        self._positions.clear()

    def _select_candidate(
        self,
        reading: HandReading | None,
        person_shoulder_y: float | None = None,
    ) -> tuple[Hand | None, int | None]:
        if reading is None:
            return None, None
        hands = getattr(reading, "hands", None)
        if not hands:
            return None, None

        max_hand_y: float | None = None
        if _is_real_number(person_shoulder_y):
            sy = float(person_shoulder_y)
            if 0.0 < sy <= 1.0:
                max_hand_y = min(1.0, sy + 0.08)

        raised: list[Hand] = []
        for h in hands:
            if not (_is_real_number(h.x) and _is_real_number(h.y)):
                continue
            x, y = float(h.x), float(h.y)
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                continue
            if max_hand_y is not None and y > max_hand_y + 1e-9:
                continue
            height_above_desk = 1.0 - y
            if height_above_desk + 1e-9 >= self.s.min_hand_y_above_desk:
                raised.append(h)

        # Require exactly one clearly raised hand (0 = resting on desk; 2+ = stretching/two-hand pose).
        if len(raised) != 1:
            return None, None

        hand = raised[0]
        # Yield to any active built-in hand sign above min_sign_score.
        if (
            hand.sign in self.blocked_signs
            and _is_real_number(hand.score)
            and float(hand.score) + 1e-9 >= self.min_sign_score
        ):
            return None, None

        fingers = hand.fingers
        if isinstance(fingers, bool) or not isinstance(fingers, int) or not (0 <= fingers <= 5):
            return None, None
        if fingers not in self._action_map:
            return None, None
        return hand, fingers

    def update(
        self,
        reading: HandReading | None,
        now: float,
        *,
        input_age: float | None = None,
        typing: bool | None = None,
        paused: bool = False,
        pc_locked: bool | None = False,
        gesture_fired: bool = False,
        gesture_in_progress: bool = False,
        wave_active: bool = False,
        person_shoulder_y: float | None = None,
    ) -> MacroTrigger | None:
        """Advance the detector with one HandReading frame; return MacroTrigger when fired."""
        if not _is_real_number(now):
            return None
        now = float(now)
        if now < self._last_now:
            self._reset_hold()
            return None
        self._last_now = now

        if gesture_fired:
            self.note_cooldown(now)
            return None

        actively_typing = self.is_typing(input_age) if typing is None else bool(typing)
        if not self.s.enabled or not self._action_map or paused or pc_locked is True:
            self.reset()
            return None
        if actively_typing or gesture_in_progress or wave_active:
            self._reset_hold()
            return None

        hand, count = self._select_candidate(reading, person_shoulder_y=person_shoulder_y)

        # Re-arm once the user lowers their hand or changes count past the grace window.
        if self._fired_fingers is not None:
            if count == self._fired_fingers:
                self._fired_last_seen = now
            elif now - self._fired_last_seen > self.s.grace_seconds + 1e-9:
                self._fired_fingers = None

        if self.cooling_down(now):
            self._reset_hold()
            return None

        if hand is None or count is None:
            if self._candidate is not None and now - self._last_match_at > self.s.grace_seconds + 1e-9:
                self._reset_hold()
            return None

        if count == self._fired_fingers:
            self._reset_hold()
            return None

        if self._candidate is None:
            self._candidate = count
            self._hold_since = now
            self._last_match_at = now
            self._positions = [(float(hand.x), float(hand.y))]
        elif count != self._candidate:
            if now - self._last_match_at <= self.s.grace_seconds + 1e-9:
                # Brief single-frame count flicker: keep current hold alive, do not trigger.
                return None
            self._candidate = count
            self._hold_since = now
            self._last_match_at = now
            self._positions = [(float(hand.x), float(hand.y))]
        else:
            self._last_match_at = now
            self._positions.append((float(hand.x), float(hand.y)))
            xs = [p[0] for p in self._positions]
            ys = [p[1] for p in self._positions]
            if (max(xs) - min(xs) > self.max_movement) or (max(ys) - min(ys) > self.max_movement):
                # Hand is moving (e.g. waving or reaching): restart hold from its new position.
                self._hold_since = now
                self._positions = [(float(hand.x), float(hand.y))]
                return None

        elapsed = now - self._hold_since
        if elapsed + 1e-9 >= self.s.hold_seconds:
            action = self._action_map[count]
            trigger = MacroTrigger(
                fingers=count,
                action=action,
                held_seconds=round(elapsed, 3),
                at=now,
                practice=self.effective_practice_mode,
            )
            self._fired_fingers = count
            self._fired_last_seen = now
            self._quiet_until = max(self._quiet_until, now + self.s.cooldown_seconds)
            self._reset_hold()
            return trigger
        return None

    def progress(self, now: float) -> MacroProgress | None:
        """Current hold progress (0.0..1.0, finger count, action), or None when idle."""
        if (
            not self.s.enabled
            or not _is_real_number(now)
            or self._candidate is None
            or self._candidate == self._fired_fingers
            or self._candidate not in self._action_map
            or self.cooling_down(now)
            or float(now) - self._last_match_at > self.s.grace_seconds + 1e-9
        ):
            return None
        elapsed = max(0.0, float(now) - self._hold_since)
        ratio = min(1.0, elapsed / self.s.hold_seconds)
        return MacroProgress(
            fingers=self._candidate,
            action=self._action_map[self._candidate],
            progress=ratio,
            held_seconds=elapsed,
            hold_seconds=self.s.hold_seconds,
        )


class AirMacroDispatcher:
    """Practice-first dispatcher for allowlisted air macro actions."""

    def __init__(
        self,
        settings: AirMacroSettings | None = None,
        *,
        global_practice_mode: bool = True,
        handler: Callable[[str], bool | None] | None = None,
        fallback_handler: Callable[[str], str | None] | None = None,
    ) -> None:
        cfg = AirMacroSettings() if settings is None else settings
        validate_settings(cfg)
        if not isinstance(global_practice_mode, bool):
            raise ValueError("global_practice_mode must be a bool")
        self.s = cfg
        self.global_practice_mode = global_practice_mode
        self.handler = handler
        self.fallback_handler = fallback_handler

    def is_practice(self, global_practice_mode: bool | None = None) -> bool:
        global_flag = self.global_practice_mode if global_practice_mode is None else bool(global_practice_mode)
        return bool(global_flag or self.s.practice_mode)

    def dispatch(
        self,
        trigger: MacroTrigger,
        *,
        events=None,
        global_practice_mode: bool | None = None,
    ) -> MacroDispatchResult:
        """Execute (or log in practice mode) a validated allowlisted macro action."""
        if trigger.action not in LIVE_ACTIONS:
            raise ValueError(f"Refusing unallowlisted air macro action: {trigger.action!r}")

        practice = self.is_practice(global_practice_mode)
        resolved = replace(trigger, practice=practice)
        held = round(resolved.held_seconds, 2)

        if practice:
            if events is not None:
                events.write(
                    "would_macro",
                    fingers=resolved.fingers,
                    action=resolved.action,
                    held_seconds=held,
                )
            log.info(
                "Practice mode: would run air macro %s (%d fingers held %.2fs)",
                resolved.action, resolved.fingers, held,
            )
            return MacroDispatchResult(trigger=resolved, status="would_macro", transport="practice")

        if self.handler is not None:
            try:
                handled = self.handler(resolved.action)
            except Exception as e:
                log.warning("Air macro %s failed: %s", resolved.action, e)
                if events is not None:
                    events.write(
                        "macro_failed",
                        fingers=resolved.fingers,
                        action=resolved.action,
                        held_seconds=held,
                        error=str(e),
                    )
                return MacroDispatchResult(
                    trigger=resolved, status="macro_failed", transport="handler", error=str(e),
                )
            if handled is not False:
                if events is not None:
                    events.write(
                        "macro",
                        fingers=resolved.fingers,
                        action=resolved.action,
                        held_seconds=held,
                        transport="handler",
                    )
                return MacroDispatchResult(trigger=resolved, status="macro", transport="handler")

        if self.fallback_handler is not None:
            try:
                transport = self.fallback_handler(resolved.action)
            except Exception as e:
                log.warning("Air macro %s fallback failed: %s", resolved.action, e)
                if events is not None:
                    events.write(
                        "macro_failed",
                        fingers=resolved.fingers,
                        action=resolved.action,
                        held_seconds=held,
                        error=str(e),
                    )
                return MacroDispatchResult(
                    trigger=resolved, status="macro_failed", transport="fallback", error=str(e),
                )
            if transport:
                if events is not None:
                    events.write(
                        "macro",
                        fingers=resolved.fingers,
                        action=resolved.action,
                        held_seconds=held,
                        transport=transport,
                    )
                return MacroDispatchResult(trigger=resolved, status="macro", transport=transport)

        log.info(
            "Air macro %s (%d fingers) has no live transport configured",
            resolved.action, resolved.fingers,
        )
        if events is not None:
            events.write(
                "macro_no_sink",
                fingers=resolved.fingers,
                action=resolved.action,
                held_seconds=held,
            )
        return MacroDispatchResult(trigger=resolved, status="macro_no_sink", transport="none")
