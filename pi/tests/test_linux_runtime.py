import builtins
import io
import json
import os
import signal
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from desk_presence import __main__ as cli
from desk_presence import config, linux_runtime


def _make_fake_sys(tmp_path: Path) -> Path:
    root = tmp_path / "sysroot"
    thermal = root / "sys/class/thermal/thermal_zone0/temp"
    thermal.parent.mkdir(parents=True)
    thermal.write_text("51234\n", encoding="utf-8")

    proc = root / "proc"
    proc.mkdir(parents=True)
    (proc / "meminfo").write_text(
        "MemTotal:        8000000 kB\n"
        "MemFree:         2000000 kB\n"
        "MemAvailable:    6500000 kB\n",
        encoding="utf-8",
    )
    (proc / "loadavg").write_text("0.42 0.38 0.31 2/241 1234\n", encoding="utf-8")
    (proc / "uptime").write_text("9005.50 18000.00\n", encoding="utf-8")

    udc = root / "sys/class/udc/fe980000.usb/state"
    udc.parent.mkdir(parents=True)
    udc.write_text("configured\n", encoding="utf-8")

    rf0 = root / "sys/class/rfkill/rfkill0"
    rf0.mkdir(parents=True)
    (rf0 / "type").write_text("bluetooth\n", encoding="utf-8")
    (rf0 / "state").write_text("0\n", encoding="utf-8")

    rf1 = root / "sys/class/rfkill/rfkill1"
    rf1.mkdir(parents=True)
    (rf1 / "type").write_text("wlan\n", encoding="utf-8")
    (rf1 / "state").write_text("1\n", encoding="utf-8")

    (root / "var/log").mkdir(parents=True)
    (root / "dev").mkdir(parents=True)
    (root / "dev/i2c-1").write_text("", encoding="utf-8")
    return root


def _make_settings(tmp_path: Path) -> config.Settings:
    events_dir = tmp_path / "home"
    events_dir.mkdir(exist_ok=True)
    kb = tmp_path / "hidg0"
    kb.write_text("", encoding="utf-8")
    helper = tmp_path / "ttyGS0"
    helper.write_text("", encoding="utf-8")
    face_file = events_dir / "face.npz"
    face_file.write_bytes(b"SECRET_BIOMETRIC_SENTINEL")
    models_dir = tmp_path / "models"
    models_dir.mkdir(exist_ok=True)
    hand_py = tmp_path / "hand_python"
    hand_py.write_text("", encoding="utf-8")
    hand_model = tmp_path / "gesture_recognizer.task"
    hand_model.write_bytes(b"model")
    objects_model = tmp_path / "object_detection_nanodet_2022nov.onnx"
    objects_model.write_bytes(b"model")
    expressions_model = tmp_path / "face_landmarker.task"
    expressions_model.write_bytes(b"model")
    habits_dir = events_dir / "habits"
    habits_dir.mkdir(exist_ok=True)
    return config.Settings(
        keyboard_device=str(kb),
        helper_device=str(helper),
        event_log=str(events_dir / "events.jsonl"),
        unlock=config.UnlockSettings(face_file=str(face_file), models_dir=str(models_dir)),
        gestures=config.GestureSettings(hand_python=str(hand_py), hand_model=str(hand_model)),
        objects=config.ObjectSettings(model=str(objects_model)),
        expressions=config.ExpressionSettings(model=str(expressions_model)),
        habits=config.HabitSettings(folder=str(habits_dir)),
    )


def test_read_cpu_temp_c(tmp_path):
    f = tmp_path / "temp"
    f.write_text("48500\n", encoding="utf-8")
    assert linux_runtime.read_cpu_temp_c(f) == pytest.approx(48.5)
    f.write_text("not-a-number", encoding="utf-8")
    assert linux_runtime.read_cpu_temp_c(f) is None
    f.write_text("nan", encoding="utf-8")
    assert linux_runtime.read_cpu_temp_c(f) is None
    assert linux_runtime.read_cpu_temp_c(tmp_path / "missing") is None


