"""Ambient lighting ergonomics, OLED auto-contrast, display contrast hooks, and config validation."""

import json
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

from desk_presence import config, display
from desk_presence.app import DeskPresence
from desk_presence.config import CameraSettings, DisplaySettings, LightingSettings
from desk_presence.display import Display, SSD1306Backend, Snapshot
from desk_presence.events import EventLog
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.lighting import (
    HARSH_GLARE,
    LOW_DESK_LIGHT,
    WARM_NIGHT_LIGHT,
    LightingMonitor,
    target_contrast,
)
from desk_presence.pose import Frame
from helpers import person
from test_unlock import FakeHelper


def test_lighting_module_is_pure_stdlib():
    import ast

    pi = Path(__file__).resolve().parents[1]
    source = (pi / "desk_presence" / "lighting.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    forbidden = {"numpy", "PIL", "cv2", "luma", "socket", "ssl", "http", "urllib", "requests"}
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not (forbidden & imported), forbidden & imported

    # On Python 3.12+, stdlib pathlib imports urllib.parse (for as_uri), so check
    # network-capable modules rather than bare 'urllib'.
    result = subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            "import desk_presence.lighting, sys; "
            "forbidden = {'numpy', 'PIL', 'cv2', 'luma', 'socket', 'ssl', 'http', 'urllib.request'}; "
            "assert not (forbidden & set(sys.modules)), forbidden & set(sys.modules)",
        ],
        cwd=pi,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_target_contrast_curve_and_clamping():
    s = LightingSettings(min_contrast=8, max_contrast=220, dark_lux=10.0, bright_lux=400.0)
    assert target_contrast(0.0, None, s) == 8
    assert target_contrast(5.0, None, s) == 8
    assert target_contrast(10.0, None, s) == 8
    mid_low = target_contrast(30.0, None, s)
    mid = target_contrast(100.0, None, s)
    mid_high = target_contrast(250.0, None, s)
    assert 8 < mid_low < mid < mid_high < 220
    assert target_contrast(400.0, None, s) == 220
    assert target_contrast(2000.0, None, s) == 220
    # Defensive against non-finite or bool inputs.
    assert target_contrast(float("nan"), None, s) == 8
    assert target_contrast(float("inf"), None, s) == 8
    assert target_contrast(True, None, s) == 8  # type: ignore[arg-type]


def test_target_contrast_warm_colour_temperature_trims_gently():
    s = LightingSettings(min_contrast=8, max_contrast=220, dark_lux=10.0, bright_lux=400.0, warm_night_kelvin=3200.0)
    cool = target_contrast(100.0, 5500.0, s)
    neutral = target_contrast(100.0, None, s)
    warm = target_contrast(100.0, 2400.0, s)
    assert cool == neutral
    assert 8 <= warm < cool
    # Never drops below min_contrast in a dark warm room.
    assert target_contrast(2.0, 2000.0, s) == 8
    # Non-positive / non-finite Kelvin values are ignored safely.
    assert target_contrast(100.0, 0.0, s) == neutral
    assert target_contrast(100.0, -2700.0, s) == neutral
    assert target_contrast(100.0, float("nan"), s) == neutral
    assert target_contrast(100.0, float("inf"), s) == neutral


def test_monitor_deadband_and_interval_prevent_i2c_flicker():
    s = LightingSettings(
        min_contrast=8,
        max_contrast=220,
        dark_lux=10.0,
        bright_lux=400.0,
        contrast_deadband=10,
        update_interval_seconds=2.0,
        smoothing=1.0,  # disable EMA lag to test deadband & interval directly
    )
    mon = LightingMonitor(s)
    # First reading applies immediately.
    u0 = mon.update(0.0, lux=100.0)
    assert u0.contrast is not None
    initial = u0.contrast

    # Tiny oscillations within deadband emit nothing even well after interval.
    for i, lux in enumerate((102.0, 98.0, 105.0, 96.0, 101.0), start=1):
        u = mon.update(i * 5.0, lux=lux)
        assert u.contrast is None

    # Large jump within update_interval_seconds is suppressed until interval elapses.
    # Last update was at t=0.0, so update at t=25.0 works; then test interval from 25.0.
    u_bright = mon.update(25.0, lux=400.0)
    assert u_bright.contrast == 220

    # Immediate drop back to dark at t=25.5 (< 2.0s later) is suppressed.
    assert mon.update(25.5, lux=5.0).contrast is None
    assert mon.update(26.9, lux=5.0).contrast is None
    # Once 2.0s elapses, the contrast change is emitted.
    u_dark = mon.update(27.0, lux=5.0)
    assert u_dark.contrast == 8
    assert initial != 8 and initial != 220


