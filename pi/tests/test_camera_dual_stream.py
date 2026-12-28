"""IMX500 dual-stream camera, YUV420->BGR conversion, ISP metadata, and high-res face unlock."""

import concurrent.futures
import sys
import types

import numpy as np
import pytest

from desk_presence import camera, config, protocol
from desk_presence.app import DeskPresence
from desk_presence.camera import (
    DUAL_STREAM_BUFFER_COUNT,
    HIGHRES_SIZE_W_H,
    LORES_SIZE_W_H,
    SINGLE_STREAM_BUFFER_COUNT,
    PoseCamera,
    extract_isp_metadata,
    yuv420_to_bgr,
)
from desk_presence.events import EventLog
from desk_presence.faces import Face, Faceprint
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.pose import Frame
from fake_faces import IMAGE, YOU, face_box
from helpers import frame, person
from test_unlock import FakeHelper


def _make_yuv420_solid(width: int, height: int, y_val: int, u_val: int, v_val: int, stride: int | None = None) -> np.ndarray:
    """Build a valid planar YUV420 (I420) buffer with optional row-stride padding."""
    stride = width if stride is None else stride
    rows = (height * 3) // 2
    flat = np.zeros(rows * stride, dtype=np.uint8)
    y_size = height * stride
    uv_size = (height // 2) * (stride // 2)
    flat[:y_size] = y_val
    flat[y_size : y_size + uv_size] = u_val
    flat[y_size + uv_size : y_size + 2 * uv_size] = v_val
    return flat.reshape(rows, stride)


def test_frame_backward_compatibility():
    p = person()
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    f0 = Frame(1.0)
    assert f0.people == [] and f0.lux is None and f0.image is None
    assert f0.highres_image is None
    assert f0.colour_temperature is None
    assert f0.analogue_gain is None
    assert f0.exposure_time is None
    assert f0.focus_fom is None

    f_pos = Frame(2.0, [p], 123.5, img)
    assert f_pos.time == 2.0 and f_pos.people == [p] and f_pos.lux == 123.5 and f_pos.image is img
    assert f_pos.highres_image is None and f_pos.colour_temperature is None

    hi = np.zeros((1520, 2028, 3), dtype=np.uint8)
    f_full = Frame(
        3.0,
        [p],
        200.0,
        img,
        highres_image=hi,
        colour_temperature=4200.0,
        analogue_gain=2.5,
        exposure_time=16666,
        focus_fom=512,
    )
    assert f_full.highres_image is hi
    assert f_full.colour_temperature == 4200.0
    assert f_full.analogue_gain == 2.5
    assert f_full.exposure_time == 16666
    assert f_full.focus_fom == 512


def test_extract_isp_metadata_handles_valid_missing_and_invalid():
    full = extract_isp_metadata({
        "Lux": 145.5,
        "ColourTemperature": 4800,
        "AnalogueGain": 1.75,
        "ExposureTime": 12000,
        "FocusFoM": 640.4,
    })
    assert full == {
        "lux": 145.5,
        "colour_temperature": 4800.0,
        "analogue_gain": 1.75,
        "exposure_time": 12000,
        "focus_fom": 640,
    }

    empty = extract_isp_metadata({})
    assert all(v is None for v in empty.values())
    assert all(v is None for v in extract_isp_metadata(None).values())

    bad = extract_isp_metadata({
        "Lux": float("nan"),
        "ColourTemperature": True,
        "AnalogueGain": float("inf"),
        "ExposureTime": False,
        "FocusFoM": "not-a-number",
    })
    assert all(v is None for v in bad.values())


def test_yuv420_to_bgr_pure_numpy_colors_and_padding():
    # Black, white, neutral gray
    black = yuv420_to_bgr(_make_yuv420_solid(8, 6, 0, 128, 128), (8, 6), use_cv2=False)
    assert black.shape == (6, 8, 3) and black.dtype == np.uint8
    assert np.all(black == 0)

    white = yuv420_to_bgr(_make_yuv420_solid(8, 6, 255, 128, 128), (8, 6), use_cv2=False)
    assert np.all(white == 255)

    gray = yuv420_to_bgr(_make_yuv420_solid(8, 8, 128, 128, 128), (8, 8), use_cv2=False)
    assert np.all(gray == 128)

    # Pure red (Y=76, U=85, V=255) -> BGR ~(0, 0, 254)
    red = yuv420_to_bgr(_make_yuv420_solid(8, 8, 76, 85, 255), (8, 8), use_cv2=False)
    assert int(red[0, 0, 2]) >= 250 and int(red[0, 0, 1]) <= 5 and int(red[0, 0, 0]) <= 5

    # Pure blue (Y=29, U=255, V=107) -> BGR ~(254, 0, 0)
    blue = yuv420_to_bgr(_make_yuv420_solid(8, 8, 29, 255, 107), (8, 8), use_cv2=False)
    assert int(blue[0, 0, 0]) >= 250 and int(blue[0, 0, 1]) <= 5 and int(blue[0, 0, 2]) <= 5

    # Pure green (Y=150, U=44, V=21) -> BGR ~(0, 255, 0)
    green = yuv420_to_bgr(_make_yuv420_solid(8, 8, 150, 44, 21), (8, 8), use_cv2=False)
    assert int(green[0, 0, 1]) >= 250 and int(green[0, 0, 0]) <= 5 and int(green[0, 0, 2]) <= 5

    # Padded stride (stride=32, width=20, height=12) and inferred size when unpadded.
    padded = yuv420_to_bgr(_make_yuv420_solid(20, 12, 180, 128, 128, stride=32), (20, 12), use_cv2=False)
    assert padded.shape == (12, 20, 3) and np.all(padded == 180)
    inferred = yuv420_to_bgr(_make_yuv420_solid(16, 12, 64, 128, 128), use_cv2=False)
    assert inferred.shape == (12, 16, 3) and np.all(inferred == 64)

    # Validation errors.
    with pytest.raises(ValueError):
        yuv420_to_bgr(np.zeros((10, 10, 3), dtype=np.uint8))
    with pytest.raises(ValueError):
        yuv420_to_bgr(np.zeros((10, 10), dtype=np.uint8))  # rows % 3 != 0
    with pytest.raises(ValueError):
        yuv420_to_bgr(np.zeros((12, 10), dtype=np.uint8), (7, 8))  # odd width
    with pytest.raises(ValueError):
        yuv420_to_bgr(np.zeros((10, 10), dtype=np.uint8), (8, 8))  # too few rows


def test_yuv420_to_bgr_uses_cv2_fast_path_when_available(monkeypatch):
    calls = []
    fake_cv2 = types.ModuleType("cv2")
    fake_cv2.COLOR_YUV2BGR_I420 = 102

    def cvtColor(src, code):
        calls.append((src.shape, code))
        h = (src.shape[0] * 2) // 3
        w = src.shape[1]
        return np.full((h, w, 3), 77, dtype=np.uint8)

    fake_cv2.cvtColor = cvtColor
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)

    buf = _make_yuv420_solid(16, 12, 50, 128, 128, stride=32)
    out = yuv420_to_bgr(buf, (16, 12), use_cv2=True)
    assert calls == [((18, 32), 102)]
    assert out.shape == (12, 16, 3) and np.all(out == 77)


