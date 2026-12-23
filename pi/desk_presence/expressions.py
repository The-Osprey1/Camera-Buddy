"""Your face, read when you look straight at Buddy: winks and smiles.

The body pose model knows where your head is but nothing about your eyelids or mouth,
so this crops a small picture of your head (from the pose points) a few times a second
and hands it to face_worker.py, which runs MediaPipe's face landmarker in the hand
tracking Python folder. The worker answers with a few numbers only: how closed each eye
is, how much you smile, and which way your head faces. Pictures stay in memory.

What Buddy does with them (see app.py and eyes.py):
- you look straight at Buddy for half a second: it smiles at you;
- you wink (one eye shut, the other open) while looking at it: it winks back;
- you smile at it for a moment: it grins and hops, with a heart.

To keep the Pi 4's processor free, it only runs while you sit there and your face is
roughly toward the camera (both eyes and the nose seen by the pose model), at `fps`
pictures a second (6 by default) of at most `input_size` pixels.
"""

from __future__ import annotations

import json
import logging
import math
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .hands import ILLEGAL_INSTRUCTION, MAX_STARTS, RESTART_SECONDS, downscale, write_frame
from .pose import LEFT_EAR, LEFT_EYE, LEFT_SHOULDER, NOSE, RIGHT_EAR, RIGHT_EYE, RIGHT_SHOULDER, Person

log = logging.getLogger(__name__)

# A reading older than this is ignored.
FRESH_SECONDS = 0.6


@dataclass(frozen=True)
class FaceReading:
    blink_a: float  # how closed one eye is, 0 open to 1 shut (eyeBlinkLeft)
    blink_b: float  # the other eye (eyeBlinkRight)
    smile: float  # 0 to 1
    turn: float  # 0.5 facing the camera; toward 0 or 1 as the head turns
    nod: float  # about 0.5 facing the camera; lower looking up, higher looking down
    gaze_away: float  # how far the eyes look off to a side, up or down (0 to 1)
    jaw_open: float = 0.0  # how wide the jaw is open (jawOpen, 0 to 1)

    @property
    def blink_left(self) -> float:
        return self.blink_a

    @property
    def blink_right(self) -> float:
        return self.blink_b

    @property
    def eye_closed(self) -> float:
        return min(self.blink_a, self.blink_b)


def _finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def decode(line: str) -> tuple[int, FaceReading | None] | None:
    """A result line from the worker: (time, reading or None for no face), or None for
    anything else."""
    try:
        data = json.loads(line)
        if not isinstance(data, dict) or "t" not in data:
            return None
        t = data["t"]
        if isinstance(t, bool) or not isinstance(t, int):
            return None
        face = data.get("face")
        if face is None:
            return t, None
        if not isinstance(face, dict):
            return None
        blink_a = face["blink_a"] if "blink_a" in face else face["blink_left"]
        blink_b = face["blink_b"] if "blink_b" in face else face["blink_right"]
        values = [blink_a, blink_b, face["smile"], face["turn"], face["nod"], face["gaze_away"]]
        if not all(_finite_number(v) for v in values):
            return None
        jaw_open = face.get("jaw_open", 0.0)
        if not _finite_number(jaw_open):
            return None
        for extra_key in ("blink_left", "blink_right", "eye_closed"):
            if extra_key in face and not _finite_number(face[extra_key]):
                return None
        return t, FaceReading(*(float(v) for v in values), jaw_open=float(jaw_open))
    except (ValueError, KeyError, TypeError):
        return None


def head_box(person: Person, width: int, height: int, min_score: float = 0.3) -> tuple[int, int, int, int] | None:
    """A square around the head in picture pixels, from the pose points, or None when
    the face isn't roughly toward the camera (both eyes and the nose not all seen)."""
    def pt(i):
        x, y, s = person.keypoints[i]
        return (x * width, y * height) if s >= min_score else None

    nose, eye_a, eye_b = pt(NOSE), pt(LEFT_EYE), pt(RIGHT_EYE)
    if nose is None or eye_a is None or eye_b is None:
        return None
    sizes = [4.0 * math.dist(eye_a, eye_b)]
    ear_a, ear_b = pt(LEFT_EAR), pt(RIGHT_EAR)
    if ear_a is not None and ear_b is not None:
        sizes.append(2.2 * math.dist(ear_a, ear_b))
    sh_a, sh_b = pt(LEFT_SHOULDER), pt(RIGHT_SHOULDER)
    if sh_a is not None and sh_b is not None:
        sizes.append(0.9 * math.dist(sh_a, sh_b))
    size = max(sizes)
    if size < 40:
        return None  # too far away to see an eyelid
    cx = (nose[0] + eye_a[0] + eye_b[0]) / 3
    cy = (nose[1] + (eye_a[1] + eye_b[1]) / 2) / 2 + 0.08 * size
    half = size / 2
    box = (max(0, int(cx - half)), max(0, int(cy - half)), min(width, int(cx + half)), min(height, int(cy + half)))
    if box[2] - box[0] < 32 or box[3] - box[1] < 32:
        return None
    return box


