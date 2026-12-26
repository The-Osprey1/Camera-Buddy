"""Recognizing your face, on the Pi, from the camera's ordinary picture.

The pose model keeps running on the camera's chip. Only while it matters (the PC is
locked and someone has sat down) does the Pi look at the picture itself, with small
offline models:
- a face finder (YuNet), which also marks the eyes, nose and mouth (used to align the
  face and check that you're facing the screen);
- a face describer (SFace 128-D from setup/get-models.sh, or optionally InsightFace
  MobileFaceNet w600k_mbf 512-D from setup/get-face-models.sh), turning a face into
  numbers so two pictures of the same person give nearly the same numbers;
- a fake-face check (MiniFAS from setup/get-models.sh checked at two crop scales, plus
  optionally multi-scale SilentFAS 2.7x and 4.0x models from setup/get-face-models.sh,
  and offline temporal/sharpness checks).

Enrolling keeps only numbers in ~/desk-presence/face.npz, never a picture.
"""

from __future__ import annotations

import logging
import math
import os
import re
import threading
import time
import zipfile
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .pose import LEFT_EAR, LEFT_EYE, LEFT_SHOULDER, NOSE, RIGHT_EAR, RIGHT_EYE, RIGHT_SHOULDER, Person

log = logging.getLogger(__name__)

# The base files setup/get-models.sh downloads (and checks) into the models folder.
DETECTOR = "face_detection_yunet_2023mar.onnx"
# The face finder's first version, for OpenCV before 4.8 (Raspberry Pi OS Bookworm has 4.6),
# which can't run the newer one.
OLD_DETECTOR = "face_detection_yunet_2022mar.onnx"
NEW_DETECTOR_OPENCV = (4, 8)
RECOGNIZER = "face_recognition_sface_2021dec.onnx"
REAL_FACE = "face_antispoof_minifas.onnx"
MODEL_FILES = (DETECTOR, OLD_DETECTOR, RECOGNIZER, REAL_FACE)

# Optional stronger offline v2 models downloaded by setup/get-face-models.sh.
STRONG_RECOGNIZER = "w600k_mbf.onnx"
SILENT_FAS_V2 = "2.7_80x80_MiniFASNetV2.onnx"
SILENT_FAS_V1SE = "4_0_0_80x80_MiniFASNetV1SE.onnx"
OPTIONAL_MODEL_FILES = (STRONG_RECOGNIZER, SILENT_FAS_V2, SILENT_FAS_V1SE)

# Numeric-only model identifiers saved in face.npz (never strings or pickles).
MODEL_ID_SFACE = 1
MODEL_ID_W600K_MBF = 2
MODEL_NAMES: dict[int, str] = {
    MODEL_ID_SFACE: "sface",
    MODEL_ID_W600K_MBF: "w600k_mbf",
}
MODEL_IDS: dict[str, int] = {name: mid for mid, name in MODEL_NAMES.items()}
MODEL_DIMS: dict[str, int] = {
    "sface": 128,
    "w600k_mbf": 512,
}

# Standard ArcFace 112x112 5-point landmark alignment target (right eye, left eye,
# nose tip, right mouth corner, left mouth corner in viewer's image coordinates).
ARCFACE_REF_POINTS = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)

# The face finder and recognizer models need OpenCV 4.5.4 or newer (standard on Raspberry Pi OS Bookworm).
MIN_OPENCV = (4, 5, 4)


def opencv_version(text: str) -> tuple[int, ...]:
    """(4, 6, 0) from "4.6.0" or "4.10.0-dev"."""
    return tuple(int(n) for n in re.findall(r"\d+", text)[:3])


def detector_for(version: tuple[int, ...]) -> str:
    return DETECTOR if version >= NEW_DETECTOR_OPENCV else OLD_DETECTOR


# Faces smaller than this many pixels across are too small to recognize.
MIN_FACE_PIXELS = 40
# A face darker than this (0 to 255) is too dark to judge.
MIN_FACE_BRIGHTNESS = 40.0
# Your face is about this share of your shoulder width; outside it, it isn't sitting on your body.
FACE_TO_SHOULDERS = (0.2, 0.9)
# And about the size it was when you enrolled, give or take leaning in or back.
FACE_TO_USUAL = (0.6, 1.7)

# Default facing-screen tolerances (overridden by UnlockSettings when passed).
DEFAULT_MAX_YAW_RATIO = 0.45
DEFAULT_MAX_ROLL_DEGREES = 25.0
DEFAULT_MIN_PITCH_RATIO = 0.22
DEFAULT_MAX_PITCH_RATIO = 0.78
DEFAULT_MATCH_TOP_K = 3
DEFAULT_BEST_MATCH_WEIGHT = 0.5
DEFAULT_DEDUP_SIMILARITY = 0.98


class FaceModelsMissing(Exception):
    pass


class FaceprintIncompatible(Exception):
    """Raised when an enrolled faceprint doesn't match the active face model."""


@dataclass
class Face:
    # Left, top, width and height in pixels.
    box: tuple[float, float, float, float]
    score: float
    # The face finder's whole result (box, eyes, nose, mouth corners, score), for lining it up.
    row: np.ndarray


@dataclass(frozen=True)
class FacingAssessment:
    """Head orientation estimate derived from YuNet's 5 facial landmarks."""

    facing: bool
    available: bool = True
    yaw_ratio: float | None = None    # signed nose shift relative to eye spacing (0 = centered)
    roll_deg: float | None = None     # signed head tilt in degrees (0 = level)
    pitch_ratio: float | None = None  # nose position between eyes and mouth (~0.5 = straight)
    reason: str = ""                  # "", "turned_left", "turned_right", "tilted", "looking_up", "looking_down", "landmarks_invalid"


@dataclass
class FaceCheck:
    """What one look at the picture found about the person in the chair."""

    found: bool  # a face sits where the pose model put your head
    fits_body: bool = False
    fit_reason: str = ""  # why it doesn't sit on your body (see body_fit)
    shoulder_ratio: float | None = None  # face width / shoulder width
    usual_ratio: float | None = None  # face width / your enrolled face width
    too_dark: bool = False
    similarity: float | None = None  # 0 to 1, how alike it is to your enrolled face
    real_score: float | None = None  # above the threshold: a real face; below: a photo or screen
    width: float | None = None  # face width as a share of the picture width
    brightness: float | None = None  # of the face, 0 to 255
    facing_screen: bool = True
    facing_reason: str = ""
    yaw_ratio: float | None = None
    roll_deg: float | None = None
    pitch_ratio: float | None = None
    sharpness: float | None = None
    spoof_reason: str = ""
    real_parts: dict | None = None  # each fake-face model's own score, for the log
    best_similarity: float | None = None
    model_mismatch: bool = False
    face_score: float | None = None
    too_blurry: bool = False

    @property
    def usable(self) -> bool:
        return (
            self.found
            and self.fits_body
            and not self.too_dark
            and self.facing_screen
            and not self.model_mismatch
            and not self.too_blurry
            and self.similarity is not None
        )


@dataclass
class Faceprint:
    """Your enrolled face: diverse look vectors (numbers only) and face sizes."""

    vectors: np.ndarray  # (n, dim), each row of length 1
    widths: np.ndarray  # (n,) face width as a share of the picture width
    brightnesses: np.ndarray | None = None  # (n,) face brightness 0..255
    qualities: np.ndarray | None = None  # (n,) enrollment sample quality 0..1
    poses: np.ndarray | None = None  # (n, 3) (yaw_ratio, roll_deg, pitch_ratio)
    model_id: int | None = None  # numeric model tag (1=sface, 2=w600k_mbf)

    @property
    def usual_width(self) -> float:
        return float(np.median(self.widths))

    @property
    def embedding_dim(self) -> int:
        return int(self.vectors.shape[1])

    @property
    def model_name(self) -> str:
        if self.model_id in MODEL_NAMES:
            return MODEL_NAMES[self.model_id]
        dim = self.embedding_dim
        if dim == MODEL_DIMS["sface"]:
            return "sface"
        if dim == MODEL_DIMS["w600k_mbf"]:
            return "w600k_mbf"
        return f"dim{dim}"

    def coverage_summary(self) -> dict[str, dict[str, int]]:
        """Counts of enrolled looks by lighting band and head-pose bucket (numbers only)."""
        lighting: dict[str, int] = {}
        angles: dict[str, int] = {}
        n = len(self.vectors)
        for i in range(n):
            b = float(self.brightnesses[i]) if self.brightnesses is not None else 120.0
            lb = lighting_bucket(b)
            lighting[lb] = lighting.get(lb, 0) + 1
            pose = tuple(float(x) for x in self.poses[i]) if self.poses is not None else (0.0, 0.0, 0.5)
            pb = pose_bucket(pose)
            angles[pb] = angles.get(pb, 0) + 1
        return {"lighting": lighting, "angles": angles}


