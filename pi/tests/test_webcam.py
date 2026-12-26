"""Tests for opt-in AI auto-framing USB webcam mode, privacy slates, ON AIR OLED, and UVC gadget script."""

from __future__ import annotations

import ast
import io
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import types
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from desk_presence import config, display, eyes, webcam
from desk_presence.app import DeskPresence
from desk_presence.display import Display, Snapshot, layout, lines, render
from desk_presence.events import EventLog
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.pose import Frame, Person
from desk_presence.presence import Observation, State
from desk_presence.webcam import (
    DEVICE_RETRY_SECONDS,
    PRACTICE_LOG_SECONDS,
    AutoFramer,
    CropBox,
    UvcDeviceWriter,
    WebcamController,
    crop_and_encode,
    encode_mjpeg,
    render_privacy_slate,
    webcam_test,
)
from helpers import frame, person
from test_display import FakeBackend, RecordingDisplay
from test_unlock import FakeHelper, LivePC, desk, play

REPO_ROOT = Path(__file__).resolve().parents[2]
PI_DIR = Path(__file__).resolve().parents[1]
UVC_SCRIPT = PI_DIR / "setup" / "usb-gadget-webcam.sh"


def _find_bash() -> str | None:
    candidates = [shutil.which("bash")]
    if os.name == "nt":
        candidates.append(r"C:\Program Files\Git\bin\bash.exe")
    for candidate in candidates:
        if not candidate or not Path(candidate).exists():
            continue
        try:
            res = subprocess.run([candidate, "-c", "exit 0"], capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if res.returncode == 0:
            return candidate
    return None


BASH = _find_bash()


class FakeUvcWriter:
    """In-memory stand-in for /dev/video2 during unit tests."""

    def __init__(self, *, fail_open: bool = False, fail_write: bool = False):
        self.fail_open = fail_open
        self.fail_write = fail_write
        self.is_open = False
        self.opens = 0
        self.closes = 0
        self.frames: list[bytes] = []

    def open(self) -> None:
        self.opens += 1
        if self.fail_open:
            raise OSError("no /dev/video2 device")
        self.is_open = True

    def write_frame(self, mjpeg_bytes: bytes) -> bool:
        if self.fail_write:
            raise OSError("USB disconnected")
        self.frames.append(mjpeg_bytes)
        return True

    def close(self) -> None:
        if self.is_open:
            self.closes += 1
        self.is_open = False


# --- Center-Stage AutoFramer math ---


@pytest.mark.parametrize("src_size", [(640, 480), (2028, 1520), (1920, 1080)])
@pytest.mark.parametrize("dst_size", [(1280, 720), (640, 360), (640, 480)])
def test_autoframer_preserves_target_aspect_ratio_and_pixel_bounds(src_size, dst_size):
    framer = AutoFramer(output_width=dst_size[0], output_height=dst_size[1])
    target = framer.target_for([person(shoulder_y=0.6, x=0.5, scale=1.0)], src_size=src_size)
    assert target is not None
    src_w, src_h = src_size
    dst_aspect = dst_size[0] / dst_size[1]
    crop_aspect = (target.width * src_w) / (target.height * src_h)
    assert crop_aspect == pytest.approx(dst_aspect, rel=1e-4)

    left, top, right, bottom = target.to_pixels(src_w, src_h)
    assert 0 <= left < right <= src_w
    assert 0 <= top < bottom <= src_h
    assert (right - left) / (bottom - top) == pytest.approx(dst_aspect, abs=0.02)


def test_autoframer_respects_zoom_bounds_and_headroom():
    framer_high = AutoFramer(min_zoom=1.0, max_zoom=2.2, headroom=0.30)
    framer_low = AutoFramer(min_zoom=1.0, max_zoom=2.2, headroom=0.05)

    distant = person(shoulder_y=0.55, x=0.5, scale=0.25)
    t_distant = framer_high.target_for([distant], src_size=(2028, 1520))
    assert t_distant is not None
    assert t_distant.zoom == pytest.approx(2.2)

    very_close = person(shoulder_y=0.70, x=0.5, scale=2.2)
    t_close = framer_high.target_for([very_close], src_size=(640, 480))
    assert t_close is not None
    assert t_close.zoom == pytest.approx(1.0)

    mid = person(shoulder_y=0.60, x=0.5, scale=0.8)
    box_high = framer_high.target_for([mid], src_size=(640, 480))
    box_low = framer_low.target_for([mid], src_size=(640, 480))
    assert box_high is not None and box_low is not None
    # Higher headroom leaves the top edge higher (smaller y) above the subject's head.
    assert box_high.y < box_low.y


def test_autoframer_deadband_ignores_small_fidgets():
    framer = AutoFramer(deadband=0.04, smoothing=0.3, max_pan_speed=2.0, max_zoom_speed=2.0)
    # Settle onto a centered person over several seconds.
    t = 0.0
    settled = None
    for _ in range(120):
        settled = framer.update([person(shoulder_y=0.60, x=0.50, scale=0.9)], t)
        t += 1.0 / 30.0

    # Small fidgets well inside the 0.04 deadband must not move the crop at all.
    for dx, dy in ((0.01, 0.0), (-0.015, 0.005), (0.012, -0.008), (0.0, 0.01)):
        after = framer.update([person(shoulder_y=0.60 + dy, x=0.50 + dx, scale=0.9)], t)
        t += 1.0 / 30.0
        assert after == settled


def test_autoframer_smooth_pan_and_velocity_clamping():
    max_pan = 0.4
    max_zoom = 0.5
    framer = AutoFramer(
        deadband=0.04,
        smoothing=0.25,
        max_pan_speed=max_pan,
        max_zoom_speed=max_zoom,
    )
    t = 0.0
    for i in range(120):
        t = i / 30.0
        prev = framer.update([person(shoulder_y=0.60, x=0.25, scale=0.8)], t)

    # Instant large jump to the right and farther away (demanding both pan and zoom).
    dt = 0.05
    jumped = person(shoulder_y=0.45, x=0.80, scale=0.45)
    target = framer.target_for([jumped])
    assert target is not None and abs(target.cx - prev.cx) > 0.2

    cur = prev
    for _ in range(40):
        t += dt
        nxt = framer.update([jumped], t)
        assert abs(nxt.cx - cur.cx) <= max_pan * dt + 1e-6
        assert abs(nxt.cy - cur.cy) <= max_pan * dt + 1e-6
        assert abs(nxt.zoom - cur.zoom) <= max_zoom * dt + 1e-6
        cur = nxt

    # After 2 seconds of smooth tracking, the crop has converged near the new target.
    assert abs(cur.cx - target.cx) < 0.05
    assert abs(cur.cy - target.cy) < 0.05


@pytest.mark.parametrize(
    "x, shoulder_y, scale",
    [(0.02, 0.20, 0.7), (0.98, 0.20, 0.7), (0.02, 0.92, 0.7), (0.98, 0.92, 0.7), (0.5, 0.05, 1.5)],
)
def test_autoframer_edge_clamping_never_exceeds_frame_bounds(x, shoulder_y, scale):
    framer = AutoFramer(smoothing=1.0, max_pan_speed=10.0, max_zoom_speed=10.0, deadband=0.0)
    p = person(shoulder_y=shoulder_y, x=x, scale=scale)
    box = framer.update([p], 1.0, src_size=(2028, 1520))
    assert 0.0 <= box.x <= 1.0
    assert 0.0 <= box.y <= 1.0
    assert box.right <= 1.0 + 1e-9
    assert box.bottom <= 1.0 + 1e-9
    assert box.width > 0.0 and box.height > 0.0


def test_autoframer_multi_person_zooms_out_and_frames_everyone():
    framer = AutoFramer()
    solo = person(shoulder_y=0.60, x=0.25, scale=0.8)
    pair = [solo, person(shoulder_y=0.60, x=0.75, scale=0.8)]

    solo_box = framer.target_for([solo], src_size=(640, 480))
    pair_box = framer.target_for(pair, src_size=(640, 480))
    assert solo_box is not None and pair_box is not None
    # Two people spread across the desk require a wider crop (lower zoom) centered between them.
    assert pair_box.zoom < solo_box.zoom
    assert 0.40 <= pair_box.cx <= 0.60
    assert pair_box.x <= 0.25 <= pair_box.right
    assert pair_box.x <= 0.75 <= pair_box.right


def test_autoframer_holds_steady_on_brief_dropout_and_ignores_nonfinite_keypoints():
    framer = AutoFramer(smoothing=0.5, max_pan_speed=5.0)
    t = 0.0
    for _ in range(30):
        stable = framer.update([person(shoulder_y=0.6, x=0.7, scale=0.9)], t)
        t += 0.05

    # No people detected: hold last framing cleanly.
    assert framer.update([], t + 0.05) == stable

    # Empty/missing keypoints list is ignored safely.
    assert framer.update([Person([])], t + 0.08) == stable

    # Single-keypoint partial pose stays clamped and finite.
    partial = Person([(0.5, 0.4, 0.95)])
    partial_box = framer.update([partial], t + 0.09)
    assert 0.0 <= partial_box.x < partial_box.right <= 1.0 + 1e-9
    assert 0.0 <= partial_box.y < partial_box.bottom <= 1.0 + 1e-9

    # Corrupt NaN/Inf keypoints and non-finite timestamps are ignored safely without poisoning state.
    bad = Person([(float("nan"), float("inf"), 0.99)] * 17)
    after_bad = framer.update([bad], t + 0.10)
    assert after_bad == partial_box
    assert math.isfinite(after_bad.cx) and math.isfinite(after_bad.zoom)
    assert framer.update([person()], float("nan")) == after_bad


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_zoom": float("nan")},
        {"max_zoom": float("inf")},
        {"headroom": float("nan")},
        {"deadband": float("inf")},
        {"smoothing": float("nan")},
        {"max_pan_speed": float("nan")},
        {"max_zoom_speed": float("inf")},
        {"min_keypoint_score": True},
        {"min_keypoint_score": 1.5},
        {"output_width": True},
    ],
)
def test_autoframer_rejects_invalid_numeric_args(kwargs):
    with pytest.raises(ValueError):
        AutoFramer(**kwargs)


