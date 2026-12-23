"""Hand tracking on the Pi's own processor, for finger-level gestures.

The AI Camera's chip runs the body pose model, which has no fingers and, on Camera
Buddy (the camera sits low and looks up at you), rarely reports wrists at all. So the
Pi's processor, which is mostly idle, runs Google's MediaPipe gesture recognizer on a
small copy of the camera's picture. It finds up to two hands, where they are, how many
fingers are raised (0 to 5), and which sign each one makes: open palm, fist, thumbs up
or down, a finger pointing up, a peace sign, or "I love you".

To stay fast and light on the Raspberry Pi 4:
- Pictures are shrunk in memory to `input_size` (longest side) before piping to the worker.
- When body pose is supplied, pose gating skips idle frames when both wrists are down,
  and handles missing wrists cleanly (probing slowly by default, speeding up immediately
  once a hand appears and staying active during a short grace window).
- Between frames where a hand is visible, a padded region of interest (ROI) around the
  last hand box is cropped for faster inference, mapped back to full-frame [0, 1]
  coordinates, and refreshed full-frame on a miss or every `roi_refresh_frames`.
- Hand signs and finger counts are temporally smoothed across a short sliding window
  (majority vote with hysteresis) so single-frame flicker doesn't break gesture holds.

MediaPipe needs newer Python packages than Raspberry Pi OS ships, so it lives in its
own folder (setup/get-hands.sh makes it) and runs as a separate program,
hand_worker.py. That also puts it on another processor core and means a crash there
can't stop the desk presence program: gestures just fall back to the body points.

The picture goes to the worker through a pipe, in memory. Nothing is saved, and the
worker never touches the network.

This file is shared with the worker, so it uses only the standard library and numpy.
"""

from __future__ import annotations

import json
import logging
import math
import os
import struct
import subprocess
import sys
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Sequence

import numpy as np

log = logging.getLogger(__name__)

# MediaPipe's names for the signs, and ours.
SIGNS = {
    "Open_Palm": "palm",
    "Closed_Fist": "fist",
    "Thumb_Up": "thumbs_up",
    "Thumb_Down": "thumbs_down",
    "Pointing_Up": "point",
    "Victory": "victory",
    "ILoveYou": "love",
}

# Each picture sent to the worker starts with this: a marker, its height, width and
# number of colours, and a time in milliseconds.
HEADER = struct.Struct("<2sHHBxQ")
MAGIC = b"HF"
# Legacy constant kept for callers/tests; HandTracker now downscales to `input_size`.
SHRINK = 2
# Default maximum width/height sent to MediaPipe (640 x 480 -> 256 x 192).
DEFAULT_INPUT_SIZE = 256
# Results older than this are stale (the worker fell behind or stopped).
FRESH_SECONDS = 0.5
# Window used to estimate live worker FPS.
FPS_WINDOW_SECONDS = 3.0
# After the worker stops on its own, wait this long before starting it again (twice
# as long after each further stop), and give up after this many tries, or after it
# has died twice before it was ready (it won't start on this Pi). The log says why.
RESTART_SECONDS = 30.0
MAX_STARTS = 5
MAX_EARLY_DEATHS = 2
# A worker killed by an illegal instruction: a MediaPipe build for newer processors
# (the Pi 4 has no Arm encryption instructions, which MediaPipe 1.x needs).
ILLEGAL_INSTRUCTION = (132, -4)
MISSING_WRIST_MODES = ("probe", "allow", "skip")

# COCO 17-keypoint indices (kept local so hands.py stays standalone for the worker).
_NOSE, _LEFT_EAR, _RIGHT_EAR = 0, 3, 4
_LEFT_SHOULDER, _RIGHT_SHOULDER = 5, 6
_LEFT_ELBOW, _RIGHT_ELBOW = 7, 8
_LEFT_WRIST, _RIGHT_WRIST = 9, 10
_EARS_TO_SHOULDERS = 2.5
_NOSE_TO_SHOULDERS = 0.67

# MediaPipe 21-landmark indices for the 4 non-thumb fingers: (MCP, PIP, DIP, TIP).
_FINGER_JOINTS = (
    (5, 6, 7, 8),      # index
    (9, 10, 11, 12),   # middle
    (13, 14, 15, 16),  # ring
    (17, 18, 19, 20),  # pinky
)
_FULL_ROI = (0.0, 0.0, 1.0, 1.0)
_NO_POSE = object()


@dataclass(frozen=True)
class Hand:
    x: float  # middle of the hand, as a share of the picture's width (0 left, 1 right)
    y: float  # and of its height (0 top)
    wrist_x: float
    wrist_y: float
    size: float  # wrist to middle knuckle, as a share of the picture's width
    sign: str | None  # one of SIGNS' values, or None for no clear sign
    score: float  # how sure the sign is (0 to 1)
    fingers: int | None = None  # raised finger count (0 to 5), or None when unknown
    box: tuple[float, float, float, float] | None = None  # (left, top, right, bottom) in [0, 1]
    handedness: str | None = None  # "left", "right", or None


@dataclass(frozen=True)
class HandReading:
    """Latest smoothed hands plus live tracking speed, ROI, and pose-gate stats."""

    hands: tuple[Hand, ...]
    fingers: tuple[int | None, ...]
    fps: float = 0.0
    frames_processed: int = 0
    roi_attempts: int = 0
    roi_hits: int = 0
    roi_hit_rate: float = 0.0
    roi_use_rate: float = 0.0
    gate_checks: int = 0
    gate_skips: int = 0
    gate_skip_rate: float = 0.0
    last_used_roi: bool = False
    pose_state: str = ""


@dataclass(frozen=True)
class _PendingFrame:
    sent_at: float
    roi: tuple[float, float, float, float]
    used_roi: bool


def _clamp01(value: float) -> float:
    if not math.isfinite(value):
        return 0.0
    return 0.0 if value < 0.0 else 1.0 if value > 1.0 else value


