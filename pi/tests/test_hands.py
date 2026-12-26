"""Hand tracking: the worker link, the hand signs, and what Buddy does about them."""

import io
import json
import math
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from desk_presence import config, hand_worker, hands, protocol
from desk_presence.__main__ import format_hands_status
from desk_presence.app import DeskPresence
from desk_presence.config import GestureSettings
from desk_presence.events import EventLog
from desk_presence.gestures import GestureDetector
from desk_presence.hands import Hand, HandReading, HandSmoother, HandTracker
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.pose import Frame, Person
from test_gestures import SHOULDER_Y, body, dropped, events, frames, sent
from test_parts import FakeHelper


def no_wrists():
    """A seated body whose arms the camera can't see (as on the desk robot)."""
    p = body()
    return Person([(x, y, 0.0) if i in (7, 8, 9, 10) else (x, y, s) for i, (x, y, s) in enumerate(p.keypoints)])


def hand(x=0.75, y=0.35, sign=None, score=0.9):
    return Hand(x, y, x, y + 0.05, 0.08, sign, score)


def play(detector, steps, step=0.1):
    """steps: hand lists, one per frame, all with the same armless body."""
    out = []
    for i, hs in enumerate(steps):
        t = round(i * step, 3)
        g = detector.update(no_wrists(), t, None, hs)
        if g:
            out.append((t, g))
    return out


def detector(**changes):
    return GestureDetector(GestureSettings(**changes))


# The link to the worker.

def test_pictures_and_results_survive_the_trip():
    buf = io.BytesIO()
    image = np.arange(4 * 6 * 3, dtype=np.uint8).reshape(4, 6, 3)
    hands.write_frame(buf, image, 1234)
    buf.seek(0)
    got, millis = hands.read_frame(buf)
    assert millis == 1234 and np.array_equal(got, image)
    assert hands.read_frame(buf) is None

    line = hands.encode_hands(77, [hand(sign="palm")])
    assert hands.decode_hands(line) == (77, [Hand(0.75, 0.35, 0.75, 0.4, 0.08, "palm", 0.9)])
    assert hands.decode_hands('{"ready": true}') is None
    assert hands.decode_hands("not json") is None


FAKE_WORKER = textwrap.dedent("""
    import sys
    from desk_presence.hands import Hand, encode_hands, read_frame
    print('{"ready": true}', flush=True)
    while True:
        got = read_frame(sys.stdin.buffer)
        if got is None:
            break
        image, millis = got
        # One thumbs up, where the picture's first pixel says.
        x = image[0, 0, 0] / 255
        print(encode_hands(millis, [Hand(x, 0.3, x, 0.35, 0.1, "thumbs_up", 0.8)]), flush=True)
""")


def test_tracker_runs_the_worker_and_keeps_the_latest_hands(tmp_path):
    script = tmp_path / "fake_worker.py"
    script.write_text(FAKE_WORKER)
    tracker = HandTracker([sys.executable, str(script)], fps=50)
    picture = np.zeros((480, 640, 3), dtype=np.uint8)
    picture[0, 0, 0] = 51
    try:
        deadline = time.monotonic() + 10
        seen = None
        while time.monotonic() < deadline:
            tracker.show(picture)
            seen = tracker.hands()
            if seen:
                break
            time.sleep(0.02)
        assert seen and seen[0].sign == "thumbs_up" and math.isclose(seen[0].x, 0.2, abs_tol=0.01)
        assert tracker.running
        # Stale results don't count.
        assert tracker.hands(time.monotonic() + 5) == []
    finally:
        tracker.stop()
    assert tracker.hands() is None


def test_missing_hand_tracking_folder_turns_it_off_quietly(tmp_path):
    tracker = HandTracker([str(tmp_path / "nowhere" / "python"), "-m", "x"])
    tracker.show(np.zeros((480, 640, 3), dtype=np.uint8))
    assert tracker.hands() is None
    assert "get-hands.sh" in tracker.why_not
    assert not tracker.start()  # doesn't keep trying


def test_a_worker_that_fails_says_why(tmp_path):
    script = tmp_path / "broken.py"
    script.write_text('print(\'{"error": "no mediapipe"}\', flush=True)\n')
    tracker = HandTracker([sys.executable, str(script)])
    tracker.show(np.zeros((480, 640, 3), dtype=np.uint8))
    deadline = time.monotonic() + 10
    while tracker.running and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.1)
    assert tracker.hands() is None
    assert tracker.why_not == "no mediapipe"
    assert not tracker.start()  # waits before trying again


def test_hand_tracking_is_built_only_when_switched_on():
    assert hands.build(GestureSettings(hand_tracking=False)) is None
    assert hands.build(GestureSettings(enabled=False)) is None
    built = hands.build(GestureSettings())
    assert built.command[:3] == ["/opt/desk-presence/hands-venv/bin/python", "-m", "desk_presence.hand_worker"]


# Gestures from hands.

def test_a_waving_hand_is_a_wave_without_any_wrist():
    steps = [[hand(x=0.75 + 0.1 * math.sin(2 * math.pi * 1.5 * i * 0.1))] for i in range(20)]
    assert [g for _, g in play(detector(), steps)] == ["wave"]


def test_thumbs_up_held_for_a_second():
    up = [[hand(sign="thumbs_up")]]
    assert play(detector(), up * 9) == []
    assert play(detector(), up * 12) == [(1.0, "thumbs_up")]


def test_unsure_signs_and_hands_on_the_desk_do_nothing():
    unsure = [[hand(sign="thumbs_up", score=0.4)]] * 20
    on_desk = [[hand(y=SHOULDER_Y + 0.2, sign="victory")]] * 20
    no_sign = [[hand()]] * 20
    assert play(detector(), unsure + on_desk + no_sign) == []


def test_a_still_open_palm_pauses_but_a_waving_one_doesnt():
    still = [[hand(sign="palm")]] * 20
    assert play(detector(), still) == [(1.5, "palm")]
    waving = [[hand(x=0.75 + 0.1 * math.sin(2 * math.pi * 1.5 * i * 0.1), sign="palm")] for i in range(25)]
    assert [g for _, g in play(detector(), waving)] == ["wave"]


def test_pointing_up_for_two_seconds_locks():
    point = [[hand(y=0.3, sign="point")]]
    assert play(detector(), point * 19) == []
    assert play(detector(), point * 22) == [(2.0, "point")]


def test_peace_sign_and_switching_signs_off():
    peace = [[hand(sign="victory")]] * 15
    assert [g for _, g in play(detector(), peace)] == ["victory"]
    assert play(detector(victory=False), peace) == []


def test_two_hands_above_the_head():
    up = [[hand(x=0.35, y=0.1), hand(x=0.65, y=0.1)]] * 12
    assert [g for _, g in play(detector(), up)] == ["hands_up"]


def test_a_sign_flickering_out_for_a_frame_still_counts():
    steps = ([[hand(sign="thumbs_up")]] * 4 + [[hand()]]) * 3
    assert [g for _, g in play(detector(), steps)] == ["thumbs_up"]


# What Buddy does.

class FakeHands:
    def __init__(self):
        self.now: list[Hand] | None = []
        self.shown = 0
        self.last_person = None
        self.running = True
        self.starts = 1
        self.why_not = ""
        self.stopped = False

    def show(self, image, now=None, person=None):
        self.shown += 1
        self.last_person = person

    def hands(self, now=None):
        return self.now

    def stop(self):
        self.stopped = True


def buddy(tmp_path):
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    helper = FakeHelper()
    helper.pc_locked = False
    kb = PracticeKeyboard()
    tracker = FakeHands()
    app = DeskPresence(settings, kb, helper, EventLog(settings.event_log), clock=lambda: 0, hands=tracker)
    for f in frames([body()], 0, 1.0):
        app.handle(f)
    return app, helper, kb, tracker


def test_thumbs_up_makes_buddy_happy_and_nothing_else(tmp_path):
    app, helper, kb, tracker = buddy(tmp_path)
    assert app.wants_images
    tracker.now = [hand(sign="thumbs_up")]
    for f in frames([no_wrists()], 1.0, 1.5):
        app.handle(f)
    assert app._display_action[0] == "THUMBS UP"
    assert sent(helper) == [] and kb.would_have_pressed == []
    assert tracker.shown > 0