# --- Privacy slates, crop encoding, and zero-camera-pixel guarantees ---


def test_privacy_slates_render_offline_and_differ_for_away_paused_and_too_dark():
    away_img = render_privacy_slate(1280, 720, "away")
    paused_img = render_privacy_slate(1280, 720, "paused")
    dark_img = render_privacy_slate(1280, 720, "too_dark")
    assert away_img.size == (1280, 720) and away_img.mode == "RGB"
    assert paused_img.size == (1280, 720) and paused_img.mode == "RGB"
    assert dark_img.size == (1280, 720) and dark_img.mode == "RGB"
    assert len({away_img.tobytes(), paused_img.tobytes(), dark_img.tobytes()}) == 3

    away_jpg = encode_mjpeg(away_img)
    assert away_jpg.startswith(b"\xff\xd8") and away_jpg.endswith(b"\xff\xd9")


def test_crop_and_encode_crops_in_memory_without_disk_writes(tmp_path):
    # Left half pure red in BGR (0, 0, 255), right half pure blue in BGR (255, 0, 0).
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:, :320] = (0, 0, 255)
    img[:, 320:] = (255, 0, 0)

    left_crop = CropBox(x=0.0, y=0.1, width=0.4, height=0.3, zoom=2.5)
    mjpeg = crop_and_encode(img, left_crop, (320, 180), input_format="BGR")
    decoded = Image.open(io.BytesIO(mjpeg))
    assert decoded.size == (320, 180)
    r, g, b = decoded.getpixel((160, 90))
    assert r > 200 and b < 40 and g < 40
    assert list(tmp_path.iterdir()) == []