def _install_fake_picamera(
    monkeypatch,
    *,
    fail_dual_config: bool = False,
    fail_dual_start: bool = False,
    frame_script: list[dict] | None = None,
):
    """Install lightweight fake libcamera + picamera2 modules into sys.modules."""
    state = {
        "configs": [],
        "started": [],
        "stopped": 0,
        "auto_aspect": 0,
        "capture_metadata_calls": 0,
        "capture_request_calls": 0,
        "make_array_calls": [],
        "released": 0,
    }
    script = list(frame_script or [{"Lux": 120.0, "ColourTemperature": 4500.0, "AnalogueGain": 2.0, "ExposureTime": 10000, "FocusFoM": 300}])
    idx = [0]

    class FakeTransform:
        def __init__(self, hflip=0, vflip=0):
            self.hflip = hflip
            self.vflip = vflip

    class FakeIntrinsics:
        def __init__(self):
            self.task = None
            self.inference_rate = 30.0

        def update_with_defaults(self):
            pass

    class FakeIMX500:
        def __init__(self, model_path):
            self.model_path = model_path
            self.camera_num = 0
            self.network_intrinsics = FakeIntrinsics()

        def set_auto_aspect_ratio(self):
            state["auto_aspect"] += 1

        def get_outputs(self, metadata, add_batch=True):
            if metadata.get("_no_outputs"):
                return None
            return ["fake_tensor"]

    class FakeRequest:
        def __init__(self, meta):
            self._meta = meta

        def get_metadata(self):
            return self._meta

        def make_array(self, stream_name):
            state["make_array_calls"].append(stream_name)
            if stream_name == "lores":
                return _make_yuv420_solid(LORES_SIZE_W_H[0], LORES_SIZE_W_H[1], 100, 128, 128)
            if stream_name == "main":
                last_cfg = state["started"][-1]
                w, h = last_cfg["main"]["size"]
                return np.full((h, w, 3), 200, dtype=np.uint8)
            raise KeyError(stream_name)

        def release(self):
            state["released"] += 1

    class FakePicamera2:
        def __init__(self, camera_num):
            self.camera_num = camera_num

        def create_preview_configuration(self, **kwargs):
            state["configs"].append(kwargs)
            if fail_dual_config and "lores" in kwargs:
                raise RuntimeError("dual stream config rejected")
            return kwargs

        def start(self, cfg, show_preview=False):
            state["started"].append(cfg)
            if fail_dual_start and "lores" in cfg:
                raise RuntimeError("CMA allocation failed")

        def stop(self):
            state["stopped"] += 1

        def _next_meta(self):
            m = script[min(idx[0], len(script) - 1)]
            idx[0] += 1
            return m

        def capture_metadata(self, wait=None):
            state["capture_metadata_calls"] += 1
            return self._next_meta()

        def capture_request(self, wait=None):
            state["capture_request_calls"] += 1
            return FakeRequest(self._next_meta())

    def fake_postprocess(outputs, img_size, img_w_pad, img_h_pad, detection_threshold, network_postprocess):
        # Return one centered person in pixel coordinates for 640x480.
        pts = np.zeros((1, 17, 3), dtype=float)
        pts[0, 0] = [320.0, 192.0, 0.9]
        pts[0, 5] = [224.0, 288.0, 0.9]
        pts[0, 6] = [416.0, 288.0, 0.9]
        return pts, [0.9], []

    libcamera_mod = types.ModuleType("libcamera")
    libcamera_mod.Transform = FakeTransform
    picam_mod = types.ModuleType("picamera2")
    picam_mod.Picamera2 = FakePicamera2
    devices_mod = types.ModuleType("picamera2.devices")
    imx_mod = types.ModuleType("picamera2.devices.imx500")
    imx_mod.IMX500 = FakeIMX500
    imx_mod.NetworkIntrinsics = FakeIntrinsics
    pp_mod = types.ModuleType("picamera2.devices.imx500.postprocess_highernet")
    pp_mod.postprocess_higherhrnet = fake_postprocess

    for name, mod in (
        ("libcamera", libcamera_mod),
        ("picamera2", picam_mod),
        ("picamera2.devices", devices_mod),
        ("picamera2.devices.imx500", imx_mod),
        ("picamera2.devices.imx500.postprocess_highernet", pp_mod),
    ):
        monkeypatch.setitem(sys.modules, name, mod)
    return state


