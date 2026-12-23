"""Opt-in AI auto-framing ("Center Stage") USB webcam mode.

Privacy rules built in from the ground up:
- Off by default (`enabled = false`) and practice mode on by default (`practice_mode = true`).
- Never saves any camera frame or picture to disk (character devices only for live UVC output).
- Never makes any network calls.
- When nobody is present (`away`) or Buddy is `paused`, sends a deterministic offline-rendered
  privacy slate instead of camera pixels (zero camera pixels ever touch the slate path).
- Exposes `is_live` so the OLED display always shows an unmistakable `ON AIR` indicator whenever
  live video is actively transmitting over USB.
"""

from __future__ import annotations

import io
import logging
import math
import os
import stat
import struct
from dataclasses import dataclass
from typing import Iterable

from .config import WebcamSettings
from .pose import Frame, UPPER_BODY, Person
from .presence import Observation, State

log = logging.getLogger(__name__)

# Nominal reference frame rate for exponential smoothing time constants.
_NOMINAL_FPS = 30.0
# How often practice mode logs a summary entry to events.jsonl while steady.
PRACTICE_LOG_SECONDS = 30.0
# How long to wait before retrying a missing/unplugged /dev/video* device.
DEVICE_RETRY_SECONDS = 10.0

# Linux V4L2 ioctl constants for setting MJPEG output format on a UVC gadget sink.
# V4L2_BUF_TYPE_VIDEO_OUTPUT = 2, V4L2_PIX_FMT_MJPEG = 'MJPG' (0x47504A4D),
# VIDIOC_S_FMT = _IOWR('V', 5, struct v4l2_format).
_V4L2_BUF_TYPE_VIDEO_OUTPUT = 2
_V4L2_PIX_FMT_MJPEG = 0x47504A4D
_V4L2_FIELD_NONE = 1


def _is_real_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


@dataclass(frozen=True)
class CropBox:
    """Normalized crop rectangle in [0, 1] x [0, 1] source coordinates."""

    x: float
    y: float
    width: float
    height: float
    zoom: float

    @property
    def cx(self) -> float:
        return self.x + self.width / 2.0

    @property
    def cy(self) -> float:
        return self.y + self.height / 2.0

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def bottom(self) -> float:
        return self.y + self.height

    def to_pixels(self, src_width: int, src_height: int) -> tuple[int, int, int, int]:
        """Convert to integer (left, top, right, bottom) pixel bounds within the source image."""
        if src_width <= 0 or src_height <= 0:
            raise ValueError("Source dimensions must be positive")
        pw = max(1, min(src_width, round(self.width * src_width)))
        ph = max(1, min(src_height, round(self.height * src_height)))
        left = round(self.cx * src_width - pw / 2.0)
        top = round(self.cy * src_height - ph / 2.0)
        left = max(0, min(src_width - pw, left))
        top = max(0, min(src_height - ph, top))
        return left, top, left + pw, top + ph


def _base_dimensions(src_aspect: float, dst_aspect: float) -> tuple[float, float]:
    """Largest normalized (w, h) rectangle with `dst_aspect` fitting inside `[0, 1] x [0, 1]`."""
    if dst_aspect >= src_aspect:
        return 1.0, src_aspect / dst_aspect
    return dst_aspect / src_aspect, 1.0


def _subject_bounds(
    people: Iterable[Person],
    min_keypoint_score: float,
) -> tuple[float, float, float, float] | None:
    """Visual union bounding box (left, top, right, bottom) covering head & shoulders of all people."""
    lefts: list[float] = []
    tops: list[float] = []
    rights: list[float] = []
    bottoms: list[float] = []

    for person in people:
        pts: list[tuple[float, float]] = []
        for idx in UPPER_BODY:
            if idx < len(person.keypoints):
                kx, ky, score = person.keypoints[idx]
                if (
                    score >= min_keypoint_score
                    and math.isfinite(kx)
                    and math.isfinite(ky)
                ):
                    pts.append((_clamp(kx, 0.0, 1.0), _clamp(ky, 0.0, 1.0)))
        if not pts:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        span_x = max_x - min_x
        span_y = max_y - min_y
        # PoseNet keypoints stop at eyes/ears/shoulders; expand visually to cover crown & upper chest.
        head_scale = max(span_y, span_x * 0.5, 0.08)
        side_pad = 0.25 * max(span_x, head_scale * 0.6)
        lefts.append(_clamp(min_x - side_pad, 0.0, 1.0))
        rights.append(_clamp(max_x + side_pad, 0.0, 1.0))
        tops.append(_clamp(min_y - 0.35 * head_scale, 0.0, 1.0))
        bottoms.append(_clamp(max_y + 0.45 * head_scale, 0.0, 1.0))

    if not lefts:
        return None
    return min(lefts), min(tops), max(rights), max(bottoms)