def test_away_and_paused_send_zero_camera_pixels():
    settings = config.WebcamSettings(
        enabled=True, practice_mode=False, width=640, height=360, fps=30,
        blank_when_away=True, blank_when_paused=True,
    )
    writer = FakeUvcWriter()
    ctrl = WebcamController(settings, global_practice_mode=False, writer=writer)

    # Bright unmistakable magenta camera image — must NEVER leak into away/paused output!
    magenta = np.full((480, 640, 3), (255, 0, 255), dtype=np.uint8)

    expected_away = encode_mjpeg(render_privacy_slate(640, 360, "away"))
    expected_paused = encode_mjpeg(render_privacy_slate(640, 360, "paused"))
    expected_dark = encode_mjpeg(render_privacy_slate(640, 360, "too_dark"))

    # Away -> privacy slate byte-for-byte, wants_images is False.
    obs_away = Observation(1.0, State.AWAY)
    assert ctrl.wants_images(obs_away, paused=False) is False
    step_away = ctrl.step(Frame(1.0, [], 100.0, image=magenta), obs_away, [], paused=False)
    assert step_away.mode == "live_slate_away"
    assert step_away.transmitted and step_away.live
    assert writer.frames[-1] == expected_away

    # Paused (even with a person in view and camera pixels present) -> paused slate byte-for-byte.
    obs_seated = Observation(2.0, State.SEATED)
    assert ctrl.wants_images(obs_seated, paused=True) is False
    step_paused = ctrl.step(Frame(2.0, [person()], 100.0, image=magenta), obs_seated, [person()], paused=True)
    assert step_paused.mode == "live_slate_paused"
    assert step_paused.transmitted and step_paused.live
    assert writer.frames[-1] == expected_paused

    # Too dark (even with camera pixels present) -> too_dark slate byte-for-byte.
    obs_dark = Observation(2.5, State.TOO_DARK)
    assert ctrl.wants_images(obs_dark, paused=False) is False
    step_dark = ctrl.step(Frame(2.5, [person()], 1.0, image=magenta), obs_dark, [person()], paused=False)
    assert step_dark.mode == "live_slate_too_dark"
    assert step_dark.transmitted and step_dark.live
    assert writer.frames[-1] == expected_dark

    # Unpaused & present -> live cropped video differs from privacy slates.
    assert ctrl.wants_images(obs_seated, paused=False) is True
    step_live = ctrl.step(Frame(3.0, [person()], 100.0, image=magenta), obs_seated, [person()], paused=False)
    assert step_live.mode == "live_video"
    assert step_live.transmitted and step_live.live
    assert writer.frames[-1] not in (expected_away, expected_paused, expected_dark)

    # Empty image shape does not crash crop sizing; too_dark still blanks even if blank_when_away=False.
    empty = np.zeros((0, 0, 3), dtype=np.uint8)
    s_no_away_blank = config.WebcamSettings(
        enabled=True, practice_mode=False, width=640, height=360, fps=30,
        blank_when_away=False, blank_when_paused=False,
    )
    writer2 = FakeUvcWriter()
    ctrl2 = WebcamController(s_no_away_blank, global_practice_mode=False, writer=writer2)
    step_dark2 = ctrl2.step(Frame(1.0, [], 0.5, image=empty), Observation(1.0, State.TOO_DARK), [], paused=False)
    assert step_dark2.mode == "live_slate_too_dark"
    assert writer2.frames[-1] == expected_dark


