"""Offline physical desk QR / ArUco action cards.

Hold up a printed coaster or card (generated with ``docs/make_desk_cards.py``) to
trigger a small, strictly allowlisted set of safe local actions:

    BUDDY:PAUSE      - toggle auto-lock pause
    BUDDY:PAUSE_2H   - pause auto-lock for 2 hours
    BUDDY:RESUME     - resume watching right away
    BUDDY:FOCUS_25   - mark a 25-minute focus session
    BUDDY:FOCUS_45   - mark a 45-minute focus session
    BUDDY:ON_CALL    - pause auto-lock while on a call
    BUDDY:BEDTIME    - mark end-of-day wind-down
    BUDDY:SUMMARY    - log a daily summary request

Security and privacy rules:
- Only the exact allowlisted ``BUDDY:<ACTION>`` tokens above are accepted.
  Arbitrary URLs, shell metacharacters, unknown tokens, non-ASCII payloads, and
  oversized strings (>32 chars) are silently rejected.
- Cards never press keyboard keys, never unlock the PC, never touch the PIN,
  never save camera pictures, and never make network calls.
- Works offline on the Pi with OpenCV (``cv2.QRCodeDetector`` and ``cv2.aruco``
  ``DICT_4X4_50``) AND with a built-in pure-NumPy fiducial decoder for the exact
  same ``DICT_4X4_50`` markers (IDs 0..7) so decoding works even without OpenCV.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from .config import CardSettings

MAX_TOKEN_LENGTH = 32
_ALLOWED_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_:")


@dataclass(frozen=True)
class CardSpec:
    """One allowlisted physical desk card."""

    marker_id: int
    token: str
    action: str
    title: str
    subtitle: str
    oled_label: str
    # Exact OpenCV DICT_4X4_50 row-major MSB-first 16-bit codeword (2 bytes).
    dict_4x4_bytes: tuple[int, int]


# Official OpenCV DICT_4X4_50 codewords for IDs 0..7 (from OpenCV's
# predefined_dictionaries.hpp DICT_4X4_1000_BYTES). Minimum pairwise Hamming
# distance across all 8 markers and all 4 rotations (32 patterns) is 6 bits.
CARDS: tuple[CardSpec, ...] = (
    CardSpec(0, "BUDDY:PAUSE", "pause", "PAUSE / RESUME", "Toggle auto-lock pause", "PAUSE", (181, 50)),
    CardSpec(1, "BUDDY:PAUSE_2H", "pause_2h", "PAUSE 2 HOURS", "Pause auto-lock for 2 hours", "PAUSE 2H", (15, 154)),
    CardSpec(2, "BUDDY:RESUME", "resume", "RESUME", "Resume watching right away", "RESUME", (51, 45)),
    CardSpec(3, "BUDDY:FOCUS_25", "focus_25", "FOCUS 25 MIN", "25-minute focus session", "FOCUS 25M", (153, 70)),
    CardSpec(4, "BUDDY:FOCUS_45", "focus_45", "FOCUS 45 MIN", "45-minute focus session", "FOCUS 45M", (84, 158)),
    CardSpec(5, "BUDDY:ON_CALL", "on_call", "ON A CALL", "Pause auto-lock while on a call", "ON CALL", (121, 205)),
    CardSpec(6, "BUDDY:BEDTIME", "bedtime", "BEDTIME", "End-of-day wind-down note", "BEDTIME", (158, 46)),
    CardSpec(7, "BUDDY:SUMMARY", "summary", "DAILY SUMMARY", "Log a summary request", "SUMMARY", (196, 242)),
)

CARDS_BY_TOKEN: dict[str, CardSpec] = {spec.token: spec for spec in CARDS}
CARDS_BY_ACTION: dict[str, CardSpec] = {spec.action: spec for spec in CARDS}
CARDS_BY_ID: dict[int, CardSpec] = {spec.marker_id: spec for spec in CARDS}
ALLOWED_TOKENS: frozenset[str] = frozenset(CARDS_BY_TOKEN)


@dataclass(frozen=True)
class CardDetection:
    """A validated card read from one camera frame."""

    token: str
    action: str
    source: str  # "qr", "aruco", or "fiducial"
    marker_id: int | None = None


def marker_bits(marker_id: int) -> np.ndarray:
    """Return the 4x4 interior binary grid (0=black, 1=white) for a DICT_4X4_50 card ID."""
    spec = CARDS_BY_ID[marker_id]
    b0, b1 = spec.dict_4x4_bytes
    bits = [(b0 >> (7 - i)) & 1 for i in range(8)] + [(b1 >> (7 - i)) & 1 for i in range(8)]
    return np.array(bits, dtype=np.uint8).reshape(4, 4)


def marker_grid(marker_id: int) -> np.ndarray:
    """Return the 6x6 marker grid including the 1-cell solid black outer border."""
    grid = np.zeros((6, 6), dtype=np.uint8)
    grid[1:5, 1:5] = marker_bits(marker_id)
    return grid


def _pack16(bits_4x4: np.ndarray) -> int:
    flat = bits_4x4.reshape(16)
    code = 0
    for b in flat:
        code = (code << 1) | int(b)
    return code


# Precomputed lookup table from all 32 exact 16-bit rotated patterns -> marker_id.
_PATTERN_TO_ID: dict[int, int] = {}
for _spec in CARDS:
    _base = marker_bits(_spec.marker_id)
    for _rot in range(4):
        _code = _pack16(np.rot90(_base, _rot))
        _PATTERN_TO_ID[_code] = _spec.marker_id


def parse_card_token(raw: str | bytes | None) -> CardSpec | None:
    """Validate and normalize a decoded payload against the strict BUDDY:<ACTION> allowlist.

    Rejects anything that is not ASCII, exceeds 32 chars/bytes, contains control or
    shell characters, or does not exactly match one of the allowlisted tokens.
    """
    if raw is None:
        return None
    if isinstance(raw, bytes):
        if len(raw) > MAX_TOKEN_LENGTH:
            return None
        try:
            text = raw.decode("ascii")
        except UnicodeDecodeError:
            return None
    elif isinstance(raw, str):
        if len(raw) > MAX_TOKEN_LENGTH or not raw.isascii():
            return None
        text = raw
    else:
        return None
    cleaned = text.strip(" \t\r\n")
    if not cleaned:
        return None
    upper = cleaned.upper()
    if any(ch not in _ALLOWED_CHARS for ch in upper):
        return None
    return CARDS_BY_TOKEN.get(upper)


def normalize_token(raw: str | bytes | None) -> str | None:
    """Return the canonical ``BUDDY:<ACTION>`` string if allowlisted, else None."""
    spec = parse_card_token(raw)
    return spec.token if spec is not None else None


def _to_gray(image: Any) -> np.ndarray | None:
    """Convert an HxW or HxWxC array to uint8 grayscale without saving or copying unnecessarily."""
    if image is None:
        return None
    arr = np.asarray(image)
    if arr.size == 0 or arr.ndim not in (2, 3):
        return None
    h, w = arr.shape[:2]
    if h < 18 or w < 18:
        return None
    if not np.issubdtype(arr.dtype, np.integer):
        if not np.all(np.isfinite(arr)):
            return None
        arr = np.clip(arr, 0, 255).astype(np.uint8)
    elif arr.dtype != np.uint8:
        arr = np.clip(arr, 0, 255).astype(np.uint8)
    if arr.ndim == 2:
        return arr
    channels = arr.shape[2]
    if channels >= 3:
        # Equal-channel integer average works identically for both BGR (Pi camera) and RGB (Pillow).
        return ((arr[:, :, 0].astype(np.uint16) + arr[:, :, 1] + arr[:, :, 2]) // 3).astype(np.uint8)
    if channels == 1:
        return arr[:, :, 0]
    return None


def _otsu_threshold(gray: np.ndarray) -> int:
    """Compute Otsu's binarization threshold in pure NumPy."""
    hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
    total = hist.sum()
    if total <= 0:
        return 128
    bins = np.arange(256, dtype=np.float64)
    weight_bg = np.cumsum(hist)
    weight_fg = total - weight_bg
    sum_total = float(np.dot(hist, bins))
    sum_bg = np.cumsum(hist * bins)
    valid = (weight_bg > 0) & (weight_fg > 0)
    if not np.any(valid):
        return 128
    mean_bg = np.zeros(256, dtype=np.float64)
    mean_fg = np.zeros(256, dtype=np.float64)
    mean_bg[valid] = sum_bg[valid] / weight_bg[valid]
    mean_fg[valid] = (sum_total - sum_bg[valid]) / weight_fg[valid]
    between = weight_bg * weight_fg * (mean_bg - mean_fg) ** 2
    return int(np.argmax(between))


