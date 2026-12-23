"""Desk object detection: worker IPC, NanoDet decoding, phone-unlock guard, drink reminder."""

from __future__ import annotations

import concurrent.futures
import io
import json
import math
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import numpy as np
import pytest

from desk_presence import config, object_worker, objects, protocol
from desk_presence.__main__ import format_object_status
from desk_presence.app import DeskPresence
from desk_presence.config import ObjectSettings, Settings, UnlockSettings
from desk_presence.events import EventLog
from desk_presence.faces import FaceCheck, Faceprint
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.objects import (
    COCO_TARGETS,
    DeskObjectMonitor,
    DetectedObject,
    ObjectStats,
    ObjectTracker,
)
from desk_presence.presence import Observation, State
from fake_faces import IMAGE, YOU, FakeEngine
from helpers import frame, person
from test_unlock import LivePC

SETUP = Path(__file__).resolve().parents[1] / "setup"
GET_OBJECTS_SH = SETUP / "get-objects.sh"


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


def det(label="cell phone", score=0.85, x1=0.3, y1=0.2, x2=0.5, y2=0.6) -> DetectedObject:
    return DetectedObject(label=label, score=score, x1=x1, y1=y1, x2=x2, y2=y2)


def events_in(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# --- Wire protocol & serialization ---


def test_frame_pipe_roundtrip_including_rotated_and_grayscale():
    buf = io.BytesIO()
    bgr = np.arange(8 * 10 * 3, dtype=np.uint8).reshape(8, 10, 3)
    rotated = bgr[::-1, ::-1]  # negative-stride view, as camera_rotate=180 produces
    gray = np.arange(6 * 8, dtype=np.uint8).reshape(6, 8)
    bgra = np.arange(4 * 5 * 4, dtype=np.uint8).reshape(4, 5, 4)

    objects.write_frame(buf, rotated, 1001)
    objects.write_frame(buf, gray, 1002)
    objects.write_frame(buf, bgra, 1003)
    buf.seek(0)

    img1, t1 = objects.read_frame(buf)
    img2, t2 = objects.read_frame(buf)
    img3, t3 = objects.read_frame(buf)
    assert t1 == 1001 and np.array_equal(img1, rotated)
    assert t2 == 1002 and np.array_equal(img2, gray)
    assert t3 == 1003 and np.array_equal(img3, bgra)
    assert objects.read_frame(buf) is None


def test_frame_pipe_rejects_corrupt_headers():
    bad_magic = io.BytesIO(objects.HEADER.pack(b"XX", 4, 4, 3, 1))
    with pytest.raises(ValueError, match="lost track"):
        objects.read_frame(bad_magic)

    zero_dim = io.BytesIO(objects.HEADER.pack(objects.MAGIC, 0, 4, 3, 1))
    with pytest.raises(ValueError, match="invalid frame header"):
        objects.read_frame(zero_dim)

    bad_ch = io.BytesIO(objects.HEADER.pack(objects.MAGIC, 4, 4, 5, 1))
    with pytest.raises(ValueError, match="invalid frame header"):
        objects.read_frame(bad_ch)

    huge = io.BytesIO(objects.HEADER.pack(objects.MAGIC, 5000, 5000, 3, 1))
    with pytest.raises(ValueError, match="invalid frame header"):
        objects.read_frame(huge)


def test_encode_and_decode_objects_validation():
    items = [det("cell phone", 0.91, 0.1, 0.2, 0.4, 0.7), det("cup", 0.62, 0.6, 0.5, 0.8, 0.9)]
    line = objects.encode_objects(250, items, inference_ms=42.345)
    decoded = objects.decode_objects(line)
    assert decoded is not None
    millis, got, ms = decoded
    assert millis == 250
    assert math.isclose(ms, 42.35, abs_tol=0.01)
    assert got == items

    # Control and malformed lines return None.
    assert objects.decode_objects('{"ready": true}') is None
    assert objects.decode_objects('{"error": "boom"}') is None
    assert objects.decode_objects("not json") is None
    assert objects.decode_objects('{"t": true, "objects": []}') is None
    assert objects.decode_objects('{"t": 1, "ms": -5, "objects": []}') is None
    assert objects.decode_objects('{"t": 1, "ms": true, "objects": []}') is None
    assert objects.decode_objects('{"t": 1, "objects": "bad"}') is None

    # Unknown labels, bool scores, degenerate boxes are skipped; out-of-range boxes clamp.
    mixed = json.dumps({
        "t": 10,
        "objects": [
            {"label": "toaster", "score": 0.9, "box": [0.1, 0.1, 0.5, 0.5]},
            {"label": "cup", "score": True, "box": [0.1, 0.1, 0.5, 0.5]},
            {"label": "cup", "score": 0.8, "box": [0.5, 0.5, 0.2, 0.8]},
            {"label": "book", "score": 0.75, "box": [-0.2, 0.1, 1.3, 0.9]},
        ],
    })
    res = objects.decode_objects(mixed)
    assert res == (10, [DetectedObject("book", 0.75, 0.0, 0.1, 1.0, 0.9)], None)


# --- NanoDet pure-NumPy pre/post-processing ---


def test_letterbox_and_unletterbox_across_aspect_ratios():
    # Landscape 480x640 -> new_w=416, new_h=312, top=52, left=0
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:, :, 0] = 10  # B
    img[:, :, 1] = 20  # G
    img[:, :, 2] = 30  # R
    canvas, scale = object_worker.letterbox(img)
    assert canvas.shape == (416, 416, 3)
    assert scale == (52, 0, 312, 416)
    # Center pixel has BGR->RGB swapped (R=30, G=20, B=10), top border is padded 0.
    assert tuple(canvas[200, 200]) == (30, 20, 10)
    assert tuple(canvas[10, 200]) == (0, 0, 0)

    # Round-trip a box covering the full active image area.
    assert object_worker.unletterbox_box(0, 52, 416, 364, scale) == (0.0, 0.0, 1.0, 1.0)
    mid = object_worker.unletterbox_box(104, 52 + 78, 312, 52 + 234, scale)
    assert mid == pytest.approx((0.25, 0.25, 0.75, 0.75))

    # Portrait 640x480 -> new_h=416, new_w=312, top=0, left=52
    _, pscale = object_worker.letterbox(np.zeros((640, 480, 3), dtype=np.uint8))
    assert pscale == (0, 52, 416, 312)
    assert object_worker.unletterbox_box(52, 0, 364, 416, pscale) == (0.0, 0.0, 1.0, 1.0)

    # Upside-down rotated view and grayscale work cleanly.
    rot_canvas, _ = object_worker.letterbox(img[::-1, ::-1])
    assert tuple(rot_canvas[200, 200]) == (30, 20, 10)
    gray_canvas, _ = object_worker.letterbox(np.full((416, 416), 77, dtype=np.uint8))
    assert tuple(gray_canvas[100, 100]) == (77, 77, 77)

    # Blob shape and dtype.
    blob = object_worker.make_blob(canvas)
    assert blob.shape == (1, 3, 416, 416) and blob.dtype == np.float32

    # Invalid / degenerate boxes guarded.
    assert object_worker.unletterbox_box(10, 10, 10, 20, scale) is None
    assert object_worker.unletterbox_box(float("nan"), 10, 50, 50, scale) is None
    assert object_worker.unletterbox_box(0, 0, 50, 50, (0, 0, 0, 416)) is None
    with pytest.raises(ValueError):
        object_worker.letterbox_params(0, 640)


