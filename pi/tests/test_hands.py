"""Hand tracking: the worker link, the hand signs, and what Buddy does about them."""

import io
import math
import sys
import textwrap
import time

import numpy as np

from desk_presence import config, hands, protocol
from desk_presence.app import DeskPresence
from desk_presence.config import GestureSettings
from desk_presence.events import EventLog
from desk_presence.gestures import GestureDetector
from desk_presence.hands import Hand, HandTracker
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.pose import Frame, Person
from test_gestures import SHOULDER_Y, body, events, frames, sent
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
        self.running = True
        self.starts = 1
        self.why_not = ""
        self.stopped = False

    def show(self, image, now=None):
        self.shown += 1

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
