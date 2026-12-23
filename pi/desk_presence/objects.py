"""Desk object detection on the Pi's own processor (phone, cup, bottle, book).

Runs a compact offline COCO detector (NanoDet-Plus via OpenCV DNN, installed by
setup/get-objects.sh) inside a separate worker process, object_worker.py, at a
low frame rate (1-2 frames a second, only while someone is at the desk or face
unlock is checking) so the Pi 4 stays light for pose and hand tracking.

Pictures go to the worker through an in-memory pipe and are dropped right away.
Nothing is saved to disk and the worker never touches the network.

First two uses, both starting in practice mode (log only):
- Phone in view during face unlock: spots someone holding up a photo on a phone.
- Drink reminder: tracks seated time without a cup or bottle in view.

This file is shared with the worker, so it uses only the standard library and numpy.
"""

from __future__ import annotations

import json
import logging
import math
import os
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Sequence

import numpy as np

log = logging.getLogger(__name__)

# Standard 0-indexed COCO 80-class IDs for the desk objects we care about.
COCO_TARGETS: dict[int, str] = {
    39: "bottle",
    41: "cup",
    67: "cell phone",
    73: "book",
}
TARGET_LABELS: tuple[str, ...] = ("cell phone", "cup", "bottle", "book")
DRINK_LABELS: frozenset[str] = frozenset({"cup", "bottle"})

# Each picture sent to the worker starts with a magic marker, height, width,
# channels, and a monotonic timestamp in milliseconds.
HEADER = struct.Struct("<2sHHBxQ")
MAGIC = b"OF"
# Reject absurd headers from a corrupt stream before allocating memory.
MAX_FRAME_BYTES = 32 * 1024 * 1024
# Keep full detail on 640x480 camera frames; only stride-shrink huge frames.
MAX_PIPE_DIM = 832
# Minimum freshness window for cached worker detections.
FRESH_SECONDS = 3.0
# If an in-flight frame takes longer than this, allow sending a fresh one.
STUCK_SECONDS = 5.0
# Wait this long before restarting a worker that stopped (doubling after each stop),
# and give up after MAX_STARTS tries or MAX_EARLY_DEATHS exits before becoming ready.
RESTART_SECONDS = 30.0
MAX_STARTS = 5
MAX_EARLY_DEATHS = 2
# Log rolling latency/FPS summary every this many completed worker frames.
STATS_LOG_EVERY = 100


@dataclass(frozen=True)
class DetectedObject:
    """One detected desk object with normalized [0, 1] box in the upright frame."""

    label: str
    score: float
    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def width(self) -> float:
        return max(0.0, self.x2 - self.x1)

    @property
    def height(self) -> float:
        return max(0.0, self.y2 - self.y1)

    @property
    def area(self) -> float:
        return self.width * self.height

    @property
    def center(self) -> tuple[float, float]:
        return ((self.x1 + self.x2) / 2.0, (self.y1 + self.y2) / 2.0)


@dataclass(frozen=True)
class ObjectStats:
    """Inference latency and effective throughput for Pi 4 load monitoring."""

    frames: int = 0
    last_ms: float | None = None
    avg_ms: float | None = None
    fps: float = 0.0


@dataclass(frozen=True)
class ObjectDecision:
    """One event to write to the event log (never presses keyboard keys)."""

    action: str
    details: dict = field(default_factory=dict)


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _clamp01(value: float) -> float:
    return 0.0 if value < 0.0 else 1.0 if value > 1.0 else value


def write_frame(out: BinaryIO, image: np.ndarray, millis: int) -> None:
    if image.ndim not in (2, 3):
        raise ValueError("object worker: expected a 2D or 3D image")
    h, w = image.shape[:2]
    channels = 1 if image.ndim == 2 else image.shape[2]
    if h <= 0 or w <= 0 or channels not in (1, 3, 4):
        raise ValueError(f"object worker: unsupported image shape {image.shape}")
    if h * w * channels > MAX_FRAME_BYTES:
        raise ValueError(f"object worker: image too large ({h}x{w}x{channels})")
    out.write(HEADER.pack(MAGIC, h, w, channels, millis))
    out.write(np.ascontiguousarray(image, dtype=np.uint8).tobytes())
    out.flush()