def _box_mean(gray: np.ndarray, radius: int) -> np.ndarray:
    """Fast 2D box-filter local mean using a NumPy integral image."""
    h, w = gray.shape
    r = max(1, min(radius, max(h, w)))
    padded = np.pad(gray.astype(np.float32), ((r, r), (r, r)), mode="edge")
    integ = np.pad(padded, ((1, 0), (1, 0)), mode="constant", constant_values=0.0)
    integ = integ.cumsum(axis=0).cumsum(axis=1)
    win = 2 * r + 1
    total = (
        integ[win : win + h, win : win + w]
        - integ[0:h, win : win + w]
        - integ[win : win + h, 0:w]
        + integ[0:h, 0:w]
    )
    return total / float(win * win)


def _find_components(
    mask: np.ndarray, min_side: int
) -> tuple[list[tuple[int, int, int, int, int, int, list[int]]], list[int], list[int], list[int]] | None:
    """Find 4-connected dark components via run-length scanline union-find.

    Returns ``(candidates, run_rows, run_c0, run_c1)`` filtered to plausible square
    marker bounding boxes, or None if no candidates survive.
    """
    h, w = mask.shape
    padded = np.pad(mask, ((0, 0), (1, 1)), mode="constant", constant_values=False)
    diff = np.diff(padded.astype(np.int8), axis=1)
    starts = np.argwhere(diff == 1)
    ends = np.argwhere(diff == -1)
    num_runs = len(starts)
    if num_runs == 0 or num_runs > 40000:
        return None

    run_rows = starts[:, 0].tolist()
    run_c0 = starts[:, 1].tolist()
    run_c1 = ends[:, 1].tolist()  # exclusive

    parent = list(range(num_runs))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    # Group run indices by row for O(runs) two-pointer adjacency merging.
    row_ranges: dict[int, tuple[int, int]] = {}
    i = 0
    while i < num_runs:
        r = run_rows[i]
        j = i + 1
        while j < num_runs and run_rows[j] == r:
            j += 1
        row_ranges[r] = (i, j)
        i = j

    for r, (cur_start, cur_end) in row_ranges.items():
        prev = row_ranges.get(r - 1)
        if prev is None:
            continue
        p, p_end = prev
        c = cur_start
        while p < p_end and c < cur_end:
            if run_c1[p] <= run_c0[c]:
                p += 1
            elif run_c1[c] <= run_c0[p]:
                c += 1
            else:
                union(p, c)
                if run_c1[p] < run_c1[c]:
                    p += 1
                else:
                    c += 1

    # Accumulate bounding boxes and areas per root.
    stats: dict[int, list[int]] = {}
    for idx in range(num_runs):
        root = find(idx)
        r = run_rows[idx]
        c0 = run_c0[idx]
        c1 = run_c1[idx] - 1
        length = c1 - c0 + 1
        box = stats.get(root)
        if box is None:
            stats[root] = [r, c0, r, c1, length]
        else:
            if r < box[0]:
                box[0] = r
            if c0 < box[1]:
                box[1] = c0
            if r > box[2]:
                box[2] = r
            if c1 > box[3]:
                box[3] = c1
            box[4] += length

    # Map surviving roots to their run indices only when needed (keeps fast path cheap).
    keep_roots: dict[int, list[int]] = {}
    for root, (r0, c0, r1, c1, area) in stats.items():
        bh = r1 - r0 + 1
        bw = c1 - c0 + 1
        if bh < min_side or bw < min_side:
            continue
        ratio = min(bw, bh) / max(bw, bh)
        if ratio < 0.65:
            continue
        fill = area / float(bw * bh)
        # Solid 6x6 marker border + 6..9 dark inner cells = 26..29 of 36 cells (~0.72..0.81),
        # or ~0.36..0.55 when rotated ~45 deg inside an axis-aligned bbox.
        if fill < 0.28 or fill > 0.96:
            continue
        keep_roots[root] = []

    if not keep_roots:
        return None

    for idx in range(num_runs):
        root = find(idx)
        bucket = keep_roots.get(root)
        if bucket is not None:
            bucket.append(idx)

    out = []
    for root, run_ids in keep_roots.items():
        r0, c0, r1, c1, area = stats[root]
        out.append((root, r0, c0, r1, c1, area, run_ids))
    # Prefer larger candidate squares first.
    out.sort(key=lambda item: item[5], reverse=True)
    return out, run_rows, run_c0, run_c1


