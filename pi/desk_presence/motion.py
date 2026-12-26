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
# Compare pictures at least this far apart, so 30 FPS doesn't shrink hand movement
# between frames below the moving threshold (and to save CPU on the Pi).
SAMPLE_INTERVAL = 0.08
# A pixel is moving when its grey level changed by more than the adaptive threshold
# (up to CHANGE in bright light, down to MIN_CHANGE in dim rooms, floored above noise).
CHANGE = 20
MIN_CHANGE = 8
# Face patch (shoulder widths square), kept separate from the side patches.
FACE_PATCH = 0.8
# Side patches: slightly wider and taller, and centered a touch above the head
# middle so natural desk waves stay inside without overlapping the face box.
PATCH_W = 1.0
PATCH_H = 1.1
OUT = 0.95
UP = 0.1
# Enough moving area (relative to shoulder-width squared, so patch size and
# edge clipping can't dilute the peaks of a wave), and the face much calmer.
MOVING_AREA = 0.02
MIN_MOVING_PIXELS = 12
FACE_CALM = 0.5
# A swing: the movement middle crossing this many shoulder widths. Measured
# relative to the head (not patch width) so edge clipping can't fake a jump.
SWING = 0.10
TURNS = 2
SECONDS = 3.0
# A swing is forgotten after this long with no movement (a wave pauses at each end).
PAUSE = 0.6


def shrink(image: np.ndarray) -> np.ndarray:
    """A small grey copy of a BGR picture, using integer math to skip float64."""
    small = image[::STEP, ::STEP]
    if small.ndim == 3 and small.shape[2] >= 3:
        return (small[:, :, 0].astype(np.int16) + small[:, :, 1] + small[:, :, 2]) // 3
    if small.ndim == 3:
        return small[:, :, :3].mean(axis=2).astype(np.int16)
    return small.astype(np.int16)


def _box(cx: float, cy: float, width_px: float, height_px: float, w: int, h: int) -> tuple[int, int, int, int] | None:
    """Pixel box (left, top, right, bottom) in the shrunken picture, or None when
    too little of it is in view."""
    half_w, half_h = width_px / 2, height_px / 2
    left, right = max(0, int(cx - half_w)), min(w, int(cx + half_w))
    top, bottom = max(0, int(cy - half_h)), min(h, int(cy + half_h))
    if (right - left) < width_px * 0.35 or (bottom - top) < height_px * 0.35 or right - left < 3 or bottom - top < 3:
        return None
    return left, top, right, bottom


def _motion_threshold(grey: np.ndarray, diff: np.ndarray) -> int:
    """Adaptive per-frame moving-pixel threshold based on brightness and noise floor."""
    mean_luma = float(grey.mean())
    bright_thresh = max(MIN_CHANGE, min(CHANGE, round(mean_luma * 0.25)))
    noise_floor = int(np.percentile(diff, 75))
    return max(bright_thresh, noise_floor * 3 + 2)


class MotionWave:
    def __init__(self, min_score: float = 0.3):
        self.score = min_score
        self.previous: np.ndarray | None = None
        self.previous_at: float | None = None
        self.middle: list[float | None] = [None, None]  # smoothed middle of movement (shoulder widths from head)
        self.extreme: list[float | None] = [None, None]
        self.heading = [0, 0]
        self.turns: list[deque[float]] = [deque(), deque()]
        self.last_moving = [0.0, 0.0]  # share of each side patch moving
        self.last_face_share = 0.0
        self.last_threshold = CHANGE
        self.moved_at = [float("-inf"), float("-inf")]

    def reset(self) -> None:
        self.previous = None
        self.previous_at = None
        self.last_moving = [0.0, 0.0]
        self.last_face_share = 0.0
        self.last_threshold = CHANGE
        for side in (0, 1):
            self._reset_side(side)

    def _reset_side(self, side: int) -> None:
        self.middle[side] = None
        self.extreme[side] = None
        self.heading[side] = 0
        self.turns[side].clear()

    def turning(self, now: float) -> bool:
        """True once at least one swing has been seen inside SECONDS (early feedback)."""
        for turns in self.turns:
            while turns and now - turns[0] > SECONDS:
                turns.popleft()
        return any(self.turns)

    def update(self, image: np.ndarray | None, person: Person, width: float, now: float) -> bool:
        """True once a hand has waved beside the head. width: shoulder width as a share of
        the picture's width."""
        if image is None:
            self.reset()
            return False
        if self.previous is not None and self.previous_at is not None and 0 <= now - self.previous_at < SAMPLE_INTERVAL:
            return False
        grey = shrink(image)
        previous, self.previous = self.previous, grey
        self.previous_at = now
        if previous is None or previous.shape != grey.shape:
            return False
        h, w = grey.shape
        head = self._head(person, w, h)
        if head is None:
            self.reset()
            self.previous = grey
            self.previous_at = now
            return False
        scale = width * w  # one shoulder width, in shrunken pixels
        if scale < 4:
            return False
        hx, hy = head
        face = _box(hx, hy, FACE_PATCH * scale, FACE_PATCH * scale, w, h)
        if face is None:
            # Can't check head stillness reliably when the head box is clipped off-frame.
            self.last_face_share = 0.0
            for side in (0, 1):
                self._fade(side, now)
                self.last_moving[side] = 0.0
            return False

        diff = np.abs(grey - previous)
        threshold = _motion_threshold(grey, diff)
        self.last_threshold = threshold
        moving = diff > threshold
        unit_area = scale * scale
        face_count = int(moving[face[1]:face[3], face[0]:face[2]].sum())
        self.last_face_share = face_count / unit_area
        patch_w, patch_h = PATCH_W * scale, PATCH_H * scale
        patch_y = hy - UP * scale
        for side, sign in ((0, -1), (1, 1)):  # the picture's left, then its right
            box = _box(hx + sign * OUT * scale, patch_y, patch_w, patch_h, w, h)
            if box is None:
                self._reset_side(side)
                self.last_moving[side] = 0.0
                continue
            left, top, right, bottom = box
            # Never let a side patch overlap the face patch.
            if sign < 0:
                right = min(right, face[0])
            else:
                left = max(left, face[2])
            if right - left < 3 or bottom - top < 3:
                self._reset_side(side)
                self.last_moving[side] = 0.0
                continue
            patch = moving[top:bottom, left:right]
            count = int(patch.sum())
            area = count / unit_area
            self.last_moving[side] = area
            if count < MIN_MOVING_PIXELS or area < MOVING_AREA or face_count > FACE_CALM * count:
                self._fade(side, now)
                continue
            xs = np.nonzero(patch)[1]
            # Head-relative horizontal position in shoulder widths.
            x = (float(xs.mean()) + left - hx) / scale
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