def test_open_palm_pauses_and_pointing_locks(tmp_path):
    app, helper, kb, tracker = buddy(tmp_path)
    tracker.now = [hand(sign="palm")]
    for f in frames([no_wrists()], 1.0, 2.0):
        app.handle(f)
    assert app.pause.until is not None
    tracker.now = []
    for f in frames([no_wrists()], 3.0, 4.0):
        app.handle(f)
    tracker.now = [hand(sign="palm")]
    for f in frames([no_wrists()], 7.0, 2.0):
        app.handle(f)
    assert app.pause.until is None
    tracker.now = []
    for f in frames([no_wrists()], 9.0, 4.0):
        app.handle(f)
    tracker.now = [hand(y=0.3, sign="point")]
    for f in frames([no_wrists()], 13.0, 2.5):
        app.handle(f)
    assert kb.would_have_pressed == ["Windows+L"]
    assert [e["reason"] for e in events(tmp_path) if e["event"] == "would_lock"] == ["finger pointing up"]
    assert sent(helper) == [protocol.PAUSED, protocol.RESUMED, protocol.WOULD_LOCK]


def test_peace_sign_plays_or_pauses_music(tmp_path):
    app, helper, _, tracker = buddy(tmp_path)
    tracker.now = [hand(sign="victory")]
    for f in frames([no_wrists()], 1.0, 1.5):
        app.handle(f)
    assert sent(helper) == [protocol.MEDIA_PLAY_PAUSE]


def test_hand_tracking_stopping_is_noted_and_it_stops_with_buddy(tmp_path):
    app, _, _, tracker = buddy(tmp_path)
    tracker.running, tracker.why_not, tracker.now = False, "no mediapipe", None
    for f in frames([no_wrists()], 1.0, 0.5):
        app.handle(f)
    assert [e.get("reason") for e in events(tmp_path) if e["event"] == "hand_tracking_off"] == ["no mediapipe"]
    app.run(iter([]))
    assert tracker.stopped


def test_ready_clears_previous_error_note(tmp_path):
    script = tmp_path / "ready_worker.py"
    script.write_text('import sys\nprint(\'{"ready": true}\', flush=True)\nsys.stdin.read()\n')
    tracker = HandTracker([sys.executable, str(script)])
    tracker.why_not = "stale error"
    tracker.start()
    try:
        deadline = time.monotonic() + 10
        while not tracker._ready.is_set() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert tracker._ready.is_set()
        assert tracker.why_not == ""
    finally:
        tracker.stop()