# --- Safe device writer, practice mode, live mode, and DeskPresence integration ---


def test_uvc_device_writer_refuses_regular_files_on_disk(tmp_path):
    disk_file = tmp_path / "not-a-device.mjpg"
    disk_file.write_bytes(b"")
    writer = UvcDeviceWriter(str(disk_file), 1280, 720)
    with pytest.raises(OSError, match="character device"):
        writer.open()
    assert not writer.is_open
    assert disk_file.read_bytes() == b""

    missing = tmp_path / "does-not-exist.mjpg"
    with pytest.raises(OSError):
        UvcDeviceWriter(str(missing), 1280, 720).open()
    assert not missing.exists()


def test_practice_mode_computes_crops_logs_events_and_never_opens_device(tmp_path):
    events = EventLog(str(tmp_path / "events.jsonl"))
    writer = FakeUvcWriter()
    settings = config.WebcamSettings(enabled=True, practice_mode=True)
    ctrl = WebcamController(settings, global_practice_mode=False, writer=writer)

    obs_seated = Observation(1.0, State.SEATED)
    assert ctrl.wants_images(obs_seated, paused=False) is False
    step1 = ctrl.step(Frame(1.0, [person()], 100.0), obs_seated, [person()], paused=False, events=events)
    assert step1.mode == "practice_video"
    assert not step1.transmitted and not step1.live and not ctrl.is_live
    assert writer.opens == 0 and writer.frames == []

    # Second steady frame before PRACTICE_LOG_SECONDS does not spam events.jsonl.
    ctrl.step(Frame(2.0, [person()], 100.0), Observation(2.0, State.SEATED), [person()], paused=False, events=events)
    # Transition to away logs immediately.
    step_away = ctrl.step(Frame(3.0, [], 100.0), Observation(3.0, State.AWAY), [], paused=False, events=events)
    assert step_away.mode == "practice_slate_away"
    # Periodic log after PRACTICE_LOG_SECONDS.
    ctrl.step(
        Frame(3.0 + PRACTICE_LOG_SECONDS + 1.0, [], 100.0),
        Observation(3.0 + PRACTICE_LOG_SECONDS + 1.0, State.AWAY),
        [],
        paused=False,
        events=events,
    )

    records = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text().splitlines()]
    webcam_records = [r for r in records if r["event"] == "would_stream_webcam"]
    assert len(webcam_records) == 3
    assert [r["mode"] for r in webcam_records] == ["practice_video", "practice_slate_away", "practice_slate_away"]
    assert all(len(r["crop"]) == 4 and r["zoom"] >= 1.0 for r in webcam_records)
    assert writer.opens == 0


def test_live_mode_handles_missing_device_and_write_error_with_retry():
    settings = config.WebcamSettings(enabled=True, practice_mode=False, width=320, height=180, fps=10)
    writer = FakeUvcWriter(fail_open=True)
    ctrl = WebcamController(settings, global_practice_mode=False, writer=writer)
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    obs = Observation(1.0, State.SEATED)

    # First attempt fails cleanly, sets retry backoff and live=False.
    s1 = ctrl.step(Frame(1.0, [person()], 100.0, image=img), obs, [person()], paused=False)
    assert s1.mode == "device_unavailable" and not s1.live and not ctrl.is_live
    assert writer.opens == 1

    # Before retry timeout, does not hammer open().
    ctrl.step(Frame(5.0, [person()], 100.0, image=img), Observation(5.0, State.SEATED), [person()], paused=False)
    assert writer.opens == 1

    # Device comes back after retry interval -> opens and goes live!
    writer.fail_open = False
    t_ok = 1.0 + DEVICE_RETRY_SECONDS + 0.5
    s2 = ctrl.step(Frame(t_ok, [person()], 100.0, image=img), Observation(t_ok, State.SEATED), [person()], paused=False)
    assert s2.mode == "live_video" and s2.transmitted and s2.live and ctrl.is_live

    # Rate limit at 10 fps: frame 0.02s later is not transmitted, but stream stays live.
    s3 = ctrl.step(
        Frame(t_ok + 0.02, [person()], 100.0, image=img),
        Observation(t_ok + 0.02, State.SEATED),
        [person()],
        paused=False,
    )
    assert not s3.transmitted and s3.live

    # Write failure closes cleanly and drops ON AIR indicator.
    writer.fail_write = True
    s4 = ctrl.step(
        Frame(t_ok + 0.2, [person()], 100.0, image=img),
        Observation(t_ok + 0.2, State.SEATED),
        [person()],
        paused=False,
    )
    assert s4.mode == "device_unavailable" and not s4.live and not ctrl.is_live and not writer.is_open


