"""How you left: a few numbers logged with each lock, to tell a real trip from Buddy
losing sight of you.

Walking off, you're moving and usually near an edge of the picture when you vanish, and
nothing is seen afterwards. When Buddy loses you, you vanish while sitting still in the
middle, and scraps of a body often keep turning up. Numbers only, never a picture, and
nothing here affects the lock.
"""

from __future__ import annotations

import math
from collections import deque

from .pose import Frame, Person
from .presence import Observation, State

# Movement is measured over this long before you vanished.
MOVE_SECONDS = 1.0


class LeavingNote:
    def __init__(self, min_score: float, confirm_seconds: float):
        self.min_score = min_score
        self.confirm_seconds = confirm_seconds
        self._start_over()

    def _start_over(self) -> None:
        self._trail: deque[tuple[float, float, float]] = deque()  # time, x, y
        self._points = 0
        self._since: float | None = None  # when this stay in view began
        self._until = 0.0  # when you were last in view
        self._left: dict = {}
        self._frames = self._scraps = 0

    def update(self, frame: Frame, seen: Observation, body: Person | None) -> None:
        """`seen` is the camera's own view of this frame, and `body` the biggest person in it."""
        if seen.state is State.TOO_DARK:
            self._start_over()
        elif seen.state is State.AWAY:
            if self._since is not None:
                # A glimpse too short to count as back doesn't replace how you left.
                if not self._left or self._until - self._since >= self.confirm_seconds:
                    self._left = self._how()
                    self._frames = self._scraps = 0
                self._since = None
                self._trail.clear()
            self._frames += 1
            self._scraps += any(p.upper_body_points(self.min_score) for p in frame.people)
        elif body is not None:
            if self._since is None:
                self._since = frame.time
            self._until = frame.time
            self._points = body.upper_body_points(self.min_score)
            middle = body.middle(self.min_score)
            if middle is not None:
                self._trail.append((frame.time, *middle))
                while frame.time - self._trail[0][0] > MOVE_SECONDS:
                    self._trail.popleft()

    def _how(self) -> dict:
        how: dict = {"in_view_seconds": round(self._until - self._since, 1), "points": self._points}
        if self._trail:
            _, x0, y0 = self._trail[0]
            _, x, y = self._trail[-1]
            how |= {"x": round(x, 2), "y": round(y, 2), "moved": round(math.hypot(x - x0, y - y0), 2)}
        return how

    def details(self, lux: float | None) -> dict:
        """For the log, once you're away. Empty if you were never seen leaving."""
        if not self._left:
            return {}
        note = dict(self._left, scraps=round(self._scraps / max(1, self._frames), 2))
        if lux is not None:
            note["lux"] = round(lux, 1)
        return {"left": note}