def test_nms_boxes_suppresses_duplicates_and_keeps_disjoint():
    boxes = np.array(
        [
            [10.0, 10.0, 100.0, 100.0],
            [12.0, 12.0, 98.0, 98.0],  # heavy overlap with 0
            [200.0, 200.0, 280.0, 280.0],  # disjoint
            [0.0, 0.0, 0.0, 0.0],  # zero-area guard
        ],
        dtype=np.float32,
    )
    scores = np.array([0.9, 0.8, 0.7, 0.6], dtype=np.float32)
    assert object_worker.nms_boxes(boxes, scores, 0.5) == [0, 2, 3]
    assert object_worker.nms_boxes(np.zeros((0, 4)), np.zeros((0,)), 0.5) == []


def _make_nanodet_outputs(placements: list[tuple[int, int, int, float, tuple[int, int, int, int]]]):
    """Build synthetic NanoDet 6-tensor outputs matching object_detection_nanodet_2022nov.onnx.

    Each placement is (stride, grid_x, grid_y, class_id_score_pair...) ->
    (stride, gx, gy, class_id, score, (l_bin, t_bin, r_bin, b_bin)).
    """
    cls_by_s = {}
    reg_by_s = {}
    for s in object_worker.STRIDES:
        feat = object_worker.INPUT_SIZE // s
        n = feat * feat
        cls_by_s[s] = np.zeros((1, n, object_worker.NUM_CLASSES), dtype=np.float32)
        reg_by_s[s] = np.zeros((1, n, object_worker.REG_CHANNELS), dtype=np.float32)

    for s, gx, gy, cid, score, bins in placements:
        feat = object_worker.INPUT_SIZE // s
        idx = gy * feat + gx
        cls_by_s[s][0, idx, cid] = score
        # Sharp one-hot logits so DFL expectation lands almost exactly on `bins`.
        logits = np.full((4, object_worker.REG_MAX + 1), -20.0, dtype=np.float32)
        for side, b in enumerate(bins):
            logits[side, b] = 20.0
        reg_by_s[s][0, idx] = logits.reshape(-1)

    return [
        cls_by_s[8], cls_by_s[16], cls_by_s[32],
        reg_by_s[8], reg_by_s[16], reg_by_s[32],
    ]


def test_decode_nanodet_handles_target_classes_and_output_order_variations():
    # Stride 16: feat=26; anchor (gx=13, gy=13) -> cx=13*16+7.5=215.5, cy=215.5.
    # Bins (2, 3, 2, 3) -> dist = (32, 48, 32, 48) -> box [183.5, 167.5, 247.5, 263.5].
    placements = [
        (16, 13, 13, 67, 0.88, (2, 3, 2, 3)),  # cell phone
        (16, 13, 12, 67, 0.70, (2, 3, 2, 3)),  # overlapping duplicate cell phone (NMS'd)
        (16, 12, 13, 41, 0.72, (2, 2, 2, 2)),  # overlapping cup (different class: kept!)
        (32, 3, 4, 39, 0.65, (1, 2, 1, 2)),    # bottle
        (8, 10, 10, 73, 0.55, (3, 2, 3, 2)),   # book
        (16, 5, 5, 0, 0.99, (2, 2, 2, 2)),     # person: ignored!
        (16, 6, 6, 41, 0.20, (2, 2, 2, 2)),    # cup below threshold: ignored!
    ]
    outputs = _make_nanodet_outputs(placements)
    scale = (0, 0, 416, 416)
    dets = object_worker.decode_nanodet(outputs, scale)
    labels = [d.label for d in dets]
    assert labels == ["cell phone", "cup", "bottle", "book"]
    phone = dets[0]
    assert phone.score == pytest.approx(0.88, abs=1e-3)
    assert phone.x1 == pytest.approx(183.5 / 416.0, abs=1e-3)
    assert phone.y1 == pytest.approx(167.5 / 416.0, abs=1e-3)
    assert phone.x2 == pytest.approx(247.5 / 416.0, abs=1e-3)
    assert phone.y2 == pytest.approx(263.5 / 416.0, abs=1e-3)

    # Interleaved/shuffled OpenCV 4.6 vs 4.8+ output order must decode identically.
    interleaved = [outputs[5], outputs[2], outputs[0], outputs[3], outputs[4], outputs[1]]
    assert object_worker.decode_nanodet(interleaved, scale) == dets

    # Combined (1, N, 112) outputs also decode identically.
    combined = [np.concatenate([outputs[i], outputs[i + 3]], axis=2) for i in range(3)]
    assert object_worker.decode_nanodet(combined, scale) == dets

    # Unexpected tensor shapes fail cleanly.
    with pytest.raises(ValueError, match="unexpected output"):
        object_worker.decode_nanodet([np.zeros((1, 10, 5), dtype=np.float32)], scale)


# --- Worker subprocess isolation & ObjectTracker ---