def test_app_integration_drives_on_air_respects_global_practice_and_closes_cleanly(tmp_path):
    # 1. Global practice_mode=True keeps webcam in practice mode even if webcam.practice_mode=False.
    s_prac = config.Settings(
        practice_mode=True,
        event_log=str(tmp_path / "prac.jsonl"),
        webcam=config.WebcamSettings(enabled=True, practice_mode=False),
    )
    built = webcam.build(s_prac.webcam, global_practice_mode=s_prac.practice_mode)
    assert built is not None and built.practice_mode is True
    assert webcam.build(config.WebcamSettings(enabled=False), global_practice_mode=False) is None

    # 2. Live mode in DeskPresence drives Snapshot.webcam_live=True and closes writer on run() exit.
    s_live, engine, fp = desk(
        tmp_path,
        practice_mode=False,
        unlock=config.UnlockSettings(mode="on"),
        webcam=config.WebcamSettings(enabled=True, practice_mode=False, width=320, height=180, fps=30),
    )
    writer = FakeUvcWriter()
    ctrl = WebcamController(s_live.webcam, global_practice_mode=s_live.practice_mode, writer=writer)
    pc = LivePC("2468")
    screen = RecordingDisplay()
    app = DeskPresence(
        s_live, pc, pc, EventLog(s_live.event_log), clock=lambda: 10.0,
        face_engine=engine, faceprint=fp, sleep=lambda _: None,
        display=screen, webcam=ctrl,
    )
    img = np.full((480, 640, 3), 80, dtype=np.uint8)
    app.run([
        Frame(1.0, [person()], 100.0, image=img),
        Frame(1.1, [person()], 100.0, image=img),
    ])
    assert writer.opens == 1
    assert writer.closes == 1
    assert not writer.is_open and not ctrl.is_live
    assert len(writer.frames) >= 1
    assert any(snap.webcam_live for snap in screen.snapshots)
    assert "2468" not in repr(screen.snapshots)


# --- Mandatory ON AIR OLED indicator tests (both status and eyes styles) ---


def test_oled_status_screen_always_shows_on_air_badge_when_live():
    samples = [
        Snapshot(webcam_live=True),
        Snapshot(phase="camera_error", webcam_live=True),
        Snapshot(phase="watching", frame_time=0, state=State.SEATED, webcam_live=True),  # stale
        Snapshot(phase="watching", frame_time=10, state=State.SEATED, people=1, upper_points=7, lux=100,
                 pc_status="UNLOCKED", practice=False, webcam_live=True),
        Snapshot(phase="watching", frame_time=10, state=State.AWAY, people=0, upper_points=0, lux=100,
                 pc_status="UNLOCKED", practice=False, webcam_live=True),
        Snapshot(phase="watching", frame_time=10, state=State.SEATED, people=1, upper_points=7, lux=100,
                 pause_until=100, practice=False, webcam_live=True),
        Snapshot(phase="watching", frame_time=10, state=State.SEATED, people=2, upper_points=7, lux=100,
                 second_person=True, practice=False, webcam_live=True),
    ]
    for snap in samples:
        assert lines(snap, 16)[0].startswith("ON AIR")
        view = layout(snap, 16)
        assert view.on_air is True
        assert view.mode == "ON AIR"
        # Header badge (x=2..49) must never collide with right-aligned PC status.
        assert 50 < 124 - display.text_width(view.pc)
        img_live = render(snap, 16)
        img_off = render(replace(snap, webcam_live=False), 16)
        assert img_live.size == (128, 64) and img_live.mode == "1"
        assert img_live.tobytes() != img_off.tobytes()
        # Top-left corner of the solid inverted ON AIR pill is lit; left 2px inset stays clean.
        assert img_live.getpixel((2, 0)) == 1
        assert img_live.getpixel((49, 10)) == 1
        assert img_live.crop((0, 0, 2, 64)).getbbox() is None
        assert img_live.crop((0, 63, 128, 64)).getbbox() is None


