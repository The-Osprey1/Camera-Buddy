"""A wave seen as movement in the picture, for when the pose model reports no wrist.

On Camera Buddy the camera sits low on the desk and looks up, and the pose model
rarely reports wrists or elbows from there, while your face and shoulders track well.
So this watches two patches of the picture, one each side of your head (sized in
shoulder widths, like the other gestures), for a hand moving back and forth.

How: each frame is shrunk to a small grey picture and compared with the one before.
Pixels that changed a lot are "moving". In a side patch, a wave shows as plenty of
movement whose middle swings left and right, while the patch over your face stays
fairly still (if your whole head or body moves, it's not a wave).

Only the shrunken grey picture of the last frame is kept, in memory. Nothing is saved.
"""

from __future__ import annotations

from collections import deque

import numpy as np

from .pose import LEFT_EAR, NOSE, RIGHT_EAR, Person

# The picture is shrunk by this much each way before comparing (640 x 480 -> 160 x 120).
STEP = 4
# A pixel is moving when its grey level changed by more than this (0 to 255).
CHANGE = 25
# A side patch: this many shoulder widths wide and tall, level with the head, its
# middle this many shoulder widths out from the head's middle.
PATCH = 0.8
OUT = 0.95
# Enough of the patch must be moving, and the face patch much less.
MOVING = 0.06
FACE_CALM = 0.5
# A swing: the middle of the movement crossing this share of the patch's width.
SWING = 0.18
TURNS = 2
SECONDS = 3.0
# A swing is forgotten after this long with no movement (a wave pauses at each end).
PAUSE = 0.6


def shrink(image: np.ndarray) -> np.ndarray:
    """A small grey copy of a BGR picture."""
    small = image[::STEP, ::STEP]
    if small.ndim == 3:
        small = small[:, :, :3].mean(axis=2)
    return small.astype(np.int16)


def _box(cx: float, cy: float, size: float, w: int, h: int) -> tuple[int, int, int, int] | None:
    """Pixel box (left, top, right, bottom) in the shrunken picture, or None when
    too little of it is in view."""
    half = size / 2
    left, right = max(0, int(cx - half)), min(w, int(cx + half))
    top, bottom = max(0, int(cy - half)), min(h, int(cy + half))
    if (right - left) < size * 0.4 or (bottom - top) < size * 0.4 or right - left < 3 or bottom - top < 3:
        return None
    return left, top, right, bottom


class MotionWave:
    def __init__(self, min_score: float = 0.3):
        self.score = min_score
        self.previous: np.ndarray | None = None
        self.middle: list[float | None] = [None, None]  # smoothed middle of the movement
        self.extreme: list[float | None] = [None, None]
        self.heading = [0, 0]
        self.turns: list[deque[float]] = [deque(), deque()]
        self.last_moving = [0.0, 0.0]  # share of each side patch moving
        self.moved_at = [float("-inf"), float("-inf")]

    def reset(self) -> None:
        self.previous = None
        for side in (0, 1):
            self._reset_side(side)

    def _reset_side(self, side: int) -> None:
        self.middle[side] = None
        self.extreme[side] = None
        self.heading[side] = 0
        self.turns[side].clear()

    def update(self, image: np.ndarray | None, person: Person, width: float, now: float) -> bool:
        """True once a hand has waved beside the head. width: shoulder width as a share of
        the picture's width."""
        if image is None:
            self.reset()
            return False
        grey = shrink(image)
        previous, self.previous = self.previous, grey
        if previous is None or previous.shape != grey.shape:
            return False
        h, w = grey.shape
        head = self._head(person, w, h)
        if head is None:
            self.reset()
            self.previous = grey
            return False
        moving = np.abs(grey - previous) > CHANGE

        hx, hy = head
        size = PATCH * width * w
        face = _box(hx, hy, size, w, h)
        face_share = float(moving[face[1]:face[3], face[0]:face[2]].mean()) if face else 0.0
        for side, sign in ((0, -1), (1, 1)):  # the picture's left, then its right
            box = _box(hx + sign * OUT * width * w, hy, size, w, h)
            if box is None:
                self._reset_side(side)
                self.last_moving[side] = 0.0
                continue
            patch = moving[box[1]:box[3], box[0]:box[2]]
            share = float(patch.mean())
            self.last_moving[side] = share
            if share < MOVING or face_share > FACE_CALM * share:
                self._fade(side, now)
                continue
            xs = np.nonzero(patch)[1]
            x = float(xs.mean()) / patch.shape[1]  # 0 to 1 across the patch
            if self._swing(side, x, now):
                return True
        return False

    def _head(self, person: Person, w: int, h: int) -> tuple[float, float] | None:
        """Middle of the head in shrunken-picture pixels."""
        pts = [person.keypoints[i] for i in (NOSE, LEFT_EAR, RIGHT_EAR) if person.keypoints[i][2] >= self.score]
        if not pts:
            return None
        x = sum(p[0] for p in pts) / len(pts)
        y = sum(p[1] for p in pts) / len(pts)
        return x * w, y * h

    def _fade(self, side: int, now: float) -> None:
        """No hand moving this frame: a wave has still moments at each end, so the swing
        is only forgotten after a longer pause."""
        turns = self.turns[side]
        while turns and now - turns[0] > SECONDS:
            turns.popleft()
        if now - self.moved_at[side] > PAUSE:
            turns.clear()
            self.middle[side] = self.extreme[side] = None
            self.heading[side] = 0

    def _swing(self, side: int, x: float, now: float) -> bool:
        self.moved_at[side] = now
        turns = self.turns[side]
        while turns and now - turns[0] > SECONDS:
            turns.popleft()
        m = self.middle[side]
        m = x if m is None else 0.5 * m + 0.5 * x
        self.middle[side] = m
        if self.extreme[side] is None:
            self.extreme[side] = m
            return False
        moved = m - self.extreme[side]
        heading = self.heading[side]
        if heading == 0:
            if abs(moved) >= SWING:
                self.heading[side] = 1 if moved > 0 else -1
                self.extreme[side] = m
        elif (moved > 0) == (heading > 0):
            self.extreme[side] = m
        elif abs(moved) >= SWING:
            self.heading[side] = -heading
            self.extreme[side] = m
            turns.append(now)
        return len(turns) >= TURNS