def test_monitor_smoothing_filters_single_frame_spikes_and_respects_disable():
    s = LightingSettings(smoothing=0.2, update_interval_seconds=0.0, contrast_deadband=8)
    mon = LightingMonitor(s)
    first = mon.update(0.0, lux=100.0).contrast
    assert first is not None
    # Single bright flash frame should not slam contrast to max_contrast.
    spike = mon.update(1.0, lux=1000.0)
    assert mon.smoothed_lux == pytest.approx(0.2 * 1000.0 + 0.8 * 100.0)
    assert (spike.contrast or first) < 220

    # Invalid readings are safely ignored.
    before_lux = mon.smoothed_lux
    assert mon.update(2.0, lux=float("nan"), colour_temperature=float("inf")).contrast is None
    assert mon.smoothed_lux == before_lux
    assert mon.update(float("nan"), lux=5.0).contrast is None

    # Auto-contrast disabled emits no contrast updates.
    off = LightingMonitor(LightingSettings(auto_contrast=False))
    assert off.update(0.0, lux=10.0).contrast is None
    assert off.update(10.0, lux=500.0).contrast is None


def test_ergonomics_hints_hold_cooldown_and_presence_gating():
    s = LightingSettings(
        smoothing=1.0,
        low_light_lux=35.0,
        glare_lux=900.0,
        warm_night_kelvin=3200.0,
        hint_hold_seconds=30.0,
        hint_cooldown_seconds=1800.0,
    )
    mon = LightingMonitor(s)

    # Empty dark room never logs desk lighting hints.
    assert mon.update(0.0, lux=15.0, colour_temperature=2600.0, present=False).hints == ()
    assert mon.update(60.0, lux=15.0, colour_temperature=2600.0, present=False).hints == ()

    # Brief dip below low_light_lux while present that recovers before hold time resets timer.
    assert mon.update(100.0, lux=20.0, colour_temperature=4500.0, present=True).hints == ()
    assert mon.update(120.0, lux=20.0, colour_temperature=4500.0, present=True).hints == ()
    assert mon.update(125.0, lux=120.0, colour_temperature=4500.0, present=True).hints == ()

    # Sustained low desk light + warm night light fires once after 30s hold.
    assert mon.update(200.0, lux=20.0, colour_temperature=2700.0, present=True).hints == ()
    assert mon.update(229.0, lux=20.0, colour_temperature=2700.0, present=True).hints == ()
    u = mon.update(230.0, lux=20.0, colour_temperature=2700.0, present=True)
    kinds = {h.kind for h in u.hints}
    assert kinds == {LOW_DESK_LIGHT, WARM_NIGHT_LIGHT}

    # Cooldown suppresses repeated hints for 1800 seconds.
    assert mon.update(500.0, lux=20.0, colour_temperature=2700.0, present=True).hints == ()
    assert mon.update(2029.0, lux=20.0, colour_temperature=2700.0, present=True).hints == ()
    u_again = mon.update(2030.0, lux=20.0, colour_temperature=2700.0, present=True)
    assert {h.kind for h in u_again.hints} == {LOW_DESK_LIGHT, WARM_NIGHT_LIGHT}

    # Harsh glare fires after hold and does NOT falsely trigger warm_night_light even if Kelvin is warm.
    assert mon.update(3000.0, lux=1200.0, colour_temperature=3000.0, present=True).hints == ()
    u_glare = mon.update(3030.0, lux=1200.0, colour_temperature=3000.0, present=True)
    assert [h.kind for h in u_glare.hints] == [HARSH_GLARE]

    # Disabled ergonomics_hints produces no hints.
    quiet = LightingMonitor(LightingSettings(ergonomics_hints=False, smoothing=1.0, hint_hold_seconds=0.0))
    assert quiet.update(0.0, lux=10.0, colour_temperature=2500.0, present=True).hints == ()


