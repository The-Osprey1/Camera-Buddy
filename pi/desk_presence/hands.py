"""Hand tracking on the Pi's own processor, for finger-level gestures.

The AI Camera's chip runs the body pose model, which has no fingers and, on Camera
Buddy (the camera sits low and looks up at you), rarely reports wrists at all. So the
Pi's processor, which is mostly idle, runs Google's MediaPipe gesture recognizer on a
small copy of the camera's picture. It finds up to two hands, where they are, and
which sign each one makes: open palm, fist, thumbs up or down, a finger pointing up,
a peace sign, or "I love you".

MediaPipe needs newer Python packages than Raspberry Pi OS ships, so it lives in its
own folder (setup/get-hands.sh makes it) and runs as a separate program,
hand_worker.py. That also puts it on another processor core and means a crash there
can't stop the desk presence program: gestures just fall back to the body points.

The picture goes to the worker through a pipe, in memory. Nothing is saved, and the
worker never touches the network.

This file is shared with the worker, so it uses only the standard library and numpy.
"""

from __future__ import annotations

import json
import logging
import os
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Sequence

import numpy as np

log = logging.getLogger(__name__)

# MediaPipe's names for the signs, and ours.
SIGNS = {
    "Open_Palm": "palm",
    "Closed_Fist": "fist",
    "Thumb_Up": "thumbs_up",
    "Thumb_Down": "thumbs_down",
    "Pointing_Up": "point",
    "Victory": "victory",
    "ILoveYou": "love",
}

# Each picture sent to the worker starts with this: a marker, its height, width and
# number of colours, and a time in milliseconds.
HEADER = struct.Struct("<2sHHBxQ")
MAGIC = b"HF"
# Half the camera's 640 x 480 picture each way is plenty to find a hand at a desk.
SHRINK = 2
# Results older than this are stale (the worker fell behind or stopped).
FRESH_SECONDS = 0.5
# After the worker stops on its own, wait this long before starting it again (twice
# as long after each further stop), and give up after this many tries, or after it
# has died twice before it was ready (it won't start on this Pi). The log says why.
RESTART_SECONDS = 30.0
MAX_STARTS = 5
MAX_EARLY_DEATHS = 2
# A worker killed by an illegal instruction: a MediaPipe build for newer processors
# (the Pi 4 has no Arm encryption instructions, which MediaPipe 1.x needs).
ILLEGAL_INSTRUCTION = (132, -4)


@dataclass(frozen=True)
class Hand:
    x: float  # middle of the hand, as a share of the picture's width (0 left, 1 right)
    y: float  # and of its height (0 top)
    wrist_x: float
    wrist_y: float
    size: float  # wrist to middle knuckle, as a share of the picture's width
    sign: str | None  # one of SIGNS' values, or None for no clear sign
    score: float  # how sure the sign is (0 to 1)


def write_frame(out: BinaryIO, image: np.ndarray, millis: int) -> None:
    h, w = image.shape[:2]
    channels = 1 if image.ndim == 2 else image.shape[2]
    out.write(HEADER.pack(MAGIC, h, w, channels, millis))
    out.write(np.ascontiguousarray(image, dtype=np.uint8).tobytes())
    out.flush()


def read_frame(inp: BinaryIO) -> tuple[np.ndarray, int] | None:
    """The next picture and its time, or None at the end of the stream."""
    head = _read_exactly(inp, HEADER.size)
    if head is None:
        return None
    magic, h, w, channels, millis = HEADER.unpack(head)
    if magic != MAGIC:
        raise ValueError("hand worker: lost track of the pictures")
    body = _read_exactly(inp, h * w * channels)
    if body is None:
        return None
    image = np.frombuffer(body, dtype=np.uint8).reshape((h, w, channels) if channels > 1 else (h, w))
    return image, millis


def _read_exactly(inp: BinaryIO, n: int) -> bytes | None:
    chunks, got = [], 0
    while got < n:
        chunk = inp.read(n - got)
        if not chunk:
            return None
        chunks.append(chunk)
        got += len(chunk)
    return b"".join(chunks)


def encode_hands(millis: int, hands: Sequence[Hand]) -> str:
    return json.dumps({"t": millis, "hands": [
        {"x": round(h.x, 4), "y": round(h.y, 4), "wx": round(h.wrist_x, 4), "wy": round(h.wrist_y, 4),
         "size": round(h.size, 4), "sign": h.sign, "score": round(h.score, 3)}
        for h in hands
    ]})


def decode_hands(line: str) -> tuple[int, list[Hand]] | None:
    """A result line from the worker, or None for any other line (start-up news)."""
    try:
        data = json.loads(line)
        if "t" not in data:
            return None
        return int(data["t"]), [
            Hand(float(h["x"]), float(h["y"]), float(h["wx"]), float(h["wy"]),
                 float(h["size"]), h.get("sign"), float(h.get("score", 0.0)))
            for h in data.get("hands", [])
        ]
    except (ValueError, KeyError, TypeError):
        return None


def default_command(python: str, model: str) -> list[str]:
    return [python, "-m", "desk_presence.hand_worker", model]


