"""Turns each camera frame into a simple observation: seated, stood up, away or too dark."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .config import PresenceSettings, SecondPersonSettings
from .pose import Frame, Person, same_person


class State(str, Enum):
    SEATED = "seated"
    STOOD_UP = "stood_up"
    AWAY = "away"
    TOO_DARK = "too_dark"


@dataclass
class Observation:
    time: float
    state: State
    # Another person of meaningful size is in view, besides you.
    second_person: bool = False


# Once it's too dark, the light has to get this much brighter than min_lux to count as light
# again, and once you're standing your shoulders have to drop to this share of stand_rise to
# count as sitting. Without the margins, being right at the limit flips back and forth.
LIGHT_MARGIN = 1.25
SIT_SHARE = 0.7


class SteadyState:
    """The state with flickers taken out, for everything except the lock countdown.

    The pose model loses you for a frame or two many times an hour, and catches ghosts in
    an empty room. You only count as away after `flicker_seconds` without a body, as back
    after `return_confirm_seconds` in view, and as standing or sitting after
    CHANGE_SECONDS. LockPolicy gets the camera's own view, so this never delays a lock.
    Darkness counts at once.
    """

    CHANGE_SECONDS = 0.5

    def __init__(self, presence: PresenceSettings):
        self.p = presence
        self.state: State | None = None
        self._next: State | None = None
        self._since = 0.0

    def update(self, obs: Observation) -> Observation:
        new = obs.state
        if self.state is None or State.TOO_DARK in (self.state, new) or self.p.flicker_seconds <= 0:
            self.state, self._next = new, None
        elif new is self.state:
            self._next = None
        else:
            # Coming back counts from the first frame in view, sitting or standing.
            back = self.state is State.AWAY and self._next is not None
            if new is not self._next:
                if not back:
                    self._since = obs.time
                self._next = new
            if new is State.AWAY:
                wait = self.p.flicker_seconds
            elif self.state is State.AWAY:
                wait = self.p.return_confirm_seconds
            else:
                wait = self.CHANGE_SECONDS
            if obs.time - self._since >= wait:
                self.state, self._next = new, None
        return Observation(obs.time, self.state, obs.second_person)


class PresenceTracker:
    def __init__(self, presence: PresenceSettings, second: SecondPersonSettings):
        self.p = presence
        self.s = second
        # Your usual seated shoulder height, learned while you sit.
        self.seated_shoulder_y: float | None = None
        self._away_since: float | None = None
        self._dark = False
        self._standing = False

    def bodies(self, frame: Frame) -> list[Person]:
        """The people in view, biggest first, each counted once."""
        score = self.p.min_keypoint_score
        found = [b for b in frame.people if b.upper_body_points(score) >= self.p.min_upper_body_points]
        found.sort(key=lambda b: b.area(score), reverse=True)
        bodies: list[Person] = []
        for b in found:
            if not any(same_person(b, kept, score) for kept in bodies):
                bodies.append(b)
        return bodies

    def update_with_bodies(self, frame: Frame) -> tuple[Observation, list[Person]]:
        """Classify presence and return the deduplicated body list computed once."""
        light = self.p.min_lux * (LIGHT_MARGIN if self._dark else 1.0)
        self._dark = self.p.min_lux > 0 and frame.lux is not None and frame.lux < light
        if self._dark:
            return Observation(frame.time, State.TOO_DARK), []

        bodies = self.bodies(frame)
        if not bodies:
            if self._away_since is None:
                self._away_since = frame.time
            elif frame.time - self._away_since > self.p.return_confirm_seconds:
                self.seated_shoulder_y = None
                self._standing = False
            return Observation(frame.time, State.AWAY), []

        self._away_since = None

        score = self.p.min_keypoint_score
        you = bodies[0]
        your_area = you.area(score)
        second = any(
            your_area > 0 and b.area(score) / your_area >= self.s.min_size_ratio for b in bodies[1:]
        )

        state = State.SEATED
        shoulder = you.shoulder_y(score)
        if shoulder is not None:
            rise = self.p.stand_rise * (SIT_SHARE if self._standing else 1.0)
            if self.seated_shoulder_y is None:
                self.seated_shoulder_y = shoulder
            elif self.seated_shoulder_y - shoulder > rise:
                state = State.STOOD_UP
            else:
                # Follow very slow changes in posture without chasing someone standing up.
                self.seated_shoulder_y = 0.995 * self.seated_shoulder_y + 0.005 * shoulder
            self._standing = state is State.STOOD_UP
        return Observation(frame.time, state, second), bodies

    def update(self, frame: Frame) -> Observation:
        return self.update_with_bodies(frame)[0]