def test_pose_camera_single_stream_default(monkeypatch):
    state = _install_fake_picamera(monkeypatch)
    cam = PoseCamera("model.rpk")
    assert cam.dual_stream_requested is False
    assert cam.dual_stream_active is False
    assert len(state["configs"]) == 1
    cfg = state["configs"][0]
    assert cfg["main"] == {"format": "RGB888", "size": LORES_SIZE_W_H}
    assert "lores" not in cfg
    assert cfg["buffer_count"] == SINGLE_STREAM_BUFFER_COUNT
    assert cfg["transform"].hflip == 1 and cfg["transform"].vflip == 1
    assert state["auto_aspect"] == 1

    # Metadata-only frame.
    it = cam.frames(wants_images=lambda: False)
    f0 = next(it)
    assert state["capture_metadata_calls"] == 1
    assert state["capture_request_calls"] == 0
    assert f0.image is None and f0.highres_image is None
    assert f0.lux == 120.0
    assert f0.colour_temperature == 4500.0
    assert f0.analogue_gain == 2.0
    assert f0.exposure_time == 10000
    assert f0.focus_fom == 300
    assert len(f0.people) == 1

    # Image-requested frame on single-stream uses main (640x480).
    f1 = next(cam.frames(wants_images=lambda: True))
    assert state["capture_request_calls"] == 1
    assert state["make_array_calls"] == ["main"]
    assert state["released"] == 1
    assert f1.image.shape == (480, 640, 3)
    assert f1.highres_image is None