# Precompute 3x3 sub-cell sample offsets for all 36 cells of the 6x6 marker grid.
_SUB_OFFSETS = np.array([-0.18, 0.0, 0.18], dtype=np.float32)
_CELL_UV: list[tuple[np.ndarray, np.ndarray]] = []
for _r in range(6):
    for _c in range(6):
        _us = (_c + 0.5 + _SUB_OFFSETS) / 6.0
        _vs = (_r + 0.5 + _SUB_OFFSETS) / 6.0
        _ug, _vg = np.meshgrid(_us, _vs)
        _CELL_UV.append((_ug.ravel(), _vg.ravel()))
_ALL_U = np.concatenate([uv[0] for uv in _CELL_UV])  # shape (324,)
_ALL_V = np.concatenate([uv[1] for uv in _CELL_UV])  # shape (324,)

# Quiet-zone sample coordinates just outside the 6x6 marker border (24 points).
_QZ_POINTS = []
for _i in range(6):
    _t = (_i + 0.5) / 6.0
    _QZ_POINTS.append((_t, -0.35 / 6.0))
    _QZ_POINTS.append((_t, 6.35 / 6.0))
    _QZ_POINTS.append((-0.35 / 6.0, _t))
    _QZ_POINTS.append((6.35 / 6.0, _t))