def test_oled_eyes_style_always_shows_on_air_alert_bar_when_live():
    base = Snapshot(
        phase="watching", frame_time=10, state=State.SEATED, people=1,
        upper_points=7, lux=100, pc_status="UNLOCKED", look_x=0.5,
        practice=False, face="FACE READY",
    )
    variants = [
        base,
        replace(base, pause_until=10 + 5 * 60),
        replace(base, second_person=True),
        replace(base, state=State.AWAY, look_x=None),
        replace(base, state=State.AWAY, lock_seconds=2.5),
    ]
    for snap in variants:
        off_look = eyes.choose(snap, 10.0)
        on_look = eyes.choose(replace(snap, webcam_live=True), 10.0)
        assert on_look.alert is True
        assert on_look.caption.startswith("ON AIR")
        assert display.text_width(on_look.caption) <= 120
        assert off_look.caption != on_look.caption

    # Render through Display.picture() in default "eyes" style.
    device = FakeBackend(None)
    d = Display(config.DisplaySettings(style="eyes"), practice=False, backend=lambda s: device)
    img_off = d.picture(base, 10.0)
    img_on = d.picture(replace(base, webcam_live=True), 10.0)
    assert img_on.tobytes() != img_off.tobytes()
    # Bottom full-width inverted alert bar (y=53..63) is lit on the edges when ON AIR.
    assert img_on.getpixel((0, 53)) == 1 and img_on.getpixel((127, 63)) == 1
    assert img_off.getpixel((0, 53)) == 0


# --- Config defaults, backwards compatibility, and validation ---


def test_webcam_config_defaults_example_and_backwards_compatibility(tmp_path):
    defaults = config.Settings().webcam
    assert defaults.enabled is False
    assert defaults.practice_mode is True
    assert defaults.device == "/dev/video2"
    assert (defaults.width, defaults.height, defaults.fps) == (1280, 720, 30)
    assert (defaults.min_zoom, defaults.max_zoom) == (1.0, 2.2)
    assert defaults.headroom == 0.25
    assert defaults.deadband == 0.04
    assert defaults.smoothing == 0.15
    assert defaults.blank_when_away is True
    assert defaults.blank_when_paused is True

    # Example config loads cleanly and keeps strict opt-in + practice defaults.
    example = config.load(PI_DIR / "config.example.toml")
    assert example.webcam == defaults

    # Older config without [webcam] still loads with safe defaults.
    old = tmp_path / "old.toml"
    old.write_text("practice_mode = true\n[presence]\naway_seconds = 6.0\n", encoding="utf-8")
    loaded = config.load(old)
    assert loaded.webcam == defaults


@pytest.mark.parametrize(
    "snippet",
    [
        "enabled = 1",
        "practice_mode = 'yes'",
        "device = ''",
        "device = '   '",
        "width = 1281",
        "width = 100",
        "width = true",
        "height = 721",
        "height = 50",
        "fps = 0",
        "fps = 120",
        "fps = true",
        "min_zoom = 0.5",
        "min_zoom = nan",
        "min_zoom = inf",
        "min_zoom = true",
        "max_zoom = 0.9",
        "min_zoom = 2.0\nmax_zoom = 1.5",
        "max_zoom = 10.0",
        "max_zoom = -inf",
        "headroom = -0.1",
        "headroom = 0.5",
        "headroom = nan",
        "deadband = -0.01",
        "deadband = 0.6",
        "deadband = inf",
        "smoothing = 0.0",
        "smoothing = 1.5",
        "smoothing = nan",
        "smoothing = false",
        "max_pan_speed = 0.0",
        "max_pan_speed = nan",
        "max_zoom_speed = -1.0",
        "max_zoom_speed = inf",
        "unknown_option = 1",
    ],
)
def test_webcam_config_validation_rejects_bad_values(tmp_path, snippet):
    cfg = tmp_path / "bad.toml"
    cfg.write_text("[webcam]\n" + snippet + "\n", encoding="utf-8")
    with pytest.raises(ValueError):
        config.load(cfg)


# --- CLI webcam-test dry-run ---


def test_webcam_test_cli_dry_run_needs_no_hardware(monkeypatch, capsys):
    from desk_presence import __main__ as cli

    monkeypatch.setattr(sys, "argv", ["desk_presence", "webcam-test"])

    def forbidden(*args, **kwargs):
        pytest.fail("dry-run webcam-test should not start camera or OLED")

    monkeypatch.setattr(cli, "run_camera", forbidden)
    monkeypatch.setattr(display, "Display", forbidden)
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "practice_mode=True" in out
    assert "practice_video" in out
    assert "practice_slate_away" in out
    assert "practice_slate_paused" in out
    assert "practice_slate_too_dark" in out
    assert "on_air=False" in out