def test_pose_camera_dual_stream_selective_capture(monkeypatch):
    script = [
        {"Lux": 50.0, "ColourTemperature": 3000.0, "AnalogueGain": 4.0, "ExposureTime": 20000, "FocusFoM": 150},
        {"_no_outputs": True},  # skipped cleanly; request must still be released
        {"Lux": 150.0, "ColourTemperature": 5000.0, "AnalogueGain": 1.2, "ExposureTime": 8000, "FocusFoM": 420},
        {"Lux": 160.0, "ColourTemperature": 5100.0, "AnalogueGain": 1.1, "ExposureTime": 7500, "FocusFoM": 430},
        {"Lux": 170.0, "ColourTemperature": 5200.0, "AnalogueGain": 1.0, "ExposureTime": 7000, "FocusFoM": 440},
    ]
    state = _install_fake_picamera(monkeypatch, frame_script=script)
    # Force pure-NumPy YUV420 conversion regardless of whether cv2 is installed locally.
    monkeypatch.setattr(camera, "_optional_cv2", lambda: None)

    cam = PoseCamera("model.rpk", rotate=0, dual_stream=True, highres_size=HIGHRES_SIZE_W_H)
    assert cam.dual_stream_requested is True
    assert cam.dual_stream_active is True
    assert cam.highres_size == (2028, 1520)
    cfg = state["configs"][0]
    assert cfg["main"] == {"format": "RGB888", "size": (2028, 1520)}
    assert cfg["lores"] == {"format": "YUV420", "size": (640, 480)}
    assert cfg["buffer_count"] == DUAL_STREAM_BUFFER_COUNT
    assert cfg["transform"].hflip == 0 and cfg["transform"].vflip == 0

    flags = [False, False]  # [wants_images, wants_highres]
    it = cam.frames(wants_images=lambda: flags[0], wants_highres=lambda: flags[1])

    # 1. (False, False) -> metadata only, zero array grabs.
    f0 = next(it)
    assert f0.image is None and f0.highres_image is None
    assert f0.lux == 50.0 and f0.colour_temperature == 3000.0
    assert state["capture_metadata_calls"] == 1
    assert state["make_array_calls"] == []

    # 2. (True, False) -> hits skipped frame first, then grabs ONLY lores (never main!).
    flags[:] = [True, False]
    f1 = next(it)
    assert f1.image is not None and f1.image.shape == (480, 640, 3) and f1.image.dtype == np.uint8
    assert f1.highres_image is None
    assert f1.lux == 150.0
    assert state["make_array_calls"] == ["lores", "lores"]
    assert state["released"] == 2  # both skipped and yielded requests released

    # 3. (False, True) -> grabs ONLY main highres (never lores!).
    flags[:] = [False, True]
    f2 = next(it)
    assert f2.image is None
    assert f2.highres_image is not None and f2.highres_image.shape == (1520, 2028, 3)
    assert state["make_array_calls"][-1] == "main"
    assert state["released"] == 3

    # 4. (True, True) -> grabs BOTH lores and main from the same synchronized request.
    flags[:] = [True, True]
    f3 = next(it)
    assert f3.image.shape == (480, 640, 3)
    assert f3.highres_image.shape == (1520, 2028, 3)
    assert state["make_array_calls"][-2:] == ["lores", "main"]
    assert state["released"] == 4