def test_away_dim_protects_oled_and_restores_immediately_on_return():
    from desk_presence.lighting import AWAY_DIM_SCALE, AWAY_DIM_SECONDS

    s = LightingSettings(smoothing=1.0, update_interval_seconds=2.0, contrast_deadband=8, min_contrast=8)
    mon = LightingMonitor(s)

    first = mon.update(0.0, lux=200.0, present=True)
    assert first.contrast is not None
    awake_level = first.contrast

    # Away less than 60s keeps full brightness.
    assert mon.update(10.0, lux=200.0, present=False).contrast is None
    assert mon.update(10.0 + AWAY_DIM_SECONDS - 1.0, lux=200.0, present=False).contrast is None

    # After 60s away, contrast dims to ~45% to protect the OLED.
    dimmed = mon.update(10.0 + AWAY_DIM_SECONDS, lux=200.0, present=False)
    assert dimmed.contrast == max(8, int(round(awake_level * AWAY_DIM_SCALE)))
    assert dimmed.contrast < awake_level

    # Returning restores full contrast IMMEDIATELY (even within update_interval_seconds).
    restored = mon.update(10.5 + AWAY_DIM_SECONDS, lux=200.0, present=True)
    assert restored.contrast == awake_level


def test_ssd1306_backend_set_contrast_clamps_and_handles_errors(monkeypatch):
    levels = []
    should_fail = [False]

    class Serial:
        def __init__(self, **_kwargs):
            pass

        def cleanup(self):
            pass

    class Device:
        def __init__(self, serial, **_kwargs):
            self.serial = serial

        def contrast(self, level):
            if should_fail[0]:
                raise OSError("I2C NACK")
            levels.append(level)

        def cleanup(self):
            self.serial.cleanup()

    for name in (
        "luma",
        "luma.core",
        "luma.core.interface",
        "luma.core.interface.serial",
        "luma.oled",
        "luma.oled.device",
    ):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    sys.modules["luma.core.interface.serial"].i2c = Serial
    sys.modules["luma.oled.device"].ssd1306 = Device

    backend = SSD1306Backend(DisplaySettings())
    assert backend.set_contrast(120) is True
    assert backend.set_contrast(-5) is True
    assert backend.set_contrast(999) is True
    assert levels == [120, 0, 255]
    # Rejects bool, non-numeric, and non-finite values safely.
    assert backend.set_contrast(True) is False  # type: ignore[arg-type]
    assert backend.set_contrast("bright") is False  # type: ignore[arg-type]
    assert backend.set_contrast(float("nan")) is False  # type: ignore[arg-type]
    assert backend.set_contrast(float("inf")) is False  # type: ignore[arg-type]
    assert backend.set_contrast(float("-inf")) is False  # type: ignore[arg-type]
    # Handles I2C exception safely.
    should_fail[0] = True
    assert backend.set_contrast(50) is False
    # Handles missing device / missing contrast method safely.
    backend.device = object()
    assert backend.set_contrast(50) is False
    backend.device = None
    assert backend.set_contrast(50) is False


def test_display_set_contrast_deduplicates_reconnects_and_never_breaks_render():
    class ContrastBackend:
        def __init__(self, fail_contrast=False):
            self.shown = []
            self.contrasts = []
            self.closed = []
            self.fail_show = False
            self.fail_contrast = fail_contrast

        def show(self, image):
            if self.fail_show:
                raise OSError("unplugged")
            self.shown.append(image)

        def set_contrast(self, level):
            if self.fail_contrast:
                raise RuntimeError("driver contrast unsupported")
            self.contrasts.append(level)

        def close(self, clear=True):
            self.closed.append(clear)

    first, second = ContrastBackend(), ContrastBackend()
    devices = iter([first, second])
    d = Display(DisplaySettings(style="status"), backend=lambda _s: next(devices))
    d.set_contrast(42)
    d.set_contrast(True)  # ignored
    d.set_contrast("bad")  # type: ignore[arg-type]
    d.set_contrast(float("nan"))  # type: ignore[arg-type]
    d.set_contrast(float("inf"))  # type: ignore[arg-type]
    d.set_contrast(float("-inf"))  # type: ignore[arg-type]
    d._tick(0.0)
    assert first.contrasts == [42] and len(first.shown) == 1
    # Unchanged contrast is not resent on later ticks.
    d._tick(0.5)
    assert first.contrasts == [42]
    # Clamping bounds.
    d.set_contrast(500)
    d._tick(1.0)
    assert first.contrasts == [42, 255]
    # Unplug & reconnect re-applies latest queued contrast to the new device.
    first.fail_show = True
    d.publish(Snapshot(phase="camera_error"))
    d._tick(1.5)
    assert d._device is None
    d._tick(32.0)
    assert second.contrasts == [255] and len(second.shown) == 1

    # Contrast error on backend never prevents screen display.
    broken_contrast = ContrastBackend(fail_contrast=True)
    d2 = Display(DisplaySettings(style="status"), backend=lambda _s: broken_contrast)
    d2.set_contrast(80)
    d2._tick(0.0)
    assert len(broken_contrast.shown) == 1

    # Disabled display never initializes hardware on set_contrast.
    def forbidden(_s):
        pytest.fail("disabled OLED opened I2C")

    d3 = Display(DisplaySettings(enabled=False), backend=forbidden)
    d3.set_contrast(100)
    d3._tick(0.0)