class HandTracker:
    """Runs hand_worker.py and keeps its latest result.

    show() hands it a picture (at most `fps` a second, and only once the last one is
    done, so it never falls behind); hands() gives what it saw, while still fresh.
    """

    def __init__(self, command: list[str], fps: float = 10.0, clock=time.monotonic):
        self.command = command
        self.fps = fps
        self.clock = clock
        self.proc: subprocess.Popen | None = None
        self.starts = 0
        self.stopped_at = float("-inf")
        self.retry_after = RESTART_SECONDS
        self.early_deaths = 0
        self.why_not = ""  # why it isn't running, for the log and desk-check
        self._lock = threading.Lock()
        self._busy = False
        self._sent_at = float("-inf")
        self._sent: dict[int, float] = {}  # picture time (ms): our clock when sent
        self._result: tuple[float, list[Hand]] = (float("-inf"), [])
        self._ready = threading.Event()

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> bool:
        if self.running:
            return True
        if self.starts >= MAX_STARTS or self.clock() - self.stopped_at < self.retry_after:
            return False
        program = self.command[0]
        if os.sep in program and not Path(program).exists():
            self.why_not = f"{program} is missing (run sudo /opt/desk-presence/setup/get-hands.sh)"
            self.starts = MAX_STARTS
            log.info("Hand tracking off: %s", self.why_not)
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
            self.why_not = f"couldn't start the hand worker: {e}"
            log.warning("Hand tracking off: %s", self.why_not)
            self.stopped_at = self.clock()
            return False
        self._busy = False
        self._ready.clear()
        threading.Thread(target=self._read, args=(self.proc,), daemon=True, name="hands").start()
        log.info("Hand tracking started (%s)", " ".join(self.command))
        return True

    def show(self, image: np.ndarray | None, now: float | None = None) -> None:
        """Offer the camera's picture (BGR, full size). Skipped while the worker is busy."""
        if image is None:
            return
        now = self.clock() if now is None else now
        if not self.running and not self.start():
            return
        with self._lock:
            if self._busy and now - self._sent_at < 1.0:
                return  # still working on the last one (a second means it's stuck: send anew)
            if now - self._sent_at < 1.0 / max(self.fps, 0.1):
                return
            self._busy = True
            self._sent_at = now
            millis = int(now * 1000)
            if self._sent and millis <= max(self._sent):
                millis = max(self._sent) + 1  # the recognizer needs times that only go up
            self._sent[millis] = now
            if len(self._sent) > 20:
                for old in sorted(self._sent)[:-20]:
                    del self._sent[old]
        small = image[::SHRINK, ::SHRINK, :3] if image.ndim == 3 else image[::SHRINK, ::SHRINK]
        try:
            write_frame(self.proc.stdin, small, millis)
        except (BrokenPipeError, OSError, ValueError, AttributeError):
            # The worker has gone; its reader thread notes why and when.
            with self._lock:
                self._busy = False

    def hands(self, now: float | None = None) -> list[Hand] | None:
        """The hands in the latest picture, [] for none, or None when hand tracking
        isn't working (so gestures fall back to the body points)."""
        now = self.clock() if now is None else now
        if not self.running:
            return None
        seen_at, hands = self._result
        if not self._ready.is_set():
            return None  # still loading the model
        if now - seen_at > FRESH_SECONDS:
            return []
        return hands

    def _read(self, proc: subprocess.Popen) -> None:
        became_ready = False
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            if line.startswith("{\"ready\""):
                self.why_not = ""
                became_ready = True
                self._ready.set()
                log.info("Hand tracking ready")
                continue
            if line.startswith("{\"error\""):
                try:
                    self.why_not = json.loads(line)["error"]
                except ValueError:
                    self.why_not = line
                log.warning("Hand tracking stopped: %s", self.why_not)
                continue
            result = decode_hands(line)
            if result is None:
                continue
            millis, hands = result
            with self._lock:
                sent = self._sent.get(millis, self.clock())
                self._result = (sent, hands)
                self._busy = False
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        if proc.returncode in ILLEGAL_INSTRUCTION:
            self.why_not = (
                "the hand worker crashed: its MediaPipe build doesn't run on this processor "
                "(run sudo /opt/desk-presence/setup/get-hands.sh to install one that does)"
            )
        elif proc.returncode not in (0, 1) and not self.why_not:
            self.why_not = f"the hand worker crashed (exit code {proc.returncode})"
        if not became_ready and proc is self.proc:
            self.early_deaths += 1
        self._gone()

    def _gone(self) -> None:
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                return
            if self.proc is not None:
                self.stopped_at = self.clock()
                self._ready.clear()
                self._busy = False
                if not self.why_not:
                    self.why_not = "the hand worker stopped"
                self.retry_after = RESTART_SECONDS * 2 ** max(0, self.starts - 1)
                if self.early_deaths >= MAX_EARLY_DEATHS or self.starts >= MAX_STARTS:
                    self.starts = MAX_STARTS
                    log.warning("Hand tracking off (%s); gestures use the body points", self.why_not)
                else:
                    log.warning("Hand tracking stopped (%s); will try again in %.0f s", self.why_not, self.retry_after)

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


def build(settings) -> HandTracker | None:
    """A tracker from the [gestures] settings, or None when hand tracking is off."""
    g = settings
    if not (g.enabled and g.hand_tracking):
        return None
    python = g.hand_python
    return HandTracker(default_command(python, g.hand_model), fps=g.hand_fps)


if __name__ == "__main__":  # pragma: no cover
    print("Run desk_presence.hand_worker in the hand tracking folder instead.", file=sys.stderr)