def read_frame(inp: BinaryIO) -> tuple[np.ndarray, int] | None:
    """Read the next picture and timestamp, or None at end of stream."""
    head = _read_exactly(inp, HEADER.size)
    if head is None:
        return None
    magic, h, w, channels, millis = HEADER.unpack(head)
    if magic != MAGIC:
        raise ValueError("object worker: lost track of the pictures")
    size = h * w * channels
    if h == 0 or w == 0 or channels not in (1, 3, 4) or size > MAX_FRAME_BYTES:
        raise ValueError(f"object worker: invalid frame header ({h}x{w}x{channels})")
    body = _read_exactly(inp, size)
    if body is None:
        return None
    shape = (h, w, channels) if channels > 1 else (h, w)
    image = np.frombuffer(body, dtype=np.uint8).reshape(shape)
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


def encode_objects(
    millis: int,
    detections: Sequence[DetectedObject],
    inference_ms: float | None = None,
) -> str:
    payload: dict[str, object] = {
        "t": int(millis),
        "objects": [
            {
                "label": d.label,
                "score": round(float(d.score), 3),
                "box": [
                    round(float(d.x1), 4),
                    round(float(d.y1), 4),
                    round(float(d.x2), 4),
                    round(float(d.y2), 4),
                ],
            }
            for d in detections
        ],
    }
    if inference_ms is not None and math.isfinite(inference_ms):
        payload["ms"] = round(float(inference_ms), 2)
    return json.dumps(payload)


def decode_objects(line: str) -> tuple[int, list[DetectedObject], float | None] | None:
    """Parse one result line from object_worker, or None for control/non-result lines."""
    try:
        data = json.loads(line)
    except ValueError:
        return None
    if not isinstance(data, dict) or "t" not in data or "objects" not in data:
        return None
    raw_t = data["t"]
    if isinstance(raw_t, bool) or not isinstance(raw_t, int):
        return None
    raw_ms = data.get("ms")
    inference_ms: float | None = None
    if raw_ms is not None:
        if not _is_number(raw_ms) or float(raw_ms) < 0.0:
            return None
        inference_ms = float(raw_ms)
    raw_objs = data["objects"]
    if not isinstance(raw_objs, list):
        return None
    out: list[DetectedObject] = []
    for item in raw_objs:
        if not isinstance(item, dict):
            return None
        label = item.get("label")
        score = item.get("score")
        box = item.get("box")
        if label not in TARGET_LABELS or not _is_number(score):
            continue
        if not isinstance(box, list) or len(box) != 4 or not all(_is_number(v) for v in box):
            continue
        x1, y1, x2, y2 = (_clamp01(float(v)) for v in box)
        if x2 <= x1 or y2 <= y1:
            continue
        out.append(DetectedObject(label=label, score=_clamp01(float(score)), x1=x1, y1=y1, x2=x2, y2=y2))
    return raw_t, out, inference_ms


def thresholds_from(settings) -> dict[str, float]:
    """Per-class confidence thresholds from ObjectSettings."""
    return {
        "cell phone": float(settings.phone_threshold),
        "cup": float(settings.cup_threshold),
        "bottle": float(settings.bottle_threshold),
        "book": float(settings.book_threshold),
    }


def default_command(
    model: str,
    thresholds: dict[str, float] | None = None,
    nms_threshold: float = 0.55,
    threads: int = 2,
    python: str | None = None,
) -> list[str]:
    cmd = [
        python or sys.executable,
        "-m",
        "desk_presence.object_worker",
        model,
        "--threads",
        str(int(threads)),
        "--nms",
        f"{float(nms_threshold):.4f}",
    ]
    if thresholds:
        cmd.extend(["--thresholds", json.dumps(thresholds, sort_keys=True)])
    return cmd