_QZ_U = np.array([p[0] for p in _QZ_POINTS], dtype=np.float32)
_QZ_V = np.array([p[1] for p in _QZ_POINTS], dtype=np.float32)

_BORDER_MASK = np.zeros((6, 6), dtype=bool)
_BORDER_MASK[0, :] = True
_BORDER_MASK[5, :] = True
_BORDER_MASK[:, 0] = True
_BORDER_MASK[:, 5] = True


def _quad_valid(quad: np.ndarray, min_side: float = 18.0) -> bool:
    """Check that quad (TL, TR, BR, BL) is roughly a convex square of sufficient size."""
    edges = np.array([
        np.linalg.norm(quad[1] - quad[0]),
        np.linalg.norm(quad[2] - quad[1]),
        np.linalg.norm(quad[3] - quad[2]),
        np.linalg.norm(quad[0] - quad[3]),
    ], dtype=np.float32)
    min_e, max_e = float(edges.min()), float(edges.max())
    if min_e < min_side or max_e <= 0:
        return False
    if min_e / max_e < 0.72:
        return False
    d1 = float(np.linalg.norm(quad[2] - quad[0]))
    d2 = float(np.linalg.norm(quad[3] - quad[1]))
    if min(d1, d2) / max(d1, d2, 1e-6) < 0.72:
        return False
    return True


def _sample_quad_id(gray: np.ndarray, quad: np.ndarray) -> int | None:
    """Sample a 6x6 grid inside quad ``[(x, y) x 4]`` (TL, TR, BR, BL) and match DICT_4X4_50 IDs 0..7."""
    if not _quad_valid(quad):
        return None
    h, w = gray.shape
    tl, tr, br, bl = quad[0], quad[1], quad[2], quad[3]

    # Bilinear map from (u, v) in [0, 1]^2 to image (x, y).
    u = _ALL_U
    v = _ALL_V
    xs = ((1.0 - u) * (1.0 - v) * tl[0] + u * (1.0 - v) * tr[0] + u * v * br[0] + (1.0 - u) * v * bl[0])
    ys = ((1.0 - u) * (1.0 - v) * tl[1] + u * (1.0 - v) * tr[1] + u * v * br[1] + (1.0 - u) * v * bl[1])
    ix = np.rint(xs).astype(np.int32)
    iy = np.rint(ys).astype(np.int32)
    if ix.min() < 0 or ix.max() >= w or iy.min() < 0 or iy.max() >= h:
        return None

    samples = gray[iy, ix].reshape(6, 6, 9).astype(np.float32)
    cell_means = samples.mean(axis=2)

    border_vals = cell_means[_BORDER_MASK]
    inner_vals = cell_means[1:5, 1:5]

    dark_ref = float(np.median(border_vals))
    light_ref = float(np.percentile(inner_vals, 80))
    contrast = light_ref - dark_ref
    if contrast < 25.0:
        return None

    threshold = 0.5 * (dark_ref + light_ref)
    # Every single one of the 20 outer border cells must be solidly dark.
    if float(border_vals.max()) >= threshold:
        return None
    if float(border_vals.max()) > dark_ref + 0.45 * contrast:
        return None

    # Quiet zone just outside the black border should be brighter than the border.
    qu, qv = _QZ_U, _QZ_V
    qxs = np.rint(
        (1.0 - qu) * (1.0 - qv) * tl[0] + qu * (1.0 - qv) * tr[0] + qu * qv * br[0] + (1.0 - qu) * qv * bl[0]
    ).astype(np.int32)
    qys = np.rint(
        (1.0 - qu) * (1.0 - qv) * tl[1] + qu * (1.0 - qv) * tr[1] + qu * qv * br[1] + (1.0 - qu) * qv * bl[1]
    ).astype(np.int32)
    in_bounds = (qxs >= 0) & (qxs < w) & (qys >= 0) & (qys < h)
    if int(in_bounds.sum()) >= 4:
        qz_vals = gray[qys[in_bounds], qxs[in_bounds]].astype(np.float32)
        if float((qz_vals >= threshold).mean()) < 0.65:
            return None

    # Check interior cell separation so noisy mid-gray blobs cannot accidentally match.
    margin = np.abs(inner_vals - threshold)
    if float(margin.mean()) < 0.22 * contrast:
        return None

    bits = (inner_vals >= threshold).astype(np.uint8)
    return _PATTERN_TO_ID.get(_pack16(bits))