def test_read_meminfo(tmp_path):
    f = tmp_path / "meminfo"
    f.write_text(
        "MemTotal:        7998120 kB\n"
        "MemAvailable:    6543210 kB\n"
        "BadLine\n"
        "Buffers:         12345 kB\n",
        encoding="utf-8",
    )
    assert linux_runtime.read_meminfo(f) == {
        "total": 7998120 * 1024,
        "available": 6543210 * 1024,
    }
    f.write_text("MemTotal: -5 kB\nMemAvailable: abc kB\n", encoding="utf-8")
    assert linux_runtime.read_meminfo(f) is None
    assert linux_runtime.read_meminfo(tmp_path / "missing") is None


def test_read_loadavg(tmp_path):
    f = tmp_path / "loadavg"
    f.write_text("1.25 0.75 0.50 1/200 4321\n", encoding="utf-8")
    assert linux_runtime.read_loadavg(f) == (1.25, 0.75, 0.50)
    f.write_text("0.10 0.20\n", encoding="utf-8")
    assert linux_runtime.read_loadavg(f) is None
    f.write_text("0.10 -1.0 0.30\n", encoding="utf-8")
    assert linux_runtime.read_loadavg(f) is None
    f.write_text("inf 0.20 0.30\n", encoding="utf-8")
    assert linux_runtime.read_loadavg(f) is None
    assert linux_runtime.read_loadavg(tmp_path / "missing") is None


def test_read_uptime_seconds(tmp_path):
    f = tmp_path / "uptime"
    f.write_text("1234.56 5678.90\n", encoding="utf-8")
    assert linux_runtime.read_uptime_seconds(f) == pytest.approx(1234.56)
    f.write_text("-10.0 0.0\n", encoding="utf-8")
    assert linux_runtime.read_uptime_seconds(f) is None
    f.write_text("garbage\n", encoding="utf-8")
    assert linux_runtime.read_uptime_seconds(f) is None
    assert linux_runtime.read_uptime_seconds(tmp_path / "missing") is None


def test_cpu_percent_sampler(tmp_path):
    # Missing file returns None cleanly (simulating non-Linux or unreadable /proc/stat).
    missing = linux_runtime.CpuPercentSampler(tmp_path / "missing")
    assert missing.sample() is None

    stat = tmp_path / "stat"
    sampler = linux_runtime.CpuPercentSampler(stat)

    # First call primes cached counters and returns None.
    stat.write_text(
        "cpu  100 20 30 300 50 0 0 0 10 5\n"
        "cpu0 50 10 15 150 25 0 0 0 5 2\n",
        encoding="utf-8",
    )
    assert sampler.sample() is None

    # Second call: total delta = (130-100)+(20-20)+(50-30)+(340-300)+(60-50) = 100
    # idle delta = (340-300)+(60-50) = 50 -> 50.0% busy (guest/guest_nice not double-counted).
    stat.write_text(
        "cpu  130 20 50 340 60 0 0 0 99 99\n"
        "cpu0 65 10 25 170 30 0 0 0 50 50\n",
        encoding="utf-8",
    )
    assert sampler.sample() == pytest.approx(50.0)

    # Zero-delta snapshot returns None without crashing.
    assert sampler.sample() is None

    # 4-column snapshot without iowait still works cleanly (idle_delta=0 -> 100.0%).
    s4 = linux_runtime.CpuPercentSampler(tmp_path / "stat4")
    (tmp_path / "stat4").write_text("cpu  10 0 10 80\n", encoding="utf-8")
    assert s4.sample() is None
    (tmp_path / "stat4").write_text("cpu  30 0 20 80\n", encoding="utf-8")
    assert s4.sample() == pytest.approx(100.0)

    # Clamp bounds: idle delta > total delta clamps to 0.0; negative idle delta clamps to 100.0.
    (tmp_path / "stat4").write_text("cpu  20 0 20 110\n", encoding="utf-8")
    assert s4.sample() == pytest.approx(0.0)
    (tmp_path / "stat4").write_text("cpu  60 0 60 80\n", encoding="utf-8")
    assert s4.sample() == pytest.approx(100.0)

    # Negative total delta (counter reset) returns None.
    (tmp_path / "stat4").write_text("cpu  1 0 1 1\n", encoding="utf-8")
    assert s4.sample() is None

    # Missing aggregate 'cpu ' line returns None.
    bad = tmp_path / "bad_stat"
    bad.write_text("cpu0 1 2 3 4\n", encoding="utf-8")
    assert linux_runtime.CpuPercentSampler(bad).sample() is None