class ExpressionTracker:
    """Runs face_worker.py and keeps its latest reading."""

    def __init__(self, command: list[str], fps: float = 6.0, input_size: int = 192, clock=time.monotonic):
        self.command = command
        self.fps = float(fps)
        self.input_size = int(input_size)
        self.clock = clock
        self.proc: subprocess.Popen | None = None
        self.starts = 0
        self.stopped_at = float("-inf")
        self.retry_after = RESTART_SECONDS
        self.why_not = ""
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._busy = False
        self._sent_at = float("-inf")
        self._last_millis = -1
        self._result: tuple[float, FaceReading | None] = (float("-inf"), None)
        self.results = 0  # pictures read so far, for the log

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @property
    def active(self) -> bool:
        """True while the worker is running or still able to start."""
        return self.running or (self.starts < MAX_STARTS and not self.why_not)

    def start(self) -> bool:
        if self.running:
            return True
        if self.starts >= MAX_STARTS or self.clock() - self.stopped_at < self.retry_after:
            return False
        program = self.command[0]
        if os.sep in program and not Path(program).exists():
            self.why_not = f"{program} is missing (run sudo /opt/desk-presence/setup/get-hands.sh)"
            self.starts = MAX_STARTS
            log.info("Face expressions off: %s", self.why_not)
            return False
        model = self.command[-1]
        if os.sep in model and not Path(model).exists():
            self.why_not = f"{model} is missing (run sudo /opt/desk-presence/setup/get-hands.sh)"
            self.starts = MAX_STARTS
            log.info("Face expressions off: %s", self.why_not)
            return False
        self.starts += 1
        package_parent = str(Path(__file__).resolve().parent.parent)
        env = dict(os.environ, PYTHONPATH=package_parent, PYTHONUNBUFFERED="1")
        try:
            self.proc = subprocess.Popen(
                self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, env=env, cwd=package_parent,
            )
        except OSError as e:
            self.why_not = f"couldn't start the face worker: {e}"
            log.warning("Face expressions off: %s", self.why_not)
            self.stopped_at = self.clock()
            return False
        with self._lock:
            self._busy = False
            self._last_millis = -1
        self._ready.clear()
        threading.Thread(target=self._read, args=(self.proc,), daemon=True, name="face-expressions").start()
        log.info("Face expressions started (%s)", " ".join(self.command))
        return True

    def show(self, image: np.ndarray | None, box: tuple[int, int, int, int] | None, now: float | None = None) -> None:
        """Offer the camera's picture and where your head is in it. Skipped while busy,
        and at most `fps` a second."""
        if image is None or box is None:
            return
        now = self.clock() if now is None else now
        if not self.running and not self.start():
            return
        with self._lock:
            if self._busy and now - self._sent_at < 1.0:
                return
            if now - self._sent_at + 1e-9 < 1.0 / max(self.fps, 0.1):
                return
            self._busy = True
            self._sent_at = now
            millis = max(int(now * 1000), self._last_millis + 1)
            self._last_millis = millis
        x0, y0, x1, y1 = box
        small = downscale(image[y0:y1, x0:x1], self.input_size)
        proc = self.proc
        try:
            if proc is None or proc.stdin is None:
                raise BrokenPipeError("face worker stopped")
            write_frame(proc.stdin, small, millis)
        except (BrokenPipeError, OSError, ValueError, AttributeError):
            with self._lock:
                self._busy = False

    def reading(self, now: float | None = None) -> FaceReading | None:
        now = self.clock() if now is None else now
        with self._lock:
            seen_at, reading = self._result
        return reading if now - seen_at <= FRESH_SECONDS else None

    def latest(self, now: float | None = None) -> tuple[int, FaceReading | None]:
        """Return (result_seq, reading) where reading is None if absent or stale."""
        now = self.clock() if now is None else now
        with self._lock:
            seq = self.results
            seen_at, reading = self._result
        return seq, (reading if now - seen_at <= FRESH_SECONDS else None)

    def _read(self, proc: subprocess.Popen) -> None:
        became_ready = False
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            if line.startswith('{"ready"'):
                became_ready = True
                self.why_not = ""
                self._ready.set()
                log.info("Face expressions ready")
                continue
            if line.startswith('{"error"'):
                try:
                    self.why_not = json.loads(line)["error"]
                except ValueError:
                    self.why_not = line
                log.warning("Face expressions stopped: %s", self.why_not)
                continue
            got = decode(line)
            if got is None:
                continue
            with self._lock:
                self._result = (self._sent_at, got[1])
                self._busy = False
                self.results += 1
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        if proc.returncode in ILLEGAL_INSTRUCTION:
            self.why_not = "the face worker crashed: its MediaPipe build doesn't run on this processor"
        elif proc.returncode not in (0, 1) and not self.why_not:
            self.why_not = f"the face worker crashed (exit code {proc.returncode})"
        with self._lock:
            if proc is self.proc:
                self.stopped_at = self.clock()
                self._busy = False
                self._ready.clear()
                if not became_ready:
                    self.starts = MAX_STARTS  # it can't load: don't keep trying
                self.retry_after = RESTART_SECONDS * 2 ** max(0, self.starts - 1)
                log.warning("Face expressions stopped (%s)", self.why_not or "the face worker stopped")

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()


