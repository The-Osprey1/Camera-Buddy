"""Runs the body pose model on the AI Camera's own chip and hands back Frames.

Only the model's results reach this code, plus the picture itself while face unlock
or gestures ask for it. Optional IMX500 dual-stream mode keeps a lightweight 640x480
lores stream for gestures/hands and grabs a 2028x1520 main image only when face unlock
requests it, falling back automatically to single-stream 640x480 if rejected.
No pictures are saved or sent anywhere.
Needs the camera software on the Pi: `sudo apt install imx500-all python3-picamera2`.
"""

from __future__ import annotations

import logging
import math
import sys
import time
from typing import Any, Callable, Iterator

import numpy as np

from .pose import Frame, Person

log = logging.getLogger(__name__)

# The size the pose model's results are reported in (height, width).
MODEL_SIZE_H_W = (480, 640)
# Picamera2 (width, height) sizes for lores (pose/gestures/hands) and high-res main (face unlock).
LORES_SIZE_W_H = (MODEL_SIZE_H_W[1], MODEL_SIZE_H_W[0])
HIGHRES_SIZE_W_H = (2028, 1520)
SINGLE_STREAM_BUFFER_COUNT = 12
# How long to wait for a picture before calling the camera stopped. The first can take
# minutes while the model uploads. Without a limit a camera that never woke up at
# power-on leaves Buddy waiting forever, looking fine but blind.
FIRST_PICTURE_SECONDS = 180.0
PICTURE_SECONDS = 20.0


class CameraStopped(RuntimeError):
    """The camera is there but sends no pictures."""
# Dual-stream 2028x1520 buffers are ~9 MB each; 6 fits comfortably inside Pi 4B CMA memory.
DUAL_STREAM_BUFFER_COUNT = 6

_cv2_checked = False


def _optional_cv2():
    """Return cv2 if available without repeatedly scanning sys.path when absent."""
    global _cv2_checked
    if "cv2" in sys.modules:
        return sys.modules["cv2"]
    if _cv2_checked:
        return None
    _cv2_checked = True
    try:
        import cv2

        return cv2
    except ImportError:
        return None