def test_read_disk_usage(tmp_path):
    usage = linux_runtime.read_disk_usage(tmp_path)
    assert usage is not None
    assert set(usage) == {"total", "used", "free"}
    assert usage["total"] >= usage["free"] >= 0
    assert linux_runtime.read_disk_usage(tmp_path / "does-not-exist") is None


def test_read_radios_and_udc(tmp_path):
    rf = tmp_path / "rfkill"
    for name, kind, state in [
        ("rfkill0", "wlan", "0"),
        ("rfkill1", "wlan", "1"),       # second wlan unblocked => wlan True
        ("rfkill2", "bluetooth", "0"),  # soft-blocked
        ("rfkill3", "nfc", "2"),        # hard-blocked
        ("rfkill4", "gps", "9"),        # invalid state ignored
        ("rfkill5", "", "1"),           # missing type ignored
    ]:
        d = rf / name
        d.mkdir(parents=True)
        if kind:
            (d / "type").write_text(f"{kind}\n", encoding="utf-8")
        (d / "state").write_text(f"{state}\n", encoding="utf-8")
    (rf / "not-a-dir").write_text("ignored", encoding="utf-8")

    assert linux_runtime.read_radios(rf) == {"wlan": True, "bluetooth": False, "nfc": False}
    assert linux_runtime.read_radios(tmp_path / "missing") == {}

    udc = tmp_path / "udc"
    assert linux_runtime.read_udc_state(udc) is None
    state = udc / "fe980000.usb/state"
    state.parent.mkdir(parents=True)
    state.write_text("not attached\n", encoding="utf-8")
    assert linux_runtime.read_udc_state(udc) == "not attached"


def test_sd_notify_noop_cases(monkeypatch):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert linux_runtime.sd_notify("READY=1") is False

    monkeypatch.setenv("NOTIFY_SOCKET", "")
    assert linux_runtime.sd_notify("READY=1") is False
    assert linux_runtime.sd_notify("READY=1", socket_path="") is False
    assert linux_runtime.sd_notify("", socket_path="/run/systemd/notify") is False
    assert linux_runtime.sd_notify("READY=1", socket_path="relative.sock") is False
    assert linux_runtime.sd_notify("READY=1", socket_path="@") is False

    monkeypatch.delattr(socket, "AF_UNIX", raising=False)
    assert linux_runtime.sd_notify("READY=1", socket_path="/run/systemd/notify") is False


def test_sd_notify_abstract_and_path_encoding(monkeypatch):
    sent = []

    class FakeSocket:
        def __init__(self, family, kind):
            sent.append(("init", family, kind))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def settimeout(self, timeout):
            pass

        def sendto(self, data, address):
            sent.append(("sendto", data, address))

    monkeypatch.setattr(socket, "AF_UNIX", 1, raising=False)
    monkeypatch.setattr(socket, "socket", FakeSocket)

    assert linux_runtime.sd_notify("READY=1", socket_path="/run/systemd/notify") is True
    assert linux_runtime.sd_notify("STOPPING=1", socket_path="@desk-notify") is True
    assert sent[1] == ("sendto", b"READY=1", "/run/systemd/notify")
    assert sent[3] == ("sendto", b"STOPPING=1", b"\x00desk-notify")


def test_sd_notify_real_unix_socket(tmp_path):
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("AF_UNIX not available on this platform")
    sock_path = str(tmp_path / "notify.sock")
    try:
        server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    except OSError:
        pytest.skip("AF_UNIX SOCK_DGRAM not supported on this platform")
    with server:
        server.bind(sock_path)
        server.settimeout(1.0)
        assert linux_runtime.sd_notify("READY=1", socket_path=sock_path) is True
        assert server.recv(1024) == b"READY=1"

    if sys.platform.startswith("linux"):
        abstract_name = f"@desk-presence-test-{os.getpid()}"
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as abstract_server:
            abstract_server.bind(b"\x00" + abstract_name[1:].encode("utf-8"))
            abstract_server.settimeout(1.0)
            assert linux_runtime.sd_notify("WATCHDOG=1", socket_path=abstract_name) is True
            assert abstract_server.recv(1024) == b"WATCHDOG=1"