class ObjectTracker:
    """Runs object_worker.py in a subprocess and keeps its latest detections.

    show() sends a picture at most `fps` times a second and skips while the worker
    is still busy, so the Pi 4 never builds up a backlog. latest() returns
    (result_seq, detections) while fresh, or (seq, None) when detection is off.
    """

    def __init__(
        self,
        command: list[str],
        fps: float = 1.5,
        clock=time.monotonic,
        model_path: str | None = None,
    ):
        self.command = list(command)
        self.fps = float(fps)
        self.clock = clock
        self.model_path = model_path
        self.proc: subprocess.Popen | None = None
        self.starts = 0
        self.stopped_at = float("-inf")
        self.retry_after = RESTART_SECONDS
        self.early_deaths = 0
        self.why_not = ""
        self._lock = threading.Lock()
        self._busy = False
        self._sent_at = float("-inf")
        self._sent: dict[int, float] = {}
        self._result_seq = 0
        self._result: tuple[float, list[DetectedObject]] = (float("-inf"), [])
        self._ready = threading.Event()
        self._frames = 0
        self._last_ms: float | None = None
        self._recent_ms: deque[float] = deque(maxlen=30)
        self._result_times: deque[float] = deque(maxlen=30)

    @property
    def running(self) -> bool:
        proc = self.proc
        return proc is not None and proc.poll() is None

    @property
    def active(self) -> bool:
        """True unless permanently disabled (missing model/binary or max restarts reached)."""
        return self.running or self.starts < MAX_STARTS

    def _fresh_seconds(self) -> float:
        return max(FRESH_SECONDS, 3.0 / max(self.fps, 0.05))

    def start(self) -> bool:
        if self.running:
            return True
        if self.starts >= MAX_STARTS or self.clock() - self.stopped_at < self.retry_after:
            return False
        if self.model_path and not Path(self.model_path).expanduser().exists():
            self.why_not = (
                f"{self.model_path} is missing (run sudo /opt/desk-presence/setup/get-objects.sh)"
            )
            self.starts = MAX_STARTS
            log.info("Desk object detection off: %s", self.why_not)
            return False
        program = self.command[0]
        if (os.sep in program or "/" in program) and not Path(program).exists():
            self.why_not = f"{program} is missing"
            self.starts = MAX_STARTS
            log.info("Desk object detection off: %s", self.why_not)
            return False
        self.starts += 1
        package_parent = str(Path(__file__).resolve().parent.parent)
        env = dict(os.environ, PYTHONPATH=package_parent, PYTHONUNBUFFERED="1")
        try:
            self.proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                cwd=package_parent,
            )
        except OSError as e:
            self.why_not = f"couldn't start the object worker: {e}"
            log.warning("Desk object detection off: %s", self.why_not)
            self.stopped_at = self.clock()
            self.retry_after = RESTART_SECONDS * 2 ** max(0, self.starts - 1)
            return False
        with self._lock:
            self._busy = False
            self._sent.clear()
        self._ready.clear()
        threading.Thread(target=self._read, args=(self.proc,), daemon=True, name="objects").start()
        log.info("Desk object detection started (%s)", " ".join(self.command))
        return True

    def show(self, image: np.ndarray | None, now: float | None = None) -> None:
        """Offer the camera's picture (BGR). Rate-limited and skipped while busy."""
        if image is None:
            return
        now = self.clock() if now is None else now
        if not self.running and not self.start():
            return
        with self._lock:
            if self._busy and now - self._sent_at < STUCK_SECONDS:
                return
            if now - self._sent_at < 1.0 / max(self.fps, 0.05):
                return
            self._busy = True
            self._sent_at = now
            millis = int(now * 1000)
            if self._sent and millis <= max(self._sent):
                millis = max(self._sent) + 1
            self._sent[millis] = now
            if len(self._sent) > 20:
                for old in sorted(self._sent)[:-20]:
                    del self._sent[old]
        h, w = image.shape[:2]
        step = max(1, max(h, w) // MAX_PIPE_DIM)
        if image.ndim == 3:
            framed = image[::step, ::step, :3]
        else:
            framed = image[::step, ::step]
        proc = self.proc
        try:
            if proc is None or proc.stdin is None:
                raise BrokenPipeError("object worker stopped")
            write_frame(proc.stdin, framed, millis)
        except (BrokenPipeError, OSError, ValueError, AttributeError):
            with self._lock:
                self._busy = False
                self._sent.pop(millis, None)

    def latest(self, now: float | None = None) -> tuple[int, list[DetectedObject] | None]:
        """Return (result_seq, detections), or (seq, None) when detection isn't ready/running."""
        now = self.clock() if now is None else now
        if not self.running or not self._ready.is_set():
            return self._result_seq, None
        with self._lock:
            seq = self._result_seq
            seen_at, items = self._result
        if now - seen_at > self._fresh_seconds():
            return seq, []
        return seq, list(items)

    def objects(self, now: float | None = None) -> list[DetectedObject] | None:
        """Latest detected objects, [] for none, or None when detection is off/loading."""
        _, items = self.latest(now)
        return items

    def stats(self, now: float | None = None) -> ObjectStats:
        """Inference latency (ms) and effective FPS for Pi 4 load monitoring."""
        now = self.clock() if now is None else now
        with self._lock:
            frames = self._frames
            last_ms = self._last_ms
            avg_ms = (sum(self._recent_ms) / len(self._recent_ms)) if self._recent_ms else None
            times = list(self._result_times)
        fps = 0.0
        if len(times) >= 2 and now - times[-1] <= max(5.0, self._fresh_seconds()):
            span = times[-1] - times[0]
            if span > 0.0:
                fps = (len(times) - 1) / span
        return ObjectStats(frames=frames, last_ms=last_ms, avg_ms=avg_ms, fps=fps)

    def _read(self, proc: subprocess.Popen) -> None:
        became_ready = False
        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                if line.startswith('{"ready"'):
                    self.why_not = ""
                    became_ready = True
                    self._ready.set()
                    log.info("Desk object detection ready")
                    continue
                if line.startswith('{"error"'):
                    try:
                        self.why_not = str(json.loads(line)["error"])
                    except (ValueError, KeyError, TypeError):
                        self.why_not = line
                    log.warning("Desk object detection stopped: %s", self.why_not)
                    continue
                if line.startswith('{"warning"'):
                    try:
                        msg = str(json.loads(line)["warning"])
                    except (ValueError, KeyError, TypeError):
                        msg = line
                    log.warning("Desk object worker warning: %s", msg)
                    continue
                result = decode_objects(line)
                if result is None:
                    continue
                millis, items, inference_ms = result
                done_at = self.clock()
                log_snapshot: ObjectStats | None = None
                with self._lock:
                    sent = self._sent.get(millis, done_at)
                    self._result_seq += 1
                    self._result = (done_at, items)
                    self._busy = False
                    self._frames += 1
                    ms = inference_ms if inference_ms is not None else max(0.0, (done_at - sent) * 1000.0)
                    self._last_ms = ms
                    self._recent_ms.append(ms)
                    self._result_times.append(done_at)
                    if self._frames == 1 or self._frames % STATS_LOG_EVERY == 0:
                        avg = sum(self._recent_ms) / len(self._recent_ms)
                        span = (
                            self._result_times[-1] - self._result_times[0]
                            if len(self._result_times) >= 2
                            else 0.0
                        )
                        fps = ((len(self._result_times) - 1) / span) if span > 0.0 else 0.0
                        log_snapshot = ObjectStats(self._frames, ms, avg, fps)
                if log_snapshot is not None:
                    log.info(
                        "Desk objects load: frames=%d latency=%.1fms avg=%.1fms fps=%.2f",
                        log_snapshot.frames,
                        log_snapshot.last_ms or 0.0,
                        log_snapshot.avg_ms or 0.0,
                        log_snapshot.fps,
                    )
        finally:
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except OSError:
                pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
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
                    self.why_not = "the object worker stopped"
                self.retry_after = RESTART_SECONDS * 2 ** max(0, self.starts - 1)
                if self.early_deaths >= MAX_EARLY_DEATHS or self.starts >= MAX_STARTS:
                    self.starts = MAX_STARTS
                    log.warning("Desk object detection off (%s)", self.why_not)
                else:
                    log.warning(
                        "Desk object detection stopped (%s); will try again in %.0f s",
                        self.why_not,
                        self.retry_after,
                    )

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


class DeskObjectMonitor:
    """Debounces detections and drives the phone-unlock guard and drink reminder.

    All timings use observation timestamps (`obs.time`), never wall clock, so tests
    and replay are deterministic. Every action defaults to practice mode (log only).
    """

    def __init__(self, settings):
        self.s = settings
        self._thresholds = thresholds_from(settings)
        self._last_seq: int | None = None
        self._streaks: dict[str, int] = {}
        self._last_seen_at: dict[str, float] = {}
        self._confirmed_until: dict[str, float] = {}
        self._confirmed_obj: dict[str, DetectedObject] = {}
        self._last_phone_log_at = float("-inf")
        self._phone_logged_active = False
        self._was_wanting_faces = False
        self.seated_without_drink_seconds: float = 0.0
        self._last_seated_at: float | None = None
        self._last_drink_seen_at: float | None = None
        self._last_drink_reminder_at: float | None = None

    def reset_detections(self) -> None:
        self._streaks.clear()
        self._last_seen_at.clear()
        self._confirmed_until.clear()
        self._confirmed_obj.clear()
        self._phone_logged_active = False

    def ingest(
        self,
        detections: Sequence[DetectedObject] | None,
        now: float,
        seq: int | None = None,
    ) -> dict[str, DetectedObject]:
        """Update multi-frame confirmation state and return currently confirmed objects."""
        if detections is None:
            self._prune_expired(now)
            return dict(self._confirmed_obj)

        is_new = seq is None or seq != self._last_seq
        if is_new:
            self._last_seq = seq
            best_by_label: dict[str, DetectedObject] = {}
            for det in detections:
                thresh = self._thresholds.get(det.label)
                if thresh is None or det.score < thresh:
                    continue
                prev = best_by_label.get(det.label)
                if prev is None or det.score > prev.score:
                    best_by_label[det.label] = det

            max_gap = max(float(self.s.hold_seconds), 3.0 / max(float(self.s.fps), 0.1))
            for label in TARGET_LABELS:
                det = best_by_label.get(label)
                if det is not None:
                    prev_at = self._last_seen_at.get(label)
                    if prev_at is not None and (now - prev_at) > max_gap:
                        streak = 1
                    else:
                        streak = self._streaks.get(label, 0) + 1
                    self._streaks[label] = streak
                    self._last_seen_at[label] = now
                    if streak >= self.s.confirm_frames:
                        self._confirmed_until[label] = now + self.s.hold_seconds
                        self._confirmed_obj[label] = det
                else:
                    self._streaks[label] = 0
                    self._last_seen_at.pop(label, None)
                    if label in self._confirmed_until and now > self._confirmed_until[label]:
                        self._confirmed_until.pop(label, None)
                        self._confirmed_obj.pop(label, None)

        self._prune_expired(now)
        return dict(self._confirmed_obj)

    def _prune_expired(self, now: float) -> None:
        expired = [label for label, until in self._confirmed_until.items() if now > until]
        for label in expired:
            self._confirmed_until.pop(label, None)
            self._confirmed_obj.pop(label, None)

    def confirmed(self, now: float) -> dict[str, DetectedObject]:
        self._prune_expired(now)
        return dict(self._confirmed_obj)

    def step(
        self,
        obs,
        detections: Sequence[DetectedObject] | None,
        *,
        want_faces: bool,
        paused: bool,
        global_practice: bool,
        seq: int | None = None,
    ) -> tuple[bool, list[ObjectDecision]]:
        """Process one camera observation and return (block_unlock, log_decisions)."""
        now = float(obs.time)
        state = obs.state.value  # "seated", "stood_up", "away", "too_dark"
        decisions: list[ObjectDecision] = []

        if not self.s.enabled:
            return False, decisions

        # Reset transient tracking when user leaves or room is too dark.
        if state == "away":
            self.reset_detections()
            self.seated_without_drink_seconds = 0.0
            self._last_seated_at = None
            self._last_drink_reminder_at = None
            self._last_phone_log_at = float("-inf")
            self._was_wanting_faces = False
            return False, decisions

        if state == "too_dark":
            self.reset_detections()
            self._last_seated_at = None
            self._was_wanting_faces = False
            return False, decisions

        confirmed = self.ingest(detections, now, seq=seq)
        live = (not global_practice) and (not self.s.practice_mode)

        # 1. Phone in view during face unlock check.
        block_unlock = False
        if not want_faces:
            self._was_wanting_faces = False
            self._phone_logged_active = False
        else:
            if not self._was_wanting_faces:
                self._was_wanting_faces = True
                self._phone_logged_active = False
            phone = confirmed.get("cell phone")
            if phone is not None and self.s.block_unlock_on_phone:
                block_unlock = live
                cooldown_ok = (now - self._last_phone_log_at) >= self.s.phone_log_cooldown_seconds
                should_log = (not self._phone_logged_active) and (
                    cooldown_ok or self._last_phone_log_at == float("-inf")
                )
                if should_log:
                    self._phone_logged_active = True
                    self._last_phone_log_at = now
                    action = "unlock_blocked_phone" if live else "would_block_unlock_phone"
                    decisions.append(
                        ObjectDecision(
                            action=action,
                            details={
                                "score": round(phone.score, 3),
                                "box": [
                                    round(phone.x1, 3),
                                    round(phone.y1, 3),
                                    round(phone.x2, 3),
                                    round(phone.y2, 3),
                                ],
                                "confirm_frames": self.s.confirm_frames,
                                "practice": not live,
                            },
                        )
                    )
            else:
                self._phone_logged_active = False

        # 2. Drink reminder: track seated time without seeing a cup or bottle.
        # Only accumulate while the detector is actually active (detections is not None).
        if paused or detections is None:
            self._last_seated_at = None
            return block_unlock, decisions

        drink_seen = any(label in confirmed for label in DRINK_LABELS)
        if drink_seen:
            self.seated_without_drink_seconds = 0.0
            self._last_drink_seen_at = now
            self._last_drink_reminder_at = None
            self._last_seated_at = now if state == "seated" else None
            return block_unlock, decisions

        if state != "seated":
            self._last_seated_at = None
            return block_unlock, decisions

        if self._last_seated_at is not None:
            dt = now - self._last_seated_at
            if dt > 0.0:
                self.seated_without_drink_seconds += dt
        self._last_seated_at = now

        if self.s.drink_reminder_minutes > 0.0:
            threshold_s = self.s.drink_reminder_minutes * 60.0
            cooldown_s = self.s.drink_cooldown_minutes * 60.0
            if self.seated_without_drink_seconds >= threshold_s:
                if (
                    self._last_drink_reminder_at is None
                    or (now - self._last_drink_reminder_at) >= cooldown_s
                ):
                    self._last_drink_reminder_at = now
                    action = "drink_reminder" if live else "would_remind_drink"
                    decisions.append(
                        ObjectDecision(
                            action=action,
                            details={
                                "seated_minutes": round(self.seated_without_drink_seconds / 60.0, 1),
                                "practice": not live,
                            },
                        )
                    )

        return block_unlock, decisions


class Pacer:
    """When desk objects are worth looking for. Always during a face check, for the phone
    guard. Otherwise only the drink reminder needs them, so it looks in short bursts, long
    enough to confirm a cup, every `idle_seconds`. That saves about half a processor core."""

    def __init__(self, settings):
        self.idle_seconds = float(settings.idle_seconds)
        self.burst = (settings.confirm_frames + 1) / max(float(settings.fps), 0.05) + 0.5
        self._since = float("-inf")  # when the latest burst began

    def peek(self, now: float, checking_face: bool) -> bool:
        """Non-mutating check matching due() for whether objects should be looked at now."""
        if checking_face or self.idle_seconds <= 0:
            return True
        if now - self._since >= max(self.idle_seconds, self.burst):
            return True
        return now - self._since < self.burst

    def due(self, now: float, checking_face: bool) -> bool:
        if checking_face or self.idle_seconds <= 0:
            return True
        if now - self._since >= max(self.idle_seconds, self.burst):
            self._since = now
        return now - self._since < self.burst


def build(settings) -> ObjectTracker | None:
    """An object tracker from [objects] settings, or None when disabled."""
    if not settings.enabled:
        return None
    model = str(Path(settings.model).expanduser())
    cmd = default_command(
        model=model,
        thresholds=thresholds_from(settings),
        nms_threshold=settings.nms_threshold,
        threads=settings.threads,
    )
    return ObjectTracker(cmd, fps=settings.fps, model_path=model)


if __name__ == "__main__":  # pragma: no cover
    print("Run desk_presence.object_worker instead.", file=sys.stderr)