def test_display_set_contrast_nonblocking_on_worker_thread():
    entered, release = threading.Event(), threading.Event()
    contrast_threads = []

    class BlockingContrastBackend:
        def __init__(self, _settings):
            pass

        def show(self, _image):
            entered.set()
            assert release.wait(5)

        def set_contrast(self, _level):
            contrast_threads.append(threading.current_thread().name)

        def close(self, clear=True):
            pass

    d = Display(DisplaySettings(style="status"), backend=BlockingContrastBackend).start()
    try:
        assert entered.wait(2)
        done = threading.Event()

        def call_contrast():
            d.set_contrast(64)
            done.set()

        t = threading.Thread(target=call_contrast)
        t.start()
        assert done.wait(1), "set_contrast blocked on I2C"
        t.join()
    finally:
        release.set()
        d.close()
    assert contrast_threads == ["oled-display"] or contrast_threads == []


def test_app_lighting_integration_updates_contrast_and_logs_hints(tmp_path):
    class RecordingBackend:
        def __init__(self):
            self.contrasts = []
            self.shown = []

        def show(self, image):
            self.shown.append(image)

        def set_contrast(self, level):
            self.contrasts.append(level)

        def close(self, clear=True):
            pass

    backend = RecordingBackend()
    oled = Display(DisplaySettings(style="status"), backend=lambda _s: backend)
    settings = config.Settings(
        event_log=str(tmp_path / "events.jsonl"),
        lighting=LightingSettings(
            smoothing=1.0,
            update_interval_seconds=2.0,
            contrast_deadband=8,
            hint_hold_seconds=10.0,
            hint_cooldown_seconds=600.0,
        ),
    )
    kb = PracticeKeyboard()
    app = DeskPresence(settings, kb, FakeHelper(), EventLog(settings.event_log), clock=lambda: 0.0, display=oled)

    # Sit in dim warm evening light for 12 seconds -> low contrast + low_desk_light + warm_night_light.
    for sec in range(13):
        f = Frame(float(sec), [person()], lux=20.0, colour_temperature=2600.0)
        app.handle(f)
        oled._tick(float(sec))

    assert len(backend.contrasts) == 1  # steady light -> single I2C write, zero flicker!
    dark_contrast = backend.contrasts[0]
    assert 8 <= dark_contrast < 80

    # Turn on bright daylight lamp -> contrast increases smoothly.
    app.handle(Frame(20.0, [person()], lux=450.0, colour_temperature=5600.0))
    oled._tick(20.0)
    assert backend.contrasts[-1] == 220

    # Verify events logged cleanly and zero keys pressed.
    logged = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text().splitlines()]
    hint_events = [e for e in logged if e["event"] in (LOW_DESK_LIGHT, WARM_NIGHT_LIGHT, HARSH_GLARE)]
    assert {e["event"] for e in hint_events} == {LOW_DESK_LIGHT, WARM_NIGHT_LIGHT}
    assert all("lux" in e for e in hint_events)
    assert kb.would_have_pressed == []

    # Broken display.set_contrast never crashes DeskPresence.handle().
    class BrokenContrastDisplay:
        def publish(self, _snapshot):
            pass

        def set_contrast(self, _level):
            raise OSError("broken I2C")

    app2 = DeskPresence(
        settings,
        PracticeKeyboard(),
        FakeHelper(),
        EventLog(str(tmp_path / "events2.jsonl")),
        clock=lambda: 0.0,
        display=BrokenContrastDisplay(),
    )
    app2.handle(Frame(0.0, [person()], lux=100.0))