def test_collect_health_never_reads_face_file(tmp_path, monkeypatch):
    root = _make_fake_sys(tmp_path)
    dest = tmp_path / "opt"
    dest.mkdir()
    (dest / "version").write_text("abc1234\n", encoding="utf-8")
    (dest / "branch").write_text("main\n", encoding="utf-8")
    settings = _make_settings(tmp_path)
    face_resolved = Path(settings.unlock.face_file).resolve()

    real_open = builtins.open
    real_read_bytes = Path.read_bytes
    real_read_text = Path.read_text

    def guarded_open(file, *args, **kwargs):
        if isinstance(file, (str, os.PathLike)) and Path(file).resolve() == face_resolved:
            raise AssertionError("collect_health must never open face.npz")
        return real_open(file, *args, **kwargs)

    def guarded_read_bytes(self):
        if self.resolve() == face_resolved:
            raise AssertionError("collect_health must never read face.npz")
        return real_read_bytes(self)

    def guarded_read_text(self, *args, **kwargs):
        if self.resolve() == face_resolved:
            raise AssertionError("collect_health must never read face.npz")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    monkeypatch.setattr(Path, "read_text", guarded_read_text)

    data = linux_runtime.collect_health(
        settings, sys_root=root, dest=dest, throttle_reader=lambda: 0x50000
    )
    assert data["version"] == "abc1234"
    assert data["branch"] == "main"
    assert data["installed"] == "abc1234 (main)"
    assert data["cpu_temp_c"] == pytest.approx(51.234)
    assert data["loadavg"] == [0.42, 0.38, 0.31]
    assert data["uptime_seconds"] == pytest.approx(9005.5)
    assert data["memory"] == {"total": 8000000 * 1024, "available": 6500000 * 1024}
    assert data["disk"]["event_log"] is not None
    assert data["disk"]["var_log"] is not None
    assert data["usb"] == {
        "udc_state": "configured",
        "keyboard_device": True,
        "helper_device": True,
        "i2c_device": True,
    }
    assert data["throttled"] == {
        "flags": 0x50000,
        "hex": "0x50000",
        "under_voltage_now": False,
        "under_voltage_since_boot": True,
        "too_hot_or_throttled": True,
    }
    assert data["radios"] == {"bluetooth": False, "wlan": True}
    assert data["readiness"] == {
        "face_file_exists": True,
        "face_models_dir_exists": True,
        "hand_python_exists": True,
        "hand_model_exists": True,
        "objects_model_exists": True,
        "expressions_model_exists": True,
        "habits_dir_exists": True,
    }

    text = linux_runtime.format_health(data)
    assert "SECRET_BIOMETRIC_SENTINEL" not in text
    assert "SECRET_BIOMETRIC_SENTINEL" not in json.dumps(data)
    assert "abc1234 (main)" in text
    assert "51.2 C" in text
    assert "0.42, 0.38, 0.31" in text
    assert "2h 30m 5s" in text
    assert "0x50000 (under-voltage since boot, throttled/hot)" in text
    assert "bluetooth: blocked, wlan: unblocked" in text
    assert "face enrolled: yes" in text
    assert "objects model: yes" in text
    assert "expressions model: yes" in text
    assert "habits dir: yes" in text


def test_format_health_handles_empty_dict():
    text = linux_runtime.format_health({})
    assert "Camera Buddy health" in text
    assert "unknown" in text


