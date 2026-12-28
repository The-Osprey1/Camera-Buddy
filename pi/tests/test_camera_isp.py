"""Unit tests for LowLightIspController and PoseCamera ExposureValue integration."""

import logging
import sys
import types

import numpy as np
import pytest

from desk_presence.camera import LowLightIspController, PoseCamera


def test_dim_boost_and_linear_mapping_with_clamping():
    ctrl = LowLightIspController(
        enabled=True,
        ev_boost=0.75,
        dark_lux=10.0,
        normal_lux=30.0,
        deadband=0.15,
        update_interval=2.0,
        smoothing=1.0,  # instant response to verify exact mapping
    )
    assert ctrl.last_ev == 0.0

    # First valid dark reading applies boost immediately.
    assert ctrl.update(5.0, 0.0) == 0.75
    assert ctrl.last_ev == 0.75

    # Boundary dark_lux stays at full boost (no change).
    assert ctrl.update(10.0, 5.0) is None

    # Midpoint lux=20.0 -> half of 0.75 = 0.375.
    assert ctrl.update(20.0, 6.0) == 0.375
    assert ctrl.last_ev == 0.375

    # Returning to bright light snaps cleanly to 0.0.
    assert ctrl.update(30.0, 9.0) == 0.0
    assert ctrl.last_ev == 0.0

    # ev_boost clamped to [0.0, 2.0].
    hi = LowLightIspController(ev_boost=5.0, smoothing=1.0)
    assert hi.ev_boost == 2.0
    assert hi.update(0.0, 1.0) == 2.0

    lo = LowLightIspController(ev_boost=-1.0, smoothing=1.0)
    assert lo.ev_boost == 0.0
    assert lo.update(0.0, 1.0) is None


def test_ema_smoothing_and_reset():
    ctrl = LowLightIspController(
        enabled=True,
        ev_boost=0.8,
        dark_lux=10.0,
        normal_lux=30.0,
        deadband=0.1,
        update_interval=2.0,
        smoothing=0.25,
    )
    # First reading initializes EMA at 30.0 -> target 0.0 (no change).
    assert ctrl.update(30.0, 0.0) is None
    assert ctrl.last_ev == 0.0

    # A single brief dim dip (0.0 lux): EMA = 0.75*30 + 0.25*0 = 22.5 -> target = 0.8 * 7.5/20 = 0.3.
    assert ctrl.update(0.0, 0.5) == 0.3
    assert ctrl.last_ev == 0.3

    # Reset clears EMA, last_ev, and update timer so a fresh reading applies immediately.
    ctrl.reset()
    assert ctrl.last_ev == 0.0
    assert ctrl.update(5.0, 0.6) == 0.8
    assert ctrl.last_ev == 0.8


def test_deadband_and_rate_limit_anti_hunt():
    ctrl = LowLightIspController(
        enabled=True,
        ev_boost=0.8,
        dark_lux=10.0,
        normal_lux=30.0,
        deadband=0.15,
        update_interval=2.0,
        smoothing=1.0,
    )
    # First dark reading applies immediately even at t=10.0.
    assert ctrl.update(10.0, 10.0) == 0.8

    # Before update_interval (2.0s) elapses, even a large jump to bright is rate-limited.
    assert ctrl.update(100.0, 11.9) is None
    assert ctrl.last_ev == 0.8

    # At t=12.0, lux=13.0 -> target = 0.8 * 17/20 = 0.68; delta 0.12 < deadband 0.15 -> suppressed.
    assert ctrl.update(13.0, 12.0) is None
    assert ctrl.last_ev == 0.8

    # lux=15.0 -> target = 0.8 * 15/20 = 0.60; delta 0.20 >= 0.15 -> emitted.
    assert ctrl.update(15.0, 12.0) == 0.6
    assert ctrl.last_ev == 0.6

    # Small remaining EV (< deadband) still snaps cleanly to 0.0 once bright.
    ctrl.reset()
    assert ctrl.update(28.0, 0.0) is None  # target = 0.08 < 0.15 from 0.0
    ctrl.last_ev = 0.08
    ctrl._last_change_time = 0.0
    assert ctrl.update(35.0, 2.5) == 0.0
    assert ctrl.last_ev == 0.0


def test_bright_return_stays_quiet_when_already_zero():
    ctrl = LowLightIspController(smoothing=1.0)
    assert ctrl.update(80.0, 0.0) is None
    assert ctrl.update(120.0, 5.0) is None
    assert ctrl.last_ev == 0.0

    # Because no EV change was emitted yet, first dim frame still applies immediately.
    assert ctrl.update(4.0, 5.1) == 0.75


def test_invalid_nonfinite_negative_and_none_lux_ignored():
    ctrl = LowLightIspController(ev_boost=0.75, smoothing=0.5)
    for bad in (None, float("nan"), float("inf"), float("-inf"), -0.1, -50.0, True, False, "bad"):
        assert ctrl.update(bad, 1.0) is None  # type: ignore[arg-type]
    assert ctrl.last_ev == 0.0

    # Valid dim frame still works immediately after invalid readings.
    assert ctrl.update(5.0, 2.0) == 0.75

    # Invalid readings do not corrupt EMA or last_ev.
    for bad in (None, float("nan"), float("inf"), -10.0):
        assert ctrl.update(bad, 10.0) is None
    assert ctrl.last_ev == 0.75

    # Non-finite timestamp is ignored safely.
    assert ctrl.update(50.0, float("nan")) is None
    assert ctrl.last_ev == 0.75