def yuv420_to_bgr(
    yuv: np.ndarray,
    size: tuple[int, int] | None = None,
    *,
    use_cv2: bool = True,
) -> np.ndarray:
    """Convert a planar YUV420 (I420) buffer from Picamera2 `lores` to BGR uint8.

    Uses OpenCV when available on the Pi and falls back cleanly to pure NumPy so tests
    and minimal installs work without OpenCV. Handles ISP row-stride padding.
    """
    arr = np.asarray(yuv)
    if arr.ndim != 2:
        raise ValueError(f"Expected 2D YUV420 array, got shape {arr.shape!r}")
    rows, stride = arr.shape
    if size is None:
        if rows % 3 != 0:
            raise ValueError(f"YUV420 row count must be divisible by 3 when size is omitted, got {rows}")
        width, height = stride, (rows * 2) // 3
    else:
        width, height = int(size[0]), int(size[1])
    if width <= 0 or height <= 0 or width % 2 != 0 or height % 2 != 0:
        raise ValueError(f"YUV420 dimensions must be positive even integers, got {(width, height)!r}")
    expected_rows = (height * 3) // 2
    if stride < width or stride % 2 != 0 or rows < expected_rows:
        raise ValueError(
            f"YUV420 buffer shape {arr.shape!r} is incompatible with size {(width, height)!r}"
        )

    if use_cv2 and rows == expected_rows:
        cv2 = _optional_cv2()
        if cv2 is not None:
            bgr = cv2.cvtColor(np.ascontiguousarray(arr, dtype=np.uint8), cv2.COLOR_YUV2BGR_I420)
            return bgr[:height, :width] if stride != width else bgr

    flat = np.ascontiguousarray(arr, dtype=np.uint8).ravel()
    y_size = height * stride
    uv_h = height // 2
    u_stride = stride // 2
    uv_size = uv_h * u_stride

    y = flat[:y_size].reshape(height, stride)[:, :width].astype(np.float32)
    u = flat[y_size : y_size + uv_size].reshape(uv_h, u_stride)[:, : width // 2]
    v = flat[y_size + uv_size : y_size + 2 * uv_size].reshape(uv_h, u_stride)[:, : width // 2]

    u_up = np.repeat(np.repeat(u, 2, axis=0), 2, axis=1).astype(np.float32) - 128.0
    v_up = np.repeat(np.repeat(v, 2, axis=0), 2, axis=1).astype(np.float32) - 128.0

    # Full-range BT.601 (matches Picamera2's default Sycc colour space).
    r = y + 1.402 * v_up
    g = y - 0.344136 * u_up - 0.714136 * v_up
    b = y + 1.772 * u_up
    bgr = np.stack((b, g, r), axis=-1)
    return np.clip(np.rint(bgr), 0, 255).astype(np.uint8)


def _lores_to_bgr(array: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    arr = np.asarray(array)
    if arr.ndim == 3 and arr.shape[2] == 3:
        width, height = size
        return np.ascontiguousarray(arr[:height, :width], dtype=np.uint8)
    return yuv420_to_bgr(arr, size)


def _finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _finite_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    return int(round(out))


def extract_isp_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Safely read free ISP telemetry already present on every libcamera frame."""
    if not isinstance(metadata, dict):
        return {
            "lux": None,
            "colour_temperature": None,
            "analogue_gain": None,
            "exposure_time": None,
            "focus_fom": None,
        }
    return {
        "lux": _finite_float(metadata.get("Lux")),
        "colour_temperature": _finite_float(metadata.get("ColourTemperature")),
        "analogue_gain": _finite_float(metadata.get("AnalogueGain")),
        "exposure_time": _finite_int(metadata.get("ExposureTime")),
        "focus_fom": _finite_int(metadata.get("FocusFoM")),
    }


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


class LowLightIspController:
    """Smooths frame Lux telemetry and computes bounded ExposureValue boosts."""

    def __init__(
        self,
        enabled: bool = True,
        ev_boost: float = 0.75,
        dark_lux: float = 10.0,
        normal_lux: float = 30.0,
        deadband: float = 0.15,
        update_interval: float = 2.0,
        smoothing: float = 0.25,
    ):
        self.enabled = bool(enabled)
        self.ev_boost = _clamp(float(ev_boost), 0.0, 2.0)
        self.dark_lux = float(dark_lux)
        self.normal_lux = float(normal_lux)
        self.deadband = max(0.0, float(deadband))
        self.update_interval = max(0.0, float(update_interval))
        self.smoothing = _clamp(float(smoothing), 0.0, 1.0)
        self.last_ev: float = 0.0
        self._smooth_lux: float | None = None
        self._last_change_time: float | None = None

    def reset(self) -> None:
        self.last_ev = 0.0
        self._smooth_lux = None
        self._last_change_time = None

    def _target_ev(self, lux: float) -> float:
        if lux <= self.dark_lux:
            raw = self.ev_boost
        elif self.normal_lux <= self.dark_lux or lux >= self.normal_lux:
            raw = 0.0
        else:
            ratio = (self.normal_lux - lux) / (self.normal_lux - self.dark_lux)
            raw = self.ev_boost * ratio
        return round(_clamp(raw, 0.0, 2.0), 3)

    def update(self, lux: float | None, now: float) -> float | None:
        if not self.enabled:
            return None
        lux_val = _finite_float(lux)
        if lux_val is None or lux_val < 0.0:
            return None
        now_val = _finite_float(now)
        if now_val is None:
            return None

        if self._smooth_lux is None:
            self._smooth_lux = lux_val
        else:
            alpha = self.smoothing
            self._smooth_lux = (1.0 - alpha) * self._smooth_lux + alpha * lux_val

        target = self._target_ev(self._smooth_lux)

        if self._last_change_time is not None and (now_val - self._last_change_time) < self.update_interval:
            return None

        returning_to_zero = target == 0.0 and self.last_ev != 0.0
        if not returning_to_zero and abs(target - self.last_ev) < self.deadband:
            return None

        self.last_ev = target
        self._last_change_time = now_val
        return target


class PoseCamera:
    def __init__(
        self,
        model_path: str,
        detection_threshold: float = 0.3,
        rotate: int = 180,
        dual_stream: bool = False,
        highres_size: tuple[int, int] = HIGHRES_SIZE_W_H,
        low_light_isp: bool = True,
        low_light_ev_boost: float = 0.75,
    ):
        from libcamera import Transform
        from picamera2 import Picamera2
        from picamera2.devices.imx500 import IMX500, NetworkIntrinsics
        from picamera2.devices.imx500.postprocess_highernet import postprocess_higherhrnet

        self._postprocess = postprocess_higherhrnet
        self.threshold = detection_threshold
        self.imx500 = IMX500(model_path)
        intrinsics = self.imx500.network_intrinsics or NetworkIntrinsics()
        intrinsics.task = "pose estimation"
        intrinsics.update_with_defaults()
        self.picam2 = Picamera2(self.imx500.camera_num)
        self.dual_stream_requested = bool(dual_stream)
        self.dual_stream_active = False
        self.highres_size: tuple[int, int] | None = None
        self._isp = LowLightIspController(enabled=low_light_isp, ev_boost=low_light_ev_boost)

        # A camera mounted upside down is turned the right way up by the sensor itself, so
        # the pose model, the face check and the keypoints all see you upright.
        transform = Transform(hflip=1, vflip=1) if rotate == 180 else Transform()
        started = False
        if self.dual_stream_requested:
            start_called = False
            try:
                if len(highres_size) != 2 or any(type(v) is not int for v in highres_size):
                    raise ValueError(f"unsupported highres_size {highres_size!r}")
                w, h = highres_size[0], highres_size[1]
                if w < LORES_SIZE_W_H[0] or h < LORES_SIZE_W_H[1] or w % 2 != 0 or h % 2 != 0:
                    raise ValueError(f"unsupported highres_size {highres_size!r}")
                dual_config = self.picam2.create_preview_configuration(
                    main={"format": "RGB888", "size": (w, h)},
                    lores={"format": "YUV420", "size": LORES_SIZE_W_H},
                    transform=transform,
                    controls={"FrameRate": intrinsics.inference_rate},
                    buffer_count=DUAL_STREAM_BUFFER_COUNT,
                )
                start_called = True
                # The first start uploads the model to the camera, which can take a minute.
                self.picam2.start(dual_config, show_preview=False)
                self.dual_stream_active = True
                self.highres_size = (w, h)
                started = True
                log.info(
                    "IMX500 dual-stream active: main=%dx%d RGB888, lores=%dx%d YUV420",
                    w, h, LORES_SIZE_W_H[0], LORES_SIZE_W_H[1],
                )
            except Exception as e:
                log.warning(
                    "IMX500 dual-stream unavailable (%s); falling back to single-stream %dx%d",
                    e, LORES_SIZE_W_H[0], LORES_SIZE_W_H[1],
                )
                if start_called and hasattr(self.picam2, "stop"):
                    try:
                        self.picam2.stop()
                    except Exception:
                        pass
                self.dual_stream_active = False

        if not started:
            # BGR in OpenCV's terms (picamera2 calls it RGB888), at the size the pose results use.
            config = self.picam2.create_preview_configuration(
                main={"format": "RGB888", "size": LORES_SIZE_W_H},
                transform=transform,
                controls={"FrameRate": intrinsics.inference_rate},
                buffer_count=SINGLE_STREAM_BUFFER_COUNT,
            )
            # The first start uploads the model to the camera, which can take a minute.
            self.picam2.start(config, show_preview=False)
        self.imx500.set_auto_aspect_ratio()

    def _people(self, metadata: dict) -> list[Person] | None:
        outputs = self.imx500.get_outputs(metadata=metadata, add_batch=True)
        if outputs is None:
            return None  # the model hasn't produced a result for this frame
        keypoints, scores, _boxes = self._postprocess(
            outputs=outputs,
            img_size=MODEL_SIZE_H_W,
            img_w_pad=(0, 0),
            img_h_pad=(0, 0),
            detection_threshold=self.threshold,
            network_postprocess=True,
        )
        if scores is None or len(scores) == 0:
            return []
        h, w = MODEL_SIZE_H_W
        people = []
        for person in keypoints:
            rows = np.asarray(person, dtype=float).reshape(17, 3)
            people.append(Person([(x / w, y / h, s) for x, y, s in rows.tolist()]))
        return people

    @staticmethod
    def _next_picture(capture: Callable[..., Any], limit: float) -> Any:
        try:
            return capture(wait=limit)
        except TimeoutError as e:
            raise CameraStopped(
                f"no picture from the camera for {limit:.0f} seconds. If this repeats, "
                "unplug the Pi for ten seconds and plug it in again"
            ) from e

    def frames(
        self,
        wants_images: Callable[[], bool] = lambda: False,
        wants_highres: Callable[[], bool] = lambda: False,
    ) -> Iterator[Frame]:
        limit = FIRST_PICTURE_SECONDS
        while True:
            need_image = bool(wants_images())
            need_highres = bool(wants_highres())
            raw_lores = None
            image = None
            highres_image = None
            if need_image or need_highres:
                request = self._next_picture(self.picam2.capture_request, limit)
                try:
                    metadata = request.get_metadata()
                    if self.dual_stream_active:
                        if need_image:
                            raw_lores = request.make_array("lores")
                        if need_highres:
                            highres_image = request.make_array("main")
                    else:
                        image = request.make_array("main")
                finally:
                    request.release()
            else:
                metadata = self._next_picture(self.picam2.capture_metadata, limit)
            limit = PICTURE_SECONDS
            people = self._people(metadata)
            if people is None:
                continue
            if raw_lores is not None:
                image = _lores_to_bgr(raw_lores, LORES_SIZE_W_H)
            now = time.monotonic()
            isp = extract_isp_metadata(metadata)
            new_ev = self._isp.update(isp["lux"], now)
            if new_ev is not None and hasattr(self.picam2, "set_controls"):
                try:
                    self.picam2.set_controls({"ExposureValue": new_ev})
                except Exception as e:
                    log.warning(
                        "Low-light ISP ExposureValue control unsupported (%s); disabling",
                        e,
                    )
                    self._isp.enabled = False
            yield Frame(
                now,
                people,
                isp["lux"],
                image,
                highres_image=highres_image,
                colour_temperature=isp["colour_temperature"],
                analogue_gain=isp["analogue_gain"],
                exposure_time=isp["exposure_time"],
                focus_fom=isp["focus_fom"],
            )