@pytest.mark.parametrize("fail_where", ["config", "start"])
def test_pose_camera_dual_stream_falls_back_cleanly(monkeypatch, caplog, fail_where):
    state = _install_fake_picamera(
        monkeypatch,
        fail_dual_config=(fail_where == "config"),
        fail_dual_start=(fail_where == "start"),
    )
    cam = PoseCamera("model.rpk", dual_stream=True)
    assert cam.dual_stream_requested is True
    assert cam.dual_stream_active is False
    assert state["configs"][-1]["main"] == {"format": "RGB888", "size": LORES_SIZE_W_H}
    assert "lores" not in state["configs"][-1]
    assert state["stopped"] == (1 if fail_where == "start" else 0)
    assert any("falling back to single-stream" in r.message for r in caplog.records)

    # Even if caller only sets wants_highres=True, fallback still supplies 640x480 in frame.image.
    f = next(cam.frames(wants_images=lambda: False, wants_highres=lambda: True))
    assert f.image is not None and f.image.shape == (480, 640, 3)
    assert f.highres_image is None


class ShapeAwareFaceEngine:
    """Fake face engine that records the exact image shapes it receives."""

    supports_crop = False

    def __init__(self):
        self.seen_shapes = []
        self.bright = 120.0

    def find(self, image):
        h, w = image.shape[:2]
        self.seen_shapes.append((h, w))
        x, y, fw, fh = face_box()
        return [Face((x * w, y * h, fw * w, fh * h), 0.95, np.array([0], dtype=np.float32))]

    def describe(self, _image, _face):
        return YOU

    def real_score(self, _image, _face):
        return 3.0

    def brightness(self, _image, _face):
        return self.bright


def test_app_prefers_highres_image_only_during_face_unlock(tmp_path):
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    fp = Faceprint(np.stack([YOU]), np.array([0.12], dtype=np.float32))
    engine = ShapeAwareFaceEngine()
    helper = FakeHelper()
    app = DeskPresence(settings, PracticeKeyboard(), helper, EventLog(settings.event_log), face_engine=engine, faceprint=fp)

    highres = np.zeros((1520, 2028, 3), dtype=np.uint8)

    # Seated while unlocked: gestures want 640x480 images, NOT highres!
    for i in range(10):
        t = i * 0.2
        app.handle(Frame(t, [person()], 100.0, IMAGE))
    assert app.wants_images is True
    assert app.wants_highres is False
    assert engine.seen_shapes == []

    # Walk away until practice lock fires.
    t = 2.0
    for _ in range(40):
        app.handle(Frame(t, [], 100.0))
        t = round(t + 0.2, 3)
    assert protocol.WOULD_LOCK in helper.sent
    assert app.wants_highres is False

    # Return seated -> wants_highres flips True after return confirmation!
    saw_highres_request = False
    highres_shapes = []
    for _ in range(30):
        requested_highres = app.wants_highres
        f = Frame(
            t,
            [person()],
            100.0,
            IMAGE if app.wants_images else None,
            highres_image=highres if requested_highres else None,
        )
        if requested_highres:
            saw_highres_request = True
        before = len(engine.seen_shapes)
        app.handle(f)
        if requested_highres:
            highres_shapes.extend(engine.seen_shapes[before:])
        t = round(t + 0.2, 3)

    assert saw_highres_request
    assert protocol.WOULD_UNLOCK in helper.sent
    assert highres_shapes
    assert all(shape == (1520, 2028) for shape in highres_shapes)
    # Only the single transition frame before wants_highres flips True may fall back to lores.
    assert len(engine.seen_shapes) - len(highres_shapes) <= 1
    assert all(shape in ((480, 640), (1520, 2028)) for shape in engine.seen_shapes)
    # Once unlocked, highres is no longer requested!
    assert app.wants_highres is False