def test_cli_health_text_and_json(tmp_path, monkeypatch, capsys):
    root = _make_fake_sys(tmp_path)
    dest = tmp_path / "opt"
    dest.mkdir()
    settings = _make_settings(tmp_path)
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f'keyboard_device = "{Path(settings.keyboard_device).as_posix()}"\n'
        f'helper_device = "{Path(settings.helper_device).as_posix()}"\n'
        f'event_log = "{Path(settings.event_log).as_posix()}"\n'
        "[unlock]\n"
        f'face_file = "{Path(settings.unlock.face_file).as_posix()}"\n'
        f'models_dir = "{Path(settings.unlock.models_dir).as_posix()}"\n'
        "[gestures]\n"
        f'hand_python = "{Path(settings.gestures.hand_python).as_posix()}"\n'
        f'hand_model = "{Path(settings.gestures.hand_model).as_posix()}"\n',
        encoding="utf-8",
    )
    real_collect = linux_runtime.collect_health
    monkeypatch.setattr(
        linux_runtime,
        "collect_health",
        lambda s: real_collect(s, sys_root=root, dest=dest, throttle_reader=lambda: 0),
    )

    monkeypatch.setattr(sys, "argv", ["desk_presence", "--config", str(cfg), "health"])
    cli.main()
    text_out = capsys.readouterr().out
    assert "Camera Buddy health" in text_out
    assert "51.2 C" in text_out
    assert "0x0 (ok)" in text_out
    assert "SECRET_BIOMETRIC_SENTINEL" not in text_out

    monkeypatch.setattr(sys, "argv", ["desk_presence", "--config", str(cfg), "health", "--json"])
    cli.main()
    payload = json.loads(capsys.readouterr().out)
    assert payload["cpu_temp_c"] == pytest.approx(51.234)
    assert payload["throttled"]["hex"] == "0x0"
    assert payload["readiness"]["face_file_exists"] is True


def test_signal_handlers_run_and_non_run(monkeypatch):
    registered = {}
    monkeypatch.setattr(signal, "signal", lambda sig, fn: registered.setdefault(sig, fn))
    monkeypatch.setattr(signal, "SIGHUP", 1, raising=False)

    cli.install_signal_handlers("run")
    assert signal.SIGTERM in registered
    assert 1 in registered
    assert registered[1] is cli._on_sighup

    cleaned = []
    handler = registered[signal.SIGTERM]
    with pytest.raises(cli.GracefulStop):
        try:
            handler(signal.SIGTERM, None)
        finally:
            cleaned.append("released")
    assert cleaned == ["released"]
    assert issubclass(cli.GracefulStop, KeyboardInterrupt)
    assert not issubclass(cli.GracefulStop, Exception)
    # Duplicate SIGTERM during teardown is ignored so finally blocks finish.
    assert handler(signal.SIGTERM, None) is None

    registered.clear()
    cli.install_signal_handlers("check")
    assert signal.SIGTERM in registered
    assert 1 not in registered
    with pytest.raises(SystemExit) as exc:
        registered[signal.SIGTERM](signal.SIGTERM, None)
    assert exc.value.code == 0


def test_sighup_handler_is_safe_and_logs(monkeypatch):
    r_fd, w_fd = os.pipe()
    try:
        monkeypatch.setattr(sys, "stderr", SimpleNamespace(fileno=lambda: w_fd))
        cli._on_sighup(1, None)
        os.close(w_fd)
        w_fd = -1
        output = os.read(r_fd, 4096)
        assert b"SIGHUP" in output
    finally:
        os.close(r_fd)
        if w_fd != -1:
            os.close(w_fd)

    class BrokenStderr:
        def fileno(self):
            raise io.UnsupportedOperation("no fileno")

    monkeypatch.setattr(sys, "stderr", BrokenStderr())
    cli._on_sighup(1, None)  # must not raise


def test_main_run_catches_graceful_stop_and_clears_display(tmp_path, monkeypatch):
    display_events = []

    class FakeDisplay:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            display_events.append("start")
            return self

        def camera_error(self):
            display_events.append("camera_error")

        def close(self, clear=True):
            display_events.append(("close", clear))

    def fake_run_camera(settings, command, display):
        try:
            cli._make_sigterm_handler()(signal.SIGTERM, None)
        finally:
            display_events.append("inner_cleanup")

    import desk_presence.display as display_mod

    monkeypatch.setattr(display_mod, "Display", FakeDisplay)
    monkeypatch.setattr(cli, "install_signal_handlers", lambda cmd: None)
    monkeypatch.setattr(cli, "run_camera", fake_run_camera)
    monkeypatch.setattr(sys, "argv", ["desk_presence", "run"])

    cli.main()
    assert display_events == ["start", "inner_cleanup", ("close", True)]