def _is_real_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _xy(point) -> tuple[float, float] | None:
    """Extract finite (x, y) from a MediaPipe landmark object or a 2+/tuple."""
    if hasattr(point, "x") and hasattr(point, "y"):
        x, y = point.x, point.y
    elif isinstance(point, (tuple, list)) and len(point) >= 2:
        x, y = point[0], point[1]
    else:
        return None
    if not (_is_real_number(x) and _is_real_number(y)):
        return None
    return float(x), float(y)


def downscale(image: np.ndarray, max_size: int = DEFAULT_INPUT_SIZE) -> np.ndarray:
    """Shrink an image in memory so its longest side is at most `max_size` pixels.

    Preserves aspect ratio, drops any alpha channel, and never upscales smaller crops.
    Uses pure numpy so it works inside both the host process and the hand worker.
    """
    if image.ndim == 3 and image.shape[2] > 3:
        image = image[:, :, :3]
    if image.ndim < 2:
        return image
    h, w = image.shape[:2]
    if h == 0 or w == 0 or max_size <= 0:
        return image
    longest = max(h, w)
    if longest <= max_size:
        return image
    scale = max_size / longest
    out_h = max(1, round(h * scale))
    out_w = max(1, round(w * scale))
    if h % out_h == 0 and w % out_w == 0:
        return image[:: h // out_h, :: w // out_w]
    ys = (np.arange(out_h, dtype=np.intp) * h) // out_h
    xs = (np.arange(out_w, dtype=np.intp) * w) // out_w
    return image[ys][:, xs]


def _cosine(ax: float, ay: float, bx: float, by: float) -> float:
    na = math.hypot(ax, ay)
    nb = math.hypot(bx, by)
    if na < 1e-9 or nb < 1e-9:
        return -1.0
    return (ax * bx + ay * by) / (na * nb)


def count_fingers(points: Sequence, handedness: str | None = None) -> int | None:
    """Count raised fingers (0 to 5) from MediaPipe's 21 hand landmarks.

    Geometry-aware (works on upright frames after `camera_rotate = 180`, left or right
    hands, palm or back of hand, thumbs up/down, and moderately tilted hands). Returns
    None when fewer than 21 valid landmarks are provided.
    """
    if points is None or len(points) < 21:
        return None
    coords: list[tuple[float, float]] = []
    for p in points[:21]:
        xy = _xy(p)
        if xy is None:
            return None
        coords.append(xy)

    wrist = coords[0]
    thumb_mcp, thumb_ip, thumb_tip = coords[2], coords[3], coords[4]
    index_mcp, middle_mcp, pinky_mcp = coords[5], coords[9], coords[17]
    palm_size = math.dist(wrist, middle_mcp)
    if palm_size < 1e-6:
        return None

    raised = 0

    # Four fingers (index, middle, ring, pinky): radially extended beyond PIP & DIP,
    # and straight enough at PIP (not hooked/curled into the palm).
    for mcp_i, pip_i, dip_i, tip_i in _FINGER_JOINTS:
        mcp, pip, dip, tip = coords[mcp_i], coords[pip_i], coords[dip_i], coords[tip_i]
        tip_w = math.dist(tip, wrist)
        pip_w = math.dist(pip, wrist)
        dip_w = math.dist(dip, wrist)
        tip_m = math.dist(tip, mcp)
        pip_m = math.dist(pip, mcp)
        cos_pip = _cosine(pip[0] - mcp[0], pip[1] - mcp[1], tip[0] - pip[0], tip[1] - pip[1])
        if (
            tip_w > pip_w * 1.10
            and tip_w > dip_w * 1.02
            and tip_m > pip_m * 1.20
            and cos_pip > 0.35
        ):
            raised += 1

    # Thumb: compare tip against pinky knuckle and the palm's lateral axis (pinky -> index),
    # which automatically adapts to left/right hands, palm/back-of-hand, and hand tilt.
    palm_dx = index_mcp[0] - pinky_mcp[0]
    palm_dy = index_mcp[1] - pinky_mcp[1]
    palm_width = math.hypot(palm_dx, palm_dy)
    thumb_cos = _cosine(
        thumb_ip[0] - thumb_mcp[0], thumb_ip[1] - thumb_mcp[1],
        thumb_tip[0] - thumb_ip[0], thumb_tip[1] - thumb_ip[1],
    )
    tip_to_index = math.dist(thumb_tip, index_mcp)
    if palm_width >= 0.15 * palm_size:
        ux, uy = palm_dx / palm_width, palm_dy / palm_width
        tip_to_pinky = math.dist(thumb_tip, pinky_mcp)
        ip_to_pinky = math.dist(thumb_ip, pinky_mcp)
        mcp_to_pinky = math.dist(thumb_mcp, pinky_mcp)
        lateral_clear = (thumb_tip[0] - index_mcp[0]) * ux + (thumb_tip[1] - index_mcp[1]) * uy
        if (
            tip_to_pinky > ip_to_pinky * 1.04
            and tip_to_pinky > mcp_to_pinky * 1.05
            and tip_to_index > 0.28 * palm_size
            and lateral_clear > 0.05 * palm_size
            and thumb_cos > 0.25
        ):
            raised += 1
    else:
        # Edge-on fallback where index and pinky knuckles overlap in 2D.
        tip_w = math.dist(thumb_tip, wrist)
        ip_w = math.dist(thumb_ip, wrist)
        side_ok = True
        if handedness in ("left", "right"):
            side_ok = math.dist(thumb_tip, middle_mcp) > math.dist(thumb_ip, middle_mcp)
        if (
            side_ok
            and tip_w > ip_w * 1.08
            and tip_to_index > 0.35 * palm_size
            and thumb_cos > 0.40
        ):
            raised += 1

    return raised


def _pose_point(keypoints: Sequence, index: int, min_score: float) -> tuple[float, float] | None:
    if index >= len(keypoints):
        return None
    pt = keypoints[index]
    if len(pt) < 3:
        return None
    x, y, s = pt[0], pt[1], pt[2]
    if not (_is_real_number(x) and _is_real_number(y) and _is_real_number(s)):
        return None
    return (float(x), float(y)) if s >= min_score else None


def pose_wrist_state(
    person,
    min_score: float = 0.3,
    min_arm_score: float = 0.2,
    raise_margin: float = 0.35,
) -> str:
    """Classify the body pose's wrists for hand-tracker gating.

    Returns:
      "raised"  - at least one wrist is raised (or near an ear), or an elbow is above shoulders
      "low"     - both wrists are visible in pose and clearly resting low
      "missing" - no pose or at least one wrist is missing/occluded from pose
    """
    if person is None:
        return "missing"
    kps = getattr(person, "keypoints", None)
    if not kps or len(kps) < 11:
        return "missing"

    ls = _pose_point(kps, _LEFT_SHOULDER, min_score)
    rs = _pose_point(kps, _RIGHT_SHOULDER, min_score)
    le = _pose_point(kps, _LEFT_EAR, min_score)
    re = _pose_point(kps, _RIGHT_EAR, min_score)
    nose = _pose_point(kps, _NOSE, min_score)
    lw = _pose_point(kps, _LEFT_WRIST, min_arm_score)
    rw = _pose_point(kps, _RIGHT_WRIST, min_arm_score)
    lel = _pose_point(kps, _LEFT_ELBOW, min_arm_score)
    rel = _pose_point(kps, _RIGHT_ELBOW, min_arm_score)

    width: float | None = None
    shoulder_y: float | None = None
    if ls is not None and rs is not None:
        width = math.dist(ls, rs)
        shoulder_y = (ls[1] + rs[1]) / 2.0
    elif le is not None and re is not None and (ls or rs or nose):
        width = _EARS_TO_SHOULDERS * math.dist(le, re)
        shoulder_y = (ls or rs)[1] if (ls or rs) else nose[1] + _NOSE_TO_SHOULDERS * width
    elif ls is not None or rs is not None:
        shoulder_y = (ls or rs)[1]
        width = 0.25
    if width is not None and width < 0.03:
        width = None
        shoulder_y = None

    ears = [e for e in (le, re) if e is not None]
    for wrist in (lw, rw):
        if wrist is None:
            continue
        if shoulder_y is not None and width is not None:
            if wrist[1] <= shoulder_y + raise_margin * width:
                return "raised"
            if any(math.dist(wrist, ear) <= 0.7 * width for ear in ears):
                return "raised"
        elif ears:
            ear_y = sum(e[1] for e in ears) / len(ears)
            head_scale = math.dist(le, re) if (le is not None and re is not None) else 0.12
            if wrist[1] <= ear_y + 2.0 * max(head_scale, 0.05):
                return "raised"
        elif nose is not None:
            if wrist[1] <= nose[1] + 0.35:
                return "raised"
        else:
            return "raised"

    if shoulder_y is not None:
        for elbow in (lel, rel):
            if elbow is not None and elbow[1] <= shoulder_y:
                return "raised"

    if lw is not None and rw is not None:
        return "low"
    return "missing"


def hand_box(hand: Hand) -> tuple[float, float, float, float]:
    """Full-frame normalized (x0, y0, x1, y1) box for a hand."""
    if hand.box is not None:
        x0, y0, x1, y1 = (_clamp01(v) for v in hand.box)
        if x0 > x1:
            x0, x1 = x1, x0
        if y0 > y1:
            y0, y1 = y1, y0
        return x0, y0, x1, y1
    half = max(hand.size, 0.08)
    return (
        _clamp01(hand.x - half),
        _clamp01(hand.y - half),
        _clamp01(hand.x + half),
        _clamp01(hand.y + half),
    )


def union_box(hands: Sequence[Hand]) -> tuple[float, float, float, float] | None:
    """Normalized bounding box enclosing all detected hands, or None if empty."""
    if not hands:
        return None
    boxes = [hand_box(h) for h in hands]
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def compute_roi(
    box: tuple[float, float, float, float],
    frame_w: int,
    frame_h: int,
    padding: float = 0.5,
    min_fraction: float = 0.25,
    max_area: float = 0.80,
) -> tuple[tuple[int, int, int, int], tuple[float, float, float, float]] | None:
    """Compute a padded pixel crop and exact normalized ROI rect around `box`.

    Returns `((px0, py0, px1, py1), (rx0, ry0, rx1, ry1))`, or None when the full
    frame should be used instead (frame too small or ROI already covers most of it).
    """
    if frame_w < 32 or frame_h < 32:
        return None
    bx0, by0, bx1, by1 = (_clamp01(v) for v in box)
    if bx0 > bx1:
        bx0, bx1 = bx1, bx0
    if by0 > by1:
        by0, by1 = by1, by0

    bw = max(bx1 - bx0, 0.10)
    bh = max(by1 - by0, 0.10)
    pad_x = max(bw * padding, 0.06)
    pad_y = max(bh * padding, 0.06)
    span_x = min(1.0, max(bw + 2.0 * pad_x, min_fraction))
    span_y = min(1.0, max(bh + 2.0 * pad_y, min_fraction))
    # Keep normalized aspect roughly balanced so MediaPipe sees undistorted hands.
    span = min(1.0, max(span_x, span_y))
    cx = (bx0 + bx1) / 2.0
    cy = (by0 + by1) / 2.0

    rx0 = cx - span / 2.0
    rx1 = cx + span / 2.0
    if rx0 < 0.0:
        rx1 = min(1.0, rx1 - rx0)
        rx0 = 0.0
    elif rx1 > 1.0:
        rx0 = max(0.0, rx0 - (rx1 - 1.0))
        rx1 = 1.0

    ry0 = cy - span / 2.0
    ry1 = cy + span / 2.0
    if ry0 < 0.0:
        ry1 = min(1.0, ry1 - ry0)
        ry0 = 0.0
    elif ry1 > 1.0:
        ry0 = max(0.0, ry0 - (ry1 - 1.0))
        ry1 = 1.0

    px0 = max(0, int(math.floor(rx0 * frame_w)))
    py0 = max(0, int(math.floor(ry0 * frame_h)))
    px1 = min(frame_w, int(math.ceil(rx1 * frame_w)))
    py1 = min(frame_h, int(math.ceil(ry1 * frame_h)))
    if px1 - px0 < 16 or py1 - py0 < 16:
        return None
    norm = (px0 / frame_w, py0 / frame_h, px1 / frame_w, py1 / frame_h)
    if (norm[2] - norm[0]) * (norm[3] - norm[1]) >= max_area:
        return None
    return (px0, py0, px1, py1), norm


def roi_contains_box(
    roi: tuple[float, float, float, float],
    box: tuple[float, float, float, float],
    margin: float = 0.15,
) -> bool:
    """True when `box` still sits comfortably inside `roi` (sticky ROI reuse)."""
    rx0, ry0, rx1, ry1 = roi
    bx0, by0, bx1, by1 = box
    rw, rh = rx1 - rx0, ry1 - ry0
    if rw <= 0.0 or rh <= 0.0:
        return False
    mx, my = rw * margin, rh * margin
    if rx0 > 0.0 and bx0 - rx0 < mx:
        return False
    if rx1 < 1.0 and rx1 - bx1 < mx:
        return False
    if ry0 > 0.0 and by0 - ry0 < my:
        return False
    if ry1 < 1.0 and ry1 - by1 < my:
        return False
    box_area = max(0.0, bx1 - bx0) * max(0.0, by1 - by0)
    roi_area = rw * rh
    if box_area > 0.0 and box_area < 0.03 * roi_area:
        return False  # shrink back down if a wide two-hand ROI now holds one small hand
    return True


def remap_hand(hand: Hand, roi: tuple[float, float, float, float]) -> Hand:
    """Map a hand detected in `roi` back into full-frame [0, 1] coordinates."""
    rx0, ry0, rx1, ry1 = roi
    rw = rx1 - rx0
    rh = ry1 - ry0
    if rw <= 0.0 or rh <= 0.0:
        rw, rh, rx0, ry0 = 1.0, 1.0, 0.0, 0.0
    mapped_box = None
    if hand.box is not None:
        bx0, by0, bx1, by1 = hand.box
        nx0 = _clamp01(rx0 + bx0 * rw)
        ny0 = _clamp01(ry0 + by0 * rh)
        nx1 = _clamp01(rx0 + bx1 * rw)
        ny1 = _clamp01(ry0 + by1 * rh)
        mapped_box = (min(nx0, nx1), min(ny0, ny1), max(nx0, nx1), max(ny0, ny1))
    return Hand(
        x=_clamp01(rx0 + hand.x * rw),
        y=_clamp01(ry0 + hand.y * rh),
        wrist_x=_clamp01(rx0 + hand.wrist_x * rw),
        wrist_y=_clamp01(ry0 + hand.wrist_y * rh),
        size=max(0.0, hand.size * math.sqrt(rw * rh)),
        sign=hand.sign,
        score=hand.score,
        fingers=hand.fingers,
        box=mapped_box,
        handedness=hand.handedness,
    )


class _HandSlot:
    def __init__(self, window: int, hand: Hand, now: float):
        self.signs: deque[tuple[str | None, float]] = deque(maxlen=window)
        self.fingers: deque[int | None] = deque(maxlen=window)
        self.current_sign: str | None = None
        self.current_fingers: int | None = None
        self.x = hand.x
        self.y = hand.y
        self.handedness = hand.handedness
        self.last_seen = now


class HandSmoother:
    """Sliding-window majority + hysteresis smoother for hand signs and finger counts.

    Spatial coordinates stay unlagged so waving gestures stay crisp; only discrete sign
    classifications and finger counts are temporally stabilized.
    """

    def __init__(self, window: int = 5, max_gap: float = FRESH_SECONDS, match_distance: float = 0.35):
        if isinstance(window, bool) or not isinstance(window, int) or window < 1:
            raise ValueError("window must be an int >= 1")
        self.window = window
        self.max_gap = max_gap
        self.match_distance = match_distance
        self._slots: list[_HandSlot] = []

    def reset(self) -> None:
        self._slots.clear()

    def update(self, hands: Sequence[Hand], now: float) -> list[Hand]:
        self._slots = [s for s in self._slots if now - s.last_seen <= self.max_gap]
        if not hands:
            return []
        if self.window == 1:
            return list(hands)

        used_slots: set[int] = set()
        out: list[Hand] = []
        for hand in hands:
            slot_idx = self._match_slot(hand, used_slots)
            if slot_idx is None:
                slot = _HandSlot(self.window, hand, now)
                self._slots.append(slot)
                used_slots.add(len(self._slots) - 1)
            else:
                slot = self._slots[slot_idx]
                used_slots.add(slot_idx)

            slot.x, slot.y = hand.x, hand.y
            if hand.handedness is not None:
                slot.handedness = hand.handedness
            slot.last_seen = now
            slot.signs.append((hand.sign, hand.score))
            slot.fingers.append(hand.fingers)

            sign, score = self._smooth_sign(slot)
            fingers = self._smooth_fingers(slot)
            out.append(Hand(
                x=hand.x,
                y=hand.y,
                wrist_x=hand.wrist_x,
                wrist_y=hand.wrist_y,
                size=hand.size,
                sign=sign,
                score=score,
                fingers=fingers,
                box=hand.box,
                handedness=hand.handedness,
            ))

        if len(self._slots) > 4:
            self._slots.sort(key=lambda s: s.last_seen, reverse=True)
            self._slots = self._slots[:4]
        return out

    def _match_slot(self, hand: Hand, used_slots: set[int]) -> int | None:
        best_idx: int | None = None
        best_cost = float("inf")
        for i, slot in enumerate(self._slots):
            if i in used_slots:
                continue
            dist = math.hypot(hand.x - slot.x, hand.y - slot.y)
            if dist > self.match_distance:
                continue
            # Prefer matching handedness when both are known.
            penalty = 0.0
            if hand.handedness and slot.handedness and hand.handedness != slot.handedness:
                penalty = 0.15
            cost = dist + penalty
            if cost < best_cost:
                best_cost = cost
                best_idx = i
        return best_idx

    def _smooth_sign(self, slot: _HandSlot) -> tuple[str | None, float]:
        counts = Counter(sign for sign, _ in slot.signs)
        top_votes = max(counts.values())
        winners = [s for s, c in counts.items() if c == top_votes]
        if slot.current_sign in winners:
            chosen = slot.current_sign
        else:
            # Among tied new candidates, prefer the most recent one.
            chosen = next(s for s, _ in reversed(slot.signs) if s in winners)
        slot.current_sign = chosen
        if chosen is None:
            return None, 0.0
        scores = [sc for s, sc in slot.signs if s == chosen]
        return chosen, sum(scores) / len(scores)

    def _smooth_fingers(self, slot: _HandSlot) -> int | None:
        valid = [f for f in slot.fingers if f is not None]
        if not valid:
            slot.current_fingers = None
            return None
        counts = Counter(valid)
        top_votes = max(counts.values())
        winners = [f for f, c in counts.items() if c == top_votes]
        if slot.current_fingers in winners:
            chosen = slot.current_fingers
        else:
            chosen = next(f for f in reversed(valid) if f in winners)
        slot.current_fingers = chosen
        return chosen


def write_frame(out: BinaryIO, image: np.ndarray, millis: int) -> None:
    h, w = image.shape[:2]
    channels = 1 if image.ndim == 2 else image.shape[2]
    out.write(HEADER.pack(MAGIC, h, w, channels, millis))
    out.write(np.ascontiguousarray(image, dtype=np.uint8).tobytes())
    out.flush()


def read_frame(inp: BinaryIO) -> tuple[np.ndarray, int] | None:
    """The next picture and its time, or None at the end of the stream."""
    head = _read_exactly(inp, HEADER.size)
    if head is None:
        return None
    magic, h, w, channels, millis = HEADER.unpack(head)
    if magic != MAGIC:
        raise ValueError("hand worker: lost track of the pictures")
    body = _read_exactly(inp, h * w * channels)
    if body is None:
        return None
    image = np.frombuffer(body, dtype=np.uint8).reshape((h, w, channels) if channels > 1 else (h, w))
    return image, millis


def _read_exactly(inp: BinaryIO, n: int) -> bytes | None:
    chunks, got = [], 0
    while got < n:
        chunk = inp.read(n - got)
        if not chunk:
            return None
        chunks.append(chunk)
        got += len(chunk)
    return b"".join(chunks)


def encode_hands(millis: int, hands: Sequence[Hand]) -> str:
    encoded = []
    for h in hands:
        item: dict[str, object] = {
            "x": round(h.x, 4),
            "y": round(h.y, 4),
            "wx": round(h.wrist_x, 4),
            "wy": round(h.wrist_y, 4),
            "size": round(h.size, 4),
            "sign": h.sign,
            "score": round(h.score, 3),
        }
        if h.fingers is not None:
            item["fingers"] = int(h.fingers)
        if h.box is not None:
            item["box"] = [round(v, 4) for v in h.box]
        if h.handedness is not None:
            item["handedness"] = h.handedness
        encoded.append(item)
    return json.dumps({"t": millis, "hands": encoded})


def decode_hands(line: str) -> tuple[int, list[Hand]] | None:
    """A result line from the worker, or None for any other line (start-up news)."""
    try:
        data = json.loads(line)
        if not isinstance(data, dict) or "t" not in data:
            return None
        t_raw = data["t"]
        if isinstance(t_raw, bool) or not isinstance(t_raw, int):
            return None
        raw_hands = data.get("hands", [])
        if not isinstance(raw_hands, list):
            return None
        out = []
        for h in raw_hands:
            if not isinstance(h, dict):
                return None
            nums = (h["x"], h["y"], h["wx"], h["wy"], h["size"], h.get("score", 0.0))
            if not all(_is_real_number(v) for v in nums):
                return None
            fingers = h.get("fingers")
            if fingers is not None:
                if isinstance(fingers, bool) or not isinstance(fingers, int) or not (0 <= fingers <= 5):
                    return None
            box_raw = h.get("box")
            box = None
            if box_raw is not None:
                if not isinstance(box_raw, list) or len(box_raw) != 4 or not all(_is_real_number(v) for v in box_raw):
                    return None
                box = tuple(float(v) for v in box_raw)
            handedness = h.get("handedness")
            if handedness is not None and handedness not in ("left", "right"):
                handedness = None
            sign = h.get("sign")
            if sign is not None and not isinstance(sign, str):
                return None
            out.append(Hand(
                float(h["x"]), float(h["y"]), float(h["wx"]), float(h["wy"]),
                float(h["size"]), sign, float(h.get("score", 0.0)),
                fingers=fingers, box=box, handedness=handedness,
            ))
        return t_raw, out
    except (ValueError, KeyError, TypeError):
        return None


def default_command(python: str, model: str) -> list[str]:
    return [python, "-m", "desk_presence.hand_worker", model]


def _validate_tracker_options(
    fps: float,
    input_size: int,
    pose_gate: bool,
    missing_wrist_mode: str,
    idle_fps: float,
    gate_grace_seconds: float,
    min_pose_score: float,
    min_arm_score: float,
    roi_enabled: bool,
    roi_padding: float,
    roi_refresh_frames: int,
    smooth_window: int,
) -> None:
    if not _is_real_number(fps) or fps <= 0:
        raise ValueError("fps must be a finite number > 0")
    if isinstance(input_size, bool) or not isinstance(input_size, int) or not (64 <= input_size <= 1920):
        raise ValueError("input_size must be an int between 64 and 1920")
    if not isinstance(pose_gate, bool):
        raise ValueError("pose_gate must be a bool")
    if missing_wrist_mode not in MISSING_WRIST_MODES:
        raise ValueError(f"missing_wrist_mode must be one of {MISSING_WRIST_MODES}")
    if not _is_real_number(idle_fps) or idle_fps <= 0:
        raise ValueError("idle_fps must be a finite number > 0")
    if not _is_real_number(gate_grace_seconds) or gate_grace_seconds < 0:
        raise ValueError("gate_grace_seconds must be a finite number >= 0")
    if not _is_real_number(min_pose_score) or not (0.0 <= min_pose_score <= 1.0):
        raise ValueError("min_pose_score must be a finite number between 0 and 1")
    if not _is_real_number(min_arm_score) or not (0.0 <= min_arm_score <= 1.0):
        raise ValueError("min_arm_score must be a finite number between 0 and 1")
    if not isinstance(roi_enabled, bool):
        raise ValueError("roi_enabled must be a bool")
    if not _is_real_number(roi_padding) or not (0.0 <= roi_padding <= 3.0):
        raise ValueError("roi_padding must be a finite number between 0 and 3")
    if isinstance(roi_refresh_frames, bool) or not isinstance(roi_refresh_frames, int) or roi_refresh_frames < 1:
        raise ValueError("roi_refresh_frames must be an int >= 1")
    if isinstance(smooth_window, bool) or not isinstance(smooth_window, int) or not (1 <= smooth_window <= 30):
        raise ValueError("smooth_window must be an int between 1 and 30")


class HandTracker:
    """Runs hand_worker.py and keeps its latest result.

    show() hands it a picture (at most `fps` a second, gated by body pose when supplied,
    cropped around the last hand box when active, and only once the last picture is done
    so it never falls behind); hands() and reading() return the smoothed results while fresh.
    """

    def __init__(
        self,
        command: list[str],
        fps: float = 10.0,
        clock=time.monotonic,
        *,
        input_size: int = DEFAULT_INPUT_SIZE,
        pose_gate: bool = True,
        missing_wrist_mode: str = "probe",
        idle_fps: float = 2.0,
        gate_grace_seconds: float = 2.0,
        min_pose_score: float = 0.3,
        min_arm_score: float = 0.2,
        roi_enabled: bool = True,
        roi_padding: float = 0.5,
        roi_refresh_frames: int = 10,
        smooth_window: int = 5,
    ):
        _validate_tracker_options(
            fps, input_size, pose_gate, missing_wrist_mode, idle_fps,
            gate_grace_seconds, min_pose_score, min_arm_score,
            roi_enabled, roi_padding, roi_refresh_frames, smooth_window,
        )
        self.command = command
        self.fps = float(fps)
        self.clock = clock
        self.input_size = input_size
        self.pose_gate = pose_gate
        self.missing_wrist_mode = missing_wrist_mode
        self.idle_fps = float(idle_fps)
        self.gate_grace_seconds = float(gate_grace_seconds)
        self.min_pose_score = float(min_pose_score)
        self.min_arm_score = float(min_arm_score)
        self.roi_enabled = roi_enabled
        self.roi_padding = float(roi_padding)
        self.roi_refresh_frames = roi_refresh_frames
        self.smooth_window = smooth_window

        self.proc: subprocess.Popen | None = None
        self.starts = 0
        self.stopped_at = float("-inf")
        self.retry_after = RESTART_SECONDS
        self.early_deaths = 0
        self.why_not = ""  # why it isn't running, for the log and desk-check
        self._lock = threading.Lock()
        self._busy = False
        self._sent_at = float("-inf")
        self._gate_slot_at = float("-inf")
        self._last_millis = -1
        self._sent: dict[int, _PendingFrame] = {}  # picture time (ms): metadata when sent
        self._result: tuple[float, list[Hand]] = (float("-inf"), [])
        self._raw_result: tuple[float, list[Hand]] = (float("-inf"), [])
        self._ready = threading.Event()
        self._smoother = HandSmoother(window=smooth_window)

        # ROI & pose-gate runtime state (all protected by _lock).
        self._last_hand_at = float("-inf")
        self._last_hands_box: tuple[float, float, float, float] | None = None
        self._active_roi: tuple[float, float, float, float] | None = None
        self._roi_streak = 0
        self._last_used_roi = False
        self._pose_state = ""

        # Performance statistics (all protected by _lock).
        self._result_times: deque[float] = deque(maxlen=64)
        self._frames_processed = 0
        self._roi_attempts = 0
        self._roi_hits = 0
        self._gate_checks = 0
        self._gate_skips = 0

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> bool:
        if self.running:
            return True
        if self.starts >= MAX_STARTS or self.clock() - self.stopped_at < self.retry_after:
            return False
        program = self.command[0]
        if os.sep in program and not Path(program).exists():
            self.why_not = f"{program} is missing (run sudo /opt/desk-presence/setup/get-hands.sh)"
            self.starts = MAX_STARTS
            log.info("Hand tracking off: %s", self.why_not)
            return False
        self.starts += 1
        package_parent = str(Path(__file__).resolve().parent.parent)
        env = dict(os.environ, PYTHONPATH=package_parent, PYTHONUNBUFFERED="1")
        try:
            self.proc = subprocess.Popen(
                self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, env=env, cwd=package_parent,
            )
        except OSError as e:
            self.why_not = f"couldn't start the hand worker: {e}"
            log.warning("Hand tracking off: %s", self.why_not)
            self.stopped_at = self.clock()
            return False
        with self._lock:
            self._busy = False
            self._last_millis = -1
            self._sent.clear()
            self._active_roi = None
            self._last_hands_box = None
            self._roi_streak = 0
            self._last_hand_at = float("-inf")
            self._smoother.reset()
        self._ready.clear()
        threading.Thread(target=self._read, args=(self.proc,), daemon=True, name="hands").start()
        log.info("Hand tracking started (%s)", " ".join(self.command))
        return True

    def _allow_by_pose_locked(self, person, now: float) -> bool:
        """Pose-gate decision (caller holds self._lock)."""
        if not self.pose_gate or person is _NO_POSE:
            self._pose_state = ""
            return True
        self._gate_checks += 1
        state = pose_wrist_state(person, self.min_pose_score, self.min_arm_score)
        self._pose_state = state
        if now - self._last_hand_at <= self.gate_grace_seconds + 1e-9:
            return True
        if state == "raised":
            return True
        if state == "low":
            self._gate_skips += 1
            return False
        # Missing wrists (common on Camera Buddy looking upward).
        if self.missing_wrist_mode == "allow":
            return True
        if self.missing_wrist_mode == "skip":
            self._gate_skips += 1
            return False
        # "probe": run slowly at idle_fps until a hand appears.
        idle_rate = min(self.idle_fps, self.fps)
        idle_period = 1.0 / max(idle_rate, 0.1)
        if now - self._sent_at + 1e-9 < idle_period:
            self._gate_skips += 1
            return False
        return True

    def _select_crop_locked(
        self, frame_w: int, frame_h: int, now: float,
    ) -> tuple[tuple[int, int, int, int] | None, tuple[float, float, float, float], bool]:
        """Choose full-frame or padded ROI crop (caller holds self._lock)."""
        if (
            not self.roi_enabled
            or self.roi_refresh_frames <= 1
            or self._last_hands_box is None
            or now - self._last_hand_at > FRESH_SECONDS
            or self._roi_streak >= self.roi_refresh_frames - 1
        ):
            self._active_roi = None
            return None, _FULL_ROI, False

        if self._active_roi is not None and roi_contains_box(self._active_roi, self._last_hands_box):
            rx0, ry0, rx1, ry1 = self._active_roi
            px0 = max(0, int(math.floor(rx0 * frame_w)))
            py0 = max(0, int(math.floor(ry0 * frame_h)))
            px1 = min(frame_w, int(math.ceil(rx1 * frame_w)))
            py1 = min(frame_h, int(math.ceil(ry1 * frame_h)))
            if px1 - px0 >= 16 and py1 - py0 >= 16:
                norm = (px0 / frame_w, py0 / frame_h, px1 / frame_w, py1 / frame_h)
                if (norm[2] - norm[0]) * (norm[3] - norm[1]) < 0.80:
                    return (px0, py0, px1, py1), norm, True

        computed = compute_roi(self._last_hands_box, frame_w, frame_h, padding=self.roi_padding)
        if computed is None:
            self._active_roi = None
            return None, _FULL_ROI, False
        px_box, norm = computed
        self._active_roi = norm
        return px_box, norm, True

    def show(self, image: np.ndarray | None, now: float | None = None, person=_NO_POSE) -> None:
        """Offer the camera's picture (BGR, full size). Skipped while busy or pose-gated."""
        if image is None or image.ndim < 2 or image.shape[0] == 0 or image.shape[1] == 0:
            return
        now = self.clock() if now is None else now
        if not self.running and not self.start():
            return
        frame_h, frame_w = image.shape[:2]
        period = 1.0 / max(self.fps, 0.1)
        with self._lock:
            if self._busy and now - self._sent_at < 1.0:
                return  # still working on the last one (a second means it's stuck: send anew)
            if now - self._gate_slot_at + 1e-9 < period:
                return
            self._gate_slot_at = now
            if not self._allow_by_pose_locked(person, now):
                return
            px_box, roi, used_roi = self._select_crop_locked(frame_w, frame_h, now)
            self._busy = True
            self._sent_at = now
            millis = int(now * 1000)
            if millis <= self._last_millis:
                millis = self._last_millis + 1  # the recognizer needs times that only go up
            self._last_millis = millis
            self._sent[millis] = _PendingFrame(now, roi, used_roi)
            if len(self._sent) > 20:
                for old in sorted(self._sent)[:-20]:
                    del self._sent[old]

        view = image[px_box[1]:px_box[3], px_box[0]:px_box[2]] if px_box is not None else image
        small = downscale(view, self.input_size)
        proc = self.proc
        try:
            if proc is None or proc.stdin is None:
                raise BrokenPipeError("hand worker stopped")
            write_frame(proc.stdin, small, millis)
        except (BrokenPipeError, OSError, ValueError, AttributeError):
            # The worker has gone; its reader thread notes why and when.
            with self._lock:
                self._busy = False
                self._sent.pop(millis, None)

    def _current_fps_locked(self, now: float) -> float:
        while self._result_times and now - self._result_times[0] > FPS_WINDOW_SECONDS:
            self._result_times.popleft()
        if len(self._result_times) < 2:
            return 0.0
        span = max(self._result_times[-1] - self._result_times[0], max(0.0, now - self._result_times[-1]))
        if span <= 1e-6:
            return 0.0
        return (len(self._result_times) - 1) / span

    def reading(self, now: float | None = None) -> HandReading | None:
        """Latest smoothed hands plus live FPS, ROI hit rate, and pose-gate skip stats,
        or None when hand tracking isn't running or ready yet."""
        now = self.clock() if now is None else now
        if not self.running or not self._ready.is_set():
            return None
        with self._lock:
            seen_at, hands = self._result
            active = tuple(hands) if now - seen_at <= FRESH_SECONDS else ()
            fps = self._current_fps_locked(now)
            frames_processed = self._frames_processed
            roi_attempts = self._roi_attempts
            roi_hits = self._roi_hits
            gate_checks = self._gate_checks
            gate_skips = self._gate_skips
            last_used_roi = self._last_used_roi
            pose_state = self._pose_state
        return HandReading(
            hands=active,
            fingers=tuple(h.fingers for h in active),
            fps=fps,
            frames_processed=frames_processed,
            roi_attempts=roi_attempts,
            roi_hits=roi_hits,
            roi_hit_rate=(roi_hits / roi_attempts) if roi_attempts > 0 else 0.0,
            roi_use_rate=(roi_attempts / frames_processed) if frames_processed > 0 else 0.0,
            gate_checks=gate_checks,
            gate_skips=gate_skips,
            gate_skip_rate=(gate_skips / gate_checks) if gate_checks > 0 else 0.0,
            last_used_roi=last_used_roi,
            pose_state=pose_state,
        )

    def hands(self, now: float | None = None) -> list[Hand] | None:
        """The hands in the latest picture, [] for none, or None when hand tracking
        isn't working (so gestures fall back to the body points)."""
        now = self.clock() if now is None else now
        if not self.running:
            return None
        if not self._ready.is_set():
            return None  # still loading the model
        with self._lock:
            seen_at, hands = self._result
        if now - seen_at > FRESH_SECONDS:
            return []
        return list(hands)

    def hands_raw(self, now: float | None = None) -> list[Hand] | None:
        """The latest unsmoothed hands (no temporal smoother lag), [] for none, or
        None when hand tracking isn't working."""
        now = self.clock() if now is None else now
        if not self.running:
            return None
        if not self._ready.is_set():
            return None  # still loading the model
        with self._lock:
            seen_at, hands = self._raw_result
        if now - seen_at > FRESH_SECONDS:
            return []
        return list(hands)

    def _read(self, proc: subprocess.Popen) -> None:
        became_ready = False
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            if line.startswith("{\"ready\""):
                self.why_not = ""
                became_ready = True
                self._ready.set()
                log.info("Hand tracking ready")
                continue
            if line.startswith("{\"error\""):
                try:
                    self.why_not = json.loads(line)["error"]
                except ValueError:
                    self.why_not = line
                log.warning("Hand tracking stopped: %s", self.why_not)
                continue
            result = decode_hands(line)
            if result is None:
                continue
            millis, raw_hands = result
            with self._lock:
                pending = self._sent.pop(millis, None)
                sent = pending.sent_at if pending is not None else self.clock()
                roi = pending.roi if pending is not None else _FULL_ROI
                used_roi = pending.used_roi if pending is not None else False
                remapped = [remap_hand(h, roi) for h in raw_hands]

                self._frames_processed += 1
                self._result_times.append(sent)
                self._last_used_roi = used_roi
                boxed = remapped if (remapped and all(h.box is not None for h in remapped)) else []
                if used_roi:
                    self._roi_attempts += 1
                    if remapped:
                        self._roi_hits += 1
                        self._roi_streak += 1
                        self._last_hands_box = union_box(boxed) if boxed else None
                    else:
                        self._roi_streak = 0
                        self._last_hands_box = None
                        self._active_roi = None
                else:
                    self._roi_streak = 0
                    self._active_roi = None
                    self._last_hands_box = union_box(boxed) if boxed else None
                if remapped:
                    self._last_hand_at = sent

                smoothed = self._smoother.update(remapped, sent)
                self._raw_result = (sent, remapped)
                self._result = (sent, smoothed)
                self._busy = False
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        if proc.returncode in ILLEGAL_INSTRUCTION:
            self.why_not = (
                "the hand worker crashed: its MediaPipe build doesn't run on this processor "
                "(run sudo /opt/desk-presence/setup/get-hands.sh to install one that does)"
            )
        elif proc.returncode not in (0, 1) and not self.why_not:
            self.why_not = f"the hand worker crashed (exit code {proc.returncode})"
        if not became_ready and proc is self.proc:
            self.early_deaths += 1
        self._gone()

    def _gone(self) -> None:
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                return
            if self.proc is not None:
                self.stopped_at = self.clock()
                self._ready.clear()
                self._busy = False
                self._active_roi = None
                self._last_hands_box = None
                self._roi_streak = 0
                self._smoother.reset()
                if not self.why_not:
                    self.why_not = "the hand worker stopped"
                self.retry_after = RESTART_SECONDS * 2 ** max(0, self.starts - 1)
                if self.early_deaths >= MAX_EARLY_DEATHS or self.starts >= MAX_STARTS:
                    self.starts = MAX_STARTS
                    log.warning("Hand tracking off (%s); gestures use the body points", self.why_not)
                else:
                    log.warning("Hand tracking stopped (%s); will try again in %.0f s", self.why_not, self.retry_after)

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()


def build(settings, min_pose_score: float = 0.3) -> HandTracker | None:
    """A tracker from the [gestures] settings, or None when hand tracking is off."""
    g = settings
    if not (g.enabled and g.hand_tracking):
        return None
    python = g.hand_python
    return HandTracker(
        default_command(python, g.hand_model),
        fps=g.hand_fps,
        input_size=g.hand_input_size,
        pose_gate=g.hand_pose_gate,
        missing_wrist_mode=g.hand_missing_wrist_mode,
        idle_fps=g.hand_idle_fps,
        gate_grace_seconds=g.hand_gate_grace_seconds,
        min_pose_score=min_pose_score,
        min_arm_score=g.min_arm_score,
        roi_enabled=g.hand_roi_enabled,
        roi_padding=g.hand_roi_padding,
        roi_refresh_frames=g.hand_roi_refresh_frames,
        smooth_window=g.hand_smooth_window,
    )


if __name__ == "__main__":  # pragma: no cover
    print("Run desk_presence.hand_worker in the hand tracking folder instead.", file=sys.stderr)