class AutoFramer:
    """Silky-smooth Center-Stage virtual pan/tilt/zoom crop tracker.

    Takes IMX500 PoseNet people keypoints (1 or multiple people) and smoothly tracks
    a target crop box preserving the requested output aspect ratio, with:
    - Configurable headroom margin above the crown of the head
    - Zoom bounds (`min_zoom` .. `max_zoom`)
    - Deadband with hysteresis so small fidgets cause zero wobble
    - Frame-rate-independent exponential smoothing
    - Maximum pan and zoom velocity clamping
    - Strict edge clamping so the crop never leaves `[0, 1] x [0, 1]`
    """

    def __init__(
        self,
        *,
        output_width: int = 1280,
        output_height: int = 720,
        min_zoom: float = 1.0,
        max_zoom: float = 2.2,
        headroom: float = 0.25,
        deadband: float = 0.04,
        smoothing: float = 0.15,
        max_pan_speed: float = 0.6,
        max_zoom_speed: float = 0.8,
        min_keypoint_score: float = 0.3,
    ):
        if (
            isinstance(output_width, bool)
            or isinstance(output_height, bool)
            or output_width <= 0
            or output_height <= 0
        ):
            raise ValueError("Output dimensions must be positive")
        for name, val in (
            ("min_zoom", min_zoom),
            ("max_zoom", max_zoom),
            ("headroom", headroom),
            ("deadband", deadband),
            ("smoothing", smoothing),
            ("max_pan_speed", max_pan_speed),
            ("max_zoom_speed", max_zoom_speed),
            ("min_keypoint_score", min_keypoint_score),
        ):
            if not _is_real_number(val):
                raise ValueError(f"{name} must be a finite number")
        if min_zoom < 1.0 or max_zoom < min_zoom:
            raise ValueError("Zoom bounds must satisfy 1.0 <= min_zoom <= max_zoom")
        if not (0.0 <= headroom <= 0.45):
            raise ValueError("headroom must be in [0.0, 0.45]")
        if not (0.0 <= deadband <= 0.5):
            raise ValueError("deadband must be in [0.0, 0.5]")
        if not (0.0 < smoothing <= 1.0):
            raise ValueError("smoothing must be in (0.0, 1.0]")
        if max_pan_speed <= 0.0 or max_zoom_speed <= 0.0:
            raise ValueError("Speed limits must be positive")
        if not (0.0 <= min_keypoint_score <= 1.0):
            raise ValueError("min_keypoint_score must be in [0.0, 1.0]")

        self.output_width = output_width
        self.output_height = output_height
        self.dst_aspect = output_width / output_height
        self.min_zoom = min_zoom
        self.max_zoom = max_zoom
        self.headroom = headroom
        self.deadband = deadband
        self.smoothing = smoothing
        self.max_pan_speed = max_pan_speed
        self.max_zoom_speed = max_zoom_speed
        self.min_keypoint_score = min_keypoint_score

        self._cx = 0.5
        self._cy = 0.5
        self._zoom = min_zoom
        self._moving_x = False
        self._moving_y = False
        self._moving_z = False
        self._last_time: float | None = None
        self._last_src_aspect: float = 4.0 / 3.0

    def reset(self) -> None:
        """Reset framing to centered wide view."""
        self._cx = 0.5
        self._cy = 0.5
        self._zoom = self.min_zoom
        self._moving_x = False
        self._moving_y = False
        self._moving_z = False
        self._last_time = None

    def target_for(
        self,
        people: Iterable[Person],
        src_size: tuple[int, int] = (640, 480),
    ) -> CropBox | None:
        """Compute the ideal instantaneous crop box for the visible people (pure, no state change)."""
        src_w, src_h = src_size
        if src_w <= 0 or src_h <= 0:
            raise ValueError("Source dimensions must be positive")
        src_aspect = src_w / src_h
        base_w, base_h = _base_dimensions(src_aspect, self.dst_aspect)

        bounds = _subject_bounds(people, self.min_keypoint_score)
        if bounds is None:
            return None
        u_left, u_top, u_right, u_bottom = bounds
        u_w = max(u_right - u_left, 1e-4)
        u_h = max(u_bottom - u_top, 1e-4)

        # Fit horizontal union with side margins and vertical union with configured headroom.
        req_w = u_w * 1.25
        req_h = u_h / max(0.2, 1.0 - self.headroom)
        zoom_w = base_w / max(req_w, 1e-6)
        zoom_h = base_h / max(req_h, 1e-6)
        target_zoom = _clamp(min(zoom_w, zoom_h), self.min_zoom, self.max_zoom)

        crop_w = base_w / target_zoom
        crop_h = base_h / target_zoom
        target_cx = (u_left + u_right) / 2.0
        # Position crop_top at `u_top - headroom * crop_h` when the full upper body fits.
        target_cy = u_top + (0.5 - self.headroom) * crop_h
        if u_bottom > target_cy + 0.5 * crop_h:
            # Keep the head inside the top edge while shifting down toward the vertical center.
            target_cy = min(u_top + 0.5 * crop_h, (u_top + u_bottom) / 2.0)

        return self._make_clamped_box(target_cx, target_cy, target_zoom, src_aspect)

    def _make_clamped_box(
        self,
        cx: float,
        cy: float,
        zoom: float,
        src_aspect: float,
    ) -> CropBox:
        zoom = _clamp(zoom, self.min_zoom, self.max_zoom)
        base_w, base_h = _base_dimensions(src_aspect, self.dst_aspect)
        crop_w = min(1.0, base_w / zoom)
        crop_h = min(1.0, base_h / zoom)
        cx = _clamp(cx, crop_w / 2.0, 1.0 - crop_w / 2.0)
        cy = _clamp(cy, crop_h / 2.0, 1.0 - crop_h / 2.0)
        x = _clamp(cx - crop_w / 2.0, 0.0, 1.0 - crop_w)
        y = _clamp(cy - crop_h / 2.0, 0.0, 1.0 - crop_h)
        return CropBox(x=x, y=y, width=crop_w, height=crop_h, zoom=zoom)

    def _step_axis(
        self,
        current: float,
        target: float,
        moving: bool,
        deadband: float,
        alpha: float,
        max_delta: float,
    ) -> tuple[float, bool]:
        diff = target - current
        abs_diff = abs(diff)
        if not moving:
            if abs_diff <= deadband:
                return current, False
            moving = True

        # Smoothly glide toward target while capping velocity; re-engage deadband once settled.
        step = diff * alpha
        step = _clamp(step, -max_delta, max_delta)
        nxt = current + step
        if abs(target - nxt) <= deadband * 0.25:
            moving = False
        return nxt, moving

    def current_crop(self, src_size: tuple[int, int] | None = None) -> CropBox:
        """Current smoothed crop box clamped to the source frame."""
        src_aspect = (
            src_size[0] / src_size[1]
            if src_size is not None and src_size[0] > 0 and src_size[1] > 0
            else self._last_src_aspect
        )
        return self._make_clamped_box(self._cx, self._cy, self._zoom, src_aspect)

    def update(
        self,
        people: Iterable[Person],
        now: float,
        src_size: tuple[int, int] = (640, 480),
    ) -> CropBox:
        """Advance smooth framing by one observation at timestamp `now` (seconds)."""
        src_w, src_h = src_size
        if src_w <= 0 or src_h <= 0:
            raise ValueError("Source dimensions must be positive")
        src_aspect = src_w / src_h
        self._last_src_aspect = src_aspect

        if not math.isfinite(now):
            return self._make_clamped_box(self._cx, self._cy, self._zoom, src_aspect)
        if self._last_time is None:
            dt = 1.0 / _NOMINAL_FPS
        else:
            dt = _clamp(now - self._last_time, 0.0, 0.5)
        self._last_time = now

        target = self.target_for(people, src_size=src_size)
        if target is None or dt <= 0.0:
            return self._make_clamped_box(self._cx, self._cy, self._zoom, src_aspect)

        alpha = 1.0 - (1.0 - self.smoothing) ** (dt * _NOMINAL_FPS)
        max_pan = self.max_pan_speed * dt
        max_zoom_step = self.max_zoom_speed * dt

        self._cx, self._moving_x = self._step_axis(
            self._cx, target.cx, self._moving_x, self.deadband, alpha, max_pan
        )
        self._cy, self._moving_y = self._step_axis(
            self._cy, target.cy, self._moving_y, self.deadband, alpha, max_pan
        )
        self._zoom, self._moving_z = self._step_axis(
            self._zoom, target.zoom, self._moving_z, self.deadband, alpha, max_zoom_step
        )

        box = self._make_clamped_box(self._cx, self._cy, self._zoom, src_aspect)
        # Keep internal state aligned with edge-clamped coordinates so deadband stays accurate.
        self._cx, self._cy, self._zoom = box.cx, box.cy, box.zoom
        return box


