"""Tests for the shared subprocess worker framework (worker.py)."""

from __future__ import annotations

import io
import logging
import subprocess
import sys

import numpy as np
import pytest

from desk_presence import worker


def test_frame_codec_roundtrip_and_guards():
    codec = worker.FrameCodec(b"TF", "test worker")
    img = np.arange(4 * 6 * 3, dtype=np.uint8).reshape(4, 6, 3)
    buf = io.BytesIO()
    codec.write(buf, img, 12345)
    buf.seek(0)
    decoded, millis = codec.read(buf)
    assert millis == 12345
    assert np.array_equal(decoded, img)

    # Empty stream returns None
    assert codec.read(io.BytesIO()) is None

    # Wrong magic rejected
    bad = worker.HEADER.pack(b"XX", 2, 2, 3, 1) + bytes(12)
    with pytest.raises(ValueError, match="lost track"):
        codec.read(io.BytesIO(bad))

    # Oversize header rejected before allocation
    huge = worker.HEADER.pack(b"TF", 10000, 10000, 3, 1)
    with pytest.raises(ValueError, match="invalid frame header"):
        codec.read(io.BytesIO(huge))

    # Truncated body returns None
    trunc = worker.HEADER.pack(b"TF", 4, 4, 3, 1) + bytes(5)
    assert codec.read(io.BytesIO(trunc)) is None


def test_downscale_preserves_aspect_and_drops_alpha():
    rgba = np.zeros((480, 640, 4), dtype=np.uint8)
    out = worker.downscale(rgba, 256)
    assert out.shape == (192, 256, 3)
    # Never upscales
    small = np.zeros((100, 120, 3), dtype=np.uint8)
    assert worker.downscale(small, 256).shape == (100, 120, 3)


def test_rolling_fps_and_control_lines():
    rf = worker.RollingFps(maxlen=10, window_seconds=5.0)
    rf.record(1.0, latency_ms=20.0)
    rf.record(1.5, latency_ms=30.0)
    rf.record(2.0, latency_ms=25.0)
    st = rf.snapshot(2.0)
    assert st.frames == 3
    assert st.last_ms == 25.0
    assert st.avg_ms == pytest.approx(25.0)
    assert st.fps == pytest.approx(2.0)

    assert worker.parse_control_line('{"ready": true}') == ("ready", "")
    assert worker.parse_control_line('{"error": "boom"}') == ("error", "boom")
    assert worker.parse_control_line('{"warning": "careful"}') == ("warning", "careful")
    assert worker.parse_control_line('{"t": 1, "objects": []}') is None


def test_subprocess_worker_lifecycle_and_sigill():
    log = logging.getLogger("test_worker")
    received: list[str] = []

    class EchoWorker(worker.SubprocessWorker):
        def on_line(self, line: str) -> None:
            received.append(line)

    script = (
        "import sys, json; "
        "sys.stdout.write(json.dumps({'ready': True}) + '\\n'); "
        "sys.stdout.write(json.dumps({'t': 1, 'ok': True}) + '\\n'); "
        "sys.stdout.flush(); "
        "sys.stdin.read()"
    )
    w = EchoWorker([sys.executable, "-c", script], name="Echo", logger=log)
    assert w.start() is True
    assert w._ready.wait(timeout=5.0)
    assert w.running
    w.stop()
    assert not w.running
    assert received == ['{"t": 1, "ok": true}']

    # Preflight error disables cleanly
    class FailingPreflight(worker.SubprocessWorker):
        def preflight_check(self) -> str | None:
            return "model missing"

    wf = FailingPreflight([sys.executable], name="Fail", logger=log)
    assert wf.start() is False
    assert wf.why_not == "model missing"
    assert not wf.active

    # Fake SIGILL exit code produces illegal_instruction_msg
    class FakeProc:
        stdout = io.BytesIO(b"")
        returncode = 132

        def poll(self):
            return 132

        def wait(self, timeout=None):
            return 132

    ws = worker.SubprocessWorker(
        [sys.executable], name="Sigill", logger=log, illegal_instruction_msg="bad CPU build"
    )
    ws.proc = FakeProc()  # type: ignore[assignment]
    ws.starts = 1
    ws._read_loop(ws.proc)  # type: ignore[arg-type]
    assert ws.why_not == "bad CPU build"