def _component_quads(
    r0: int,
    c0: int,
    r1: int,
    c1: int,
    run_ids: list[int],
    run_rows: list[int],
    run_c0: list[int],
    run_c1: list[int],
    scale: float,
) -> list[np.ndarray]:
    """Generate axis-aligned, diagonal-corner, and cardinal-corner candidate quads."""
    x0, y0 = c0 * scale, r0 * scale
    x1, y1 = (c1 + 1) * scale - 1.0, (r1 + 1) * scale - 1.0
    quads = [np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=np.float32)]

    # Use run endpoints (boundary pixels of the component) to recover rotated square corners.
    pts_x = []
    pts_y = []
    for idx in run_ids:
        y = run_rows[idx]
        pts_x.append(run_c0[idx])
        pts_y.append(y)
        pts_x.append(run_c1[idx] - 1)
        pts_y.append(y)
    xs = np.array(pts_x, dtype=np.float32) * scale
    ys = np.array(pts_y, dtype=np.float32) * scale

    # Diagonal extrema recover corners for arbitrary tilts away from 45 deg.
    s = xs + ys
    d = xs - ys
    tl_i = int(np.argmin(s))
    tr_i = int(np.argmax(d))
    br_i = int(np.argmax(s))
    bl_i = int(np.argmin(d))
    quads.append(np.array([
        [xs[tl_i], ys[tl_i]],
        [xs[tr_i], ys[tr_i]],
        [xs[br_i], ys[br_i]],
        [xs[bl_i], ys[bl_i]],
    ], dtype=np.float32))

    # Cardinal extrema recover corners when rotated close to 45 deg.
    top_i = int(np.argmin(ys))
    right_i = int(np.argmax(xs))
    bot_i = int(np.argmax(ys))
    left_i = int(np.argmin(xs))
    quads.append(np.array([
        [xs[top_i], ys[top_i]],
        [xs[right_i], ys[right_i]],
        [xs[bot_i], ys[bot_i]],
        [xs[left_i], ys[left_i]],
    ], dtype=np.float32))
    return quads


def _scan_mask_for_ids(gray: np.ndarray, mask: np.ndarray, scale: float) -> dict[int, int]:
    """Scan a binary mask of dark pixels and return ``{marker_id: approx_area}``."""
    min_side = max(12, int(18.0 / scale))
    result = _find_components(mask, min_side=min_side)
    if not result:
        return {}
    candidates, run_rows, run_c0, run_c1 = result
    found: dict[int, int] = {}
    # Cap candidate inspections so pathological high-clutter frames stay fast on the Pi.
    for _root, r0, c0, r1, c1, area, run_ids in candidates[:80]:
        for quad in _component_quads(r0, c0, r1, c1, run_ids, run_rows, run_c0, run_c1, scale):
            marker_id = _sample_quad_id(gray, quad)
            if marker_id is not None:
                full_area = int(area * scale * scale)
                if full_area > found.get(marker_id, -1):
                    found[marker_id] = full_area
                break
    return found


