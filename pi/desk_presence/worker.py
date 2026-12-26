"""Shared in-memory subprocess worker framework for Pi CPU vision models.

Used by hands.py, expressions.py, objects.py, and their worker processes
(hand_worker.py, face_worker.py, object_worker.py). Keeps dependencies to the
Python standard library + numpy so it imports cleanly inside standalone
venvs such as /opt/desk-presence/hands-venv.

Pictures pass only through anonymous OS pipes in memory and are dropped right
after inference. Nothing is saved to disk and workers never touch the network.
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
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable

import numpy as np

# Each picture sent to a worker starts with: 2-byte magic, height, width, channels,
# 1 padding byte, and a monotonic timestamp in milliseconds.
HEADER = struct.Struct("<2sHHBxQ")
# Reject absurd headers before allocating memory.
MAX_FRAME_BYTES = 32 * 1024 * 1024
# Backoff and lifecycle limits.
RESTART_SECONDS = 30.0
MAX_STARTS = 5
MAX_EARLY_DEATHS = 2
# MediaPipe 1.x on Pi 4 triggers SIGILL (exit 132 or -4).
ILLEGAL_INSTRUCTION = (132, -4)
FPS_WINDOW_SECONDS = 3.0


def _read_exactly(inp: BinaryIO, n: int) -> bytes | None:
    chunks: list[bytes] = []
    got = 0
    while got < n:
        chunk = inp.read(n - got)
        if not chunk:
            return None
        chunks.append(chunk)
        got += len(chunk)
    return b"".join(chunks)


def downscale(image: np.ndarray, max_size: int) -> np.ndarray:
    """Shrink an image in memory so its longest side is at most ``max_size`` pixels.

    Preserves aspect ratio, drops any alpha channel, and never upscales smaller crops.
    """
    if image.ndim == 3 and image.shape[2] > 3:
        image = image[:, :, :3]
    if image.ndim < 2:
        return image
    h, w = image.shape[:2]
    if h == 0 or w == 0 or max_size <= 0:
        return image
    longest = max(h, w)
    if longest <= max_size:
        return image
    scale = max_size / longest
    out_h = max(1, round(h * scale))
    out_w = max(1, round(w * scale))
    if h % out_h == 0 and w % out_w == 0:
        return image[:: h // out_h, :: w // out_w]
    ys = (np.arange(out_h, dtype=np.intp) * h) // out_h
    xs = (np.arange(out_w, dtype=np.intp) * w) // out_w
    return image[ys][:, xs]


def enhance_low_light(
    image: np.ndarray,
    *,
    target_luma: float = 115.0,
    trigger_luma: float = 85.0,
    max_gain: float = 2.6,
    min_gamma: float = 0.45,
) -> np.ndarray:
    """Brighten dim uint8 frames in memory with a bounded linear stretch + gamma LUT.

    Returns the original array untouched when well-lit, nearly black, or uniform
    (flat synthetic test frames). Uses numpy only so it imports in standalone venvs.
    """
    if image.size == 0 or image.dtype != np.uint8 or image.ndim not in (2, 3):
        return image
    h, w = image.shape[:2]
    sample = image[::4, ::4] if (h >= 8 and w >= 8) else image
    mean = float(sample.mean())
    if mean >= trigger_luma or mean < 1.0:
        return image
    if float(sample.std()) < 1.0:
        return image
    p99 = float(np.percentile(sample, 99))
    stretch = min(max_gain, 220.0 / max(p99, 32.0)) if p99 < 180.0 else 1.0
    scaled_mean = min(250.0, mean * stretch)
    if scaled_mean < target_luma:
        gamma = max(min_gamma, min(1.0, math.log(target_luma / 255.0) / math.log(max(scaled_mean, 8.0) / 255.0)))
    else:
        gamma = 1.0
    x = np.arange(256, dtype=np.float32)
    norm = np.clip((x * stretch) / 255.0, 0.0, 1.0)
    lut = np.clip(np.round((norm ** gamma) * 255.0), 0, 255).astype(np.uint8)
    return lut[image]


class FrameCodec:
    """Validated binary frame encoder/decoder for stdin/stdout worker pipes."""

    def __init__(self, magic: bytes, label: str, *, max_bytes: int = MAX_FRAME_BYTES):
        if len(magic) != 2:
            raise ValueError("FrameCodec magic must be exactly 2 bytes")
        self.magic = magic
        self.label = label
        self.max_bytes = max_bytes

    def write(self, out: BinaryIO, image: np.ndarray, millis: int) -> None:
        if image.ndim not in (2, 3):
            raise ValueError(f"{self.label}: expected a 2D or 3D image")
        h, w = image.shape[:2]
        channels = 1 if image.ndim == 2 else image.shape[2]
        if h <= 0 or w <= 0 or channels not in (1, 3, 4):
            raise ValueError(f"{self.label}: unsupported image shape {image.shape}")
        if h * w * channels > self.max_bytes:
            raise ValueError(f"{self.label}: image too large ({h}x{w}x{channels})")
        out.write(HEADER.pack(self.magic, h, w, channels, millis))
        out.write(np.ascontiguousarray(image, dtype=np.uint8).tobytes())
        out.flush()

    def read(self, inp: BinaryIO) -> tuple[np.ndarray, int] | None:
        head = _read_exactly(inp, HEADER.size)
        if head is None:
            return None
        magic, h, w, channels, millis = HEADER.unpack(head)
        if magic != self.magic:
            raise ValueError(f"{self.label}: lost track of the pictures")
        size = h * w * channels
        if h == 0 or w == 0 or channels not in (1, 3, 4) or size > self.max_bytes:
            raise ValueError(f"{self.label}: invalid frame header ({h}x{w}x{channels})")
        body = _read_exactly(inp, size)
        if body is None:
            return None
        shape = (h, w, channels) if channels > 1 else (h, w)
        return np.frombuffer(body, dtype=np.uint8).reshape(shape), millis


def isolate_protocol_stdout():
    """Reserve original fd 1 strictly for JSON protocol lines; redirect stray stdout to stderr."""
    proto_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return os.fdopen(proto_fd, "w", encoding="utf-8", buffering=1)


@dataclass(frozen=True)
class WorkerStats:
    """Throughput and latency snapshot for a subprocess vision worker."""

    frames: int = 0
    last_ms: float | None = None
    avg_ms: float | None = None
    fps: float = 0.0


class RollingFps:
    """Sliding-window FPS and latency tracker (thread-external; caller holds lock)."""

    def __init__(self, maxlen: int = 64, window_seconds: float = FPS_WINDOW_SECONDS):
        self.window_seconds = float(window_seconds)
        self._times: deque[float] = deque(maxlen=maxlen)
        self._latencies: deque[float] = deque(maxlen=min(maxlen, 30))
        self.frames = 0
        self.last_ms: float | None = None

    def reset(self) -> None:
        self._times.clear()
        self._latencies.clear()
        self.frames = 0
        self.last_ms = None

    def record(self, timestamp: float, latency_ms: float | None = None) -> None:
        self.frames += 1
        self._times.append(timestamp)
        if latency_ms is not None and math.isfinite(latency_ms) and latency_ms >= 0.0:
            self.last_ms = float(latency_ms)
            self._latencies.append(float(latency_ms))

    def fps(self, now: float, *, min_window: float = 0.0) -> float:
        cutoff = max(self.window_seconds, min_window)
        while self._times and now - self._times[0] > cutoff:
            self._times.popleft()
        if len(self._times) < 2:
            return 0.0
        span = max(self._times[-1] - self._times[0], max(0.0, now - self._times[-1]))
        if span <= 1e-6:
            return 0.0
        return (len(self._times) - 1) / span

    def snapshot(self, now: float, *, min_window: float = 0.0) -> WorkerStats:
        avg_ms = (sum(self._latencies) / len(self._latencies)) if self._latencies else None
        return WorkerStats(
            frames=self.frames,
            last_ms=self.last_ms,
            avg_ms=avg_ms,
            fps=self.fps(now, min_window=min_window),
        )


def parse_control_line(line: str) -> tuple[str, str] | None:
    """Classify a worker JSON control line as ('ready'|'error'|'warning', message) or None."""
    if line.startswith('{"ready"'):
        return "ready", ""
    if line.startswith('{"error"'):
        try:
            return "error", str(json.loads(line)["error"])
        except (ValueError, KeyError, TypeError):
            return "error", line
    if line.startswith('{"warning"'):
        try:
            return "warning", str(json.loads(line)["warning"])
        except (ValueError, KeyError, TypeError):
            return "warning", line
    return None


class SubprocessWorker:
    """Lifecycle manager for an isolated JSON-over-pipe CPU vision worker.

    Handles executable/model pre-checks, PYTHONPATH injection, ready handshake,
    stderr silencing, exponential backoff restarts, early-death protection,
    SIGILL detection, and graceful shutdown.
    """

    def __init__(
        self,
        command: list[str],
        *,
        name: str,
        logger: logging.Logger,
        clock: Callable[[], float] = time.monotonic,
        max_starts: int = MAX_STARTS,
        max_early_deaths: int = MAX_EARLY_DEATHS,
        restart_seconds: float = RESTART_SECONDS,
        illegal_instruction_msg: str | None = None,
        stop_on_first_early_death: bool = False,
        fallback_note: str = "",
    ):
        self.command = list(command)
        self.name = name
        self.log = logger
        self.clock = clock
        self.max_starts = max_starts
        self.max_early_deaths = max_early_deaths
        self.restart_seconds = restart_seconds
        self.illegal_instruction_msg = illegal_instruction_msg
        self.stop_on_first_early_death = stop_on_first_early_death
        self.fallback_note = fallback_note

        self.proc: subprocess.Popen | None = None
        self.starts = 0
        self.stopped_at = float("-inf")
        self.retry_after = restart_seconds
        self.early_deaths = 0
        self.why_not = ""
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._reader: threading.Thread | None = None

    @property
    def running(self) -> bool:
        proc = self.proc
        return proc is not None and proc.poll() is None

    @property
    def ready(self) -> bool:
        return self._ready.is_set()

    @property
    def active(self) -> bool:
        return self.running or (self.starts < self.max_starts and not self.why_not)

    def preflight_check(self) -> str | None:
        """Override to check model/python paths before spawn; return error text or None."""
        return None

    def on_starting(self) -> None:
        """Override to reset subclass state while spawning a fresh worker."""

    def on_line(self, line: str) -> None:
        """Override to decode one non-control JSON result line from the worker."""

    def on_stopped(self) -> None:
        """Override to clear transient state after a worker exits."""

    def start(self) -> bool:
        if self.running:
            return True
        if self.starts >= self.max_starts or self.clock() - self.stopped_at < self.retry_after:
            return False
        err = self.preflight_check()
        if err:
            self.why_not = err
            self.starts = self.max_starts
            self.log.info("%s off: %s", self.name, self.why_not)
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
            self.why_not = f"couldn't start the {self.name.lower()} worker: {e}"
            self.log.warning("%s off: %s", self.name, self.why_not)
            self.stopped_at = self.clock()
            self.retry_after = self.restart_seconds * 2 ** max(0, self.starts - 1)
            return False
        self.on_starting()
        self._ready.clear()
        self._reader = threading.Thread(
            target=self._read_loop,
            args=(self.proc,),
            daemon=True,
            name=self.name.lower().replace(" ", "-"),
        )
        self._reader.start()
        self.log.info("%s started (%s)", self.name, " ".join(self.command))
        return True

    def _read_loop(self, proc: subprocess.Popen) -> None:
        became_ready = False
        try:
            stdout = proc.stdout
            if stdout is None:
                return
            for raw in stdout:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                ctrl = parse_control_line(line)
                if ctrl is not None:
                    kind, msg = ctrl
                    if kind == "ready":
                        self.why_not = ""
                        became_ready = True
                        self._ready.set()
                        self.log.info("%s ready", self.name)
                    elif kind == "error":
                        self.why_not = msg
                        self.log.warning("%s stopped: %s", self.name, self.why_not)
                    else:
                        self.log.warning("%s worker warning: %s", self.name, msg)
                    continue
                self.on_line(line)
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
        if proc.returncode in ILLEGAL_INSTRUCTION and self.illegal_instruction_msg:
            self.why_not = self.illegal_instruction_msg
        elif proc.returncode not in (0, 1) and not self.why_not:
            self.why_not = f"the {self.name.lower()} worker crashed (exit code {proc.returncode})"
        if not became_ready and proc is self.proc:
            self.early_deaths += 1
        self._handle_exit(proc, became_ready)

    def _handle_exit(self, proc: subprocess.Popen, became_ready: bool) -> None:
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                return
            if self.proc is None or proc is not self.proc:
                return
            self.stopped_at = self.clock()
            self._ready.clear()
            self.on_stopped()
            if not self.why_not:
                self.why_not = f"the {self.name.lower()} worker stopped"
            self.retry_after = self.restart_seconds * 2 ** max(0, self.starts - 1)
            give_up = (
                (self.stop_on_first_early_death and not became_ready)
                or self.early_deaths >= self.max_early_deaths
                or self.starts >= self.max_starts
            )
            if give_up:
                self.starts = self.max_starts
                suffix = f"; {self.fallback_note}" if self.fallback_note else ""
                self.log.warning("%s off (%s)%s", self.name, self.why_not, suffix)
            else:
                self.log.warning(
                    "%s stopped (%s); will try again in %.0f s",
                    self.name, self.why_not, self.retry_after,
                )

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        reader, self._reader = self._reader, None
        self._ready.clear()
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
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=1.0)