def test_config_camera_and_lighting_backwards_compat_and_validation(tmp_path):
    path = tmp_path / "config.toml"
    # Older config without [camera] or [lighting] loads with defaults.
    path.write_text("practice_mode = true\n", encoding="utf-8")
    loaded = config.load(path)
    assert loaded.camera == CameraSettings()
    assert loaded.lighting == LightingSettings()

    # Full custom valid config loads cleanly.
    path.write_text(
        "[camera]\n"
        "dual_stream = true\n"
        "highres_size = [2028, 1520]\n"
        "[lighting]\n"
        "auto_contrast = true\n"
        "min_contrast = 12\n"
        "max_contrast = 200\n"
        "dark_lux = 5\n"
        "bright_lux = 500\n"
        "contrast_deadband = 10\n"
        "update_interval_seconds = 3\n"
        "smoothing = 0.25\n"
        "ergonomics_hints = false\n"
        "low_light_lux = 30\n"
        "glare_lux = 800\n"
        "warm_night_kelvin = 3000\n"
        "hint_hold_seconds = 45\n"
        "hint_cooldown_seconds = 900\n",
        encoding="utf-8",
    )
    s = config.load(path)
    assert s.camera.dual_stream is True
    assert s.camera.highres_size == [2028, 1520]
    assert s.lighting.min_contrast == 12
    assert s.lighting.max_contrast == 200
    assert s.lighting.dark_lux == 5.0
    assert s.lighting.ergonomics_hints is False

    # Invalid [camera] settings (bools, odd/small/huge dims, bad lengths, wrong types).
    for bad in (
        "[camera]\ndual_stream = 1\n",
        "[camera]\nhighres_size = [true, 1520]\n",
        "[camera]\nhighres_size = [2028, false]\n",
        "[camera]\nhighres_size = [2028]\n",
        "[camera]\nhighres_size = [2028, 1520, 3]\n",
        "[camera]\nhighres_size = [320, 240]\n",
        "[camera]\nhighres_size = [5000, 3040]\n",
        "[camera]\nhighres_size = [2029, 1520]\n",
        "[camera]\nhighres_size = [2028, 1521]\n",
        "[camera]\nhighres_size = [2028.0, 1520]\n",
        "camera = true\n",
        "[camera.dual_stream]\nx = 1\n",
    ):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(ValueError):
            config.load(path)

    # Invalid [lighting] settings (bools, nan/inf, out-of-range, inverted bounds).
    for bad in (
        "[lighting]\nauto_contrast = 1\n",
        "[lighting]\nergonomics_hints = 'yes'\n",
        "[lighting]\nmin_contrast = true\n",
        "[lighting]\nmin_contrast = -1\n",
        "[lighting]\nmax_contrast = 256\n",
        "[lighting]\nmin_contrast = 200\nmax_contrast = 100\n",
        "[lighting]\ncontrast_deadband = -1\n",
        "[lighting]\ncontrast_deadband = 256\n",
        "[lighting]\ndark_lux = nan\n",
        "[lighting]\nbright_lux = inf\n",
        "[lighting]\ndark_lux = -1.0\n",
        "[lighting]\ndark_lux = 400.0\nbright_lux = 400.0\n",
        "[lighting]\nupdate_interval_seconds = -0.5\n",
        "[lighting]\nupdate_interval_seconds = inf\n",
        "[lighting]\nsmoothing = 0.0\n",
        "[lighting]\nsmoothing = 1.5\n",
        "[lighting]\nsmoothing = nan\n",
        "[lighting]\nsmoothing = true\n",
        "[lighting]\nlow_light_lux = -5.0\n",
        "[lighting]\nlow_light_lux = 500.0\nglare_lux = 400.0\n",
        "[lighting]\nglare_lux = inf\n",
        "[lighting]\nwarm_night_kelvin = 500.0\n",
        "[lighting]\nwarm_night_kelvin = 20000.0\n",
        "[lighting]\nwarm_night_kelvin = nan\n",
        "[lighting]\nhint_hold_seconds = -1.0\n",
        "[lighting]\nhint_hold_seconds = inf\n",
        "[lighting]\nhint_cooldown_seconds = -1.0\n",
        "[lighting]\nhint_cooldown_seconds = nan\n",
        "[lighting]\nunknown_key = 1\n",
        "lighting = 123\n",
    ):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(ValueError):
            config.load(path)