def test_webcam_test_cli_camera_flag_stays_dry_run(monkeypatch, capsys):
    from desk_presence import __main__ as cli

    screen = RecordingDisplay()
    screen.start = lambda: screen
    screen.close = lambda clear=True: None
    monkeypatch.setattr(display, "Display", lambda *args: screen)
    monkeypatch.setattr(sys, "argv", ["desk_presence", "webcam-test", "--camera"])
    monkeypatch.setattr(cli.signal, "signal", lambda sig, fn: None)

    camera_module = types.ModuleType("desk_presence.camera")

    class FakeCam:
        def __init__(self, model, rotate=0, low_light_isp=True, low_light_ev_boost=0.75):
            pass

        def frames(self):
            yield frame(1.0, [person()])
            yield frame(2.0, [])

    camera_module.PoseCamera = FakeCam
    monkeypatch.setitem(sys.modules, "desk_presence.camera", camera_module)
    cli.main()
    out = capsys.readouterr().out
    assert "practice_video" in out
    assert all(not snap.webcam_live for snap in screen.snapshots)


# --- Privacy & Python 3.11 syntax static audits ---


def test_webcam_module_privacy_and_python311_syntax():
    checked_files = [
        PI_DIR / "desk_presence" / "webcam.py",
        PI_DIR / "desk_presence" / "display.py",
        PI_DIR / "desk_presence" / "eyes.py",
        PI_DIR / "desk_presence" / "app.py",
        PI_DIR / "desk_presence" / "config.py",
        PI_DIR / "desk_presence" / "__main__.py",
    ]
    for path in checked_files:
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 11))

    # webcam.py must never import networking or subprocess modules.
    tree = ast.parse((PI_DIR / "desk_presence" / "webcam.py").read_text(encoding="utf-8"))
    forbidden_imports = {"socket", "urllib", "http", "requests", "subprocess", "ftplib", "smtplib"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden_imports
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in forbidden_imports

    # Importing webcam must not eagerly pull in Pillow or luma.
    res = subprocess.run(
        [sys.executable, "-S", "-c", "import desk_presence.webcam, sys; "
         "assert 'PIL' not in sys.modules; assert 'luma' not in sys.modules"],
        cwd=PI_DIR, capture_output=True, text=True,
    )
    assert res.returncode == 0, res.stderr


# --- pi/setup/usb-gadget-webcam.sh LF, mode, bash -n, configfs PAGE_SIZE, and dry-run tests ---


def _git_blob_bytes(rel_posix: str) -> bytes | None:
    """Read raw blob bytes directly from git index/HEAD (immune to Windows core.autocrlf)."""
    for spec in (f":{rel_posix}", f"HEAD:{rel_posix}"):
        try:
            res = subprocess.run(
                ["git", "cat-file", "-p", spec],
                cwd=REPO_ROOT, capture_output=True, timeout=5,
            )
        except OSError:
            return None
        if res.returncode == 0:
            return res.stdout
    return None


def _script_for_bash(tmp_path: Path) -> Path:
    """Provide an LF copy for Git Bash on Windows when core.autocrlf checked out CRLF."""
    raw = UVC_SCRIPT.read_bytes()
    if b"\r" not in raw:
        return UVC_SCRIPT
    lf_copy = tmp_path / "usb-gadget-webcam.sh"
    lf_copy.write_bytes(raw.replace(b"\r\n", b"\n"))
    return lf_copy


def _run_uvc_script(tmp_path: Path, *args: str, controller: bool = True, **extra_env: str):
    udc = tmp_path / "udc"
    udc.mkdir(exist_ok=True)
    if controller:
        (udc / "fe980000.usb").mkdir(exist_ok=True)
    env = dict(
        os.environ,
        DESK_CONFIGFS=(tmp_path / "config").as_posix(),
        DESK_UDC_CLASS=udc.as_posix(),
        DESK_UDC_WAIT="1",
    )
    env.update(extra_env)
    script = _script_for_bash(tmp_path)
    return subprocess.run([BASH, str(script), *args], env=env, capture_output=True, text=True)


def test_uvc_script_pure_lf_executable_mode_and_no_configfs_s_trap():
    assert UVC_SCRIPT.exists()

    # Windows core.autocrlf=true-safe LF check: inspect git blob when tracked, else working tree.
    blob = _git_blob_bytes("pi/setup/usb-gadget-webcam.sh")
    checked = blob if blob is not None else UVC_SCRIPT.read_bytes()
    assert checked.count(b"\r") == 0, "usb-gadget-webcam.sh must use pure LF line endings"
    if os.name != "nt":
        assert UVC_SCRIPT.read_bytes().count(b"\r") == 0
        assert UVC_SCRIPT.stat().st_mode & stat.S_IXUSR

    # When tracked by git, verify mode 100755 directly in git index.
    stage = subprocess.run(
        ["git", "ls-files", "--stage", "pi/setup/usb-gadget-webcam.sh"],
        cwd=REPO_ROOT, capture_output=True, text=True,
    )
    if stage.returncode == 0 and stage.stdout.strip():
        assert stage.stdout.strip().startswith("100755 "), f"Expected mode 100755, got: {stage.stdout}"

    # Must avoid Linux configfs `[ -s ]` / `test -s` PAGE_SIZE trap in executable code.
    code_lines = [
        line for line in checked.decode("utf-8").splitlines()
        if not line.lstrip().startswith("#")
    ]
    code_text = "\n".join(code_lines)
    assert not re.search(r"(\[|\btest)\s+-s\b", code_text), "Avoid `[ -s ]` on Linux configfs files"
    assert "wc -c" in code_text


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_uvc_script_bash_syntax_clean(tmp_path):
    script = _script_for_bash(tmp_path)
    res = subprocess.run([BASH, "-n", str(script)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_uvc_script_enable_status_disable_and_page_size_udc(tmp_path):
    gadget = tmp_path / "config" / "usb_gadget" / "deskpresence"

    # Initial status reports disabled.
    st0 = _run_uvc_script(tmp_path, "status")
    assert st0.returncode == 0, st0.stderr
    assert "uvc: disabled" in st0.stdout

    # Pre-seed existing keyboard + serial gadget with a PAGE_SIZE (4096-byte whitespace)
    # empty UDC file to verify we never fall into Linux configfs `[ -s ]` trap.
    (gadget / "functions" / "hid.usb0").mkdir(parents=True)
    (gadget / "functions" / "acm.usb0").mkdir(parents=True)
    (gadget / "configs" / "c.1" / "hid.usb0").mkdir(parents=True)
    (gadget / "configs" / "c.1" / "acm.usb0").mkdir(parents=True)
    (gadget / "UDC").write_bytes(b"\n" * 4096)

    st_page = _run_uvc_script(tmp_path, "status")
    assert st_page.returncode == 0
    assert "udc: unbound" in st_page.stdout

    # Enable UVC webcam profile.
    en = _run_uvc_script(tmp_path, "enable")
    assert en.returncode == 0, en.stderr
    assert (gadget / "UDC").read_text().strip() == "fe980000.usb"
    uvc = gadget / "functions" / "uvc.usb0"
    assert (uvc / "streaming_maxpacket").read_text().strip() == "1024"
    assert (uvc / "streaming/mjpeg/m/720p/wWidth").read_text().strip() == "1280"
    assert (uvc / "streaming/mjpeg/m/720p/wHeight").read_text().strip() == "720"
    assert (uvc / "streaming/mjpeg/m/720p/dwFrameInterval").read_text().strip() == "333333"
    assert (uvc / "streaming/mjpeg/m/360p/wWidth").read_text().strip() == "640"
    assert (uvc / "streaming/mjpeg/m/360p/wHeight").read_text().strip() == "360"
    assert (gadget / "configs/c.1/uvc.usb0").exists() or (gadget / "configs/c.1/uvc.usb0").is_symlink()

    # Status reports enabled + bound UDC + maxpacket.
    st1 = _run_uvc_script(tmp_path, "status")
    assert st1.returncode == 0
    assert "uvc: enabled" in st1.stdout
    assert "udc: fe980000.usb" in st1.stdout
    assert "maxpacket: 1024" in st1.stdout

    # Idempotent re-run leaves working link alone.
    en2 = _run_uvc_script(tmp_path, "enable")
    assert en2.returncode == 0
    assert "already enabled and connected" in en2.stdout

    # Disable removes UVC while preserving & re-binding existing HID + ACM functions.
    dis = _run_uvc_script(tmp_path, "disable")
    assert dis.returncode == 0, dis.stderr
    assert not (gadget / "configs/c.1/uvc.usb0").exists()
    assert not (gadget / "configs/c.1/uvc.usb0").is_symlink()
    assert (gadget / "configs/c.1/hid.usb0").exists()
    assert (gadget / "configs/c.1/acm.usb0").exists()
    assert (gadget / "UDC").read_text().strip() == "fe980000.usb"

    st2 = _run_uvc_script(tmp_path, "status")
    assert "uvc: disabled" in st2.stdout


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_uvc_script_error_handling(tmp_path):
    no_udc = _run_uvc_script(tmp_path, "enable", controller=False)
    assert no_udc.returncode != 0
    assert "dwc2" in no_udc.stderr

    bad_cmd = _run_uvc_script(tmp_path, "bogus")
    assert bad_cmd.returncode != 0
    assert "Usage:" in bad_cmd.stderr

    bad_pkt = _run_uvc_script(tmp_path, "enable", DESK_UVC_MAXPACKET="notanumber")
    assert bad_pkt.returncode != 0
    assert "DESK_UVC_MAXPACKET" in bad_pkt.stderr