def test_disabled_mode_never_emits():
    ctrl = LowLightIspController(enabled=False, ev_boost=1.0, smoothing=1.0)
    assert ctrl.update(0.0, 0.0) is None
    assert ctrl.update(2.0, 10.0) is None
    assert ctrl.last_ev == 0.0


def test_degenerate_lux_range_handled_safely():
    ctrl = LowLightIspController(dark_lux=20.0, normal_lux=20.0, ev_boost=0.6, smoothing=1.0)
    assert ctrl.update(20.0, 0.0) == 0.6
    assert ctrl.update(20.1, 3.0) == 0.0


def _install_fake_picamera(monkeypatch, frame_script, *, raise_on_set_controls=None, include_set_controls=True):
    state = {"controls": [], "set_calls": 0}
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
            self.camera_num = 0
            self.network_intrinsics = FakeIntrinsics()

        def set_auto_aspect_ratio(self):
            pass

        def get_outputs(self, metadata, add_batch=True):
            return ["tensor"]

    class BaseFakePicamera2:
        def __init__(self, camera_num):
            pass

        def create_preview_configuration(self, **kwargs):
            return kwargs

        def start(self, cfg, show_preview=False):
            pass

        def capture_metadata(self, wait=None):
            meta = frame_script[min(idx[0], len(frame_script) - 1)]
            idx[0] += 1
            return meta

    if include_set_controls:
        class FakePicamera2(BaseFakePicamera2):
            def set_controls(self, controls):
                state["set_calls"] += 1
                if raise_on_set_controls is not None:
                    raise raise_on_set_controls
                state["controls"].append(dict(controls))
    else:
        FakePicamera2 = BaseFakePicamera2

    def fake_postprocess(outputs, img_size, img_w_pad, img_h_pad, detection_threshold, network_postprocess):
        pts = np.zeros((1, 17, 3), dtype=float)
        pts[0, 0] = [320.0, 192.0, 0.9]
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


def test_pose_camera_applies_low_light_ev_boost(monkeypatch):
    clock = [10.0]
    monkeypatch.setattr("desk_presence.camera.time.monotonic", lambda: clock[0])
    state = _install_fake_picamera(
        monkeypatch,
        frame_script=[
            {"Lux": 4.0},
            {"Lux": 4.0},
            {"Lux": 100.0},
            {"Lux": 100.0},
            {"Lux": 100.0},
            {"Lux": 100.0},
            {"Lux": 100.0},
            {"Lux": 100.0},
            {"Lux": 100.0},
            {"Lux": 100.0},
        ],
    )
    cam = PoseCamera("model.rpk", low_light_isp=True, low_light_ev_boost=0.75)
    it = cam.frames()

    f0 = next(it)
    assert f0.time == 10.0 and f0.lux == 4.0
    assert state["controls"] == [{"ExposureValue": 0.75}]

    # Immediate second frame is rate-limited (no extra set_controls call).
    clock[0] = 10.5
    next(it)
    assert state["set_calls"] == 1

    # Advance time with bright frames until EMA reaches normal_lux and snaps back to 0.0.
    for _ in range(8):
        clock[0] += 3.0
        next(it)
    assert state["controls"][-1] == {"ExposureValue": 0.0}
    assert cam._isp.last_ev == 0.0


def test_pose_camera_disables_isp_once_when_set_controls_raises(monkeypatch, caplog):
    clock = [1.0]
    monkeypatch.setattr("desk_presence.camera.time.monotonic", lambda: clock[0])
    state = _install_fake_picamera(
        monkeypatch,
        frame_script=[{"Lux": 2.0}, {"Lux": 2.0}, {"Lux": 100.0}],
        raise_on_set_controls=RuntimeError("ExposureValue not supported"),
    )
    cam = PoseCamera("model.rpk", low_light_isp=True, low_light_ev_boost=0.75)
    it = cam.frames()

    with caplog.at_level(logging.WARNING, logger="desk_presence.camera"):
        f0 = next(it)
        assert f0.lux == 2.0
        assert state["set_calls"] == 1
        assert cam._isp.enabled is False

        # Subsequent frames must not retry set_controls or spam warnings.
        clock[0] = 10.0
        next(it)
        clock[0] = 20.0
        next(it)

    assert state["set_calls"] == 1
    isp_warnings = [r for r in caplog.records if "ExposureValue" in r.message]
    assert len(isp_warnings) == 1


def test_pose_camera_handles_disabled_or_missing_set_controls(monkeypatch):
    clock = [1.0]
    monkeypatch.setattr("desk_presence.camera.time.monotonic", lambda: clock[0])
    state = _install_fake_picamera(monkeypatch, frame_script=[{"Lux": 2.0}], include_set_controls=True)
    cam_off = PoseCamera("model.rpk", low_light_isp=False, low_light_ev_boost=0.9)
    next(cam_off.frames())
    assert state["set_calls"] == 0

    _install_fake_picamera(monkeypatch, frame_script=[{"Lux": 2.0}], include_set_controls=False)
    cam_no_api = PoseCamera("model.rpk", low_light_isp=True, low_light_ev_boost=0.9)
    f = next(cam_no_api.frames())
    assert f.lux == 2.0
    assert cam_no_api._isp.last_ev == 0.9