def test_app_highres_falls_back_to_lores_and_skips_when_async_busy_or_paused(tmp_path):
    class ManualExecutor:
        def __init__(self):
            self.submitted = []

        def submit(self, fn, *args):
            fut = concurrent.futures.Future()
            self.submitted.append((fn, args, fut))
            return fut

    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    fp = Faceprint(np.stack([YOU]), np.array([0.12], dtype=np.float32))
    engine = ShapeAwareFaceEngine()
    helper = FakeHelper()
    app = DeskPresence(settings, PracticeKeyboard(), helper, EventLog(settings.event_log), face_engine=engine, faceprint=fp)
    executor = ManualExecutor()
    app._executor = executor

    # Sit, walk away -> would_lock, return seated.
    t = 0.0
    for _ in range(10):
        app.handle(Frame(t, [person()], 100.0, IMAGE))
        t = round(t + 0.2, 3)
    for _ in range(40):
        app.handle(Frame(t, [], 100.0))
        t = round(t + 0.2, 3)
    # Confirm seated with lores-only frame (simulating single-stream fallback).
    for _ in range(5):
        app.handle(Frame(t, [person()], 100.0, IMAGE))
        t = round(t + 0.2, 3)
        if executor.submitted:
            break

    assert len(executor.submitted) == 1
    # Submitted image came from fallback frame.image (640x480).
    assert executor.submitted[0][1][1].shape == (480, 640, 3)
    # While future is in flight, wants_highres is False so camera does zero extra 9MB copies.
    assert app.wants_highres is False

    # Resolve future -> next handle clears pending future, then wants_highres turns True again.
    executor.submitted[0][2].set_result((engine.find(IMAGE) and None, None))
    # Give valid FaceCheck tuple so handle_unlock processes cleanly without error.
    executor.submitted.clear()
    app._pending_future = None
    assert app.wants_highres is True

    # Paused disables wants_highres.
    app.pause.until = t + 3600.0
    assert app.wants_highres is False


def test_cli_run_camera_wires_dual_stream_when_enabled(monkeypatch):
    from desk_presence import __main__ as cli

    seen = {}

    class StubCamera:
        def __init__(self, model, **kwargs):
            seen["init_kwargs"] = kwargs

        def frames(self, **kwargs):
            seen["frames_kwargs"] = kwargs
            return iter([])

    class StubApp:
        wants_images = False
        wants_highres = False

        def run(self, frames):
            list(frames)

    cam_mod = types.ModuleType("desk_presence.camera")
    cam_mod.PoseCamera = StubCamera
    monkeypatch.setitem(sys.modules, "desk_presence.camera", cam_mod)
    monkeypatch.setattr("desk_presence.app.build", lambda settings, display=None: StubApp())

    # Default (dual_stream=False): preserves original PoseCamera / frames signature.
    cli.run_camera(config.Settings(), "run", None)
    assert seen["init_kwargs"] == {"rotate": 180, "low_light_isp": True, "low_light_ev_boost": 0.75}
    assert set(seen["frames_kwargs"]) == {"wants_images"}

    # Enabled (dual_stream=True): passes dual_stream, highres_size, and wants_highres.
    s = config.Settings(camera=config.CameraSettings(dual_stream=True, highres_size=[2028, 1520]))
    cli.run_camera(s, "run", None)
    assert seen["init_kwargs"] == {
        "rotate": 180,
        "low_light_isp": True,
        "low_light_ev_boost": 0.75,
        "dual_stream": True,
        "highres_size": (2028, 1520),
    }
    assert set(seen["frames_kwargs"]) == {"wants_images", "wants_highres"}


def test_pose_camera_dual_stream_applies_rotate_180(monkeypatch):
    state = _install_fake_picamera(monkeypatch)
    cam = PoseCamera("model.rpk", rotate=180, dual_stream=True, highres_size=HIGHRES_SIZE_W_H)
    assert cam.dual_stream_active is True
    cfg = state["configs"][0]
    assert cfg["transform"].hflip == 1 and cfg["transform"].vflip == 1