def decode_all_fiducials(image: Any) -> list[CardDetection]:
    """Pure-NumPy detector for all allowlisted DICT_4X4_50 desk cards in ``image``."""
    gray = _to_gray(image)
    if gray is None:
        return []
    h, w = gray.shape
    # Downscale large images for fast component search, then sample bits from full-res gray.
    max_dim = max(h, w)
    step = max(1, max_dim // 420)
    small = gray[::step, ::step]
    scale = float(step)

    # Pass 1: Global Otsu threshold (fast and exact for crisp / uniformly lit cards).
    otsu = _otsu_threshold(small)
    found = _scan_mask_for_ids(gray, small < otsu, scale)

    # Pass 2: Adaptive local-mean threshold handles uneven shadows across a desk frame.
    if not found:
        radius = max(12, min(small.shape) // 5)
        local_mean = _box_mean(small, radius)
        found = _scan_mask_for_ids(gray, small.astype(np.float32) < (local_mean - 10.0), scale)

    detections = []
    for marker_id in sorted(found):
        spec = CARDS_BY_ID[marker_id]
        detections.append(CardDetection(token=spec.token, action=spec.action, source="fiducial", marker_id=marker_id))
    return detections


def decode_fiducial(image: Any) -> CardDetection | None:
    """Decode a single unambiguous allowlisted fiducial card in pure NumPy."""
    found = decode_all_fiducials(image)
    if len(found) == 1:
        return found[0]
    return None


def _try_import_cv2() -> Any:
    try:
        import cv2

        return cv2
    except Exception:
        return None


class CardDecoder:
    """Offline card decoder combining OpenCV QR/ArUco (when available) and pure-NumPy fiducials."""

    def __init__(self, cv2_module: Any = None, *, use_cv2: bool = True):
        self._cv2 = cv2_module if cv2_module is not None else (_try_import_cv2() if use_cv2 else None)
        self._qr_detector: Any = None
        self._aruco_dict: Any = None
        self._aruco_detector: Any = None
        self._init_cv2_detectors()

    def _init_cv2_detectors(self) -> None:
        cv2 = self._cv2
        if cv2 is None:
            return
        try:
            qr_cls = getattr(cv2, "QRCodeDetector", None)
            if qr_cls is not None:
                self._qr_detector = qr_cls()
        except Exception:
            self._qr_detector = None

        aruco = getattr(cv2, "aruco", None)
        if aruco is None:
            return
        try:
            dict_id = getattr(aruco, "DICT_4X4_50", None)
            if dict_id is None:
                return
            if hasattr(aruco, "getPredefinedDictionary"):
                self._aruco_dict = aruco.getPredefinedDictionary(dict_id)
            elif hasattr(aruco, "Dictionary_get"):
                self._aruco_dict = aruco.Dictionary_get(dict_id)
            if self._aruco_dict is not None and hasattr(aruco, "ArucoDetector"):
                params = aruco.DetectorParameters() if hasattr(aruco, "DetectorParameters") else None
                self._aruco_detector = (
                    aruco.ArucoDetector(self._aruco_dict, params)
                    if params is not None
                    else aruco.ArucoDetector(self._aruco_dict)
                )
        except Exception:
            self._aruco_dict = None
            self._aruco_detector = None

    def _decode_qr(self, image: np.ndarray) -> CardDetection | None:
        det = self._qr_detector
        if det is None:
            return None
        payloads: list[str] = []
        try:
            if hasattr(det, "detectAndDecodeMulti"):
                ok, decoded_info, _points, _straight = det.detectAndDecodeMulti(image)
                if ok and decoded_info is not None:
                    payloads.extend(
                        item for item in decoded_info if item and isinstance(item, (str, bytes))
                    )
            elif hasattr(det, "detectAndDecode"):
                text, _points, _straight = det.detectAndDecode(image)
                if text and isinstance(text, (str, bytes)):
                    payloads.append(text)
        except Exception:
            return None

        valid: dict[str, CardSpec] = {}
        for payload in payloads:
            spec = parse_card_token(payload)
            if spec is not None:
                valid[spec.token] = spec
        if len(valid) == 1:
            spec = next(iter(valid.values()))
            return CardDetection(token=spec.token, action=spec.action, source="qr", marker_id=spec.marker_id)
        return None

    def _decode_aruco(self, gray: np.ndarray) -> CardDetection | None:
        cv2 = self._cv2
        if cv2 is None or self._aruco_dict is None:
            return None
        aruco = getattr(cv2, "aruco", None)
        if aruco is None:
            return None
        try:
            if self._aruco_detector is not None:
                _corners, ids, _rejected = self._aruco_detector.detectMarkers(gray)
            elif hasattr(aruco, "detectMarkers"):
                _corners, ids, _rejected = aruco.detectMarkers(gray, self._aruco_dict)
            else:
                return None
        except Exception:
            return None

        if ids is None:
            return None
        flat_ids = np.asarray(ids).ravel().tolist()
        valid: dict[str, CardSpec] = {}
        for raw_id in flat_ids:
            if isinstance(raw_id, (bool, np.bool_)) or not isinstance(raw_id, (int, np.integer)):
                continue
            marker_id = int(raw_id)
            spec = CARDS_BY_ID.get(marker_id)
            if spec is not None:
                valid[spec.token] = spec
        if len(valid) == 1:
            spec = next(iter(valid.values()))
            return CardDetection(token=spec.token, action=spec.action, source="aruco", marker_id=spec.marker_id)
        return None

    def decode(self, image: Any) -> CardDetection | None:
        """Decode one unambiguous allowlisted card from ``image``, or return None."""
        gray = _to_gray(image)
        if gray is None:
            return None
        # 1. OpenCV QRCodeDetector (when cv2 is installed)
        arr = np.asarray(image)
        if arr.dtype != np.uint8:
            arr = gray
        qr = self._decode_qr(arr)
        if qr is not None:
            return qr
        # 2. OpenCV ArUco DICT_4X4_50 (when cv2.aruco is installed)
        aruco = self._decode_aruco(gray)
        if aruco is not None:
            return aruco
        # 3. Pure-NumPy DICT_4X4_50 fiducial fallback (works with zero OpenCV)
        return decode_fiducial(gray)


class CardScanner:
    """Rate-limited, multi-frame debounced, per-card cooldown scanner."""

    def __init__(self, settings: CardSettings, decoder: CardDecoder | None = None):
        self.settings = settings
        self._decoder = decoder
        self._min_interval = 1.0 / settings.scan_fps
        self._max_gap = max(3.0, 2.5 * self._min_interval)
        self.last_scan_at: float = float("-inf")
        self.last_detection: CardDetection | None = None
        self._streak_token: str | None = None
        self._streak_count: int = 0
        self._streak_last_at: float = float("-inf")
        self._cooldown_until: dict[str, float] = {}

    @property
    def decoder(self) -> CardDecoder:
        """Lazily create CardDecoder so disabled cards never import OpenCV."""
        if self._decoder is None:
            self._decoder = CardDecoder()
        return self._decoder

    def reset(self) -> None:
        """Clear pending confirmation streak (keeps cooldowns active)."""
        self._streak_token = None
        self._streak_count = 0
        self._streak_last_at = float("-inf")
        self.last_detection = None

    def ready(self, now: float) -> bool:
        """True if enough time has elapsed since the previous scan."""
        return (now - self.last_scan_at) >= (self._min_interval - 1e-9)

    def cooldown_remaining(self, token: str, now: float) -> float:
        """Seconds left in cooldown for ``token``, or 0.0."""
        until = self._cooldown_until.get(token, float("-inf"))
        return max(0.0, until - now)

    @property
    def streak(self) -> tuple[str | None, int]:
        """Current (candidate_token, consecutive_count) for diagnostics."""
        return self._streak_token, self._streak_count

    def scan(self, image: Any, now: float) -> CardDetection | None:
        """Inspect ``image`` if rate limit permits; return detection only when confirmed and off cooldown."""
        if image is None or not self.ready(now):
            return None
        self.last_scan_at = now
        det = self.decoder.decode(image)
        self.last_detection = det
        if det is None:
            self._streak_token = None
            self._streak_count = 0
            return None

        if det.token == self._streak_token and (now - self._streak_last_at) <= self._max_gap:
            self._streak_count += 1
        else:
            self._streak_token = det.token
            self._streak_count = 1
        self._streak_last_at = now

        if self._streak_count < self.settings.confirm_frames:
            return None

        if now < self._cooldown_until.get(det.token, float("-inf")):
            return None

        self._cooldown_until[det.token] = now + self.settings.cooldown_seconds
        self._streak_token = None
        self._streak_count = 0
        return det