def normalized(vector: np.ndarray) -> np.ndarray:
    v = np.asarray(vector, dtype=np.float32).reshape(-1)
    if v.size == 0 or not np.all(np.isfinite(v)):
        return np.zeros_like(v, dtype=np.float32)
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def lighting_bucket(brightness: float) -> str:
    if brightness < 80.0:
        return "dim"
    if brightness >= 165.0:
        return "bright"
    return "normal"


def pose_bucket(pose: tuple[float, float, float]) -> str:
    yaw, _roll, pitch = pose
    if yaw < -0.12:
        return "left"
    if yaw > 0.12:
        return "right"
    if pitch < 0.38:
        return "up"
    if pitch > 0.62:
        return "down"
    return "center"


def landmarks_from_row(row: np.ndarray) -> np.ndarray | None:
    """Extracts YuNet's 5 (x, y) landmarks if present and non-empty."""
    arr = np.asarray(row, dtype=np.float32).reshape(-1)
    if arr.size < 14:
        return None
    lm = arr[4:14]
    if not np.all(np.isfinite(lm)) or not np.any(lm != 0.0):
        return None
    return lm.reshape(5, 2)


def landmark_geometry_ok(face: Face) -> tuple[bool, str]:
    """Checks that YuNet's 5 landmarks sit inside sensible anatomical bounds of the face box."""
    lm = landmarks_from_row(face.row)
    if lm is None:
        return True, ""
    x, y, w, h = face.box
    if w <= 0 or h <= 0:
        return False, "landmarks_invalid"
    margin_x, margin_y = 0.25 * w, 0.25 * h
    xs, ys = lm[:, 0], lm[:, 1]
    if np.any(xs < x - margin_x) or np.any(xs > x + w + margin_x):
        return False, "landmarks_invalid"
    if np.any(ys < y - margin_y) or np.any(ys > y + h + margin_y):
        return False, "landmarks_invalid"
    e_a, e_b = lm[0], lm[1]
    eye_dist = math.hypot(float(e_b[0] - e_a[0]), float(e_b[1] - e_a[1]))
    if eye_dist < 1e-3 or not (0.13 <= eye_dist / w <= 0.85):
        return False, "landmarks_invalid"
    # Order eyes left-to-right in image space so the downward perpendicular is well-defined.
    e_l, e_r = (e_a, e_b) if e_a[0] <= e_b[0] else (e_b, e_a)
    dx, dy = float(e_r[0] - e_l[0]), float(e_r[1] - e_l[1])
    ux, uy = dx / eye_dist, dy / eye_dist
    vx, vy = -uy, ux
    eye_mid = ((float(e_l[0]) + float(e_r[0])) / 2.0, (float(e_l[1]) + float(e_r[1])) / 2.0)
    mouth_mid = ((float(lm[3, 0]) + float(lm[4, 0])) / 2.0, (float(lm[3, 1]) + float(lm[4, 1])) / 2.0)
    eye_mouth = (mouth_mid[0] - eye_mid[0]) * vx + (mouth_mid[1] - eye_mid[1]) * vy
    if eye_mouth < 0.15 * eye_dist:
        return False, "landmarks_invalid"
    return True, ""


def assess_facing(
    face: Face,
    max_yaw_ratio: float = DEFAULT_MAX_YAW_RATIO,
    max_roll_degrees: float = DEFAULT_MAX_ROLL_DEGREES,
    min_pitch_ratio: float = DEFAULT_MIN_PITCH_RATIO,
    max_pitch_ratio: float = DEFAULT_MAX_PITCH_RATIO,
) -> FacingAssessment:
    """Checks whether a detected face is facing the screen using YuNet's 5 landmarks.

    Computes rotation-invariant yaw, roll, and pitch proxy ratios so head tilt doesn't
    corrupt yaw or pitch. If landmarks aren't present (for example in minimal mock tests),
    returns available=False with facing=True.
    """
    lm = landmarks_from_row(face.row)
    if lm is None:
        return FacingAssessment(facing=True, available=False)
    geom_ok, geom_reason = landmark_geometry_ok(face)
    if not geom_ok:
        return FacingAssessment(facing=False, available=True, reason=geom_reason)

    e_a, e_b = lm[0], lm[1]
    e_l, e_r = (e_a, e_b) if e_a[0] <= e_b[0] else (e_b, e_a)
    dx = float(e_r[0] - e_l[0])
    dy = float(e_r[1] - e_l[1])
    eye_dist = math.hypot(dx, dy)
    if eye_dist < 1e-3:
        return FacingAssessment(facing=False, available=True, reason="landmarks_invalid")

    roll_deg = math.degrees(math.atan2(dy, dx))
    ux, uy = dx / eye_dist, dy / eye_dist
    vx, vy = -uy, ux  # downward perpendicular in image coordinates (y increases downward)

    eye_mid_x = (float(e_l[0]) + float(e_r[0])) / 2.0
    eye_mid_y = (float(e_l[1]) + float(e_r[1])) / 2.0
    mouth_mid_x = (float(lm[3, 0]) + float(lm[4, 0])) / 2.0
    mouth_mid_y = (float(lm[3, 1]) + float(lm[4, 1])) / 2.0
    nose_x, nose_y = float(lm[2, 0]), float(lm[2, 1])

    nx, ny = nose_x - eye_mid_x, nose_y - eye_mid_y
    nose_x_local = nx * ux + ny * uy
    nose_y_local = nx * vx + ny * vy

    mx, my = mouth_mid_x - eye_mid_x, mouth_mid_y - eye_mid_y
    eye_mouth_dist = mx * vx + my * vy
    if eye_mouth_dist < 1e-3:
        return FacingAssessment(
            facing=False, available=True, roll_deg=roll_deg, reason="landmarks_invalid"
        )

    yaw_ratio = nose_x_local / eye_dist
    pitch_ratio = nose_y_local / eye_mouth_dist

    reason = ""
    if abs(roll_deg) > max_roll_degrees:
        reason = "tilted"
    elif abs(yaw_ratio) > max_yaw_ratio:
        reason = "turned_left" if yaw_ratio < 0 else "turned_right"
    elif pitch_ratio < min_pitch_ratio:
        reason = "looking_up"
    elif pitch_ratio > max_pitch_ratio:
        reason = "looking_down"

    return FacingAssessment(
        facing=(reason == ""),
        available=True,
        yaw_ratio=yaw_ratio,
        roll_deg=roll_deg,
        pitch_ratio=pitch_ratio,
        reason=reason,
    )