def _draw_bitmap_centered(draw, text: str, center_x: int, y: int, *, scale: int, fill) -> None:
    """Draw crisp uppercase bitmap text using the built-in 5x7 font (zero external font files)."""
    from .display import _FONT, text_width

    text = text.upper()
    advance = 5 * scale + 1
    total_w = text_width(text, scale=scale)
    start_x = center_x - total_w // 2
    for col, char in enumerate(text):
        bitmap = _FONT.get(char, _FONT["?"])
        for row, bits in enumerate(bitmap):
            for bit_col in range(5):
                if bits & (1 << (4 - bit_col)):
                    px = start_x + col * advance + bit_col * scale
                    py = y + row * scale
                    draw.rectangle((px, py, px + scale - 1, py + scale - 1), fill=fill)


def render_privacy_slate(
    width: int,
    height: int,
    reason: str = "away",
):
    """Render a deterministic offline privacy slate as an RGB Pillow Image.

    Accepts NO camera image so camera pixels can never leak into privacy slates.
    """
    from PIL import Image, ImageDraw

    if width <= 0 or height <= 0:
        raise ValueError("Slate dimensions must be positive")

    headlines = {
        "away": "STEPPED AWAY",
        "paused": "CAMERA PAUSED",
        "too_dark": "TOO DARK",
        "no_signal": "CAMERA STANDBY",
    }
    headline = headlines.get(reason, "PRIVACY MODE")
    subtitle = "CAMERA BUDDY - NO VIDEO SENT"

    # Deep slate background with clean geometric framing and a camera-off emblem.
    bg = (18, 24, 34)
    panel = (28, 37, 52)
    border = (76, 98, 130)
    accent = (232, 168, 72) if reason == "paused" else (112, 184, 240)
    text_main = (242, 246, 252)
    text_sub = (156, 174, 198)

    image = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(image)

    pad_x = max(16, width // 10)
    pad_y = max(12, height // 8)
    draw.rounded_rectangle(
        (pad_x, pad_y, width - pad_x, height - pad_y),
        radius=max(8, min(width, height) // 30),
        fill=panel,
        outline=border,
        width=max(2, min(width, height) // 240),
    )

    cx = width // 2
    icon_cy = int(height * 0.36)
    icon_r = max(16, min(width, height) // 12)
    stroke = max(3, icon_r // 8)
    # Camera body + lens ring + diagonal privacy slash.
    cam_w = int(icon_r * 1.45)
    cam_h = int(icon_r * 0.95)
    draw.rounded_rectangle(
        (cx - cam_w, icon_cy - cam_h, cx + cam_w, icon_cy + cam_h),
        radius=max(4, icon_r // 4),
        outline=accent,
        width=stroke,
    )
    lens_r = int(icon_r * 0.5)
    draw.ellipse(
        (cx - lens_r, icon_cy - lens_r, cx + lens_r, icon_cy + lens_r),
        outline=accent,
        width=stroke,
    )
    slash_r = int(icon_r * 1.35)
    draw.line(
        (cx - slash_r, icon_cy + slash_r, cx + slash_r, icon_cy - slash_r),
        fill=accent,
        width=max(4, stroke + 1),
    )

    # Scale built-in 5x7 font cleanly to fit inside the card at any resolution.
    max_text_w = max(80, width - 2 * pad_x - 32)
    headline_scale = max(1, min(height // 90, max_text_w // max(1, len(headline) * 6)))
    sub_scale = max(1, min(headline_scale - 1 if headline_scale > 2 else 1, max_text_w // max(1, len(subtitle) * 6)))

    _draw_bitmap_centered(draw, headline, cx, int(height * 0.57), scale=headline_scale, fill=text_main)
    _draw_bitmap_centered(draw, subtitle, cx, int(height * 0.72), scale=sub_scale, fill=text_sub)
    return image


def encode_mjpeg(image, *, quality: int = 85) -> bytes:
    """Encode a Pillow RGB image to MJPEG bytes strictly in memory (never touches disk)."""
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def crop_and_encode(
    frame_image,
    crop: CropBox,
    output_size: tuple[int, int],
    *,
    input_format: str = "BGR",
    quality: int = 85,
) -> bytes:
    """Crop a NumPy (H, W, 3) uint8 frame to `crop`, resize to `output_size`, and MJPEG-encode in memory."""
    import numpy as np
    from PIL import Image

    arr = np.asarray(frame_image)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError(f"Expected (H, W, 3) image array, got shape {arr.shape}")
    src_h, src_w = int(arr.shape[0]), int(arr.shape[1])
    left, top, right, bottom = crop.to_pixels(src_w, src_h)
    sub = arr[top:bottom, left:right, :3]
    if input_format.upper() == "BGR":
        sub = sub[:, :, ::-1]
    if sub.dtype != np.uint8:
        sub = np.clip(sub, 0, 255).astype(np.uint8)
    pil_img = Image.fromarray(np.ascontiguousarray(sub), mode="RGB")
    if pil_img.size != output_size:
        pil_img = pil_img.resize(output_size, Image.Resampling.BILINEAR)
    return encode_mjpeg(pil_img, quality=quality)


class UvcDeviceWriter:
    """Local-only writer for a Linux UVC gadget video character device (e.g. `/dev/video2`).

    Refuses to open regular files or create new paths so camera frames can never be
    written to disk even if misconfigured.
    """

    def __init__(self, device: str, width: int, height: int):
        self.device = device
        self.width = width
        self.height = height
        self._fd: int | None = None

    @property
    def is_open(self) -> bool:
        return self._fd is not None

    def open(self) -> None:
        if self._fd is not None:
            return
        st = os.stat(self.device)
        if not stat.S_ISCHR(st.st_mode):
            raise OSError(
                f"Refusing to open {self.device!r}: not a video character device (frames are never saved to disk)"
            )
        flags = os.O_RDWR | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(self.device, flags)
        try:
            fst = os.fstat(fd)
            if not stat.S_ISCHR(fst.st_mode):
                raise OSError(
                    f"Refusing to open {self.device!r}: not a video character device (frames are never saved to disk)"
                )
            self._configure_v4l2_mjpeg(fd)
        except Exception:
            os.close(fd)
            raise
        self._fd = fd

    def _configure_v4l2_mjpeg(self, fd: int) -> None:
        try:
            import fcntl
        except ImportError:
            return
        # struct v4l2_format: u32 type + 4-byte pad on 64-bit (union contains pointer) + 200-byte union.
        # Total size is 208 bytes on 64-bit (0xC0D05605), 204 bytes on 32-bit (0xC0CC5605).
        ptr_size = struct.calcsize("P")
        pad = 4 if ptr_size == 8 else 0
        total_size = 4 + pad + 200
        ioctl_s_fmt = (3 << 30) | (total_size << 16) | (ord("V") << 8) | 5
        # struct v4l2_pix_format: width, height, pixelformat, field, bytesperline, sizeimage, colorspace
        size_image = self.width * self.height * 2
        header = struct.pack(
            f"<I{pad}xIIIIIII",
            _V4L2_BUF_TYPE_VIDEO_OUTPUT,
            self.width,
            self.height,
            _V4L2_PIX_FMT_MJPEG,
            _V4L2_FIELD_NONE,
            0,
            size_image,
            8,  # V4L2_COLORSPACE_SRGB
        )
        buf = bytearray(total_size)
        buf[: len(header)] = header
        try:
            fcntl.ioctl(fd, ioctl_s_fmt, buf)
        except OSError as exc:
            # Some virtual/loopback character devices negotiate format externally; log and continue.
            log.debug("VIDIOC_S_FMT on %s skipped: %s", self.device, exc)

    def write_frame(self, mjpeg_bytes: bytes) -> bool:
        if self._fd is None:
            return False
        try:
            os.write(self._fd, mjpeg_bytes)
            return True
        except BlockingIOError:
            return False

    def close(self) -> None:
        fd, self._fd = self._fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


@dataclass(frozen=True)
class WebcamStep:
    """Diagnostic summary of one `WebcamController.step` call (numbers and labels only)."""

    mode: str  # "off", "practice_video", "practice_slate_away", "practice_slate_paused", "live_video", "live_slate_away", "live_slate_paused", "device_unavailable"
    crop: CropBox
    transmitted: bool
    live: bool


class WebcamController:
    """Coordinates Center-Stage auto-framing, privacy slates, practice mode, and live UVC output."""

    def __init__(
        self,
        settings: WebcamSettings,
        *,
        global_practice_mode: bool = False,
        min_keypoint_score: float = 0.3,
        writer=None,
        input_format: str = "BGR",
    ):
        self.settings = settings
        self.practice_mode = bool(settings.practice_mode or global_practice_mode)
        self.input_format = input_format
        self.framer = AutoFramer(
            output_width=settings.width,
            output_height=settings.height,
            min_zoom=settings.min_zoom,
            max_zoom=settings.max_zoom,
            headroom=settings.headroom,
            deadband=settings.deadband,
            smoothing=settings.smoothing,
            max_pan_speed=settings.max_pan_speed,
            max_zoom_speed=settings.max_zoom_speed,
            min_keypoint_score=min_keypoint_score,
        )
        self._writer = writer
        self._live = False
        self._slate_cache: dict[str, bytes] = {}
        self._last_emit = float("-inf")
        self._last_practice_log = float("-inf")
        self._last_practice_mode = ""
        self._retry_at = float("-inf")
        self._error_logged = False
        self.frames_processed = 0
        self.frames_sent = 0

    @property
    def is_live(self) -> bool:
        """True whenever live UVC transmission is active (drives mandatory `ON AIR` OLED badge)."""
        return self._live

    def _privacy_reason(self, obs: Observation, paused: bool) -> str | None:
        if paused and self.settings.blank_when_paused:
            return "paused"
        if obs.state is State.AWAY and self.settings.blank_when_away:
            return "away"
        if obs.state is State.TOO_DARK:
            return "too_dark"
        return None

    def wants_images(self, obs: Observation, paused: bool) -> bool:
        """Ask the camera for image pixels ONLY when live webcam actually needs camera video."""
        if not self.settings.enabled or self.practice_mode:
            return False
        if self._privacy_reason(obs, paused) is not None:
            return False
        if obs.state is State.TOO_DARK:
            return False
        return True

    def _slate_mjpeg(self, reason: str) -> bytes:
        cached = self._slate_cache.get(reason)
        if cached is None:
            slate_img = render_privacy_slate(self.settings.width, self.settings.height, reason=reason)
            cached = encode_mjpeg(slate_img)
            self._slate_cache[reason] = cached
        return cached

    def _ensure_writer(self, now: float) -> bool:
        if self._writer is None:
            self._writer = UvcDeviceWriter(self.settings.device, self.settings.width, self.settings.height)
        if getattr(self._writer, "is_open", False):
            self._live = True
            return True
        if now < self._retry_at:
            self._live = False
            return False
        try:
            self._writer.open()
            self._live = True
            if self._error_logged:
                log.info("USB webcam device %s connected again", self.settings.device)
                self._error_logged = False
            return True
        except Exception as exc:
            self._live = False
            self._retry_at = now + DEVICE_RETRY_SECONDS
            if not self._error_logged:
                log.warning("USB webcam device %s unavailable (%s); retrying every %ds",
                            self.settings.device, exc, int(DEVICE_RETRY_SECONDS))
                self._error_logged = True
            return False

    def step(
        self,
        frame: Frame,
        obs: Observation,
        bodies: list[Person],
        paused: bool,
        events=None,
    ) -> WebcamStep:
        """Process one pose frame: update Center-Stage crop, log in practice mode, or emit live UVC."""
        if not self.settings.enabled:
            self.close()
            return WebcamStep("off", self.framer.current_crop(), transmitted=False, live=False)

        src_size = (640, 480)
        if frame.image is not None and hasattr(frame.image, "shape") and len(frame.image.shape) >= 2:
            sh, sw = int(frame.image.shape[0]), int(frame.image.shape[1])
            if sw > 0 and sh > 0:
                src_size = (sw, sh)

        reason = self._privacy_reason(obs, paused)
        if reason is None:
            crop = self.framer.update(bodies, frame.time, src_size=src_size)
        else:
            crop = self.framer.current_crop(src_size=src_size)

        self.frames_processed += 1

        if self.practice_mode:
            self._live = False
            mode = f"practice_slate_{reason}" if reason is not None else "practice_video"
            if events is not None and (
                mode != self._last_practice_mode
                or frame.time - self._last_practice_log >= PRACTICE_LOG_SECONDS
            ):
                self._last_practice_mode = mode
                self._last_practice_log = frame.time
                events.write(
                    "would_stream_webcam",
                    mode=mode,
                    people=len(bodies),
                    zoom=round(crop.zoom, 2),
                    crop=[round(crop.x, 3), round(crop.y, 3), round(crop.width, 3), round(crop.height, 3)],
                    size=[self.settings.width, self.settings.height],
                    fps=self.settings.fps,
                )
            return WebcamStep(mode, crop, transmitted=False, live=False)

        # Live UVC streaming mode.
        if not self._ensure_writer(frame.time):
            return WebcamStep("device_unavailable", crop, transmitted=False, live=False)

        min_interval = 1.0 / self.settings.fps
        if frame.time - self._last_emit < min_interval - 1e-6:
            mode = f"live_slate_{reason}" if reason is not None else "live_video"
            return WebcamStep(mode, crop, transmitted=False, live=self._live)

        try:
            if reason is not None:
                # Privacy guarantee: zero camera pixels are read or sent.
                payload = self._slate_mjpeg(reason)
                mode = f"live_slate_{reason}"
            elif frame.image is None:
                payload = self._slate_mjpeg("no_signal")
                mode = "live_slate_no_signal"
            else:
                payload = crop_and_encode(
                    frame.image,
                    crop,
                    (self.settings.width, self.settings.height),
                    input_format=self.input_format,
                )
                mode = "live_video"

            sent = bool(self._writer.write_frame(payload))
            if sent:
                self._last_emit = frame.time
                self.frames_sent += 1
            return WebcamStep(mode, crop, transmitted=sent, live=self._live)
        except Exception as exc:
            log.warning("USB webcam write failed (%s); closing stream and retrying", exc)
            self.close()
            self._retry_at = frame.time + DEVICE_RETRY_SECONDS
            return WebcamStep("device_unavailable", crop, transmitted=False, live=False)

    def close(self) -> None:
        self._live = False
        if self._writer is not None:
            try:
                self._writer.close()
            except Exception:
                pass


def build(
    settings: WebcamSettings,
    *,
    global_practice_mode: bool = True,
    min_keypoint_score: float = 0.3,
) -> WebcamController | None:
    """Return a configured WebcamController when enabled, or None when webcam mode is off."""
    if not settings.enabled:
        return None
    return WebcamController(
        settings,
        global_practice_mode=global_practice_mode,
        min_keypoint_score=min_keypoint_score,
    )


def format_webcam_status(step: WebcamStep, people: int) -> str:
    """Compact human-readable diagnostic line for `webcam-test` (no images or secrets)."""
    c = step.crop
    return (
        f"mode={step.mode:<22} people={people} zoom={c.zoom:.2f}x "
        f"crop=({c.x:.3f},{c.y:.3f},{c.width:.3f}x{c.height:.3f}) on_air={step.live}"
    )


def _synthetic_person(x: float, shoulder_y: float, scale: float = 1.0) -> Person:
    pts = [(0.0, 0.0, 0.0)] * 17
    head_y = shoulder_y - 0.2 * scale
    pts[0] = (x, head_y, 0.9)
    pts[1] = (x - 0.03 * scale, head_y - 0.02, 0.9)
    pts[2] = (x + 0.03 * scale, head_y - 0.02, 0.9)
    pts[3] = (x - 0.06 * scale, head_y, 0.9)
    pts[4] = (x + 0.06 * scale, head_y, 0.9)
    pts[5] = (x - 0.15 * scale, shoulder_y, 0.9)
    pts[6] = (x + 0.15 * scale, shoulder_y, 0.9)
    return Person(pts)


def webcam_test(settings: WebcamSettings, *, out=None) -> int:
    """Dry-run Center-Stage auto-framing & privacy slate self-test without camera or /dev/video*."""
    stream = out if out is not None else None
    dry_settings = WebcamSettings(
        enabled=True,
        practice_mode=True,
        device=settings.device,
        width=settings.width,
        height=settings.height,
        fps=settings.fps,
        min_zoom=settings.min_zoom,
        max_zoom=settings.max_zoom,
        headroom=settings.headroom,
        deadband=settings.deadband,
        smoothing=settings.smoothing,
        max_pan_speed=settings.max_pan_speed,
        max_zoom_speed=settings.max_zoom_speed,
        blank_when_away=settings.blank_when_away,
        blank_when_paused=settings.blank_when_paused,
    )
    controller = WebcamController(dry_settings, global_practice_mode=True)

    scenarios = [
        ("seated center", 0.0, State.SEATED, [_synthetic_person(0.50, 0.60, 1.0)], False),
        ("small fidget", 0.5, State.SEATED, [_synthetic_person(0.51, 0.60, 1.0)], False),
        ("lean right", 1.0, State.SEATED, [_synthetic_person(0.76, 0.58, 1.0)], False),
        ("stood up", 1.5, State.STOOD_UP, [_synthetic_person(0.72, 0.36, 0.9)], False),
        ("two people", 2.0, State.SEATED, [_synthetic_person(0.28, 0.60, 0.9), _synthetic_person(0.74, 0.60, 0.9)], False),
        ("stepped away", 2.5, State.AWAY, [], False),
        ("paused", 3.0, State.SEATED, [_synthetic_person(0.50, 0.60, 1.0)], True),
        ("too dark", 3.5, State.TOO_DARK, [], False),
    ]

    lines_out = [
        f"Webcam dry-run test ({settings.width}x{settings.height} @ {settings.fps} fps, "
        f"device={settings.device}, practice_mode=True — no /dev/video* opened, no files saved)",
    ]
    for label, ts, state, bodies, paused in scenarios:
        f = Frame(time=ts, people=bodies, lux=100.0, image=None)
        obs = Observation(time=ts, state=state)
        step = controller.step(f, obs, bodies, paused)
        lines_out.append(f"  {label:<14} -> {format_webcam_status(step, len(bodies))}")

    away_bytes = len(encode_mjpeg(render_privacy_slate(settings.width, settings.height, "away")))
    paused_bytes = len(encode_mjpeg(render_privacy_slate(settings.width, settings.height, "paused")))
    lines_out.append(
        f"Offline privacy slates ready in memory: away={away_bytes} bytes, paused={paused_bytes} bytes."
    )
    text = "\n".join(lines_out)
    if stream is not None:
        stream.write(text + "\n")
    else:
        print(text)
    return 0