def test_object_worker_isolates_stdout_from_library_chatter(tmp_path):
    fake_model = tmp_path / "nanodet.onnx"
    fake_model.write_bytes(b"fake-onnx")
    fake_cv2 = tmp_path / "cv2.py"
    fake_cv2.write_text(
        textwrap.dedent("""
            import os
            import numpy as np

            __version__ = "4.6.0"
            INTER_AREA = 3
            INTER_LINEAR = 1

            print("cv2 import stdout noise", end="", flush=True)
            os.write(1, b"raw fd1 import noise\\n")

            def setNumThreads(_n):
                os.write(1, b"raw threads noise\\n")

            def setUseOptimized(_flag):
                pass

            def resize(img, dsize, interpolation=None):
                new_w, new_h = dsize
                h, w = img.shape[:2]
                ys = np.minimum((np.arange(new_h) * h) // new_h, h - 1)
                xs = np.minimum((np.arange(new_w) * w) // new_w, w - 1)
                return img[np.ix_(ys, xs)]

            class _Net:
                def __init__(self):
                    self.blob = None

                def setPreferableBackend(self, _b): pass
                def setPreferableTarget(self, _t): pass
                def getUnconnectedOutLayersNames(self):
                    return ["792", "795", "814", "817", "836", "839"]

                def setInput(self, blob):
                    self.blob = blob

                def forward(self, _names):
                    print("forward stdout noise", end="", flush=True)
                    os.write(1, b"raw forward noise\\n")
                    c8 = np.zeros((1, 2704, 80), dtype=np.float32)
                    r8 = np.zeros((1, 2704, 32), dtype=np.float32)
                    c16 = np.zeros((1, 676, 80), dtype=np.float32)
                    r16 = np.zeros((1, 676, 32), dtype=np.float32)
                    c32 = np.zeros((1, 169, 80), dtype=np.float32)
                    r32 = np.zeros((1, 169, 32), dtype=np.float32)
                    # Signal cell phone when input isn't the blank startup frame.
                    if self.blob is not None and float(np.max(self.blob)) > 0.0:
                        c16[0, 13 * 26 + 13, 67] = 0.87
                        logits = np.full((4, 8), -20.0, dtype=np.float32)
                        logits[:, 3] = 20.0
                        r16[0, 13 * 26 + 13] = logits.reshape(-1)
                    return [c8, r8, c16, r16, c32, r32]

            class dnn:
                DNN_BACKEND_OPENCV = 3
                DNN_TARGET_CPU = 0

                @staticmethod
                def readNetFromONNX(_path):
                    os.write(1, b"raw load noise\\n")
                    return _Net()
        """),
        encoding="utf-8",
    )
    package_parent = str(Path(__file__).resolve().parents[1])
    env = dict(os.environ, PYTHONPATH=str(tmp_path) + os.pathsep + package_parent)
    proc = subprocess.Popen(
        [sys.executable, "-m", "desk_presence.object_worker", str(fake_model), "--threads", "2"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    try:
        buf = io.BytesIO()
        picture = np.full((480, 640, 3), 220, dtype=np.uint8)
        objects.write_frame(buf, picture, 500)
        out, err = proc.communicate(input=buf.getvalue(), timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()

    assert proc.returncode == 0, err.decode("utf-8", "replace")
    lines = [line for line in out.decode("utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    assert json.loads(lines[0]) == {"ready": True}
    decoded = objects.decode_objects(lines[1])
    assert decoded is not None
    millis, dets, ms = decoded
    assert millis == 500
    assert ms is not None and ms >= 0.0
    assert len(dets) == 1 and dets[0].label == "cell phone"
    assert dets[0].score == pytest.approx(0.87, abs=1e-2)
    err_text = err.decode("utf-8", "replace")
    assert "cv2 import stdout noise" in err_text
    assert "raw forward noise" in err_text


def test_object_worker_reports_missing_model_cleanly(tmp_path):
    fake_cv2 = tmp_path / "cv2.py"
    fake_cv2.write_text("__version__ = '4.6.0'\n", encoding="utf-8")
    package_parent = str(Path(__file__).resolve().parents[1])
    env = dict(os.environ, PYTHONPATH=str(tmp_path) + os.pathsep + package_parent)
    done = subprocess.run(
        [sys.executable, "-m", "desk_presence.object_worker", str(tmp_path / "missing.onnx")],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    assert done.returncode == 1
    payload = json.loads(done.stdout.strip().splitlines()[0])
    assert "get-objects.sh" in payload["error"]


FAKE_OBJECT_WORKER = textwrap.dedent("""
    import sys
    from desk_presence.objects import DetectedObject, encode_objects, read_frame
    print('{"ready": true}', flush=True)
    while True:
        got = read_frame(sys.stdin.buffer)
        if got is None:
            break
        image, millis = got
        val = int(image[0, 0, 0])
        items = []
        if val >= 100:
            items.append(DetectedObject("cell phone", 0.88, 0.2, 0.2, 0.5, 0.7))
        elif val >= 50:
            items.append(DetectedObject("cup", 0.77, 0.6, 0.5, 0.8, 0.9))
        print(encode_objects(millis, items, inference_ms=12.5), flush=True)
""")


def test_tracker_runs_worker_tracks_stats_and_stops_cleanly(tmp_path):
    script = tmp_path / "fake_obj_worker.py"
    script.write_text(FAKE_OBJECT_WORKER, encoding="utf-8")
    tracker = ObjectTracker([sys.executable, str(script)], fps=50.0)
    pic_phone = np.full((64, 64, 3), 120, dtype=np.uint8)
    pic_cup = np.full((64, 64, 3), 60, dtype=np.uint8)
    try:
        deadline = time.monotonic() + 10
        seq1, seen1 = 0, None
        while time.monotonic() < deadline:
            tracker.show(pic_phone)
            seq1, seen1 = tracker.latest()
            if seen1:
                break
            time.sleep(0.02)
        assert seen1 and seen1[0].label == "cell phone" and seq1 >= 1

        deadline = time.monotonic() + 10
        seq2, seen2 = seq1, seen1
        while time.monotonic() < deadline:
            tracker.show(pic_cup)
            seq2, seen2 = tracker.latest()
            if seq2 > seq1 and seen2 and seen2[0].label == "cup":
                break
            time.sleep(0.02)
        assert seq2 > seq1 and seen2[0].label == "cup"

        st = tracker.stats()
        assert st.frames >= 2
        assert st.last_ms == pytest.approx(12.5)
        assert st.avg_ms == pytest.approx(12.5)
        assert st.fps > 0.0

        # Stale results expire to empty list.
        assert tracker.objects(time.monotonic() + 20.0) == []
    finally:
        tracker.stop()
    assert not tracker.running
    assert tracker.objects() is None


def test_tracker_missing_model_turns_off_quietly(tmp_path):
    missing = tmp_path / "no-model.onnx"
    tracker = ObjectTracker([sys.executable, "-m", "desk_presence.object_worker", str(missing)], model_path=str(missing))
    tracker.show(np.zeros((64, 64, 3), dtype=np.uint8))
    assert tracker.objects() is None
    assert not tracker.active
    assert "get-objects.sh" in tracker.why_not
    assert not tracker.start()  # doesn't keep retrying


def test_tracker_records_worker_error_and_ready_clears_stale_note(tmp_path):
    broken = tmp_path / "broken.py"
    broken.write_text('print(\'{"error": "no opencv"}\', flush=True)\n', encoding="utf-8")
    tracker = ObjectTracker([sys.executable, str(broken)])
    tracker.show(np.zeros((64, 64, 3), dtype=np.uint8))
    deadline = time.monotonic() + 10
    while tracker.running and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.1)
    assert tracker.objects() is None
    assert tracker.why_not == "no opencv"
    assert not tracker.start()  # waits RESTART_SECONDS

    ready_script = tmp_path / "ready.py"
    ready_script.write_text('import sys\nprint(\'{"ready": true}\', flush=True)\nsys.stdin.read()\n', encoding="utf-8")
    t2 = ObjectTracker([sys.executable, str(ready_script)])
    t2.why_not = "stale error"
    t2.start()
    try:
        deadline = time.monotonic() + 10
        while not t2._ready.is_set() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert t2._ready.is_set()
        assert t2.why_not == ""
    finally:
        t2.stop()


def test_build_respects_enabled_flag():
    assert objects.build(ObjectSettings(enabled=False)) is None
    built = objects.build(ObjectSettings(enabled=True, fps=2.0, threads=3))
    assert built is not None
    assert built.fps == 2.0
    assert "desk_presence.object_worker" in built.command
    assert "--threads" in built.command and "3" in built.command


# --- Multi-frame confirmation & debounce ---


def test_multi_frame_confirmation_requires_distinct_worker_results():
    mon = DeskObjectMonitor(ObjectSettings(confirm_frames=2, hold_seconds=2.0, fps=1.5))
    phone = [det("cell phone", 0.8)]

    # Same worker seq repeated 10 times (simulating 30 FPS camera loop) must NOT confirm!
    for i in range(10):
        c = mon.ingest(phone, now=1.0 + i * 0.03, seq=1)
        assert "cell phone" not in c

    # Second distinct worker result confirms it.
    c = mon.ingest(phone, now=1.7, seq=2)
    assert "cell phone" in c

    # Single miss keeps it confirmed within hold_seconds, then expires cleanly.
    assert "cell phone" in mon.ingest([], now=2.5, seq=3)
    assert "cell phone" not in mon.ingest([], now=3.8, seq=4)


def test_long_gap_resets_confirmation_streak():
    mon = DeskObjectMonitor(ObjectSettings(confirm_frames=2, hold_seconds=2.0, fps=1.5))
    assert "cell phone" not in mon.ingest([det("cell phone", 0.9)], now=10.0, seq=1)
    # 20 seconds later: ancient sighting must not pair with a single fresh flicker.
    assert "cell phone" not in mon.ingest([det("cell phone", 0.9)], now=30.0, seq=2)
    # Immediate follow-up frame confirms it.
    assert "cell phone" in mon.ingest([det("cell phone", 0.9)], now=30.7, seq=3)


def test_per_class_threshold_filters_weak_detections():
    mon = DeskObjectMonitor(ObjectSettings(confirm_frames=1, phone_threshold=0.6, cup_threshold=0.5))
    c = mon.ingest([det("cell phone", 0.55), det("cup", 0.52)], now=1.0, seq=1)
    assert "cell phone" not in c
    assert "cup" in c


# --- Phone-in-view unlock guard (unit + DeskPresence integration) ---


def test_phone_in_view_practice_vs_live_unit():
    obs = Observation(10.0, State.SEATED)
    phone = [det("cell phone", 0.9)]

    # Default practice mode: logs would_block_unlock_phone, does NOT block.
    mon = DeskObjectMonitor(ObjectSettings(confirm_frames=2, practice_mode=True))
    b1, d1 = mon.step(obs, phone, want_faces=True, paused=False, global_practice=False, seq=1)
    assert not b1 and d1 == []
    b2, d2 = mon.step(Observation(10.7, State.SEATED), phone, want_faces=True, paused=False, global_practice=False, seq=2)
    assert not b2
    assert [d.action for d in d2] == ["would_block_unlock_phone"]
    assert d2[0].details["practice"] is True

    # Global practice_mode=True STILL forces practice-only even when objects.practice_mode=False!
    mon_global = DeskObjectMonitor(ObjectSettings(confirm_frames=1, practice_mode=False))
    bg, dg = mon_global.step(obs, phone, want_faces=True, paused=False, global_practice=True, seq=1)
    assert not bg
    assert [d.action for d in dg] == ["would_block_unlock_phone"]

    # Live blocking ONLY when BOTH practice_mode and objects.practice_mode are False.
    mon_live = DeskObjectMonitor(ObjectSettings(confirm_frames=1, practice_mode=False, phone_log_cooldown_seconds=15.0))
    bl1, dl1 = mon_live.step(obs, phone, want_faces=True, paused=False, global_practice=False, seq=1)
    assert bl1 is True
    assert [d.action for d in dl1] == ["unlock_blocked_phone"]
    assert dl1[0].details["practice"] is False
    # Next frame while phone remains in view: STILL blocks, does NOT spam event log.
    bl2, dl2 = mon_live.step(Observation(11.0, State.SEATED), phone, want_faces=True, paused=False, global_practice=False, seq=2)
    assert bl2 is True and dl2 == []

    # When block_unlock_on_phone=False: neither logs nor blocks.
    mon_off = DeskObjectMonitor(ObjectSettings(confirm_frames=1, practice_mode=False, block_unlock_on_phone=False))
    bo, do = mon_off.step(obs, phone, want_faces=True, paused=False, global_practice=False, seq=1)
    assert bo is False and do == []


# --- Drink reminder (unit) ---


def test_drink_reminder_practice_cooldown_and_resets():
    mon = DeskObjectMonitor(ObjectSettings(
        confirm_frames=2,
        hold_seconds=1.0,
        practice_mode=True,
        drink_reminder_minutes=60.0,
        drink_cooldown_minutes=30.0,
    ))
    # Start seated with empty desk at t=0.
    _, d = mon.step(Observation(0.0, State.SEATED), [], want_faces=False, paused=False, global_practice=True, seq=1)
    assert d == []

    # Book on desk does NOT reset drink timer.
    _, d = mon.step(Observation(1800.0, State.SEATED), [det("book", 0.8)], want_faces=False, paused=False, global_practice=True, seq=2)
    assert d == [] and mon.seated_without_drink_seconds == pytest.approx(1800.0)

    # Reaching 60 min fires would_remind_drink in practice mode.
    _, d = mon.step(Observation(3600.0, State.SEATED), [], want_faces=False, paused=False, global_practice=True, seq=3)
    assert [x.action for x in d] == ["would_remind_drink"]
    assert d[0].details["seated_minutes"] == pytest.approx(60.0)
    assert d[0].details["practice"] is True

    # Within 30-min cooldown: silent.
    _, d = mon.step(Observation(4500.0, State.SEATED), [], want_faces=False, paused=False, global_practice=True, seq=4)
    assert d == []

    # After 30-min cooldown: fires again.
    _, d = mon.step(Observation(5400.0, State.SEATED), [], want_faces=False, paused=False, global_practice=True, seq=5)
    assert [x.action for x in d] == ["would_remind_drink"]

    # Confirmed cup resets timer and cooldown.
    mon.step(Observation(5401.0, State.SEATED), [det("cup", 0.7)], want_faces=False, paused=False, global_practice=True, seq=6)
    mon.step(Observation(5401.7, State.SEATED), [det("cup", 0.7)], want_faces=False, paused=False, global_practice=True, seq=7)
    assert mon.seated_without_drink_seconds == 0.0

    # Confirmed bottle also resets timer.
    mon.step(Observation(7200.0, State.SEATED), [], want_faces=False, paused=False, global_practice=True, seq=8)
    assert mon.seated_without_drink_seconds > 1000.0
    mon.step(Observation(7201.0, State.SEATED), [det("bottle", 0.75)], want_faces=False, paused=False, global_practice=True, seq=9)
    mon.step(Observation(7201.7, State.SEATED), [det("bottle", 0.75)], want_faces=False, paused=False, global_practice=True, seq=10)
    assert mon.seated_without_drink_seconds == 0.0

    # Leaving desk (AWAY) resets timer completely.
    mon.step(Observation(9000.0, State.SEATED), [], want_faces=False, paused=False, global_practice=True, seq=11)
    assert mon.seated_without_drink_seconds > 1000.0
    mon.step(Observation(9010.0, State.AWAY), [], want_faces=False, paused=False, global_practice=True, seq=12)
    assert mon.seated_without_drink_seconds == 0.0


def test_drink_reminder_live_mode_and_worker_off_and_pause_guards():
    # Live mode logs drink_reminder (never presses keys).
    mon = DeskObjectMonitor(ObjectSettings(practice_mode=False, drink_reminder_minutes=10.0, drink_cooldown_minutes=5.0))
    mon.step(Observation(0.0, State.SEATED), [], want_faces=False, paused=False, global_practice=False, seq=1)
    # Paused for 20 minutes: must NOT accumulate seated time while paused!
    mon.step(Observation(1200.0, State.SEATED), [], want_faces=False, paused=True, global_practice=False, seq=2)
    assert mon.seated_without_drink_seconds == 0.0
    # Worker off (detections=None) for 20 minutes: must NOT accumulate or fire false reminders!
    mon.step(Observation(2400.0, State.SEATED), None, want_faces=False, paused=False, global_practice=False, seq=2)
    assert mon.seated_without_drink_seconds == 0.0
    # Detector resumes at t=2400, 10 minutes later fires live drink_reminder.
    mon.step(Observation(2400.0, State.SEATED), [], want_faces=False, paused=False, global_practice=False, seq=3)
    _, d = mon.step(Observation(3000.0, State.SEATED), [], want_faces=False, paused=False, global_practice=False, seq=4)
    assert [x.action for x in d] == ["drink_reminder"]
    assert d[0].details["practice"] is False

    # Disabled when drink_reminder_minutes=0.
    mon_off = DeskObjectMonitor(ObjectSettings(practice_mode=False, drink_reminder_minutes=0.0))
    mon_off.step(Observation(0.0, State.SEATED), [], want_faces=False, paused=False, global_practice=False, seq=1)
    _, d = mon_off.step(Observation(10000.0, State.SEATED), [], want_faces=False, paused=False, global_practice=False, seq=2)
    assert d == []


# --- Full DeskPresence integration tests ---


class FakeObjects:
    def __init__(self):
        self.items: list[DetectedObject] | None = []
        self.seq = 0
        self.shown = 0
        self.running = True
        self.active = True
        self.starts = 1
        self.why_not = ""
        self.stopped = False

    def push(self, items: list[DetectedObject] | None) -> None:
        self.items = items
        self.seq += 1

    def show(self, image, now=None) -> None:
        if image is not None:
            self.shown += 1

    def latest(self, now=None):
        return self.seq, self.items

    def stop(self) -> None:
        self.stopped = True


def _play_with_images(app: DeskPresence, start: float, seconds: float, people, step: float = 0.2):
    t = start
    while t < start + seconds:
        f = frame(t, people)
        if app.wants_images:
            f.image = IMAGE
        app.handle(f)
        t = round(t + step, 3)
    return t


def test_app_phone_practice_logs_would_block_without_blocking_unlock(tmp_path):
    s = Settings(
        event_log=str(tmp_path / "events.jsonl"),
        practice_mode=True,
        objects=ObjectSettings(practice_mode=True, confirm_frames=2),
    )
    fp = Faceprint(np.stack([YOU]), np.array([0.12], dtype=np.float32))
    engine = FakeEngine()
    pc = LivePC("2468")
    obj = FakeObjects()
    app = DeskPresence(s, PracticeKeyboard(), pc, EventLog(s.event_log), face_engine=engine, faceprint=fp, objects=obj)

    t = _play_with_images(app, 0.0, 2.0, [person()])
    t = _play_with_images(app, t, 8.0, [])  # away -> would_lock
    # Return while holding up a phone (2 distinct worker results).
    obj.push([det("cell phone", 0.91)])
    t = _play_with_images(app, t, 1.0, [person()])
    obj.push([det("cell phone", 0.92)])
    _play_with_images(app, t, 3.0, [person()])

    evs = events_in(tmp_path / "events.jsonl")
    names = [e["event"] for e in evs]
    assert names.count("would_block_unlock_phone") == 1
    assert "unlock_blocked_phone" not in names
    assert names.count("would_unlock") == 1  # practice mode did not alter unlock behavior


def test_app_live_phone_blocks_face_unlock_until_phone_removed(tmp_path):
    s = Settings(
        event_log=str(tmp_path / "events.jsonl"),
        practice_mode=False,
        unlock=UnlockSettings(mode="on"),
        objects=ObjectSettings(practice_mode=False, confirm_frames=2, hold_seconds=1.0),
    )
    fp = Faceprint(np.stack([YOU]), np.array([0.12], dtype=np.float32))
    engine = FakeEngine()
    pc = LivePC("2468")
    obj = FakeObjects()
    app = DeskPresence(
        s, pc, pc, EventLog(s.event_log), face_engine=engine, faceprint=fp,
        sleep=lambda _: None, objects=obj,
    )

    t = _play_with_images(app, 0.0, 2.0, [person()])
    app.receive_pin("2468")
    t = _play_with_images(app, t, 8.0, [])
    assert pc.status == protocol.LOCK_SCREEN

    # Sit back down with a phone held up: confirm across two worker results and keep showing it.
    obj.push([det("cell phone", 0.90)])
    t = _play_with_images(app, t, 0.6, [person()])
    obj.push([det("cell phone", 0.92)])
    for _ in range(5):
        obj.push([det("cell phone", 0.91)])
        t = _play_with_images(app, t, 0.6, [person()])

    assert pc.status == protocol.LOCK_SCREEN
    assert "PIN" not in pc.pressed
    assert app._face_hint[0] == "PHONE IN VIEW"

    # Put the phone away: once hold_seconds elapses, face unlock succeeds cleanly!
    obj.push([])
    t = _play_with_images(app, t, 4.0, [person()])
    assert pc.status == protocol.UNLOCKED
    assert pc.pressed.count("PIN") == 1

    raw_log = (tmp_path / "events.jsonl").read_text(encoding="utf-8")
    assert "2468" not in raw_log  # PIN never logged!
    names = [e["event"] for e in events_in(tmp_path / "events.jsonl")]
    assert names.count("unlock_blocked_phone") == 1
    assert names.count("unlocked") == 1


def test_app_live_phone_discards_in_flight_async_face_check(tmp_path):
    class ManualExecutor:
        def __init__(self):
            self.futures = []

        def submit(self, _fn, *_args):
            fut = concurrent.futures.Future()
            self.futures.append(fut)
            return fut

    s = Settings(
        event_log=str(tmp_path / "events.jsonl"),
        practice_mode=False,
        unlock=UnlockSettings(mode="on", match_frames=1, match_seconds=0.0),
        objects=ObjectSettings(practice_mode=False, confirm_frames=1),
    )
    fp = Faceprint(np.stack([YOU]), np.array([0.12], dtype=np.float32))
    pc = LivePC("2468")
    obj = FakeObjects()
    app = DeskPresence(
        s, pc, pc, EventLog(s.event_log), face_engine=FakeEngine(), faceprint=fp,
        sleep=lambda _: None, objects=obj,
    )
    executor = ManualExecutor()
    app._executor = executor

    t = _play_with_images(app, 0.0, 2.0, [person()])
    app.receive_pin("2468")
    t = _play_with_images(app, t, 8.0, [])
    # Sit down without phone -> launches async face check.
    t = _play_with_images(app, t, 0.8, [person()])
    assert len(executor.futures) == 1

    # Phone appears right as the in-flight face check resolves with a strong match!
    obj.push([det("cell phone", 0.95)])
    executor.futures[0].set_result((FaceCheck(found=True, fits_body=True, similarity=0.99, real_score=3.0), None))
    f = frame(t, [person()])
    f.image = IMAGE
    app.handle(f)
    assert pc.status == protocol.LOCK_SCREEN
    assert "PIN" not in pc.pressed
    assert app.unlock.streak == []


def test_app_drink_reminder_and_objects_off_and_lifecycle(tmp_path):
    s = Settings(
        event_log=str(tmp_path / "events.jsonl"),
        practice_mode=True,
        gestures=config.GestureSettings(enabled=False),
        objects=ObjectSettings(practice_mode=True, drink_reminder_minutes=1.0, drink_cooldown_minutes=1.0),
    )
    kb = PracticeKeyboard()
    pc = LivePC("2468")
    obj = FakeObjects()
    app = DeskPresence(s, kb, pc, EventLog(s.event_log), objects=obj)

    # Establish SEATED: wants_images becomes True even with gestures disabled.
    app.handle(frame(0.0, [person()]))
    app.handle(frame(0.6, [person()]))
    assert app.wants_images is True

    # Seated 65s without a cup -> logs would_remind_drink, presses no keys.
    f1 = frame(1.0, [person()])
    f1.image = IMAGE
    app.handle(f1)
    assert obj.shown == 1
    f2 = frame(65.0, [person()])
    f2.image = IMAGE
    app.handle(f2)
    assert kb.would_have_pressed == []

    # AWAY: does not ask for images or feed frames to object worker.
    shown_before_away = obj.shown
    app.handle(frame(70.0, []))
    app.handle(frame(71.0, []))
    assert app.wants_images is False
    assert obj.shown == shown_before_away

    # Worker fails -> logs objects_off once and stops asking for images.
    obj.running, obj.active, obj.why_not = False, False, "model missing"
    obj.push(None)
    app.handle(frame(72.0, [person()]))
    app.handle(frame(73.0, [person()]))
    assert app.wants_images is False

    evs = events_in(tmp_path / "events.jsonl")
    assert [e["event"] for e in evs if e["event"] == "would_remind_drink"] == ["would_remind_drink"]
    assert [e.get("reason") for e in evs if e["event"] == "objects_off"] == ["model missing"]

    # app.run() stops the object worker cleanly on exit.
    app.run(iter([]))
    assert obj.stopped is True


# --- Config loading, backward compatibility, and validation ---


def test_config_without_objects_section_loads_safely(tmp_path):
    old_cfg = tmp_path / "old.toml"
    old_cfg.write_text("practice_mode = true\n[presence]\naway_seconds = 6.0\n", encoding="utf-8")
    loaded = config.load(old_cfg)
    assert loaded.objects.enabled is True
    assert loaded.objects.practice_mode is True
    assert loaded.objects.fps == 1.5
    assert loaded.objects.block_unlock_on_phone is True
    assert loaded.objects.drink_reminder_minutes == 60.0


def test_config_objects_accepts_valid_overrides(tmp_path):
    cfg = tmp_path / "valid.toml"
    cfg.write_text(
        textwrap.dedent("""
            practice_mode = false
            [objects]
            enabled = true
            practice_mode = false
            model = "/tmp/custom.onnx"
            fps = 2
            threads = 4
            phone_threshold = 0.5
            cup_threshold = 0.35
            bottle_threshold = 0.35
            book_threshold = 0.45
            nms_threshold = 0.6
            confirm_frames = 3
            hold_seconds = 1.5
            block_unlock_on_phone = true
            phone_log_cooldown_seconds = 10
            drink_reminder_minutes = 45
            drink_cooldown_minutes = 20
        """),
        encoding="utf-8",
    )
    loaded = config.load(cfg)
    assert loaded.objects.fps == 2.0
    assert loaded.objects.threads == 4
    assert loaded.objects.confirm_frames == 3
    assert loaded.objects.drink_reminder_minutes == 45.0


@pytest.mark.parametrize(
    "snippet",
    [
        "fps = true",
        "fps = false",
        "fps = 0",
        "fps = -1.0",
        "fps = 99.0",
        "fps = nan",
        "fps = inf",
        "fps = -inf",
        "threads = true",
        "threads = 0",
        "threads = 9",
        "phone_threshold = true",
        "phone_threshold = 0.0",
        "phone_threshold = 1.1",
        "phone_threshold = nan",
        "cup_threshold = inf",
        "bottle_threshold = -0.1",
        "book_threshold = 0.0",
        "nms_threshold = 0.0",
        "nms_threshold = 1.2",
        "nms_threshold = nan",
        "confirm_frames = true",
        "confirm_frames = 0",
        "confirm_frames = 31",
        "hold_seconds = -0.5",
        "hold_seconds = nan",
        "hold_seconds = inf",
        "phone_log_cooldown_seconds = -1.0",
        "phone_log_cooldown_seconds = inf",
        "drink_reminder_minutes = false",
        "drink_reminder_minutes = -1.0",
        "drink_reminder_minutes = nan",
        "drink_cooldown_minutes = 0.0",
        "drink_cooldown_minutes = inf",
        'model = "   "',
        "unknown_key = 1",
    ],
)
def test_config_objects_rejects_bool_nan_inf_and_invalid_ranges(tmp_path, snippet):
    cfg = tmp_path / "bad.toml"
    cfg.write_text(f"[objects]\n{snippet}\n", encoding="utf-8")
    with pytest.raises(ValueError):
        config.load(cfg)


# --- objects-test formatting ---


def test_format_object_status_displays_latency_and_fps():
    stats = ObjectStats(frames=12, last_ms=138.4, avg_ms=141.2, fps=1.48)
    line = format_object_status(
        [det("cell phone", 0.85, 0.2, 0.2, 0.4, 0.6)],
        {"cell phone": det("cell phone", 0.85)},
        stats,
        now_str="12:34:56",
    )
    assert "12:34:56" in line
    assert "cell phone (0.85" in line
    assert "confirmed=[cell phone]" in line
    assert "latency=138.4ms" in line
    assert "avg=141.2ms" in line
    assert "fps=1.48" in line
    assert "frames=12" in line

    empty = format_object_status([], {}, ObjectStats(), now_str="00:00:00")
    assert "objects=[none]" in empty and "confirmed=[none]" in empty and "latency=-" in empty


# --- pi/setup/get-objects.sh verification ---


def test_get_objects_script_has_lf_endings_and_pinned_real_sha256():
    raw = GET_OBJECTS_SH.read_bytes()
    if os.name != "nt":
        assert b"\r\n" not in raw, "get-objects.sh must use LF line endings"
    else:
        # On Windows with core.autocrlf=true, actions/checkout may materialize CRLF in
        # the working tree; verify the committed git blob (when available) stays pure LF.
        repo_root = GET_OBJECTS_SH.parents[2]
        blob = subprocess.run(
            ["git", "-C", str(repo_root), "show", "HEAD:pi/setup/get-objects.sh"],
            capture_output=True,
        )
        if blob.returncode == 0:
            assert b"\r\n" not in blob.stdout, "committed get-objects.sh must use LF line endings"
    text = raw.decode("utf-8")
    assert "48b10fa505aeb51fbd127fc60a5c660040e823b7" in text
    assert "object_detection_nanodet_2022nov.onnx" in text
    assert re.search(r"\b[0-9a-f]{64}\b", text), "must contain a 64-hex-char SHA-256 checksum"
    assert "4b82da9944b88577175ee23a459dce2e26e6e4be573def65b1055dc2d9720186" in text


def _write_exec(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body + "\n", encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _bash_path(path: Path) -> str:
    if os.name == "nt":
        out = subprocess.run(
            [BASH, "-c", 'command -v cygpath >/dev/null && cygpath -u "$1" || printf "%s" "$1"', "_", str(path)],
            capture_output=True, text=True, check=True,
        )
        return out.stdout.strip()
    return path.as_posix()


def _bash_env(bin_dir: Path, **extra: str) -> dict[str, str]:
    env = dict(os.environ)
    pos_bin = _bash_path(bin_dir)
    bash_env = bin_dir.parent / ".bash_env"
    bash_env.write_text(
        f'case "$PATH" in "{pos_bin}:"*) ;; *) export PATH="{pos_bin}:$PATH" ;; esac\n',
        encoding="utf-8",
        newline="\n",
    )
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["BASH_ENV"] = bash_env.as_posix()
    env.update(extra)
    return env


def _make_stub_bin(tmp_path: Path, uid: int = 0, *, mode: str = "valid") -> tuple[Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    log_file = tmp_path / "curl.log"
    _write_exec(bin_dir / "id", f'if [ "${{1:-}}" = "-u" ]; then echo {uid}; else command id "$@"; fi')
    _write_exec(
        bin_dir / "sha256sum",
        'IFS= read -r line || exit 1\n'
        'path="${line#*  }"\n'
        '[ -f "$path" ] && [ "$(cat "$path")" = "VALID" ]',
    )
    body = (
        'out=""\n'
        'while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift 2;; *) shift;; esac; done\n'
        'name="$(basename "$out" .part)"\n'
        f'echo "$name" >> "{log_file.as_posix()}"\n'
    )
    if mode == "fail":
        body += "exit 22\n"
    elif mode == "badsum":
        body += 'printf "CORRUPT" > "$out"\n'
    else:
        body += 'printf "VALID" > "$out"\n'
    _write_exec(bin_dir / "curl", body)
    return bin_dir, log_file


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_get_objects_bash_syntax_and_behavior(tmp_path):
    syntax = subprocess.run([BASH, "-n", str(GET_OBJECTS_SH)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    # Requires root.
    bin_nonroot, _ = _make_stub_bin(tmp_path / "nonroot", uid=1000)
    res = subprocess.run(
        [BASH, str(GET_OBJECTS_SH)],
        env=_bash_env(bin_nonroot, DESK_MODELS_DIR=(tmp_path / "m0").as_posix()),
        capture_output=True, text=True,
    )
    assert res.returncode == 1 and "sudo" in res.stdout

    # Downloads missing model and skips on second run.
    models = tmp_path / "m1"
    bin_ok, log1 = _make_stub_bin(tmp_path / "ok", uid=0, mode="valid")
    res = subprocess.run(
        [BASH, str(GET_OBJECTS_SH)],
        env=_bash_env(bin_ok, DESK_MODELS_DIR=models.as_posix()),
        capture_output=True, text=True,
    )
    assert res.returncode == 0, res.stderr + res.stdout
    assert (models / "object_detection_nanodet_2022nov.onnx").read_text() == "VALID"
    assert not list(models.glob("*.part"))
    assert log1.read_text().splitlines() == ["object_detection_nanodet_2022nov.onnx"]

    # Second run skips already-valid file.
    res2 = subprocess.run(
        [BASH, str(GET_OBJECTS_SH)],
        env=_bash_env(bin_ok, DESK_MODELS_DIR=models.as_posix()),
        capture_output=True, text=True,
    )
    assert res2.returncode == 0
    assert log1.read_text().splitlines() == ["object_detection_nanodet_2022nov.onnx"]

    # Bad checksum removes .part and exits nonzero.
    models_bad = tmp_path / "m2"
    bin_bad, _ = _make_stub_bin(tmp_path / "bad", uid=0, mode="badsum")
    res3 = subprocess.run(
        [BASH, str(GET_OBJECTS_SH)],
        env=_bash_env(bin_bad, DESK_MODELS_DIR=models_bad.as_posix()),
        capture_output=True, text=True,
    )
    assert res3.returncode != 0
    assert not (models_bad / "object_detection_nanodet_2022nov.onnx").exists()
    assert not list(models_bad.glob("*.part"))

    # Curl failure removes .part and exits nonzero.
    models_fail = tmp_path / "m3"
    bin_fail, _ = _make_stub_bin(tmp_path / "fail", uid=0, mode="fail")
    res4 = subprocess.run(
        [BASH, str(GET_OBJECTS_SH)],
        env=_bash_env(bin_fail, DESK_MODELS_DIR=models_fail.as_posix()),
        capture_output=True, text=True,
    )
    assert res4.returncode != 0
    assert not (models_fail / "object_detection_nanodet_2022nov.onnx").exists()
    assert not list(models_fail.glob("*.part"))


def test_pacer_peek_is_non_mutating_and_app_wants_images_idles(tmp_path):
    pacer = objects.Pacer(ObjectSettings(idle_seconds=30.0))
    assert pacer.peek(0.0, False) is True
    assert pacer._since == float("-inf")
    assert pacer.due(0.0, False) is True
    assert pacer._since == 0.0
    assert pacer.peek(1.0, False) is True
    assert pacer.peek(10.0, False) is False
    assert pacer._since == 0.0
    assert pacer.peek(10.0, True) is True
    assert pacer.peek(30.0, False) is True
    assert pacer._since == 0.0

    s = Settings(
        event_log=str(tmp_path / "events.jsonl"),
        practice_mode=True,
        gestures=config.GestureSettings(enabled=False),
        objects=ObjectSettings(idle_seconds=30.0),
    )
    obj = FakeObjects()
    app = DeskPresence(s, PracticeKeyboard(), LivePC("2468"), EventLog(s.event_log), objects=obj)
    app.handle(frame(0.0, [person()]))
    app.handle(frame(0.6, [person()]))
    assert app.wants_images is True  # burst window just started at 0.6
    app.handle(frame(10.0, [person()]))
    assert app.wants_images is False  # idle window skips 30 FPS image copies
    app.handle(frame(31.0, [person()]))
    assert app.wants_images is True  # next burst starts


def test_object_tracker_clears_sent_handles_none_proc_and_early_death_backoff(tmp_path):
    now = [0.0]
    crash = tmp_path / "crash.py"
    crash.write_text('print(\'{"error": "boom"}\', flush=True)\n', encoding="utf-8")
    tracker = ObjectTracker([sys.executable, str(crash)], clock=lambda: now[0])
    tracker._sent = {1: 0.0, 2: 0.1}
    assert tracker.start() is True
    assert tracker._sent == {}

    deadline = time.monotonic() + 10
    while tracker.running and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.1)
    assert tracker.early_deaths == 1
    assert tracker.retry_after == pytest.approx(objects.RESTART_SECONDS)
    assert tracker.active is True
    assert not tracker.start()

    # Second early death permanently disables the tracker instead of spinning forever.
    now[0] += objects.RESTART_SECONDS + 1.0
    assert tracker.start() is True
    deadline = time.monotonic() + 10
    while tracker.running and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.1)
    assert tracker.early_deaths == objects.MAX_EARLY_DEATHS
    assert tracker.active is False
    now[0] += 1000.0
    assert tracker.start() is False

    # show() with a cleared proc doesn't raise AttributeError.
    t2 = ObjectTracker([sys.executable, str(crash)], clock=lambda: now[0])
    t2.start = lambda: True
    t2.proc = None
    t2.show(np.zeros((32, 32, 3), dtype=np.uint8))