class ExpressionDetector:
    """Turns readings into moments: you started or stopped looking at Buddy, a wink, a
    smile. Winks and smiles only count while you look at it."""

    def __init__(self, settings):
        self.s = settings
        self.looking = False
        self._toward_since: float | None = None
        self._away_since: float | None = None
        self._smile_since: float | None = None
        self._smile_armed = True
        self._wink_armed = True
        self._wink_since: float | None = None
        self._quiet_until = float("-inf")

    def toward(self, r: FaceReading) -> bool:
        return (abs(r.turn - 0.5) <= self.s.max_turn and self.s.min_nod <= r.nod <= self.s.max_nod
                and r.gaze_away < 0.6)

    def update(self, r: FaceReading | None, now: float) -> list[str]:
        out: list[str] = []
        toward = r is not None and self.toward(r)
        if toward:
            self._away_since = None
            self._toward_since = now if self._toward_since is None else self._toward_since
            if not self.looking and now - self._toward_since >= self.s.look_seconds:
                self.looking = True
                out.append("look")
        else:
            self._toward_since = None
            self._away_since = now if self._away_since is None else self._away_since
            if self.looking and now - self._away_since >= 0.8:
                self.looking = False
                out.append("look_away")
        if r is None:
            self._smile_since = None
            return out

        shut, open_ = max(r.blink_a, r.blink_b), min(r.blink_a, r.blink_b)
        if open_ < 0.4 and shut < 0.4:
            self._wink_armed = True
        if r.smile < 0.3:
            self._smile_armed = True
            self._smile_since = None
        watching = self.looking or toward
        if not watching or now < self._quiet_until:
            self._wink_since = None
            return out
        # One eye shut and the other open, held a moment: a blink shuts both, and is
        # quicker than a wink anyway. A big smile squints both eyes about equally.
        winking = self.s.wink and self._wink_armed and shut >= 0.45 and open_ <= 0.3 and shut - open_ >= 0.3
        if winking:
            self._wink_since = now if self._wink_since is None else self._wink_since
            if now - self._wink_since >= self.s.wink_seconds:
                self._wink_armed = False
                self._wink_since = None
                self._quiet_until = now + self.s.cooldown_seconds
                out.append("wink")
            return out
        self._wink_since = None
        if self.s.smile and self._smile_armed and r.smile >= 0.55:
            self._smile_since = now if self._smile_since is None else self._smile_since
            if now - self._smile_since >= self.s.smile_seconds:
                self._smile_armed = False
                self._quiet_until = now + self.s.cooldown_seconds
                out.append("smile")
        elif r.smile < 0.55:
            self._smile_since = None
        return out


def build(settings, python: str) -> ExpressionTracker | None:
    """A tracker from the [expressions] settings, or None when they're off."""
    if not settings.enabled:
        return None
    return ExpressionTracker([python, "-m", "desk_presence.face_worker", settings.model],
                             fps=settings.fps, input_size=settings.input_size)