def face_sharpness(image: np.ndarray, box: tuple[float, float, float, float]) -> float:
    """Pure-NumPy focus/sharpness estimate (2D discrete Laplacian variance on the face crop)."""
    if image is None or image.ndim < 2 or image.size == 0:
        return 0.0
    ih, iw = image.shape[:2]
    x, y, w, h = box
    x1 = max(0, int(math.floor(x)))
    y1 = max(0, int(math.floor(y)))
    x2 = min(iw, int(math.ceil(x + w)))
    y2 = min(ih, int(math.ceil(y + h)))
    if x2 - x1 < 4 or y2 - y1 < 4:
        return 0.0
    roi = image[y1:y2, x1:x2]
    step = max(1, max(roi.shape[0], roi.shape[1]) // 64)
    roi = roi[::step, ::step]
    if roi.shape[0] < 3 or roi.shape[1] < 3:
        return 0.0
    if roi.ndim == 3 and roi.shape[2] >= 3:
        # BGR luminance (OpenCV order)
        gray = (
            0.114 * roi[:, :, 0].astype(np.float32)
            + 0.587 * roi[:, :, 1].astype(np.float32)
            + 0.299 * roi[:, :, 2].astype(np.float32)
        )
    else:
        gray = roi.astype(np.float32)
    lap = (
        gray[:-2, 1:-1]
        + gray[2:, 1:-1]
        + gray[1:-1, :-2]
        + gray[1:-1, 2:]
        - 4.0 * gray[1:-1, 1:-1]
    )
    return float(np.var(lap))


def _face_has_variation(image: np.ndarray, box: tuple[float, float, float, float]) -> bool:
    """True if the face crop has real pixel variation (guards flat synthetic test images)."""
    if image is None or image.ndim < 2 or image.size == 0:
        return False
    ih, iw = image.shape[:2]
    x, y, w, h = box
    x1 = max(0, int(math.floor(x)))
    y1 = max(0, int(math.floor(y)))
    x2 = min(iw, int(math.ceil(x + w)))
    y2 = min(ih, int(math.ceil(y + h)))
    if x2 - x1 < 4 or y2 - y1 < 4:
        return False
    return bool(float(np.std(image[y1:y2, x1:x2])) > 1.0)


def sample_quality(
    face_score: float,
    brightness: float | None,
    facing: FacingAssessment | None = None,
    sharpness: float | None = None,
) -> float:
    """Rates an enrollment sample from 0 to 1 using confidence, light, pose, and focus."""
    conf = min(max(float(face_score), 0.0), 1.0)
    if brightness is None:
        light = 0.8
    elif brightness < MIN_FACE_BRIGHTNESS:
        light = 0.0
    elif brightness < 80.0:
        light = 0.5 + 0.5 * (brightness - MIN_FACE_BRIGHTNESS) / (80.0 - MIN_FACE_BRIGHTNESS)
    elif brightness <= 210.0:
        light = 1.0
    else:
        light = max(0.3, 1.0 - (brightness - 210.0) / 90.0)

    pose_q = 1.0
    if facing is not None and facing.available:
        if not facing.facing:
            pose_q = 0.0
        else:
            yaw_pen = min(abs(facing.yaw_ratio or 0.0) / 0.45, 0.5)
            roll_pen = min(abs(facing.roll_deg or 0.0) / 45.0, 0.3)
            pitch_pen = min(abs((facing.pitch_ratio if facing.pitch_ratio is not None else 0.5) - 0.5) / 0.4, 0.3)
            pose_q = max(0.2, 1.0 - 0.5 * yaw_pen - 0.25 * roll_pen - 0.25 * pitch_pen)

    if sharpness is None or sharpness <= 0.0:
        sharp_q = 0.8
    else:
        sharp_q = min(1.0, math.sqrt(sharpness / 120.0))

    return float(min(max(0.30 * conf + 0.25 * light + 0.25 * pose_q + 0.20 * sharp_q, 0.0), 1.0))


def similarity_details(
    vector: np.ndarray,
    faceprint: Faceprint,
    top_k: int = DEFAULT_MATCH_TOP_K,
    best_weight: float = DEFAULT_BEST_MATCH_WEIGHT,
) -> tuple[float, float]:
    """Compares a face vector against stored diverse looks.

    Returns (combined_score, best_single_score). Blending the closest look with the
    top-K average keeps a sparse evening or slight-angle look from being drowned out
    by dozens of bright frontal looks, while still resisting single-frame noise.
    """
    v = normalized(vector)
    if v.size != faceprint.vectors.shape[1]:
        raise FaceprintIncompatible(
            f"face vector size {v.size} does not match enrolled face ({faceprint.vectors.shape[1]})"
        )
    if float(np.linalg.norm(v)) == 0.0:
        return 0.0, 0.0
    scores = faceprint.vectors @ v
    k = min(max(1, int(top_k)), len(scores))
    best_k = np.sort(scores)[-k:]
    best_single = float(best_k[-1])
    topk_mean = float(np.mean(best_k))
    w = min(max(float(best_weight), 0.0), 1.0)
    combined = w * best_single + (1.0 - w) * topk_mean
    return float(combined), best_single


def similarity(
    vector: np.ndarray,
    faceprint: Faceprint,
    top_k: int = DEFAULT_MATCH_TOP_K,
    best_weight: float = DEFAULT_BEST_MATCH_WEIGHT,
) -> float:
    """How alike a face is to yours (blended best + top-K enrolled looks)."""
    return similarity_details(vector, faceprint, top_k=top_k, best_weight=best_weight)[0]


def select_diverse_faceprints(
    vectors: np.ndarray | list[np.ndarray],
    widths: np.ndarray | list[float],
    brightnesses: np.ndarray | list[float] | None = None,
    qualities: np.ndarray | list[float] | None = None,
    poses: np.ndarray | list[tuple[float, float, float]] | None = None,
    model_id: int | None = None,
    max_looks: int = 200,
    dedup_similarity: float = DEFAULT_DEDUP_SIMILARITY,
) -> Faceprint:
    """Builds a compact, diverse faceprint bank across lighting conditions and head angles.

    1. Drops non-finite or zero-norm vectors.
    2. Deduplicates near-identical looks within each (lighting, pose) bucket, keeping
       the highest-quality sample.
    3. If more than `max_looks` remain, balances across buckets using farthest-point
       diversity selection so older lighting conditions are never blindly pushed out.
    """
    vec_arr = np.asarray(vectors, dtype=np.float32)
    if vec_arr.ndim == 1:
        vec_arr = vec_arr.reshape(1, -1)
    width_arr = np.asarray(widths, dtype=np.float32).reshape(-1)
    if vec_arr.ndim != 2 or len(vec_arr) == 0 or len(vec_arr) != len(width_arr):
        raise ValueError("vectors and widths must be non-empty and match in length")

    has_b = brightnesses is not None
    has_q = qualities is not None
    has_p = poses is not None
    b_arr = np.asarray(brightnesses, dtype=np.float32).reshape(-1) if has_b else np.full(len(vec_arr), 120.0, dtype=np.float32)
    q_arr = np.asarray(qualities, dtype=np.float32).reshape(-1) if has_q else np.full(len(vec_arr), 0.7, dtype=np.float32)
    p_arr = np.asarray(poses, dtype=np.float32).reshape(-1, 3) if has_p else np.tile(np.array([0.0, 0.0, 0.5], dtype=np.float32), (len(vec_arr), 1))
    if len(b_arr) != len(vec_arr) or len(q_arr) != len(vec_arr) or len(p_arr) != len(vec_arr):
        raise ValueError("brightnesses, qualities, and poses must match vectors length")

    # Filter out invalid rows.
    valid_indices: list[int] = []
    norm_vecs: list[np.ndarray] = []
    for i in range(len(vec_arr)):
        w = float(width_arr[i])
        if not math.isfinite(w) or w <= 0.0:
            continue
        if not np.all(np.isfinite(vec_arr[i])):
            continue
        nv = normalized(vec_arr[i])
        if float(np.linalg.norm(nv)) == 0.0:
            continue
        valid_indices.append(i)
        norm_vecs.append(nv)

    if not valid_indices:
        raise ValueError("no valid finite face vectors to enroll")

    norm_mat = np.stack(norm_vecs).astype(np.float32)
    width_arr = width_arr[valid_indices]
    b_arr = np.where(np.isfinite(b_arr[valid_indices]), b_arr[valid_indices], 120.0).astype(np.float32)
    q_arr = np.where(np.isfinite(q_arr[valid_indices]), np.clip(q_arr[valid_indices], 0.0, 1.0), 0.7).astype(np.float32)
    p_valid = p_arr[valid_indices]
    p_arr = np.where(np.isfinite(p_valid), p_valid, np.array([0.0, 0.0, 0.5], dtype=np.float32)).astype(np.float32)

    # Group by (lighting band, pose bucket) and deduplicate within each bucket.
    buckets: dict[tuple[str, str], list[int]] = {}
    for i in range(len(norm_mat)):
        key = (lighting_bucket(float(b_arr[i])), pose_bucket((float(p_arr[i, 0]), float(p_arr[i, 1]), float(p_arr[i, 2]))))
        buckets.setdefault(key, []).append(i)

    deduped_by_bucket: dict[tuple[str, str], list[int]] = {}
    for key, idxs in buckets.items():
        # Highest quality first so duplicates yield to crisper, better-lit frames.
        ordered = sorted(idxs, key=lambda idx: float(q_arr[idx]), reverse=True)
        kept: list[int] = []
        for idx in ordered:
            if not kept:
                kept.append(idx)
                continue
            sims = norm_mat[kept] @ norm_mat[idx]
            if float(np.max(sims)) < dedup_similarity:
                kept.append(idx)
        deduped_by_bucket[key] = kept

    total_kept = sum(len(v) for v in deduped_by_bucket.values())
    budget = max(1, int(max_looks))
    if total_kept <= budget:
        selected = [idx for key in sorted(deduped_by_bucket) for idx in deduped_by_bucket[key]]
    else:
        # Balanced round-robin farthest-point selection across all lighting/pose buckets.
        selected: list[int] = []
        bucket_keys = sorted(deduped_by_bucket)
        remaining = {k: list(deduped_by_bucket[k]) for k in bucket_keys}
        chosen_in_bucket: dict[tuple[str, str], list[int]] = {k: [] for k in bucket_keys}
        while len(selected) < budget:
            progressed = False
            for k in bucket_keys:
                rem = remaining[k]
                if not rem or len(selected) >= budget:
                    continue
                progressed = True
                if not chosen_in_bucket[k]:
                    # First pick per bucket: highest quality (already sorted).
                    pick = rem.pop(0)
                else:
                    # Farthest-point from already-chosen prototypes in this bucket (lowest max cosine).
                    chosen_mat = norm_mat[chosen_in_bucket[k]]
                    best_pos = 0
                    best_score = (-2.0, -1.0)
                    for pos, cand in enumerate(rem):
                        max_sim = float(np.max(chosen_mat @ norm_mat[cand]))
                        # Higher diversity (-max_sim) first, quality breaks ties.
                        score = (-round(max_sim, 4), float(q_arr[cand]))
                        if score > best_score:
                            best_score = score
                            best_pos = pos
                    pick = rem.pop(best_pos)
                chosen_in_bucket[k].append(pick)
                selected.append(pick)
            if not progressed:
                break

    sel = np.asarray(selected, dtype=np.int64)
    return Faceprint(
        vectors=norm_mat[sel].astype(np.float32),
        widths=width_arr[sel].astype(np.float32),
        brightnesses=b_arr[sel].astype(np.float32) if has_b else None,
        qualities=q_arr[sel].astype(np.float32) if has_q else None,
        poses=p_arr[sel].astype(np.float32) if has_p else None,
        model_id=model_id,
    )


def merge_faceprints(
    old: Faceprint | None,
    new: Faceprint,
    max_looks: int = 200,
    dedup_similarity: float = DEFAULT_DEDUP_SIMILARITY,
) -> Faceprint:
    """Combines an existing enrolled faceprint with newly captured looks safely."""
    if old is None:
        return select_diverse_faceprints(
            new.vectors,
            new.widths,
            brightnesses=new.brightnesses,
            qualities=new.qualities,
            poses=new.poses,
            model_id=new.model_id,
            max_looks=max_looks,
            dedup_similarity=dedup_similarity,
        )
    if old.embedding_dim != new.embedding_dim:
        raise FaceprintIncompatible(
            f"existing enrolled face uses {old.model_name} ({old.embedding_dim} numbers) "
            f"but the active model is {new.model_name} ({new.embedding_dim} numbers); "
            "run desk-face enroll to start fresh with the active model"
        )
    if old.model_id is not None and new.model_id is not None and old.model_id != new.model_id:
        raise FaceprintIncompatible(
            f"existing enrolled face uses {old.model_name} but the active model is {new.model_name}; "
            "run desk-face enroll to start fresh"
        )

    vectors = np.concatenate([old.vectors, new.vectors], axis=0)
    widths = np.concatenate([old.widths, new.widths], axis=0)
    use_meta = any(
        x is not None
        for x in (old.brightnesses, new.brightnesses, old.qualities, new.qualities, old.poses, new.poses)
    )
    if use_meta:
        old_b = old.brightnesses if old.brightnesses is not None else np.full(len(old.vectors), 120.0, dtype=np.float32)
        new_b = new.brightnesses if new.brightnesses is not None else np.full(len(new.vectors), 120.0, dtype=np.float32)
        brightnesses = np.concatenate([old_b, new_b], axis=0)

        old_q = old.qualities if old.qualities is not None else np.full(len(old.vectors), 0.65, dtype=np.float32)
        new_q = new.qualities if new.qualities is not None else np.full(len(new.vectors), 0.7, dtype=np.float32)
        qualities = np.concatenate([old_q, new_q], axis=0)

        old_p = old.poses if old.poses is not None else np.tile(np.array([0.0, 0.0, 0.5], dtype=np.float32), (len(old.vectors), 1))
        new_p = new.poses if new.poses is not None else np.tile(np.array([0.0, 0.0, 0.5], dtype=np.float32), (len(new.vectors), 1))
        poses = np.concatenate([old_p, new_p], axis=0)
    else:
        brightnesses = qualities = poses = None

    model_id = new.model_id if new.model_id is not None else old.model_id
    return select_diverse_faceprints(
        vectors,
        widths,
        brightnesses=brightnesses,
        qualities=qualities,
        poses=poses,
        model_id=model_id,
        max_looks=max_looks,
        dedup_similarity=dedup_similarity,
    )


def _fsync_dir(path: Path) -> None:
    if not hasattr(os, "O_DIRECTORY"):
        return
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def save_faceprint(path: str | Path, faceprint: Faceprint) -> None:
    """Atomically saves enrolled face numbers (and optional numeric-only v2 metadata)."""
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp.npz")
    arrays: dict[str, np.ndarray] = {
        "vectors": np.asarray(faceprint.vectors, dtype=np.float32),
        "widths": np.asarray(faceprint.widths, dtype=np.float32),
    }
    has_v2 = False
    if faceprint.brightnesses is not None:
        arrays["brightnesses"] = np.asarray(faceprint.brightnesses, dtype=np.float32)
        has_v2 = True
    if faceprint.qualities is not None:
        arrays["qualities"] = np.asarray(faceprint.qualities, dtype=np.float32)
        has_v2 = True
    if faceprint.poses is not None:
        arrays["poses"] = np.asarray(faceprint.poses, dtype=np.float32)
        has_v2 = True
    if faceprint.model_id is not None:
        arrays["model_id"] = np.array([int(faceprint.model_id)], dtype=np.int32)
        has_v2 = True
    if has_v2:
        arrays["format_version"] = np.array([2], dtype=np.int32)

    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            np.savez(f, **arrays)
            if hasattr(os, "fchmod"):
                os.fchmod(f.fileno(), 0o600)
            f.flush()
            os.fsync(f.fileno())  # on the card before the swap, in case the power goes
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    os.replace(tmp, p)
    _fsync_dir(p.parent)


def _is_real_number_array(arr: np.ndarray) -> bool:
    return bool(np.issubdtype(arr.dtype, np.number) and arr.dtype != np.bool_)


def load_faceprint_status(path: str | Path) -> tuple[Faceprint | None, str | None]:
    """Loads v1 or v2 face.npz safely.

    Returns (faceprint, None) on success, (None, None) if the file doesn't exist,
    or (None, plain_english_reason) if the file is damaged or incompatible.
    """
    p = Path(path).expanduser()
    if not p.exists():
        return None, None
    try:
        with np.load(p, allow_pickle=False) as data:
            vectors = np.array(data["vectors"])
            widths = np.array(data["widths"])
            brightnesses = np.array(data["brightnesses"]) if "brightnesses" in data.files else None
            qualities = np.array(data["qualities"]) if "qualities" in data.files else None
            poses = np.array(data["poses"]) if "poses" in data.files else None
            model_id_arr = np.array(data["model_id"]) if "model_id" in data.files else None
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as e:
        return None, f"could not read enrolled face ({e})"

    if not (_is_real_number_array(vectors) and _is_real_number_array(widths)):
        return None, "enrolled face contains non-numeric data"
    if (
        vectors.ndim != 2
        or widths.ndim != 1
        or len(vectors) == 0
        or vectors.shape[1] == 0
        or len(vectors) != len(widths)
    ):
        return None, "enrolled face looks damaged"
    if not (np.all(np.isfinite(vectors)) and np.all(np.isfinite(widths))):
        return None, "enrolled face contains invalid numbers"
    if np.any(widths <= 0):
        return None, "enrolled face contains invalid face widths"

    norms = np.linalg.norm(vectors.astype(np.float32), axis=1)
    if np.any(norms == 0):
        return None, "enrolled face contains empty face vectors"

    n = len(vectors)
    if brightnesses is not None:
        if not _is_real_number_array(brightnesses) or brightnesses.shape != (n,) or not np.all(np.isfinite(brightnesses)):
            return None, "enrolled face brightness metadata looks damaged"
        brightnesses = brightnesses.astype(np.float32)
    if qualities is not None:
        if not _is_real_number_array(qualities) or qualities.shape != (n,) or not np.all(np.isfinite(qualities)):
            return None, "enrolled face quality metadata looks damaged"
        qualities = qualities.astype(np.float32)
    if poses is not None:
        if not _is_real_number_array(poses) or poses.shape != (n, 3) or not np.all(np.isfinite(poses)):
            return None, "enrolled face pose metadata looks damaged"
        poses = poses.astype(np.float32)

    model_id: int | None = None
    if model_id_arr is not None:
        if not _is_real_number_array(model_id_arr) or model_id_arr.size != 1 or not np.all(np.isfinite(model_id_arr)):
            return None, "enrolled face model metadata looks damaged"
        model_id = int(model_id_arr.reshape(-1)[0])
        if model_id not in MODEL_NAMES:
            return None, f"enrolled face uses an unsupported model id ({model_id})"
        expected_dim = MODEL_DIMS[MODEL_NAMES[model_id]]
        if vectors.shape[1] != expected_dim:
            return None, f"enrolled face size ({vectors.shape[1]}) doesn't match model {MODEL_NAMES[model_id]}"

    norm_vectors = np.stack([normalized(v) for v in vectors]).astype(np.float32)
    return (
        Faceprint(
            vectors=norm_vectors,
            widths=widths.astype(np.float32),
            brightnesses=brightnesses,
            qualities=qualities,
            poses=poses,
            model_id=model_id,
        ),
        None,
    )


def load_faceprint(path: str | Path) -> Faceprint | None:
    fp, reason = load_faceprint_status(path)
    if reason is not None:
        log.warning("Enrolled face at %s is unusable (%s); run desk-face to re-enroll", Path(path).expanduser(), reason)
    return fp


def head_point(body: Person, min_score: float) -> tuple[float, float] | None:
    """Where the pose model puts your face: your nose, or else the middle of your eyes and ears."""
    if body.visible(NOSE, min_score):
        return body.keypoints[NOSE][:2]
    pts = [body.keypoints[i][:2] for i in (LEFT_EYE, RIGHT_EYE, LEFT_EAR, RIGHT_EAR) if body.visible(i, min_score)]
    if not pts:
        return None
    return sum(x for x, _ in pts) / len(pts), sum(y for _, y in pts) / len(pts)


def on_head(box: tuple[float, float, float, float], point: tuple[float, float], margin: float = 0.25) -> bool:
    """Whether a face box (as shares of the picture) covers the head point, with some slack."""
    left, top, width, height = box
    x, y = point
    return (
        left - margin * width <= x <= left + (1 + margin) * width
        and top - margin * height <= y <= top + (1 + margin) * height
    )


# A shoulder this close to the picture's edge, or past it, may simply be out of view.
EDGE_MARGIN = 0.04


def body_fit(
    box: tuple[float, float, float, float], body: Person, min_score: float, usual_width: float | None
) -> tuple[str, float | None, float | None]:
    """Why the face doesn't sit on a seated body at your normal distance ("" if it does),
    with the face's width as a share of the shoulders' and of your enrolled face's.
    A photo held up close is too big for the shoulders, and one held away is too small."""
    point = head_point(body, min_score)
    if point is None:
        return "no_head", None, None
    if not on_head(box, point):
        return "off_head", None, None
    width = box[2]
    usual_ratio = width / usual_width if usual_width else None
    left = body.visible(LEFT_SHOULDER, min_score)
    right = body.visible(RIGHT_SHOULDER, min_score)
    shoulder_ratio = None
    def _bottom_cropped_ok() -> bool:
        if usual_ratio is None:
            return False
        head_points = sum(
            1 for i in (NOSE, LEFT_EYE, RIGHT_EYE, LEFT_EAR, RIGHT_EAR) if body.visible(i, min_score)
        )
        pred_shoulder_y = box[1] + box[3] + 0.9 * box[3]
        return head_points >= 3 and pred_shoulder_y >= 1.0 - EDGE_MARGIN

    if left and right:
        (lx, ly), (rx, ry) = body.keypoints[LEFT_SHOULDER][:2], body.keypoints[RIGHT_SHOULDER][:2]
        # Straight-line distance, so leaning to one side doesn't make the shoulders look narrow.
        shoulders = math.hypot(lx - rx, ly - ry)
        shoulder_ratio = width / shoulders if shoulders > 0 else None
        if shoulder_ratio is None or shoulder_ratio > FACE_TO_SHOULDERS[1]:
            return "big_for_shoulders", shoulder_ratio, usual_ratio
        if shoulder_ratio < FACE_TO_SHOULDERS[0]:
            return "small_for_shoulders", shoulder_ratio, usual_ratio
    elif left or right:
        # Sitting near the side of the picture: the other shoulder can be out of view.
        # Only then, and only once your face size is known, that size has to do alone.
        seen = body.keypoints[LEFT_SHOULDER if left else RIGHT_SHOULDER][0]
        hidden = 2 * point[0] - seen  # mirrored about your head
        if usual_ratio is None or (EDGE_MARGIN <= hidden <= 1 - EDGE_MARGIN and not _bottom_cropped_ok()):
            return "no_shoulders", None, usual_ratio
    else:
        if not _bottom_cropped_ok():
            return "no_shoulders", None, usual_ratio
    if usual_ratio is not None:
        if usual_ratio > FACE_TO_USUAL[1]:
            return "bigger_than_usual", shoulder_ratio, usual_ratio
        if usual_ratio < FACE_TO_USUAL[0]:
            return "smaller_than_usual", shoulder_ratio, usual_ratio
    return "", shoulder_ratio, usual_ratio


def fits_body(box: tuple[float, float, float, float], body: Person, min_score: float, usual_width: float | None) -> bool:
    """The face has to sit on a seated body at your normal distance from the camera."""
    return body_fit(box, body, min_score, usual_width)[0] == ""


def square_crop(image: np.ndarray, box: tuple[float, float, float, float], scale: float) -> np.ndarray:
    """A square around the face, `scale` times its longer side, mirrored at the picture's edges."""
    import cv2

    x, y, w, h = box
    size = max(int(max(w, h) * scale), 1)
    left = int(x + w / 2 - size / 2)
    top = int(y + h / 2 - size / 2)
    ih, iw = image.shape[:2]
    pad = [max(0, -top), max(0, top + size - ih), max(0, -left), max(0, left + size - iw)]
    part = image[max(0, top) : min(ih, top + size), max(0, left) : min(iw, left + size)]
    if part.size == 0:
        return np.zeros((size, size, 3), dtype=image.dtype)
    out = cv2.copyMakeBorder(part, *pad, cv2.BORDER_REFLECT_101)
    return out[:size, :size]


def silent_fas_box(src_w: int, src_h: int, box: tuple[float, float, float, float], scale: float) -> tuple[int, int, int, int]:
    """Expanded crop coordinates matching Silent-Face-Anti-Spoofing (2.7x / 4.0x)."""
    x, y, box_w, box_h = box
    if box_w <= 0 or box_h <= 0 or src_w <= 1 or src_h <= 1:
        return 0, 0, max(0, src_w - 1), max(0, src_h - 1)
    clamped_scale = min((src_h - 1) / box_h, (src_w - 1) / box_w, scale)
    new_w = box_w * clamped_scale
    new_h = box_h * clamped_scale
    cx = x + box_w / 2.0
    cy = y + box_h / 2.0
    left = cx - new_w / 2.0
    top = cy - new_h / 2.0
    right = cx + new_w / 2.0
    bottom = cy + new_h / 2.0
    if left < 0:
        right -= left
        left = 0.0
    if top < 0:
        bottom -= top
        top = 0.0
    if right > src_w - 1:
        left -= right - (src_w - 1)
        right = float(src_w - 1)
    if bottom > src_h - 1:
        top -= bottom - (src_h - 1)
        bottom = float(src_h - 1)
    x1 = max(0, min(src_w - 1, int(left)))
    y1 = max(0, min(src_h - 1, int(top)))
    x2 = max(x1, min(src_w - 1, int(right)))
    y2 = max(y1, min(src_h - 1, int(bottom)))
    return x1, y1, x2, y2


def silent_fas_margin(logits_list: list[np.ndarray]) -> float:
    """Converts 3-class SilentFAS logits [paper, real, screen] into a real-vs-fake log-odds score.

    Positive means real, negative means fake, 0.0 is the even line (same sign convention
    as the base MiniFAS score).
    """
    if not logits_list:
        return 0.0
    probs_sum = np.zeros(3, dtype=np.float64)
    for logits in logits_list:
        arr = np.asarray(logits, dtype=np.float64).reshape(-1)[:3]
        shifted = arr - np.max(arr)
        exp = np.exp(shifted)
        total = float(np.sum(exp))
        if total > 0 and math.isfinite(total):
            probs_sum += exp / total
    avg = probs_sum / len(logits_list)
    p_real = max(float(avg[1]), 1e-6)
    p_fake = max(float(avg[0] + avg[2]), 1e-6)
    return float(max(-8.0, min(8.0, math.log(p_real / p_fake))))


def fuse_spoof_scores(primary_scores: list[float], silent_score: float | None = None) -> float:
    """Combines primary multi-crop MiniFAS scores with optional SilentFAS ensemble output.

    Conservative when any scale/model flags fake, so a photo or phone bezel caught on
    the wider crop can't be hidden by a high tight-crop score. Allows strong wide-crop +
    SilentFAS consensus to override a mild indoor or dim evening wobble on the legacy
    tight crop while keeping severe tight-crop rejections strictly negative.
    """
    if not primary_scores:
        return 0.0 if silent_score is None else float(silent_score)
    if len(primary_scores) == 1:
        tight = float(primary_scores[0])
        wide = tight
        blended = tight
        primary = tight
    else:
        tight = float(primary_scores[0])
        wide = float(np.mean(primary_scores[1:]))
        blended = 0.7 * tight + 0.3 * wide
        primary = min(tight, blended)
    if silent_score is None:
        return primary
    s = float(silent_score)
    if s < 0.0:
        return min(primary, s)
    if primary < 0.0:
        if len(primary_scores) > 1:
            if s >= 2.0 and wide >= 0.0 and tight > -1.5:
                return 0.35 * max(0.0, blended) + 0.65 * s
            if s >= 4.0 and wide >= 0.5 and tight > -3.0:
                return 0.25 * max(0.0, wide) + 0.75 * s
            if s >= 6.0 and wide >= -0.4 and tight > -2.2:
                return 0.25 * max(0.0, wide) + 0.75 * s
        return min(primary, s)
    return 0.5 * (primary + s)


def _face_thumbnail(image: np.ndarray, box: tuple[float, float, float, float]) -> np.ndarray | None:
    """Tiny 16x16 in-memory grayscale crop for frozen-frame replay checks (never saved)."""
    if image is None or image.ndim < 2 or image.size == 0:
        return None
    ih, iw = image.shape[:2]
    x, y, w, h = box
    x1 = max(0, int(math.floor(x)))
    y1 = max(0, int(math.floor(y)))
    x2 = min(iw, int(math.ceil(x + w)))
    y2 = min(ih, int(math.ceil(y + h)))
    if x2 - x1 < 8 or y2 - y1 < 8:
        return None
    roi = image[y1:y2, x1:x2]
    ys = np.linspace(0, roi.shape[0] - 1, 16, dtype=np.int32)
    xs = np.linspace(0, roi.shape[1] - 1, 16, dtype=np.int32)
    sampled = roi[np.ix_(ys, xs)]
    if sampled.ndim == 3 and sampled.shape[2] >= 3:
        gray = (
            0.114 * sampled[:, :, 0].astype(np.float32)
            + 0.587 * sampled[:, :, 1].astype(np.float32)
            + 0.299 * sampled[:, :, 2].astype(np.float32)
        )
    else:
        gray = sampled.astype(np.float32)
    return gray


class TemporalAntiSpoof:
    """Short-window offline anti-spoof helper (all in memory, zero saved frames).

    - Spots frozen/identical replay feeds on real textured camera pictures.
    - Smooths flickering photo scores with a short rolling median so one lucky frame
      can't slip past while a single real-face glitch still recovers cleanly.
    - Notes sudden unnatural box jumps (e.g., snapping a phone up in front of the camera).
    """

    def __init__(self, window_seconds: float = 2.5, max_samples: int = 3):
        self.window_seconds = window_seconds
        self.max_samples = max(3, int(max_samples))
        self._lock = threading.Lock()
        self._generation = 0
        self._scores: deque[tuple[float, float]] = deque(maxlen=self.max_samples)
        self._last_time: float | None = None
        self._last_thumb: np.ndarray | None = None
        self._last_box: tuple[float, float, float, float] | None = None
        self._frozen_streak = 0

    def reset(self) -> int:
        with self._lock:
            self._scores.clear()
            self._last_time = None
            self._last_thumb = None
            self._last_box = None
            self._frozen_streak = 0
            self._generation += 1
            return self._generation

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def update(
        self,
        now: float,
        image: np.ndarray,
        pixel_box: tuple[float, float, float, float],
        norm_box: tuple[float, float, float, float],
        raw_score: float,
        expected_generation: int | None = None,
    ) -> tuple[float, str]:
        thumb = _face_thumbnail(image, pixel_box)
        with self._lock:
            if expected_generation is not None and expected_generation != self._generation:
                return float(raw_score), ""
            if self._last_time is not None and (now < self._last_time or now - self._last_time > self.window_seconds):
                self._scores.clear()
                self._last_time = None
                self._last_thumb = None
                self._last_box = None
                self._frozen_streak = 0
            while self._scores and now - self._scores[0][0] > self.window_seconds:
                self._scores.popleft()

            reason = ""
            if thumb is not None and float(np.std(thumb)) > 1.0:
                if self._last_thumb is not None and self._last_time is not None and (now - self._last_time) >= 0.08:
                    mad = float(np.mean(np.abs(thumb - self._last_thumb)))
                    if mad < 0.35:
                        self._frozen_streak += 1
                    else:
                        self._frozen_streak = 0
                self._last_thumb = thumb
            else:
                # Constant/synthetic blank test image: never falsely flag as frozen.
                self._frozen_streak = 0
                self._last_thumb = None

            if self._last_box is not None and self._last_time is not None and 0.0 < (now - self._last_time) <= 0.35:
                old_cx = self._last_box[0] + self._last_box[2] / 2.0
                old_cy = self._last_box[1] + self._last_box[3] / 2.0
                new_cx = norm_box[0] + norm_box[2] / 2.0
                new_cy = norm_box[1] + norm_box[3] / 2.0
                shift = math.hypot(new_cx - old_cx, new_cy - old_cy)
                w_ratio = norm_box[2] / self._last_box[2] if self._last_box[2] > 0 else 1.0
                if shift > 0.25 or w_ratio < 0.6 or w_ratio > 1.65:
                    reason = "sudden_jump"
            self._last_box = norm_box
            self._last_time = now

            effective = float(raw_score)
            if self._frozen_streak >= 2:
                reason = "frozen_frame"
                effective = min(effective, -2.0)

            self._scores.append((now, effective))
            if len(self._scores) >= 3 and reason != "frozen_frame":
                recent = [s for _, s in self._scores]
                effective = min(effective, float(np.median(recent)))
            if effective < 0.0 and not reason:
                reason = "spoof_model"
            return effective, reason


def align_face_crop(cv2, image: np.ndarray, face: Face, size: int = 112) -> np.ndarray | None:
    """Aligns a face to the standard 112x112 ArcFace reference using YuNet's 5 landmarks."""
    lm = landmarks_from_row(face.row)
    if lm is None:
        return None
    ref = ARCFACE_REF_POINTS * (float(size) / 112.0)
    matrix, _ = cv2.estimateAffinePartial2D(lm, ref, method=cv2.LMEDS)
    if matrix is None:
        return None
    return cv2.warpAffine(image, matrix, (size, size), borderValue=0.0)


class _OnnxRunner:
    """Thin ONNX runner preferring onnxruntime with transparent OpenCV DNN fallback."""

    def __init__(self, path: str | Path, cv2_mod, *, threads: int = 4):
        model_path = str(path)
        self.backend = "opencv"
        self._session = None
        self._input_name: str | None = None
        self._net = None
        try:
            import onnxruntime as ort

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = threads
            opts.inter_op_num_threads = 1
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            session = ort.InferenceSession(
                model_path,
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            self._input_name = session.get_inputs()[0].name
            self._session = session
            self.backend = "onnxruntime"
        except Exception as e:
            if not isinstance(e, ImportError):
                log.debug(
                    "onnxruntime couldn't load %s (%s); falling back to OpenCV DNN",
                    Path(model_path).name,
                    e,
                )
            self._net = cv2_mod.dnn.readNetFromONNX(model_path)

    def forward(self, blob: np.ndarray) -> np.ndarray:
        if self._session is not None:
            inputs = {self._input_name: np.ascontiguousarray(blob, dtype=np.float32)}
            return np.asarray(self._session.run(None, inputs)[0], dtype=np.float32)
        self._net.setInput(blob)
        return np.asarray(self._net.forward(), dtype=np.float32)


class FaceEngine:
    """The offline face models. Pictures are BGR (OpenCV's usual colour order)."""

    supports_crop = True

    def __init__(self, models_dir: str, unlock=None, preferred_model: str | None = None):
        try:
            import cv2
        except ImportError as e:
            raise FaceModelsMissing("OpenCV isn't installed (sudo apt install python3-opencv).") from e
        version = opencv_version(cv2.__version__)
        if version < MIN_OPENCV or not hasattr(cv2, "FaceDetectorYN"):
            raise FaceModelsMissing(
                f"this Pi's OpenCV ({cv2.__version__}) is too old for the face models (needs 4.5.4+). "
                "Run `sudo apt install python3-opencv`."
            )
        # Take full advantage of the Pi 4B's 4 CPU cores
        try:
            cv2.setNumThreads(4)
            if hasattr(cv2, "setUseOptimized"):
                cv2.setUseOptimized(True)
        except Exception:
            pass
        folder = Path(models_dir)
        detector = detector_for(version)
        missing = [name for name in (detector, RECOGNIZER, REAL_FACE) if not (folder / name).exists()]
        if missing:
            raise FaceModelsMissing(
                f"the face models aren't downloaded yet ({', '.join(missing)}). "
                "Connect the Pi to the internet and run desk-face again."
            )
        self.cv2 = cv2
        self.anti_spoof_multicrop = bool(getattr(unlock, "anti_spoof_multicrop", True))
        requested = str(getattr(unlock, "face_model", "auto"))
        try:
            self.detector = cv2.FaceDetectorYN.create(str(folder / detector), "", (640, 480), 0.8, 0.3, 20)
            self.recognizer = cv2.FaceRecognizerSF.create(str(folder / RECOGNIZER), "")
            self.real_net = _OnnxRunner(folder / REAL_FACE, cv2)
            # Some models load on an OpenCV that can't run them, so try each one once now,
            # rather than failing on every picture later.
            blank = np.zeros((480, 640, 3), dtype=np.uint8)
            self.find(blank)
            self._real_score_primary(blank, Face((280.0, 200.0, 80.0, 100.0), 1.0, np.zeros(15, dtype=np.float32)), 1.5)
        except cv2.error as e:
            raise FaceModelsMissing(
                f"the face models don't run on this Pi's OpenCV ({cv2.__version__}): {str(e).strip()[-200:]}"
            ) from e

        # Optional stronger recognizer (w600k_mbf.onnx from setup/get-face-models.sh).
        # In "auto" mode, match an existing enrolled v1 sface faceprint so upgrades never break it.
        self.strong_net = None
        self.model_name = "sface"
        self.model_id = MODEL_ID_SFACE
        self.embedding_dim = MODEL_DIMS["sface"]
        want_strong = requested == "w600k_mbf" or (requested == "auto" and preferred_model != "sface")
        strong_path = folder / STRONG_RECOGNIZER
        if want_strong and strong_path.exists():
            try:
                net = _OnnxRunner(strong_path, cv2)
                test_blob = np.zeros((1, 3, 112, 112), dtype=np.float32)
                out = np.asarray(net.forward(test_blob), dtype=np.float32).reshape(-1)
                if out.size == MODEL_DIMS["w600k_mbf"] and np.all(np.isfinite(out)):
                    self.strong_net = net
                    self.model_name = "w600k_mbf"
                    self.model_id = MODEL_ID_W600K_MBF
                    self.embedding_dim = MODEL_DIMS["w600k_mbf"]
                else:
                    log.warning("Optional face model %s returned unexpected output; using SFace", STRONG_RECOGNIZER)
            except Exception as e:
                log.warning("Optional face model %s couldn't run on this OpenCV (%s); using SFace", STRONG_RECOGNIZER, e)
        elif requested == "w600k_mbf":
            log.warning(
                "Configured face_model='w600k_mbf' not found at %s (run setup/get-face-models.sh); using SFace",
                strong_path,
            )

        # Optional multi-scale SilentFAS models (2.7x + 4.0x) for stronger offline anti-spoof.
        self.silent_fas_nets: list[tuple[float, str, object]] = []
        if self.anti_spoof_multicrop:
            for scale, filename in ((2.7, SILENT_FAS_V2), (4.0, SILENT_FAS_V1SE)):
                model_path = folder / filename
                if not model_path.exists():
                    continue
                try:
                    net = _OnnxRunner(model_path, cv2)
                    test_blob = np.zeros((1, 3, 80, 80), dtype=np.float32)
                    out = np.asarray(net.forward(test_blob), dtype=np.float32).reshape(-1)
                    if out.size >= 3 and np.all(np.isfinite(out[:3])):
                        self.silent_fas_nets.append((scale, filename, net))
                except Exception as e:
                    log.warning("Optional anti-spoof model %s couldn't run (%s); skipping it", filename, e)

    @property
    def backend(self) -> str:
        runners = [getattr(self, "real_net", None), getattr(self, "strong_net", None)]
        runners.extend(net for _, _, net in getattr(self, "silent_fas_nets", ()))
        if any(getattr(r, "backend", None) == "onnxruntime" for r in runners if r is not None):
            return "onnxruntime"
        return "opencv"

    @property
    def loaded_models(self) -> dict[str, object]:
        return {
            "recognizer": self.model_name,
            "embedding_dim": self.embedding_dim,
            "anti_spoof_multicrop": self.anti_spoof_multicrop,
            "silent_fas_models": [name for _, name, _ in self.silent_fas_nets],
            "backend": self.backend,
        }

    def find(self, image: np.ndarray) -> list[Face]:
        h, w = image.shape[:2]
        if w > 360 or h > 270:
            scale = min(320.0 / w, 240.0 / h)
            dw = max(1, int(round(w * scale)))
            dh = max(1, int(round(h * scale)))
            det_img = self.cv2.resize(image, (dw, dh), interpolation=self.cv2.INTER_AREA)
            sx, sy = w / dw, h / dh
            self.detector.setInputSize((dw, dh))
        else:
            det_img = image
            sx = sy = 1.0
            self.detector.setInputSize((w, h))
        _, rows = self.detector.detect(det_img)
        if rows is None:
            return []
        faces = []
        for raw in rows:
            if sx != 1.0 or sy != 1.0:
                row = np.array(raw, dtype=np.float32, copy=True)
                row[0] *= sx
                row[1] *= sy
                row[2] *= sx
                row[3] *= sy
                if row.size >= 14:
                    row[4:14:2] *= sx
                    row[5:14:2] *= sy
            else:
                row = raw
            x, y, fw, fh = (float(v) for v in row[:4])
            if min(fw, fh) >= MIN_FACE_PIXELS:
                faces.append(Face((x, y, fw, fh), float(row[14]), row))
        return faces

    def describe(self, image: np.ndarray, face: Face) -> np.ndarray:
        if self.strong_net is not None:
            aligned = align_face_crop(self.cv2, image, face, 112)
            if aligned is None:
                aligned = self.recognizer.alignCrop(image, face.row)
            blob = self.cv2.dnn.blobFromImage(
                aligned,
                scalefactor=1.0 / 127.5,
                size=(112, 112),
                mean=(127.5, 127.5, 127.5),
                swapRB=True,
            )
            return normalized(self.strong_net.forward(blob))
        aligned = self.recognizer.alignCrop(image, face.row)
        return normalized(self.recognizer.feature(aligned))

    def _real_score_primary(self, image: np.ndarray, face: Face, scale: float) -> float:
        cv2 = self.cv2
        crop = square_crop(image, face.box, scale)
        crop = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
        crop = cv2.resize(crop, (128, 128), interpolation=cv2.INTER_AREA if crop.shape[0] > 128 else cv2.INTER_LINEAR)
        blob = crop.transpose(2, 0, 1)[None].astype(np.float32) / 255.0
        real, fake = self.real_net.forward(blob)[0][:2]
        return float(real - fake)

    def _real_score_silent_fas(self, image: np.ndarray, face: Face) -> float | None:
        if not self.silent_fas_nets:
            return None
        cv2 = self.cv2
        ih, iw = image.shape[:2]
        logits: list[np.ndarray] = []
        for scale, _name, net in self.silent_fas_nets:
            x1, y1, x2, y2 = silent_fas_box(iw, ih, face.box, scale)
            crop = image[y1 : y2 + 1, x1 : x2 + 1]
            if crop.size == 0:
                continue
            resized = cv2.resize(crop, (80, 80), interpolation=cv2.INTER_AREA if min(crop.shape[:2]) > 80 else cv2.INTER_LINEAR)
            # Silent-Face-Anti-Spoofing takes BGR float32 in [0, 255] (CHW).
            blob = resized.astype(np.float32).transpose(2, 0, 1)[None]
            logits.append(np.asarray(net.forward(blob), dtype=np.float32).reshape(-1)[:3])
        return silent_fas_margin(logits) if logits else None

    def real_score(self, image: np.ndarray, face: Face) -> float:
        """Above 0: looks like a real face. Below 0: looks like a photo or a screen."""
        if self.anti_spoof_multicrop and self.silent_fas_nets:
            silent = self._real_score_silent_fas(image, face)
            if silent is not None and silent < 0.0:
                self.last_real_parts = {"silent": round(float(silent), 1)}
                return float(silent)
            tight = self._real_score_primary(image, face, 1.5)
            if silent is not None and silent >= 3.0 and tight >= 1.5:
                self.last_real_parts = {
                    "crop_1.5": round(float(tight), 1),
                    "silent": round(float(silent), 1),
                }
                return fuse_spoof_scores([tight], silent)
            wide = self._real_score_primary(image, face, 2.0)
            parts = {
                "crop_1.5": round(float(tight), 1),
                "crop_2.0": round(float(wide), 1),
            }
            if silent is not None:
                parts["silent"] = round(float(silent), 1)
            self.last_real_parts = parts
            return fuse_spoof_scores([tight, wide], silent)
        scales = (1.5, 2.0) if self.anti_spoof_multicrop else (1.5,)
        primary_scores = [self._real_score_primary(image, face, s) for s in scales]
        silent = self._real_score_silent_fas(image, face) if self.anti_spoof_multicrop else None
        self.last_real_parts = {f"crop_{s}": round(float(v), 1) for s, v in zip(scales, primary_scores)}
        if silent is not None:
            self.last_real_parts["silent"] = round(float(silent), 1)
        return fuse_spoof_scores(primary_scores, silent)

    def brightness(self, image: np.ndarray, face: Face) -> float:
        x, y, w, h = (int(v) for v in face.box)
        part = image[max(0, y) : y + h, max(0, x) : x + w]
        return float(part.mean()) if part.size else 0.0

    def benchmark(self, runs: int = 10, image_size: tuple[int, int] = (640, 480)) -> dict[str, object]:
        """Offline synthetic timing check (no camera, no saved pictures)."""
        return benchmark_engine(self, runs=runs, image_size=image_size)


def benchmark_engine(engine, runs: int = 10, image_size: tuple[int, int] = (640, 480)) -> dict[str, object]:
    """Times detect + describe + anti-spoof on an in-memory synthetic image (never saved)."""
    n_runs = max(1, int(runs))
    w, h = image_size
    rng = np.random.default_rng(0)
    image = rng.integers(40, 210, size=(h, w, 3), dtype=np.uint8)
    # Synthetic upright frontal face box & 5 landmarks in the center of the frame.
    fx, fy, fw, fh = w * 0.42, h * 0.28, w * 0.16, h * 0.24
    row = np.array(
        [
            fx, fy, fw, fh,
            fx + 0.32 * fw, fy + 0.38 * fh,
            fx + 0.68 * fw, fy + 0.38 * fh,
            fx + 0.50 * fw, fy + 0.58 * fh,
            fx + 0.36 * fw, fy + 0.78 * fh,
            fx + 0.64 * fw, fy + 0.78 * fh,
            0.98,
        ],
        dtype=np.float32,
    )
    sample_face = Face((fx, fy, fw, fh), 0.98, row)
    # Warm up once.
    detected = engine.find(image)
    face_for_stages = detected[0] if detected else sample_face
    engine.describe(image, face_for_stages)
    engine.real_score(image, face_for_stages)

    det_ms: list[float] = []
    desc_ms: list[float] = []
    spoof_ms: list[float] = []
    tot_ms: list[float] = []
    for _ in range(n_runs):
        t0 = time.perf_counter()
        engine.find(image)
        t1 = time.perf_counter()
        engine.describe(image, face_for_stages)
        t2 = time.perf_counter()
        engine.real_score(image, face_for_stages)
        t3 = time.perf_counter()
        det_ms.append((t1 - t0) * 1000.0)
        desc_ms.append((t2 - t1) * 1000.0)
        spoof_ms.append((t3 - t2) * 1000.0)
        tot_ms.append((t3 - t0) * 1000.0)

    median_total = float(np.median(tot_ms))
    p95_total = float(np.percentile(tot_ms, 95))
    return {
        "recognizer": getattr(engine, "model_name", "sface"),
        "embedding_dim": int(getattr(engine, "embedding_dim", 128)),
        "anti_spoof_multicrop": bool(getattr(engine, "anti_spoof_multicrop", False)),
        "silent_fas_models": [name for _, name, _ in getattr(engine, "silent_fas_nets", [])],
        "backend": getattr(engine, "backend", "opencv"),
        "runs": n_runs,
        "detect_ms": round(float(np.median(det_ms)), 1),
        "describe_ms": round(float(np.median(desc_ms)), 1),
        "real_score_ms": round(float(np.median(spoof_ms)), 1),
        "total_ms": round(median_total, 1),
        "p95_total_ms": round(p95_total, 1),
        "under_150ms": median_total < 150.0,
    }


def _offset_face(face: Face, dx: int, dy: int) -> Face:
    """Shift a face detected inside a cropped region back into full-frame pixel space."""
    x, y, fw, fh = face.box
    row = np.array(face.row, copy=True)
    if row.size >= 2:
        row[0] += dx
        row[1] += dy
    if row.size >= 14:
        row[4:14:2] += dx
        row[5:14:2] += dy
    return Face((x + dx, y + dy, fw, fh), face.score, row)


def _head_crop_bounds(
    point: tuple[float, float], w: int, h: int, fraction: float = 0.55, max_area_ratio: float = 0.7
) -> tuple[int, int, int, int] | None:
    """Return a generous (x1, y1, x2, y2) crop centered on the head point, or None."""
    if w < 320 or h < 240:
        return None
    crop_w = int(round(w * fraction))
    crop_h = int(round(h * fraction))
    if crop_w <= 0 or crop_h <= 0 or (crop_w * crop_h) >= max_area_ratio * (w * h):
        return None
    cx = int(round(point[0] * w))
    cy = int(round(point[1] * h))
    x1 = max(0, min(w - crop_w, cx - crop_w // 2))
    y1 = max(0, min(h - crop_h, cy - crop_h // 2))
    return x1, y1, x1 + crop_w, y1 + crop_h


def look(
    engine: FaceEngine,
    image: np.ndarray,
    body: Person,
    min_score: float,
    faceprint: Faceprint | None,
    describe_only_if_fits: bool = True,
    unlock=None,
    temporal_spoof: TemporalAntiSpoof | None = None,
    now: float | None = None,
    spoof_generation: int | None = None,
    check_real_on_mismatch: bool = False,
) -> tuple[FaceCheck, np.ndarray | None]:
    """Finds the face on the main body, checks orientation/light, matches and runs anti-spoof.
    Also returns its embedding vector, for enrolling."""
    h, w = image.shape[:2]
    point = head_point(body, min_score)
    if point is None:
        return FaceCheck(found=False), None
    candidates = []
    crop_bounds = (
        _head_crop_bounds(point, w, h)
        if getattr(engine, "supports_crop", True)
        else None
    )
    if crop_bounds is not None:
        x1, y1, x2, y2 = crop_bounds
        crop = np.ascontiguousarray(image[y1:y2, x1:x2])
        for raw_face in engine.find(crop):
            face = _offset_face(raw_face, x1, y1)
            x, y, fw, fh = face.box
            box = (x / w, y / h, fw / w, fh / h)
            if on_head(box, point):
                candidates.append((fw * fh, face, box))
    if not candidates:
        for face in engine.find(image):
            x, y, fw, fh = face.box
            box = (x / w, y / h, fw / w, fh / h)
            if on_head(box, point):
                candidates.append((fw * fh, face, box))
    if not candidates:
        return FaceCheck(found=False), None
    _, face, box = max(candidates, key=lambda c: c[0])
    usual = faceprint.usual_width if faceprint is not None else None
    fit_reason, shoulder_ratio, usual_ratio = body_fit(box, body, min_score, usual)
    check = FaceCheck(
        found=True, fits_body=fit_reason == "", width=box[2], fit_reason=fit_reason,
        shoulder_ratio=shoulder_ratio, usual_ratio=usual_ratio,
    )
    check.face_score = float(face.score)
    check.brightness = engine.brightness(image, face)
    check.too_dark = check.brightness < MIN_FACE_BRIGHTNESS
    check.sharpness = face_sharpness(image, face.box)

    facing_enabled = bool(getattr(unlock, "facing_check", True))
    max_yaw = float(getattr(unlock, "max_yaw_ratio", DEFAULT_MAX_YAW_RATIO))
    max_roll = float(getattr(unlock, "max_roll_degrees", DEFAULT_MAX_ROLL_DEGREES))
    min_pitch = float(getattr(unlock, "min_pitch_ratio", DEFAULT_MIN_PITCH_RATIO))
    max_pitch = float(getattr(unlock, "max_pitch_ratio", DEFAULT_MAX_PITCH_RATIO))
    facing = assess_facing(
        face,
        max_yaw_ratio=max_yaw,
        max_roll_degrees=max_roll,
        min_pitch_ratio=min_pitch,
        max_pitch_ratio=max_pitch,
    )
    check.yaw_ratio = facing.yaw_ratio
    check.roll_deg = facing.roll_deg
    check.pitch_ratio = facing.pitch_ratio
    if facing_enabled:
        check.facing_screen = facing.facing
        check.facing_reason = facing.reason
    else:
        check.facing_screen = True
        check.facing_reason = ""

    if describe_only_if_fits and (not check.fits_body or check.too_dark or not check.facing_screen):
        return check, None

    vector = engine.describe(image, face)
    if faceprint is not None:
        top_k = int(getattr(unlock, "match_top_k", DEFAULT_MATCH_TOP_K))
        try:
            sim, best_sim = similarity_details(vector, faceprint, top_k=top_k)
        except FaceprintIncompatible as e:
            log.warning("Enrolled face doesn't match active face model (%s); run desk-face enroll", e)
            check.model_mismatch = True
            check.similarity = None
            return check, None
        check.similarity = sim
        check.best_similarity = best_sim

    if (
        faceprint is not None
        and unlock is not None
        and check.similarity is not None
        and check.similarity < unlock.match_threshold
        and not check_real_on_mismatch
    ):
        check.real_score = None
        return check, vector

    min_unlock_sharp = float(getattr(unlock, "min_unlock_sharpness", 0.0)) if unlock is not None else 0.0
    if (
        faceprint is not None
        and min_unlock_sharp > 0.0
        and check.sharpness is not None
        and check.sharpness < min_unlock_sharp
        and _face_has_variation(image, face.box)
    ):
        check.real_score = None
        check.spoof_reason = "too_blurry"
        check.too_blurry = True
        return check, None

    raw_real = engine.real_score(image, face)
    check.real_parts = getattr(engine, "last_real_parts", None)
    if temporal_spoof is not None:
        ts = time.monotonic() if now is None else float(now)
        real, spoof_reason = temporal_spoof.update(
            ts, image, face.box, box, raw_real, expected_generation=spoof_generation
        )
        check.real_score = real
        check.spoof_reason = spoof_reason
    else:
        check.real_score = raw_real
        if raw_real < 0.0:
            check.spoof_reason = "spoof_model"
    return check, vector