def test_hand_worker_isolates_stdout_from_library_chatter(tmp_path):
    import json
    import os
    import subprocess
    from pathlib import Path

    # Fake mediapipe package that spams both Python stdout and raw fd 1.
    mp_pkg = tmp_path / "mediapipe"
    tasks_py = mp_pkg / "tasks" / "python"
    processors = tasks_py / "components" / "processors"
    processors.mkdir(parents=True)
    (mp_pkg / "__init__.py").write_text(
        "import os\n"
        "print('import noise', end='', flush=True)\n"
        "os.write(1, b'raw import noise')\n"
        "class ImageFormat:\n"
        "    SRGB = 1\n"
        "class Image:\n"
        "    def __init__(self, image_format, data):\n"
        "        self.data = data\n"
    )
    (mp_pkg / "tasks" / "__init__.py").write_text("")
    (tasks_py / "__init__.py").write_text(
        "class BaseOptions:\n"
        "    def __init__(self, model_asset_path): self.path = model_asset_path\n"
        "class _Pt:\n"
        "    def __init__(self, x, y): self.x = x; self.y = y\n"
        "class _Gest:\n"
        "    category_name = 'Thumb_Up'\n"
        "    score = 0.9\n"
        "class _Result:\n"
        "    hand_landmarks = [[_Pt(0.5, 0.4)] * 10]\n"
        "    gestures = [[_Gest()]]\n"
        "class _Recognizer:\n"
        "    def recognize_for_video(self, image, millis):\n"
        "        import os\n"
        "        print('frame noise', end='', flush=True)\n"
        "        os.write(1, b'raw frame noise')\n"
        "        return _Result()\n"
        "class vision:\n"
        "    class RunningMode:\n"
        "        VIDEO = 1\n"
        "    class GestureRecognizerOptions:\n"
        "        def __init__(self, **kw): pass\n"
        "    class GestureRecognizer:\n"
        "        @staticmethod\n"
        "        def create_from_options(_opts):\n"
        "            import os\n"
        "            os.write(1, b'create noise')\n"
        "            return _Recognizer()\n"
    )
    (tasks_py / "components" / "__init__.py").write_text("")
    (processors / "__init__.py").write_text(
        "class ClassifierOptions:\n"
        "    def __init__(self, **kw): pass\n"
    )
    package_parent = str(Path(__file__).resolve().parents[1])
    env = dict(os.environ, PYTHONPATH=str(tmp_path) + os.pathsep + package_parent)
    proc = subprocess.Popen(
        [sys.executable, "-m", "desk_presence.hand_worker", "fake.task"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )
    try:
        buf = io.BytesIO()
        hands.write_frame(buf, np.zeros((16, 16, 3), dtype=np.uint8), 100)
        out, err = proc.communicate(input=buf.getvalue(), timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    lines = [line for line in out.decode("utf-8").splitlines() if line.strip()]
    assert proc.returncode == 0, err.decode("utf-8", "replace")
    assert len(lines) == 2
    assert json.loads(lines[0]) == {"ready": True}
    decoded = hands.decode_hands(lines[1])
    assert decoded is not None and decoded[0] == 100 and decoded[1][0].sign == "thumbs_up"
    err_text = err.decode("utf-8", "replace")
    assert "import noise" in err_text and "raw frame noise" in err_text


def test_a_worker_that_crashes_on_start_is_given_up_after_two_tries(tmp_path):
    # MediaPipe 1.x builds die with an illegal instruction on a Pi 4.
    script = tmp_path / "sigill.py"
    # Windows has no such signal: there, exit as a shell reports it (128 + 4).
    script.write_text(
        "import os, signal\n"
        "os.kill(os.getpid(), signal.SIGILL) if os.name == 'posix' else os._exit(132)\n"
    )
    now = [1000.0]
    tracker = HandTracker([sys.executable, str(script)], clock=lambda: now[0])
    picture = np.zeros((480, 640, 3), dtype=np.uint8)

    def crash_once():
        tracker.show(picture)
        proc = tracker.proc
        deadline = time.monotonic() + 10
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        while tracker.stopped_at != now[0] and time.monotonic() < deadline:
            time.sleep(0.02)  # the reader thread notes the stop, then why

    crash_once()
    assert "doesn't run on this processor" in tracker.why_not
    assert tracker.early_deaths == 1 and tracker.starts == 1
    assert not tracker.start()  # waits before trying again
    now[0] += hands.RESTART_SECONDS + 1
    crash_once()
    assert tracker.early_deaths == 2
    now[0] += 10_000
    assert not tracker.start()  # given up: gestures use the body points
    assert tracker.hands() is None


# --- Task 4: faster, more detailed hand tracking ---


def _pt(x: float, y: float):
    return SimpleNamespace(x=x, y=y)


def _transform_points(pts, *, mirror_x: bool = False, angle_deg: float = 0.0, cx: float = 0.5, cy: float = 0.6, scale: float = 0.15):
    rad = math.radians(angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    out = []
    for x, y in pts:
        if mirror_x:
            x = -x
        rx = x * ca - y * sa
        ry = x * sa + y * ca
        out.append(_pt(cx + rx * scale, cy + ry * scale))
    return out


def make_hand_landmarks(
    *,
    thumb: bool = False,
    index: bool = False,
    middle: bool = False,
    ring: bool = False,
    pinky: bool = False,
    thumb_style: str = "splayed",  # "splayed", "upright", "side_fist"
    mirror_x: bool = False,
    angle_deg: float = 0.0,
):
    """Build 21 anatomically scaled hand landmarks in local upright coordinates (y up is negative)."""
    pts: list[tuple[float, float]] = [(0.0, 0.0)] * 21
    pts[0] = (0.0, 0.0)  # wrist
    # Knuckles (MCPs) across the top of the palm.
    pts[5] = (-0.35, -0.95)  # index MCP
    pts[9] = (0.00, -1.00)   # middle MCP (palm_size == 1.0)
    pts[13] = (0.25, -0.92)  # ring MCP
    pts[17] = (0.45, -0.82)  # pinky MCP

    # Thumb: CMC, MCP, IP, TIP.
    pts[1] = (-0.25, -0.22)
    pts[2] = (-0.45, -0.45)
    if thumb:
        if thumb_style == "upright":
            pts[3] = (-0.58, -0.78)
            pts[4] = (-0.64, -1.08)
        else:
            pts[3] = (-0.72, -0.68)
            pts[4] = (-0.95, -0.85)
    else:
        if thumb_style == "side_fist":
            pts[3] = (-0.55, -0.72)
            pts[4] = (-0.38, -0.85)
        else:
            pts[3] = (-0.20, -0.75)
            pts[4] = (0.10, -0.82)

    specs = (
        (index, 5, 6, 7, 8, (-0.35, -0.95), (-0.40, -1.35), (-0.43, -1.60), (-0.46, -1.82)),
        (middle, 9, 10, 11, 12, (0.00, -1.00), (0.00, -1.42), (0.00, -1.68), (0.00, -1.92)),
        (ring, 13, 14, 15, 16, (0.25, -0.92), (0.28, -1.30), (0.30, -1.55), (0.32, -1.76)),
        (pinky, 17, 18, 19, 20, (0.45, -0.82), (0.50, -1.08), (0.53, -1.25), (0.55, -1.40)),
    )
    for is_up, mcp_i, pip_i, dip_i, tip_i, mcp, pip, dip, tip in specs:
        pts[mcp_i] = mcp
        if is_up:
            pts[pip_i], pts[dip_i], pts[tip_i] = pip, dip, tip
        else:
            # Curled back toward the palm/wrist.
            pts[pip_i] = (mcp[0], mcp[1] - 0.15)
            pts[dip_i] = (mcp[0], mcp[1] + 0.05)
            pts[tip_i] = (mcp[0], mcp[1] + 0.25)

    return _transform_points(pts, mirror_x=mirror_x, angle_deg=angle_deg)


# 1. Smaller input image.

def test_downscale_shrinks_large_frames_and_preserves_small_crops():
    bgr = np.zeros((480, 640, 3), dtype=np.uint8)
    bgr[0, 0] = (11, 22, 33)
    small = hands.downscale(bgr, 256)
    assert small.shape == (192, 256, 3)
    assert tuple(small[0, 0]) == (11, 22, 33)

    half = hands.downscale(bgr, 320)
    assert half.shape == (240, 320, 3)

    bgra = np.zeros((480, 640, 4), dtype=np.uint8)
    assert hands.downscale(bgra, 256).shape == (192, 256, 3)

    crop = np.zeros((100, 120, 3), dtype=np.uint8)
    assert hands.downscale(crop, 256).shape == (100, 120, 3)

    grey = np.zeros((480, 640), dtype=np.uint8)
    assert hands.downscale(grey, 160).shape == (120, 160)

    empty = np.zeros((0, 0, 3), dtype=np.uint8)
    assert hands.downscale(empty, 256).shape == (0, 0, 3)


def test_tracker_sends_downscaled_input_and_preserves_full_frame_coords(tmp_path):
    worker = tmp_path / "size_worker.py"
    worker.write_text(textwrap.dedent("""
        import sys
        from desk_presence.hands import Hand, encode_hands, read_frame
        print('{"ready": true}', flush=True)
        while True:
            got = read_frame(sys.stdin.buffer)
            if got is None:
                break
            image, millis = got
            h, w = image.shape[:2]
            # Report height/1000 and width/1000 via x, y to prove exact frame size received.
            print(encode_hands(millis, [
                Hand(w / 1000.0, h / 1000.0, 0.5, 0.5, 0.1, "palm", 0.9, fingers=5, box=(0.4, 0.4, 0.6, 0.6))
            ]), flush=True)
    """))
    now = [10.0]
    tracker = HandTracker(
        [sys.executable, str(worker)], fps=50, clock=lambda: now[0],
        input_size=160, roi_enabled=False, smooth_window=1,
    )
    picture = np.zeros((480, 640, 3), dtype=np.uint8)
    try:
        tracker.start()
        assert tracker._ready.wait(timeout=10)
        tracker.show(picture, now=now[0])
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            r = tracker.reading(now[0])
            if r is not None and r.frames_processed >= 1:
                break
            time.sleep(0.01)
        reading = tracker.reading(now[0])
        assert reading is not None and reading.hands
        assert math.isclose(reading.hands[0].x, 0.160, abs_tol=0.002)
        assert math.isclose(reading.hands[0].y, 0.120, abs_tol=0.002)
        assert reading.fingers == (5,)
    finally:
        tracker.stop()


# 2. Pose-gated invocation & missing-wrist fallbacks.

def test_pose_wrist_state_classifies_raised_low_and_missing():
    assert hands.pose_wrist_state(body()) == "low"
    assert hands.pose_wrist_state(body(right=(0.75, 0.35))) == "raised"
    assert hands.pose_wrist_state(body(left=(0.30, 0.65))) == "raised"  # chest-level sign
    assert hands.pose_wrist_state(body(right=(0.58, 0.42))) == "raised"  # hand at ear
    assert hands.pose_wrist_state(no_wrists()) == "missing"
    assert hands.pose_wrist_state(dropped(body(), 10)) == "missing"  # one wrist hidden
    assert hands.pose_wrist_state(None) == "missing"

    # Shoulders missing, estimated from ears + nose.
    assert hands.pose_wrist_state(dropped(body(right=(0.75, 0.35)), 5, 6)) == "raised"
    assert hands.pose_wrist_state(dropped(body(), 5, 6)) == "low"

    # Elbow raised above shoulder counts as raised even when wrists are missing.
    pts = list(no_wrists().keypoints)
    pts[8] = (0.70, SHOULDER_Y - 0.05, 0.6)
    assert hands.pose_wrist_state(Person(pts)) == "raised"


def _make_counting_worker(tmp_path: Path, *, return_hand: bool = True) -> Path:
    script = tmp_path / "count_worker.py"
    hand_expr = '[Hand(0.7, 0.35, 0.7, 0.42, 0.1, "thumbs_up", 0.9, fingers=1, box=(0.62, 0.25, 0.78, 0.45))]' if return_hand else "[]"
    script.write_text(textwrap.dedent(f"""
        import sys
        from desk_presence.hands import Hand, encode_hands, read_frame
        print('{{"ready": true}}', flush=True)
        while True:
            got = read_frame(sys.stdin.buffer)
            if got is None:
                break
            _image, millis = got
            print(encode_hands(millis, {hand_expr}), flush=True)
    """))
    return script


def _wait_processed(tracker: HandTracker, target: int, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = tracker.reading()
        if r is not None and r.frames_processed >= target:
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {target} processed frames")


def test_pose_gate_skips_low_wrists_runs_when_raised_and_honors_grace(tmp_path):
    worker = _make_counting_worker(tmp_path, return_hand=True)
    now = [10.0]
    tracker = HandTracker(
        [sys.executable, str(worker)], fps=10.0, clock=lambda: now[0],
        pose_gate=True, gate_grace_seconds=1.0, roi_enabled=False, smooth_window=1,
    )
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    try:
        tracker.start()
        assert tracker._ready.wait(timeout=10)
        # Resting wrists: skipped completely.
        for _ in range(5):
            tracker.show(img, now=now[0], person=body())
            now[0] += 0.1
        reading = tracker.reading(now[0])
        assert reading is not None
        assert reading.frames_processed == 0
        assert reading.gate_checks == 5 and reading.gate_skips == 5
        assert math.isclose(reading.gate_skip_rate, 1.0)
        assert reading.pose_state == "low"

        # Raise right wrist: immediately invokes worker.
        tracker.show(img, now=now[0], person=body(right=(0.75, 0.35)))
        _wait_processed(tracker, 1)
        assert tracker.hands(now[0])

        # Lower wrists immediately, still inside 1.0s grace window -> keeps running!
        now[0] += 0.2
        tracker.show(img, now=now[0], person=body())
        _wait_processed(tracker, 2)

        # Past grace window -> low wrists are skipped again.
        now[0] += 2.0
        before_skips = tracker.reading(now[0]).gate_skips
        tracker.show(img, now=now[0], person=body())
        after = tracker.reading(now[0])
        assert after.frames_processed == 2
        assert after.gate_skips == before_skips + 1
    finally:
        tracker.stop()


def test_pose_gate_missing_wrist_modes_probe_allow_and_skip(tmp_path):
    empty_worker = _make_counting_worker(tmp_path, return_hand=False)
    img = np.zeros((480, 640, 3), dtype=np.uint8)

    # "skip" mode ignores missing-wrist frames.
    now = [10.0]
    t_skip = HandTracker(
        [sys.executable, str(empty_worker)], fps=10.0, clock=lambda: now[0],
        pose_gate=True, missing_wrist_mode="skip",
    )
    try:
        t_skip.start()
        assert t_skip._ready.wait(timeout=10)
        for _ in range(5):
            t_skip.show(img, now=now[0], person=no_wrists())
            now[0] += 0.1
        r = t_skip.reading(now[0])
        assert r.frames_processed == 0 and r.gate_skips == 5
    finally:
        t_skip.stop()

    # "allow" mode runs full fps even when wrists are missing.
    now = [10.0]
    t_allow = HandTracker(
        [sys.executable, str(empty_worker)], fps=10.0, clock=lambda: now[0],
        pose_gate=True, missing_wrist_mode="allow",
    )
    try:
        t_allow.start()
        assert t_allow._ready.wait(timeout=10)
        for expected in range(1, 4):
            t_allow.show(img, now=now[0], person=no_wrists())
            _wait_processed(t_allow, expected)
            now[0] += 0.1
        r = t_allow.reading(now[0])
        assert r.frames_processed == 3 and r.gate_skips == 0
    finally:
        t_allow.stop()

    # "probe" mode checks slowly at idle_fps (2 Hz vs 10 Hz -> ~80% skipped),
    # then immediately speeds up to full fps once a hand is seen.
    hand_worker_script = _make_counting_worker(tmp_path, return_hand=False)
    now = [10.0]
    t_probe = HandTracker(
        [sys.executable, str(hand_worker_script)], fps=10.0, clock=lambda: now[0],
        pose_gate=True, missing_wrist_mode="probe", idle_fps=2.0,
    )
    try:
        t_probe.start()
        assert t_probe._ready.wait(timeout=10)
        # 10 slots at 0.1s intervals -> probes at t=10.0 and t=10.5 (2 processed, 8 skipped).
        processed = 0
        for i in range(10):
            t_probe.show(img, now=now[0], person=no_wrists())
            if i in (0, 5):
                processed += 1
                _wait_processed(t_probe, processed)
            now[0] += 0.1
        r = t_probe.reading(now[0])
        assert r.frames_processed == 2
        assert r.gate_checks == 10 and r.gate_skips == 8
        assert math.isclose(r.gate_skip_rate, 0.8)
    finally:
        t_probe.stop()

    # Once a probe frame DOES spot a hand, the grace window immediately lifts throttling to full fps!
    seen_worker = _make_counting_worker(tmp_path, return_hand=True)
    now = [10.0]
    t_probe_hit = HandTracker(
        [sys.executable, str(seen_worker)], fps=10.0, clock=lambda: now[0],
        pose_gate=True, missing_wrist_mode="probe", idle_fps=2.0, gate_grace_seconds=1.0,
        roi_enabled=False, smooth_window=1,
    )
    try:
        t_probe_hit.start()
        assert t_probe_hit._ready.wait(timeout=10)
        for expected in range(1, 5):
            t_probe_hit.show(img, now=now[0], person=no_wrists())
            _wait_processed(t_probe_hit, expected)
            now[0] += 0.1
        r = t_probe_hit.reading(now[0])
        assert r.frames_processed == 4 and r.gate_skips == 0
    finally:
        t_probe_hit.stop()


def test_app_passes_merged_pose_person_to_hands_show(tmp_path):
    app, _, _, tracker = buddy(tmp_path)
    raised = body(right=(0.75, 0.35))
    app.handle(Frame(2.0, [raised], 100.0, image=np.zeros((480, 640, 3), dtype=np.uint8)))
    assert tracker.last_person is not None
    assert math.isclose(tracker.last_person.keypoints[10][1], 0.35)


# 3. Hand ROI / bounding-box reuse & remapping.

def test_roi_compute_sticky_and_remap_math():
    px_box, norm = hands.compute_roi((0.70, 0.28, 0.80, 0.42), 640, 480, padding=0.5)
    assert 0 <= px_box[0] < px_box[2] <= 640
    assert 0 <= px_box[1] < px_box[3] <= 480
    assert norm == (px_box[0] / 640, px_box[1] / 480, px_box[2] / 640, px_box[3] / 480)
    assert (norm[2] - norm[0]) * (norm[3] - norm[1]) < 0.80

    # Wide box covering almost the entire frame skips ROI.
    assert hands.compute_roi((0.05, 0.05, 0.95, 0.95), 640, 480, padding=0.5) is None
    # Tiny frame skips ROI.
    assert hands.compute_roi((0.4, 0.4, 0.5, 0.5), 16, 16) is None

    # Sticky ROI holds while hand stays comfortably inside, triggers recenter near edge.
    assert hands.roi_contains_box(norm, (0.71, 0.29, 0.81, 0.43))
    assert not hands.roi_contains_box(norm, (norm[2] - 0.02, 0.29, norm[2], 0.43))
    # Edge-anchored ROI (rx1 == 1.0) doesn't thrash when hand touches the frame edge.
    edge_roi = (0.6, 0.2, 1.0, 0.6)
    assert hands.roi_contains_box(edge_roi, (0.85, 0.35, 1.0, 0.48))

    # Remap crop-normalized coordinates cleanly back into full-frame [0, 1].
    roi = (0.5, 0.25, 0.9, 0.75)  # rw=0.4, rh=0.5
    local = Hand(0.5, 0.4, 0.5, 0.6, 0.2, "victory", 0.92, fingers=2, box=(0.25, 0.2, 0.75, 0.8), handedness="right")
    mapped = hands.remap_hand(local, roi)
    assert math.isclose(mapped.x, 0.70)
    assert math.isclose(mapped.y, 0.45)
    assert math.isclose(mapped.wrist_x, 0.70)
    assert math.isclose(mapped.wrist_y, 0.55)
    assert math.isclose(mapped.size, 0.2 * math.sqrt(0.4 * 0.5))
    assert mapped.box == (pytest.approx(0.60), pytest.approx(0.35), pytest.approx(0.80), pytest.approx(0.65))
    assert mapped.fingers == 2 and mapped.handedness == "right"

    # Out-of-bounds crop coords clamp cleanly to [0, 1].
    oob = hands.remap_hand(Hand(1.5, -0.2, 1.2, -0.1, 0.1, None, 0.0, box=(-0.1, -0.1, 1.2, 1.2)), (0.8, 0.0, 1.0, 0.5))
    assert 0.0 <= oob.x <= 1.0 and 0.0 <= oob.y <= 1.0
    assert all(0.0 <= v <= 1.0 for v in oob.box)


def test_tracker_roi_reuse_miss_fallback_and_periodic_refresh(tmp_path):
    # Fake detector: finds bright green (>=200) blobs as hands in whatever image it receives,
    # and logs each received frame's dimensions to a file so the test can assert full vs ROI!
    log_file = tmp_path / "shapes.jsonl"
    worker = tmp_path / "blob_worker.py"
    worker.write_text(textwrap.dedent(f"""
        import json, sys
        import numpy as np
        from desk_presence.hands import Hand, encode_hands, read_frame
        log_path = {str(log_file)!r}
        print('{{"ready": true}}', flush=True)
        while True:
            got = read_frame(sys.stdin.buffer)
            if got is None:
                break
            image, millis = got
            h, w = image.shape[:2]
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps([h, w]) + "\\n")
            found = []
            # Channel 1 (>=200) = hand A, Channel 2 (>=200) = hand B.
            for ch, sign, fingers in ((1, "thumbs_up", 1), (2, "victory", 2)):
                ys, xs = np.nonzero(image[:, :, ch] >= 200)
                if len(xs) >= 4:
                    x0, x1 = float(xs.min()) / w, float(xs.max() + 1) / w
                    y0, y1 = float(ys.min()) / h, float(ys.max() + 1) / h
                    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
                    found.append(Hand(cx, cy, cx, min(1.0, cy + 0.05), (x1 - x0) * 0.5,
                                      sign, 0.9, fingers=fingers, box=(x0, y0, x1, y1)))
            print(encode_hands(millis, found), flush=True)
    """))

    def make_scene(hand_a: bool = True, hand_b: bool = False) -> np.ndarray:
        frame_img = np.zeros((480, 640, 3), dtype=np.uint8)
        if hand_a:
            # Hand A around full-frame x=0.75 (448..512), y=0.35 (144..192).
            frame_img[144:192, 448:512, 1] = 255
        if hand_b:
            # Hand B far away around full-frame x=0.20 (96..160), y=0.35 (144..192).
            frame_img[144:192, 96:160, 2] = 255
        return frame_img

    now = [10.0]
    tracker = HandTracker(
        [sys.executable, str(worker)], fps=20.0, clock=lambda: now[0],
        input_size=256, pose_gate=False, roi_enabled=True, roi_padding=0.5,
        roi_refresh_frames=3, smooth_window=1,
    )
    try:
        tracker.start()
        assert tracker._ready.wait(timeout=10)

        # Frame 1: full frame (192x256) finds Hand A at (0.75, 0.35).
        tracker.show(make_scene(hand_a=True), now=now[0])
        _wait_processed(tracker, 1)
        r1 = tracker.reading(now[0])
        assert len(r1.hands) == 1
        assert math.isclose(r1.hands[0].x, 0.75, abs_tol=0.03)
        assert math.isclose(r1.hands[0].y, 0.35, abs_tol=0.03)
        assert not r1.last_used_roi

        # Frames 2 & 3: ROI cropped around Hand A, still maps back to full-frame (0.75, 0.35)!
        # Even though Hand B appears on Frame 3, ROI only sees Hand A until refresh on Frame 4.
        now[0] += 0.1
        tracker.show(make_scene(hand_a=True), now=now[0])
        _wait_processed(tracker, 2)
        r2 = tracker.reading(now[0])
        assert r2.last_used_roi and r2.roi_attempts == 1 and r2.roi_hits == 1
        assert math.isclose(r2.hands[0].x, 0.75, abs_tol=0.03)
        assert math.isclose(r2.hands[0].y, 0.35, abs_tol=0.03)

        now[0] += 0.1
        tracker.show(make_scene(hand_a=True, hand_b=True), now=now[0])
        _wait_processed(tracker, 3)
        r3 = tracker.reading(now[0])
        assert r3.last_used_roi and r3.roi_attempts == 2 and r3.roi_hits == 2

        # Frame 4 (roi_refresh_frames == 3 -> 1 full + 2 ROI -> refresh full frame!):
        # catches BOTH Hand A and Hand B!
        now[0] += 0.1
        tracker.show(make_scene(hand_a=True, hand_b=True), now=now[0])
        _wait_processed(tracker, 4)
        r4 = tracker.reading(now[0])
        assert not r4.last_used_roi
        assert len(r4.hands) == 2
        xs = sorted(h.x for h in r4.hands)
        assert math.isclose(xs[0], 0.20, abs_tol=0.03)
        assert math.isclose(xs[1], 0.75, abs_tol=0.03)

        # Now track single Hand A again, then make it disappear on an ROI frame -> miss!
        now[0] += 0.1
        tracker.show(make_scene(hand_a=True, hand_b=False), now=now[0])
        _wait_processed(tracker, 5)
        now[0] += 0.1
        tracker.show(make_scene(hand_a=False, hand_b=False), now=now[0])
        _wait_processed(tracker, 6)
        r6 = tracker.reading(now[0])
        assert r6.last_used_roi and r6.hands == ()
        # After miss, Frame 7 MUST immediately fall back to full frame and catch Hand B!
        now[0] += 0.1
        tracker.show(make_scene(hand_a=False, hand_b=True), now=now[0])
        _wait_processed(tracker, 7)
        r7 = tracker.reading(now[0])
        assert not r7.last_used_roi
        assert len(r7.hands) == 1 and math.isclose(r7.hands[0].x, 0.20, abs_tol=0.03)
        assert r7.roi_hit_rate < 1.0 and r7.roi_hits >= 2
        assert r7.fps > 0.0

        shapes = [json.loads(line) for line in log_file.read_text().splitlines()]
        assert shapes[0] == [192, 256]  # full frame
        # ROI frames (index 1, 2) have strictly fewer pixels than full frame (192x256).
        assert shapes[1][0] * shapes[1][1] < 192 * 256
        assert shapes[2][0] * shapes[2][1] < 192 * 256
        assert shapes[3] == [192, 256]  # periodic refresh full frame
        assert shapes[6] == [192, 256]  # post-miss full frame
    finally:
        tracker.stop()


def test_tracker_skips_roi_crop_when_worker_reports_no_bounding_box(tmp_path):
    script = tmp_path / "no_box_worker.py"
    script.write_text(FAKE_WORKER)
    now = [10.0]
    tracker = HandTracker(
        [sys.executable, str(script)], fps=50.0, clock=lambda: now[0],
        pose_gate=False, roi_enabled=True, smooth_window=1,
    )
    picture = np.zeros((480, 640, 3), dtype=np.uint8)
    picture[0, 0, 0] = 51
    try:
        tracker.start()
        assert tracker._ready.wait(timeout=10)
        for expected in range(1, 4):
            tracker.show(picture, now=now[0])
            _wait_processed(tracker, expected)
            r = tracker.reading(now[0])
            assert r is not None and not r.last_used_roi and r.roi_attempts == 0
            assert math.isclose(r.hands[0].x, 0.2, abs_tol=0.01)
            now[0] += 0.05
    finally:
        tracker.stop()


# 4. Multi-frame temporal smoothing.

def test_hand_smoother_suppresses_flicker_and_uses_hysteresis():
    s = HandSmoother(window=4)
    t = 0.0
    # Steady thumbs_up with 1-frame flicker to None or wrong sign stays thumbs_up.
    for sign, score, fingers in (
        ("thumbs_up", 0.9, 1),
        ("thumbs_up", 0.8, 1),
        (None, 0.0, 0),
        ("thumbs_up", 0.9, 1),
    ):
        t += 0.1
        out = s.update([Hand(0.7, 0.35, 0.7, 0.4, 0.1, sign, score, fingers=fingers)], t)
        assert out[0].sign == "thumbs_up"
        assert out[0].fingers == 1

    # Transition from thumbs_up to palm: 2-vs-2 tie holds thumbs_up (hysteresis), 3rd switches!
    s2 = HandSmoother(window=4)
    for i in range(4):
        s2.update([Hand(0.7, 0.35, 0.7, 0.4, 0.1, "thumbs_up", 0.9, fingers=1)], i * 0.1)
    assert s2.update([Hand(0.7, 0.35, 0.7, 0.4, 0.1, "palm", 0.9, fingers=5)], 0.4)[0].sign == "thumbs_up"
    tie = s2.update([Hand(0.7, 0.35, 0.7, 0.4, 0.1, "palm", 0.9, fingers=5)], 0.5)[0]
    assert tie.sign == "thumbs_up" and tie.fingers == 1
    switched = s2.update([Hand(0.7, 0.35, 0.7, 0.4, 0.1, "palm", 0.9, fingers=5)], 0.6)[0]
    assert switched.sign == "palm" and switched.fingers == 5

    # Two hands swapping order preserve independent smoothing histories.
    s3 = HandSmoother(window=3)
    left = Hand(0.25, 0.35, 0.25, 0.4, 0.1, "palm", 0.9, fingers=5, handedness="left")
    right = Hand(0.75, 0.35, 0.75, 0.4, 0.1, "victory", 0.9, fingers=2, handedness="right")
    s3.update([left, right], 0.0)
    s3.update([left, right], 0.1)
    # Swap order AND inject 1-frame flicker on both hands.
    swapped = s3.update([
        Hand(0.76, 0.35, 0.76, 0.4, 0.1, "fist", 0.8, fingers=0, handedness="right"),
        Hand(0.24, 0.35, 0.24, 0.4, 0.1, None, 0.0, fingers=4, handedness="left"),
    ], 0.2)
    assert swapped[0].sign == "victory" and swapped[0].fingers == 2
    assert swapped[1].sign == "palm" and swapped[1].fingers == 5

    # Stale slots expire cleanly after max_gap.
    fresh = s3.update([Hand(0.25, 0.35, 0.25, 0.4, 0.1, "point", 0.9, fingers=1, handedness="left")], 5.0)
    assert fresh[0].sign == "point" and fresh[0].fingers == 1

    # window=1 is pass-through.
    p = HandSmoother(window=1)
    raw = Hand(0.5, 0.5, 0.5, 0.55, 0.1, "fist", 0.7, fingers=0)
    assert p.update([raw], 0.0) == [raw]


def test_smoothed_signs_keep_gesture_hold_alive_across_wrong_sign_flicker():
    smoother = HandSmoother(window=5)
    d = detector()
    fired = []
    # Single-frame wrong-sign flickers ("fist") inside a thumbs_up hold would normally reset
    # GestureDetector's pose; temporal smoothing eliminates them cleanly.
    for i in range(13):
        t = round(i * 0.1, 3)
        raw_sign = "fist" if i in (3, 7) else "thumbs_up"
        smoothed = smoother.update([hand(sign=raw_sign, score=0.9)], t)
        g = d.update(no_wrists(), t, None, smoothed)
        if g:
            fired.append((t, g))
    assert fired == [(1.0, "thumbs_up")]


# 5. Finger counting (0-5) & hand_worker integration.

def test_count_fingers_0_to_5_across_orientations_and_handedness():
    cases = [
        (0, dict()),
        (0, dict(thumb_style="side_fist")),
        (1, dict(index=True)),
        (1, dict(thumb=True)),
        (1, dict(thumb=True, angle_deg=-90)),  # thumbs up (horizontal fist, thumb straight up)
        (1, dict(thumb=True, angle_deg=90)),   # thumbs down
        (2, dict(index=True, middle=True)),
        (3, dict(index=True, middle=True, ring=True)),
        (3, dict(thumb=True, index=True, middle=True)),
        (3, dict(thumb=True, index=True, pinky=True)),  # I love you
        (4, dict(index=True, middle=True, ring=True, pinky=True)),
        (5, dict(thumb=True, index=True, middle=True, ring=True, pinky=True)),
        (5, dict(thumb=True, index=True, middle=True, ring=True, pinky=True, thumb_style="upright")),
    ]
    for expected, kwargs in cases:
        for mirror_x, side in ((False, "right"), (True, "left")):
            pts = make_hand_landmarks(mirror_x=mirror_x, **kwargs)
            assert hands.count_fingers(pts, handedness=side) == expected, (expected, kwargs, side)
            # Works on tuples too, and when rotated 25 degrees.
            if "angle_deg" not in kwargs:
                tilted = make_hand_landmarks(mirror_x=mirror_x, angle_deg=25, **kwargs)
                assert hands.count_fingers(tilted, handedness=side) == expected
                as_tuples = [(p.x, p.y) for p in pts]
                assert hands.count_fingers(as_tuples, handedness=side) == expected


def test_count_fingers_edge_on_and_invalid_landmarks():
    # Incomplete, collapsed, or non-finite landmarks return None safely.
    assert hands.count_fingers([_pt(0.5, 0.5)] * 10) is None
    assert hands.count_fingers([_pt(0.5, 0.5)] * 21) is None
    bad = make_hand_landmarks(index=True)
    bad[8] = _pt(float("nan"), 0.2)
    assert hands.count_fingers(bad) is None
    assert hands.count_fingers(None) is None

    # Edge-on palm (index_mcp and pinky_mcp coincide in 2D) still counts extended thumb + index.
    edge = [(0.5, 0.7)] * 21
    edge[0] = (0.50, 0.70)
    edge[1] = (0.48, 0.65)
    edge[2] = (0.46, 0.60)
    edge[3] = (0.42, 0.53)
    edge[4] = (0.37, 0.45)  # extended thumb away from wrist & middle_mcp
    edge[5] = (0.50, 0.50)  # index MCP
    edge[6] = (0.50, 0.42)
    edge[7] = (0.50, 0.36)
    edge[8] = (0.50, 0.30)  # index extended
    edge[9] = (0.50, 0.50)
    edge[13] = (0.50, 0.50)
    edge[17] = (0.50, 0.50)  # collapsed palm width -> triggers edge-on branch
    for mcp, pip, dip, tip in ((9, 10, 11, 12), (13, 14, 15, 16), (17, 18, 19, 20)):
        edge[pip] = (0.50, 0.48)
        edge[dip] = (0.50, 0.52)
        edge[tip] = (0.50, 0.56)
    assert hands.count_fingers(edge, handedness="right") == 2


def test_hand_worker_hands_from_populates_fingers_box_and_handedness():
    pts = make_hand_landmarks(index=True, middle=True)
    bad_pts = make_hand_landmarks(index=True)
    bad_pts[4] = _pt(float("inf"), 0.5)
    fake_result = SimpleNamespace(
        hand_landmarks=[pts, bad_pts],
        gestures=[[SimpleNamespace(category_name="Victory", score=0.91)], []],
        handedness=[[SimpleNamespace(category_name="Right")], []],
    )
    found = hand_worker.hands_from(fake_result)
    assert len(found) == 1
    h = found[0]
    assert h.sign == "victory" and math.isclose(h.score, 0.91)
    assert h.fingers == 2
    assert h.handedness == "right"
    assert h.box is not None and len(h.box) == 4
    assert all(0.0 <= v <= 1.0 for v in h.box)
    assert h.box[0] < h.x < h.box[2] and h.box[1] < h.y < h.box[3]


# 6. Wire protocol, HandReading, hands-test formatter, and config hardening.

def test_encode_decode_hands_round_trips_details_and_rejects_bad_values():
    detailed = Hand(0.6, 0.4, 0.6, 0.48, 0.11, "victory", 0.88, fingers=2, box=(0.5, 0.25, 0.7, 0.55), handedness="left")
    line = hands.encode_hands(42, [detailed])
    assert hands.decode_hands(line) == (42, [detailed])

    # Malformed or out-of-range fields are rejected cleanly.
    for bad in (
        '{"t": true, "hands": []}',
        '{"t": 1, "hands": [{"x": 0.5, "y": 0.5, "wx": 0.5, "wy": 0.5, "size": 0.1, "fingers": 6}]}',
        '{"t": 1, "hands": [{"x": 0.5, "y": 0.5, "wx": 0.5, "wy": 0.5, "size": 0.1, "fingers": true}]}',
        '{"t": 1, "hands": [{"x": 0.5, "y": 0.5, "wx": 0.5, "wy": 0.5, "size": 0.1, "box": [0, 1]}]}',
        '{"t": 1, "hands": [{"x": true, "y": 0.5, "wx": 0.5, "wy": 0.5, "size": 0.1}]}',
    ):
        assert hands.decode_hands(bad) is None


def test_hand_reading_and_hands_test_formatter_without_hardware():
    empty = HandReading(hands=(), fingers=())
    line_empty = format_hands_status(empty)
    assert "no hands" in line_empty and "fps=0.0" in line_empty and "roi=0%(0/0)" in line_empty and "skip=0%(0/0)" in line_empty

    h = Hand(0.68, 0.35, 0.68, 0.42, 0.1, "victory", 0.91, fingers=2)
    reading = HandReading(
        hands=(h,), fingers=(2,), fps=12.4, frames_processed=20,
        roi_attempts=18, roi_hits=17, roi_hit_rate=17 / 18, roi_use_rate=18 / 20,
        gate_checks=50, gate_skips=20, gate_skip_rate=0.4, last_used_roi=True, pose_state="raised",
    )
    line = format_hands_status(reading)
    assert "victory (0.91) fingers=2" in line
    assert "fps=12.4" in line
    assert "roi=94%(17/18)" in line
    assert "skip=40%(20/50)" in line


def test_hands_test_cli_prints_fingers_and_stats_without_hardware(tmp_path, capsys):
    from desk_presence.__main__ import hands_test

    worker = _make_counting_worker(tmp_path, return_hand=True)
    settings = config.Settings()
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    created: list[HandTracker] = []

    orig_build = hands.build

    def ready_build(_g, min_pose_score=0.3):
        t = HandTracker(
            [sys.executable, str(worker)], fps=50.0, min_pose_score=min_pose_score,
            roi_enabled=False, smooth_window=1,
        )
        t.start()
        assert t._ready.wait(timeout=10)
        created.append(t)
        return t

    class FakeCamera:
        def frames(self, wants_images=lambda: True):
            yield Frame(0.1, [body(right=(0.75, 0.35))], 100.0, image=img)
            _wait_processed(created[0], 1)
            yield Frame(1.0, [body(right=(0.75, 0.35))], 100.0, image=img)

    hands.build = ready_build
    try:
        hands_test(settings, FakeCamera())
    finally:
        hands.build = orig_build
    assert created and not created[0].running
    out = capsys.readouterr().out
    assert "thumbs_up" in out and "fingers=1" in out and "fps=" in out and "roi=" in out and "skip=" in out


def test_new_hand_config_backward_compat_and_validation(tmp_path):
    # Older config without any of the new Task 4 keys (and with a low hand_fps) loads cleanly.
    old = tmp_path / "old.toml"
    old.write_text("[gestures]\nhand_tracking = true\nhand_fps = 1.0\n")
    loaded = config.load(old)
    assert loaded.gestures.hand_fps == 1.0
    assert loaded.gestures.hand_input_size == 320
    assert loaded.gestures.hand_pose_gate is True
    assert loaded.gestures.hand_missing_wrist_mode == "probe"
    assert loaded.gestures.hand_roi_refresh_frames == 10
    assert loaded.gestures.hand_smooth_window == 3

    # build() passes all configured options into HandTracker.
    tracker = hands.build(loaded.gestures, min_pose_score=0.35)
    assert tracker is not None
    assert tracker.input_size == 320 and tracker.min_pose_score == 0.35
    assert tracker.pose_gate is True and tracker.missing_wrist_mode == "probe"
    assert tracker.roi_refresh_frames == 10 and tracker.smooth_window == 3

    # Reject bool, nan, inf, bad enums, and out-of-range values.
    bad_configs = (
        "[gestures]\nhand_fps = nan\n",
        "[gestures]\nhand_fps = inf\n",
        "[gestures]\nhand_input_size = 32\n",
        "[gestures]\nhand_input_size = 4000\n",
        "[gestures]\nhand_input_size = true\n",
        "[gestures]\nhand_pose_gate = 1\n",
        "[gestures]\nhand_missing_wrist_mode = 'always'\n",
        "[gestures]\nhand_idle_fps = 0\n",
        "[gestures]\nhand_idle_fps = nan\n",
        "[gestures]\nhand_idle_fps = -1.0\n",
        "[gestures]\nhand_gate_grace_seconds = -0.5\n",
        "[gestures]\nhand_gate_grace_seconds = inf\n",
        "[gestures]\nhand_roi_enabled = 'yes'\n",
        "[gestures]\nhand_roi_padding = -0.1\n",
        "[gestures]\nhand_roi_padding = 5.0\n",
        "[gestures]\nhand_roi_padding = nan\n",
        "[gestures]\nhand_roi_refresh_frames = 0\n",
        "[gestures]\nhand_roi_refresh_frames = true\n",
        "[gestures]\nhand_smooth_window = 0\n",
        "[gestures]\nhand_smooth_window = 50\n",
        "[gestures]\nhand_smooth_window = false\n",
    )
    cfg = tmp_path / "bad.toml"
    for bad in bad_configs:
        cfg.write_text(bad)
        with pytest.raises(ValueError, match="."):
            config.load(cfg)

    # Direct HandTracker construction also rejects invalid values.
    for kw in (
        dict(fps=float("nan")),
        dict(fps=True),
        dict(input_size=32),
        dict(input_size=True),
        dict(missing_wrist_mode="bogus"),
        dict(idle_fps=0.0),
        dict(gate_grace_seconds=-1.0),
        dict(roi_padding=float("inf")),
        dict(roi_refresh_frames=0),
        dict(smooth_window=0),
    ):
        with pytest.raises(ValueError):
            HandTracker(["python", "-m", "x"], **kw)


def test_hands_raw_returns_unsmoothed_hands_with_freshness(tmp_path):
    worker = tmp_path / "flip_worker.py"
    worker.write_text(textwrap.dedent("""
        import sys
        from desk_presence.hands import Hand, encode_hands, read_frame
        print('{"ready": true}', flush=True)
        signs = ["fist", "fist", "fist", "palm"]
        i = 0
        while True:
            got = read_frame(sys.stdin.buffer)
            if got is None:
                break
            _image, millis = got
            sign = signs[min(i, len(signs) - 1)]
            i += 1
            print(encode_hands(millis, [Hand(0.7, 0.35, 0.7, 0.42, 0.1, sign, 0.9)]), flush=True)
    """))
    now = [10.0]
    tracker = HandTracker(
        [sys.executable, str(worker)], fps=50.0, clock=lambda: now[0],
        pose_gate=False, roi_enabled=False, smooth_window=5,
    )
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    assert tracker.hands_raw(now[0]) is None
    try:
        tracker.start()
        assert tracker._ready.wait(timeout=10)
        for expected in range(1, 5):
            tracker.show(img, now=now[0])
            _wait_processed(tracker, expected)
            now[0] += 0.05
        # 3 fists then 1 palm: smoothed view stays "fist", raw view immediately sees "palm".
        assert tracker.hands(now[0])[0].sign == "fist"
        assert tracker.hands_raw(now[0])[0].sign == "palm"
        # Stale raw results expire with the same FRESH_SECONDS semantics as hands().
        assert tracker.hands_raw(now[0] + hands.FRESH_SECONDS + 1.0) == []
    finally:
        tracker.stop()
    assert tracker.hands_raw(now[0]) is None


# --- Low-light reliability & repeatability ---


def test_enhance_low_light_boosts_dim_frames_and_leaves_bright_or_flat_untouched():
    from desk_presence.worker import enhance_low_light

    rng = np.random.default_rng(7)
    dim = np.full((192, 256, 3), 22, dtype=np.int16)
    dim[60:140, 100:170] = 48  # dim hand patch
    dim += rng.integers(-2, 3, dim.shape, dtype=np.int16)
    dim_u8 = np.clip(dim, 0, 255).astype(np.uint8)

    lit = enhance_low_light(dim_u8)
    assert lit.shape == dim_u8.shape and lit.dtype == np.uint8
    assert 90.0 <= float(lit.mean()) <= 145.0
    bg_lit = float(lit[10:40, 10:40].mean())
    hand_lit = float(lit[80:120, 120:150].mean())
    assert hand_lit - bg_lit > 48 - 22  # contrast separation preserved and expanded

    # 2D grayscale support.
    grey_lit = enhance_low_light(dim_u8[:, :, 0])
    assert grey_lit.shape == (192, 256) and grey_lit.dtype == np.uint8
    assert float(grey_lit.mean()) > float(dim_u8[:, :, 0].mean()) * 2.5

    # No-ops: bright frame, all-black frame, uniform flat frame, empty frame.
    bright = np.full((64, 64, 3), 130, dtype=np.uint8)
    bright[:32] = 100
    assert enhance_low_light(bright) is bright

    black = np.zeros((64, 64, 3), dtype=np.uint8)
    assert enhance_low_light(black) is black

    flat_dim = np.full((64, 64, 3), 30, dtype=np.uint8)
    assert enhance_low_light(flat_dim) is flat_dim

    empty = np.zeros((0, 0, 3), dtype=np.uint8)
    assert enhance_low_light(empty) is empty


def test_low_light_hand_worker_thresholds_and_sign_score():
    assert (hand_worker.MIN_HAND, hand_worker.MIN_TRACK, hand_worker.MIN_SIGN) == (0.35, 0.35, 0.40)
    # Default GestureSettings accepts dim-confidence sign (0.52) and still rejects 0.40.
    assert [g for _, g in play(detector(), [[hand(sign="thumbs_up", score=0.52)]] * 12)] == ["thumbs_up"]
    assert play(detector(), [[hand(sign="thumbs_up", score=0.40)]] * 12) == []


def test_dim_light_shoulder_dropout_preserves_hand_sign_hold_and_wave():
    d = detector()
    no_body_pts = Person([(0.0, 0.0, 0.0)] * 17)

    # First frames establish valid body geometry, then shoulders/ears vanish during dim flicker.
    fired = []
    for i in range(12):
        t = round(i * 0.1, 3)
        p = no_wrists() if i < 2 else no_body_pts
        g = d.update(p, t, None, [hand(sign="thumbs_up", score=0.65)])
        if g:
            fired.append((t, g))
    assert [g for _, g in fired] == ["thumbs_up"]

    # Same resilience for "love" and hand-based waves when body pose briefly drops out.
    d_love = detector()
    fired_love = []
    for i in range(10):
        t = round(i * 0.1, 3)
        p = no_wrists() if i < 2 else no_body_pts
        g = d_love.update(p, t, None, [hand(sign="love", score=0.65)])
        if g:
            fired_love.append((t, g))
    assert [g for _, g in fired_love] == ["love"]

    d_wave = detector()
    fired_wave = []
    for i in range(18):
        t = round(i * 0.1, 3)
        p = no_wrists() if i < 2 else no_body_pts
        hx = 0.75 + 0.1 * math.sin(2 * math.pi * 1.5 * t)
        g = d_wave.update(p, t, None, [hand(x=hx)])
        if g:
            fired_wave.append(g)
    assert fired_wave == ["wave"]

    # Once person is None past grace_seconds, cached geometry clears so stale signs cannot fire.
    d_wave.update(None, 5.0, None, None)
    assert d_wave._last_measure is None
    assert d_wave.update(no_body_pts, 5.1, None, [hand(sign="thumbs_up", score=0.9)]) is None


def test_classify_landmarks_sign_all_signs_and_air_macro_safety():
    assert hands.DEFAULT_INPUT_SIZE == 320

    # All 6 unambiguous signs across right & left hands (and moderate tilt where upright).
    cases = [
        (("thumbs_up", 0.65), dict(thumb=True, thumb_style="upright")),
        (("thumbs_up", 0.65), dict(thumb=True, angle_deg=90), dict(thumb=True, angle_deg=-90)),
        (("point", 0.65), dict(index=True)),
        (("victory", 0.65), dict(index=True, middle=True)),
        (("love", 0.68), dict(thumb=True, index=True, pinky=True)),
        (("palm", 0.65), dict(thumb=True, index=True, middle=True, ring=True, pinky=True)),
        (("fist", 0.65), dict()),
        (("fist", 0.65), dict(thumb_style="side_fist")),
    ]
    for case in cases:
        expected = case[0]
        right_kw = case[1]
        left_kw = case[2] if len(case) > 2 else right_kw
        for mirror_x, side, kw in ((False, "right", right_kw), (True, "left", left_kw)):
            pts = make_hand_landmarks(mirror_x=mirror_x, **kw)
            assert hands.classify_landmarks_sign(pts, handedness=side) == expected, (expected, side, kw)
            if "angle_deg" not in kw:
                tilted = make_hand_landmarks(mirror_x=mirror_x, angle_deg=20, **kw)
                assert hands.classify_landmarks_sign(tilted, handedness=side) == expected
                as_tuples = [(p.x, p.y) for p in pts]
                assert hands.classify_landmarks_sign(as_tuples, handedness=side) == expected

    # Thumbs down (pointing downward) must not trigger thumbs_up.
    assert hands.classify_landmarks_sign(
        make_hand_landmarks(thumb=True, angle_deg=-90), handedness="right"
    ) == (None, 0.0)
    assert hands.classify_landmarks_sign(
        make_hand_landmarks(thumb=True, mirror_x=True, angle_deg=90), handedness="left"
    ) == (None, 0.0)

    # Unspread index+middle (tips close together) must not trigger victory.
    parallel_two = make_hand_landmarks(index=True, middle=True)
    scale = 0.15
    parallel_two[8] = _pt(parallel_two[12].x - 0.10 * scale, parallel_two[8].y)
    assert hands.classify_landmarks_sign(parallel_two, handedness="right") == (None, 0.0)

    # Air Macro poses MUST return (None, 0.0) so 3f=mic_mute and 4f=media_next stay unblocked.
    three_f = make_hand_landmarks(index=True, middle=True, ring=True)
    four_f = make_hand_landmarks(index=True, middle=True, ring=True, pinky=True)
    three_f_thumb = make_hand_landmarks(thumb=True, index=True, middle=True)
    for pose in (three_f, four_f, three_f_thumb):
        assert hands.classify_landmarks_sign(pose, handedness="right") == (None, 0.0)
        assert hands.classify_landmarks_sign(
            make_hand_landmarks(mirror_x=True, index=True, middle=True, ring=True), handedness="left"
        ) == (None, 0.0)
        assert hands.classify_landmarks_sign(
            make_hand_landmarks(mirror_x=True, index=True, middle=True, ring=True, pinky=True), handedness="left"
        ) == (None, 0.0)

    # Invalid / incomplete / collapsed landmarks safely return (None, 0.0).
    assert hands.classify_landmarks_sign(None) == (None, 0.0)
    assert hands.classify_landmarks_sign([_pt(0.5, 0.5)] * 10) == (None, 0.0)
    assert hands.classify_landmarks_sign([_pt(0.5, 0.5)] * 21) == (None, 0.0)
    bad = make_hand_landmarks(index=True)
    bad[8] = _pt(float("nan"), 0.2)
    assert hands.classify_landmarks_sign(bad) == (None, 0.0)


def test_hand_worker_hands_from_landmark_fallback():
    love_pts = make_hand_landmarks(thumb=True, index=True, pinky=True)
    palm_pts = make_hand_landmarks(thumb=True, index=True, middle=True, ring=True, pinky=True)
    three_pts = make_hand_landmarks(index=True, middle=True, ring=True)
    four_pts = make_hand_landmarks(index=True, middle=True, ring=True, pinky=True)

    # 1. Empty gestures -> landmark fallback supplies ("love", 0.68).
    res_empty = SimpleNamespace(
        hand_landmarks=[love_pts],
        gestures=[[]],
        handedness=[[SimpleNamespace(category_name="Right")]],
    )
    found_empty = hand_worker.hands_from(res_empty)
    assert len(found_empty) == 1
    assert found_empty[0].sign == "love"
    assert math.isclose(found_empty[0].score, 0.68)
    assert found_empty[0].fingers == 3

    # 2. Low-confidence canned gesture (0.3 < 0.45) -> landmark fallback overrides.
    res_low = SimpleNamespace(
        hand_landmarks=[palm_pts],
        gestures=[[SimpleNamespace(category_name="Pointing_Up", score=0.3)]],
        handedness=[[SimpleNamespace(category_name="Left")]],
    )
    found_low = hand_worker.hands_from(res_low)
    assert len(found_low) == 1
    assert found_low[0].sign == "palm"
    assert math.isclose(found_low[0].score, 0.65)
    assert found_low[0].fingers == 5

    # 3. Confident canned gesture (>= 0.45) is preserved without fallback override.
    res_ok = SimpleNamespace(
        hand_landmarks=[palm_pts],
        gestures=[[SimpleNamespace(category_name="Pointing_Up", score=0.5)]],
        handedness=[[SimpleNamespace(category_name="Right")]],
    )
    found_ok = hand_worker.hands_from(res_ok)
    assert found_ok[0].sign == "point" and math.isclose(found_ok[0].score, 0.5)

    # 4. 3f and 4f with empty gestures stay (None, 0.0) so Air Macros work unimpeded.
    res_macros = SimpleNamespace(
        hand_landmarks=[three_pts, four_pts],
        gestures=[[], []],
        handedness=[
            [SimpleNamespace(category_name="Right")],
            [SimpleNamespace(category_name="Left")],
        ],
    )
    found_macros = hand_worker.hands_from(res_macros)
    assert [(h.sign, h.score, h.fingers) for h in found_macros] == [
        (None, 0.0, 3),
        (None, 0.0, 4),
    ]
