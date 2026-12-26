"""Single-pass per-frame context builder for DeskPresence.

Previously, DeskPresence.handle() called tracker.bodies(frame) up to 5-6 times
on a single camera frame (body, gestures, expressions, habits, webcam, unlock,
plus display). Building a FrameContext once per frame runs deduplication and
copy-merging exactly once and shares the result across every stage.
"""

from __future__ import annotations

from dataclasses import dataclass

from .pose import Frame, Person, merged, same_person
from .presence import Observation, PresenceTracker, State, SteadyState


@dataclass(frozen=True)
class FrameContext:
    """Computed once per camera frame and passed read-only to each pipeline stage."""

    frame: Frame
    seen: Observation  # raw camera observation (for LockPolicy countdown)
    obs: Observation   # flicker-smoothed observation (for display, habits, unlock)
    bodies: tuple[Person, ...]  # deduplicated people, biggest first (empty when TOO_DARK)
    primary_person: Person | None  # bodies[0] merged with duplicate pose copies

    @property
    def now(self) -> float:
        return self.frame.time

    @property
    def is_dark(self) -> bool:
        return self.obs.state is State.TOO_DARK

    @property
    def body(self) -> Person | None:
        return self.bodies[0] if self.bodies else None


def build_frame_context(
    frame: Frame,
    tracker: PresenceTracker,
    steady: SteadyState,
    min_keypoint_score: float,
) -> FrameContext:
    """Classify presence and extract deduplicated/merged bodies exactly once."""
    if hasattr(tracker, "update_with_bodies"):
        seen, raw_bodies = tracker.update_with_bodies(frame)
    else:
        seen = tracker.update(frame)
        raw_bodies = tracker.bodies(frame) if seen.state is not State.TOO_DARK else []
    obs = steady.update(seen)
    if obs.state is State.TOO_DARK:
        return FrameContext(frame=frame, seen=seen, obs=obs, bodies=(), primary_person=None)
    bodies = tuple(raw_bodies)
    primary: Person | None = None
    if bodies:
        copies = [p for p in frame.people if p is not bodies[0] and same_person(p, bodies[0], min_keypoint_score)]
        primary = merged(bodies[0], copies) if copies else bodies[0]
    return FrameContext(frame=frame, seen=seen, obs=obs, bodies=bodies, primary_person=primary)
