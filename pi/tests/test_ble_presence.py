"""Tests for offline Bluetooth 5.0 phone-nearby proximity and practice-first unlock gating."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from desk_presence import ble_presence, config, protocol
from desk_presence.app import DeskPresence
from desk_presence.ble_presence import (
    BleProximityTracker,
    BleSnapshot,
    BleState,
    BluezCliBackend,
    BluezDbusBackend,
    ProbeReading,
    ble_test,
    format_status,
    parse_bluetoothctl_info,
    parse_bluetoothctl_show,
    parse_bluez_dbus_objects,
    parse_hcitool_rssi,
    validate_mac,
)
from desk_presence.config import BleSettings, Settings, UnlockSettings
from desk_presence.events import EventLog
from desk_presence.faces import Faceprint
from desk_presence.keyboard import PracticeKeyboard
from fake_faces import IMAGE, YOU, FakeEngine
from helpers import frame, person

REPO_ROOT = Path(__file__).resolve().parents[2]
DESK_BLE_PAIR = REPO_ROOT / "pi" / "setup" / "desk-ble-pair"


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


def _events_in(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class FakeBackend:
    """In-memory BlueZ probe backend for deterministic unit tests."""

    def __init__(self, reading: ProbeReading | None = None):
        self.reading = reading or ProbeReading(available=True, rssi=-62, paired=True, resolved_rpa=True)
        self.calls: list[str] = []
        self.error: Exception | None = None

    def probe(self, mac: str) -> ProbeReading:
        self.calls.append(mac)
        if self.error is not None:
            raise self.error
        return self.reading


class FakeHelper:
    def __init__(self, status: str = protocol.UNLOCKED):
        self.status = status
        self.silent_for = 0.0
        self.sent: list[str] = []

    @property
    def pc_locked(self):
        return None if self.status is None else self.status != protocol.UNLOCKED

    def send(self, m: str) -> None:
        if m not in protocol.CAMERA.values():
            self.sent.append(m)


class LivePC(FakeHelper):
    """Locks on Windows+L and unlocks when the right PIN is typed."""

    def __init__(self, pin: str = "2468"):
        super().__init__(status=protocol.UNLOCKED)
        self.pin = pin
        self.pressed: list[str] = []

    def lock_pc(self) -> None:
        self.pressed.append("Windows+L")
        self.status = protocol.LOCK_SCREEN

    def wake(self) -> None:
        self.pressed.append("Ctrl")

    def type_text(self, text: str) -> None:
        self.pressed.append("PIN")
        if text == self.pin:
            self.status = protocol.UNLOCKED

    def enter(self) -> None:
        self.pressed.append("Enter")

    def clear(self, count: int) -> None:
        self.pressed.append("Backspace")


def _play(app: DeskPresence, start: float, seconds: float, people, step: float = 0.1) -> float:
    t = start
    while t < start + seconds:
        f = frame(t, people)
        if app.wants_images:
            f.image = IMAGE
        app.handle(f)
        t = round(t + step, 3)
    return t


def _desk_parts(tmp_path: Path, **settings_kwargs):
    s = Settings(event_log=str(tmp_path / "events.jsonl"), **settings_kwargs)
    fp = Faceprint(np.stack([YOU]), np.array([0.12], dtype=np.float32))
    return s, FakeEngine(), fp


# --- MAC validation & injection safety ---


def test_validate_mac_accepts_and_normalizes_valid_addresses():
    assert validate_mac("AA:BB:CC:DD:EE:FF") == "AA:BB:CC:DD:EE:FF"
    assert validate_mac("aa:bb:cc:dd:ee:ff") == "AA:BB:CC:DD:EE:FF"
    assert validate_mac("01:23:45:67:89:aB") == "01:23:45:67:89:AB"


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "not-a-mac",
        "AA-BB-CC-DD-EE-FF",
        "AABBCCDDEEFF",
        "AA:BB:CC:DD:EE",
        "AA:BB:CC:DD:EE:FF:00",
        "GG:BB:CC:DD:EE:FF",
        " AA:BB:CC:DD:EE:FF",
        "AA:BB:CC:DD:EE:FF ",
        "AA:BB:CC:DD:EE:FF\n",
        "AA:BB:CC:DD:EE:FF; rm -rf /",
        "$(id)",
        "--help",
        "00:00:00:00:00:00",
        "FF:FF:FF:FF:FF:FF",
        "ff:ff:ff:ff:ff:ff",
        123,
        None,
        True,
    ],
)
def test_validate_mac_rejects_invalid_and_injection_inputs(bad):
    with pytest.raises(ValueError):
        validate_mac(bad)


def test_backends_reject_invalid_mac_before_running_commands():
    called = []

    def fail_runner(*args, **kwargs):
        called.append(args)
        raise AssertionError("runner must never be called for an invalid MAC")

    cli = BluezCliBackend(runner=fail_runner)
    dbus = BluezDbusBackend(runner=fail_runner)
    for bad in ("AA:BB:CC:DD:EE:FF; whoami", "--version", "00:00:00:00:00:00", ""):
        with pytest.raises(ValueError):
            cli.probe(bad)
        with pytest.raises(ValueError):
            dbus.probe(bad)
    assert called == []


# --- Config [ble] validation & backward compatibility ---


def test_ble_config_defaults_and_backward_compatibility(tmp_path):
    old_cfg = tmp_path / "old.toml"
    old_cfg.write_text("practice_mode = true\n[presence]\naway_seconds = 6.0\n", encoding="utf-8")
    loaded = config.load(old_cfg)
    assert loaded.ble == BleSettings()
    assert loaded.ble.enabled is False
    assert loaded.ble.device_mac == ""
    assert loaded.ble.require_for_unlock is False
    assert loaded.ble.practice_mode is True
    assert loaded.ble.enter_rssi == -68
    assert loaded.ble.leave_rssi == -78
    assert loaded.ble.poll_seconds == 5.0
    assert loaded.ble.stale_grace_seconds == 180.0
    assert loaded.ble.fail_open_if_unavailable is True


def test_ble_config_loads_valid_section_and_normalizes_mac(tmp_path):
    cfg = tmp_path / "ble.toml"
    cfg.write_text(
        "[ble]\n"
        "enabled = true\n"
        'device_mac = "a1:b2:c3:d4:e5:f6"\n'
        "require_for_unlock = true\n"
        "practice_mode = false\n"
        "enter_rssi = -65\n"
        "leave_rssi = -80\n"
        "poll_seconds = 3\n"
        "stale_grace_seconds = 120\n"
        "fail_open_if_unavailable = false\n",
        encoding="utf-8",
    )
    loaded = config.load(cfg)
    assert loaded.ble.enabled is True
    assert loaded.ble.device_mac == "A1:B2:C3:D4:E5:F6"
    assert loaded.ble.poll_seconds == 3.0
    assert loaded.ble.stale_grace_seconds == 120.0
    assert loaded.ble.fail_open_if_unavailable is False


@pytest.mark.parametrize(
    "toml_body",
    [
        "[ble]\nunknown_key = true\n",
        '[ble]\ndevice_mac = "not-a-mac"\n',
        '[ble]\nenabled = false\ndevice_mac = "AA:BB:CC:DD:EE:FF; id"\n',
        '[ble]\ndevice_mac = "00:00:00:00:00:00"\n',
        '[ble]\ndevice_mac = "FF:FF:FF:FF:FF:FF"\n',
        "[ble]\nenabled = 1\n",
        '[ble]\nrequire_for_unlock = "yes"\n',
        "[ble]\npractice_mode = 0\n",
        "[ble]\nfail_open_if_unavailable = 1\n",
        "[ble]\nenter_rssi = true\n",
        "[ble]\nleave_rssi = false\n",
        "[ble]\nenter_rssi = -68.5\n",
        "[ble]\nenter_rssi = 1\n",
        "[ble]\nenter_rssi = -128\n",
        "[ble]\nleave_rssi = -128\n",
        "[ble]\nenter_rssi = -70\nleave_rssi = -70\n",
        "[ble]\nenter_rssi = -78\nleave_rssi = -68\n",
        "[ble]\npoll_seconds = true\n",
        "[ble]\npoll_seconds = nan\n",
        "[ble]\npoll_seconds = inf\n",
        "[ble]\npoll_seconds = -inf\n",
        "[ble]\npoll_seconds = 0.0\n",
        "[ble]\npoll_seconds = 0.1\n",
        "[ble]\npoll_seconds = 301.0\n",
        "[ble]\nstale_grace_seconds = false\n",
        "[ble]\nstale_grace_seconds = nan\n",
        "[ble]\nstale_grace_seconds = inf\n",
        "[ble]\nstale_grace_seconds = -1.0\n",
        "[ble]\nstale_grace_seconds = 3601.0\n",
    ],
)
def test_ble_config_rejects_bad_types_nan_inf_ranges_and_macs(tmp_path, toml_body):
    cfg = tmp_path / "bad.toml"
    cfg.write_text(toml_body, encoding="utf-8")
    with pytest.raises(ValueError):
        config.load(cfg)


# --- BlueZ parsers and pluggable backends ---


def test_parse_bluetoothctl_show_states():
    ready, reason = parse_bluetoothctl_show(
        "\x1b[0;94mController DC:A6:32:11:22:33 (public)\x1b[0m\n\tPowered: yes\n\tDiscoverable: no\n"
    )
    assert ready is True and reason == ""

    ready, reason = parse_bluetoothctl_show("Controller DC:A6:32:11:22:33 (public)\n\tPowered: no\n")
    assert ready is False and "powered off" in reason.lower()

    ready, reason = parse_bluetoothctl_show("No default controller available\n")
    assert ready is False and "no bluetooth controller" in reason.lower()

    ready, reason = parse_bluetoothctl_show("Failed to connect to org.bluez: Permission denied\n")
    assert ready is False and reason


def test_parse_bluetoothctl_info_formats():
    # BlueZ 5.66+ hex + parenthesized signed decimal RSSI
    r1 = parse_bluetoothctl_info(
        "Device AA:BB:CC:DD:EE:FF (public)\n"
        "\tName: My iPhone\n"
        "\tPaired: yes\n"
        "\tBonded: yes\n"
        "\tTrusted: yes\n"
        "\tConnected: no\n"
        "\tRSSI: 0xffffffc2 (-62)\n"
    )
    assert r1 == ProbeReading(available=True, rssi=-62, connected=False, paired=True, resolved_rpa=True)

    # Plain signed integer RSSI
    r2 = parse_bluetoothctl_info("Device AA:BB:CC:DD:EE:FF (random)\n\tPaired: yes\n\tConnected: yes\n\tRSSI: -71\n")
    assert r2 == ProbeReading(available=True, rssi=-71, connected=True, paired=True, resolved_rpa=True)

    # 127 (0x7f) means RSSI unavailable in Bluetooth Core Spec
    r3 = parse_bluetoothctl_info(
        "Device AA:BB:CC:DD:EE:FF (public)\n\tPaired: yes\n\tConnected: yes\n\tRSSI: 0x0000007f (127)\n"
    )
    assert r3 == ProbeReading(available=True, rssi=None, connected=True, paired=True, resolved_rpa=True)

    # Signed hex without parenthesized decimal must not misparse `0x...` as `0` dBm
    r_hex = parse_bluetoothctl_info(
        "Device AA:BB:CC:DD:EE:FF (public)\n\tPaired: yes\n\tConnected: no\n\tRSSI: 0xffffffc2\n"
    )
    assert r_hex == ProbeReading(available=True, rssi=-62, connected=False, paired=True, resolved_rpa=True)

    # Unknown / unpaired device
    r4 = parse_bluetoothctl_info("Device AA:BB:CC:DD:EE:FF not available\n")
    assert r4.available is False and "not paired" in r4.reason.lower()

    r5 = parse_bluetoothctl_info("Device AA:BB:CC:DD:EE:FF (public)\n\tPaired: no\n\tConnected: no\n")
    assert r5.available is False and "not paired" in r5.reason.lower()


def test_parse_hcitool_rssi():
    assert parse_hcitool_rssi("RSSI return value: -58\n") == -58
    assert parse_hcitool_rssi("RSSI return value: -85") == -85
    assert parse_hcitool_rssi("RSSI return value: 127") is None
    assert parse_hcitool_rssi("Not connected.\n") is None


def test_bluez_cli_backend_uses_bluetoothctl_and_optional_hcitool():
    calls = []

    def fake_runner(args, **kwargs):
        assert kwargs.get("shell", False) is False
        calls.append(list(args))
        if args[:2] == ["bluetoothctl", "show"]:
            return subprocess.CompletedProcess(args, 0, "Controller 11:22:33:44:55:66\n\tPowered: yes\n", "")
        if args[:2] == ["bluetoothctl", "info"]:
            return subprocess.CompletedProcess(
                args, 0, "Device AA:BB:CC:DD:EE:FF (public)\n\tPaired: yes\n\tConnected: yes\n", ""
            )
        if args[:2] == ["hcitool", "rssi"]:
            return subprocess.CompletedProcess(args, 0, "RSSI return value: -61\n", "")
        raise AssertionError(f"unexpected cmd {args}")

    backend = BluezCliBackend(runner=fake_runner)
    reading = backend.probe("aa:bb:cc:dd:ee:ff")
    assert reading == ProbeReading(available=True, rssi=-61, connected=True, paired=True, resolved_rpa=True)
    assert calls == [
        ["bluetoothctl", "show"],
        ["bluetoothctl", "info", "AA:BB:CC:DD:EE:FF"],
        ["hcitool", "rssi", "AA:BB:CC:DD:EE:FF"],
    ]


def test_bluez_cli_backend_handles_adapter_off_timeout_and_missing_hcitool():
    # Adapter powered off -> stops immediately after `show`
    def off_runner(args, **_kwargs):
        assert args == ["bluetoothctl", "show"]
        return subprocess.CompletedProcess(args, 0, "Controller 11:22:33:44:55:66\n\tPowered: no\n", "")

    r_off = BluezCliBackend(runner=off_runner).probe("AA:BB:CC:DD:EE:FF")
    assert r_off.available is False and "powered off" in r_off.reason.lower()

    # Connected: yes when hcitool is missing -> still available & connected
    def no_hcitool_runner(args, **_kwargs):
        if args[:2] == ["bluetoothctl", "show"]:
            return subprocess.CompletedProcess(args, 0, "Controller 11:22:33:44:55:66\n\tPowered: yes\n", "")
        if args[:2] == ["bluetoothctl", "info"]:
            return subprocess.CompletedProcess(
                args, 0, "Device AA:BB:CC:DD:EE:FF (public)\n\tPaired: yes\n\tConnected: yes\n", ""
            )
        raise FileNotFoundError("hcitool")

    r_conn = BluezCliBackend(runner=no_hcitool_runner).probe("AA:BB:CC:DD:EE:FF")
    assert r_conn.available is True and r_conn.connected is True and r_conn.rssi is None

    # Timeout
    def timeout_runner(args, **_kwargs):
        raise subprocess.TimeoutExpired(args, 3.0)

    r_to = BluezCliBackend(runner=timeout_runner).probe("AA:BB:CC:DD:EE:FF")
    assert r_to.available is False and "timed out" in r_to.reason.lower()


def test_bluez_dbus_backend_plain_and_busctl_json():
    plain_payload = {
        "/org/bluez/hci0": {"org.bluez.Adapter1": {"Powered": True}},
        "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF": {
            "org.bluez.Device1": {
                "Address": "AA:BB:CC:DD:EE:FF",
                "Paired": True,
                "Bonded": True,
                "Connected": False,
                "RSSI": -64,
            }
        },
    }
    reading = BluezDbusBackend(get_objects=lambda: plain_payload).probe("aa:bb:cc:dd:ee:ff")
    assert reading == ProbeReading(available=True, rssi=-64, connected=False, paired=True, resolved_rpa=True)

    busctl_json = json.dumps(
        {
            "type": "a{oa{sa{sv}}}",
            "data": [
                {
                    "/org/bluez/hci0": {"org.bluez.Adapter1": {"Powered": {"type": "b", "data": True}}},
                    "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF": {
                        "org.bluez.Device1": {
                            "Address": {"type": "s", "data": "AA:BB:CC:DD:EE:FF"},
                            "Paired": {"type": "b", "data": True},
                            "Connected": {"type": "b", "data": True},
                            "RSSI": {"type": "n", "data": -66},
                        }
                    },
                }
            ],
        }
    )

    def fake_busctl(args, **_kwargs):
        assert args[0] == "busctl"
        return subprocess.CompletedProcess(args, 0, busctl_json, "")

    reading2 = BluezDbusBackend(runner=fake_busctl).probe("AA:BB:CC:DD:EE:FF")
    assert reading2 == ProbeReading(available=True, rssi=-66, connected=True, paired=True, resolved_rpa=True)

    # Adapter off over D-Bus
    off_payload = {"/org/bluez/hci0": {"org.bluez.Adapter1": {"Powered": False}}}
    assert parse_bluez_dbus_objects(off_payload, "AA:BB:CC:DD:EE:FF").available is False

    # busctl errors & bad JSON degrade cleanly
    def bad_json(_args, **_kwargs):
        return subprocess.CompletedProcess([], 0, "{not json", "")

    assert BluezDbusBackend(runner=bad_json).probe("AA:BB:CC:DD:EE:FF").available is False

    def missing_busctl(_args, **_kwargs):
        raise FileNotFoundError("busctl")

    assert BluezDbusBackend(runner=missing_busctl).probe("AA:BB:CC:DD:EE:FF").available is False

    def failing_objects():
        raise RuntimeError("dbus disconnected")

    assert BluezDbusBackend(get_objects=failing_objects).probe("AA:BB:CC:DD:EE:FF").available is False


# --- Proximity state machine: hysteresis, grace window, background poller ---


def test_hysteresis_prevents_desk_edge_flapping():
    now = [0.0]
    cfg = BleSettings(
        enabled=True,
        device_mac="AA:BB:CC:DD:EE:FF",
        enter_rssi=-68,
        leave_rssi=-78,
        stale_grace_seconds=180.0,
    )
    tracker = BleProximityTracker(cfg, backend=FakeBackend(), clock=lambda: now[0])

    # Before first poll -> unknown / unavailable
    assert tracker.snapshot().state is BleState.UNKNOWN

    # Deadband (-72) from initial state stays AWAY (must reach >= -68 to enter)
    now[0] = 10.0
    s = tracker.record(ProbeReading(available=True, rssi=-72, paired=True))
    assert s.state is BleState.AWAY and s.rssi == -72

    # Strong reading (-68 == enter_rssi) enters NEAR
    now[0] = 15.0
    s = tracker.record(ProbeReading(available=True, rssi=-68, paired=True))
    assert s.state is BleState.NEAR and s.in_grace is False

    # Deadband fluctuations (-70, -75, -77) while NEAR stay NEAR without flapping
    for t, rssi in ((20.0, -70), (25.0, -75), (30.0, -77)):
        now[0] = t
        s = tracker.record(ProbeReading(available=True, rssi=rssi, paired=True))
        assert s.state is BleState.NEAR and s.in_grace is False and s.rssi == rssi

    # Weak reading (-78 == leave_rssi) exits to AWAY immediately
    now[0] = 35.0
    s = tracker.record(ProbeReading(available=True, rssi=-78, paired=True))
    assert s.state is BleState.AWAY and s.rssi == -78

    # Deadband (-69) after leaving must NOT re-enter NEAR until >= -68
    now[0] = 40.0
    s = tracker.record(ProbeReading(available=True, rssi=-69, paired=True))
    assert s.state is BleState.AWAY

    now[0] = 45.0
    s = tracker.record(ProbeReading(available=True, rssi=-67, paired=True))
    assert s.state is BleState.NEAR


def test_stationary_phone_advertising_dropout_grace_window():
    now = [10.0]
    cfg = BleSettings(
        enabled=True,
        device_mac="AA:BB:CC:DD:EE:FF",
        enter_rssi=-68,
        leave_rssi=-78,
        stale_grace_seconds=180.0,
    )
    tracker = BleProximityTracker(cfg, backend=FakeBackend(), clock=lambda: now[0])

    # Phone seen strong on desk
    s = tracker.record(ProbeReading(available=True, rssi=-62, paired=True))
    assert s.state is BleState.NEAR and s.in_grace is False and s.age_seconds == 0.0

    # Screen turns off -> phone stops advertising (rssi=None, connected=False)
    now[0] = 70.0
    s = tracker.record(ProbeReading(available=True, rssi=None, connected=False, paired=True))
    assert s.state is BleState.NEAR and s.in_grace is True and s.age_seconds == 60.0 and s.rssi is None and s.last_rssi == -62

    # Still within 180s grace at t=190.0 (age=180.0s)
    now[0] = 190.0
    s = tracker.record(ProbeReading(available=True, rssi=None, connected=False, paired=True))
    assert s.state is BleState.NEAR and s.in_grace is True and s.age_seconds == 180.0

    # Past grace window even before next poll (via snapshot)
    now[0] = 190.5
    assert tracker.snapshot().state is BleState.AWAY

    # Confirmed AWAY on next silent poll
    now[0] = 195.0
    s = tracker.record(ProbeReading(available=True, rssi=None, connected=False, paired=True))
    assert s.state is BleState.AWAY and s.in_grace is False

    # Quick recovery on fresh strong RSSI
    now[0] = 200.0
    s = tracker.record(ProbeReading(available=True, rssi=-64, paired=True))
    assert s.state is BleState.NEAR and s.in_grace is False and s.age_seconds == 0.0


def test_explicit_weak_rssi_overrides_grace_and_connected_state():
    now = [10.0]
    cfg = BleSettings(enabled=True, device_mac="AA:BB:CC:DD:EE:FF", stale_grace_seconds=180.0)
    tracker = BleProximityTracker(cfg, backend=FakeBackend(), clock=lambda: now[0])

    # Active connection without RSSI keeps phone NEAR
    s = tracker.record(ProbeReading(available=True, rssi=None, connected=True, paired=True))
    assert s.state is BleState.NEAR and s.connected is True and s.in_grace is False

    # Phone walks away while still weakly connected (-84 dBm <= -78) -> immediately AWAY
    now[0] = 20.0
    s = tracker.record(ProbeReading(available=True, rssi=-84, connected=True, paired=True))
    assert s.state is BleState.AWAY

    # Subsequent silent poll must NOT resurrect the old grace window
    now[0] = 25.0
    s = tracker.record(ProbeReading(available=True, rssi=None, connected=False, paired=True))
    assert s.state is BleState.AWAY


def test_zero_grace_window_and_unavailable_recovery():
    now = [10.0]
    cfg = BleSettings(enabled=True, device_mac="AA:BB:CC:DD:EE:FF", stale_grace_seconds=0.0)
    tracker = BleProximityTracker(cfg, backend=FakeBackend(), clock=lambda: now[0])

    assert tracker.record(ProbeReading(available=True, rssi=-60, paired=True)).state is BleState.NEAR
    now[0] = 11.0
    assert tracker.record(ProbeReading(available=True, rssi=None, connected=False, paired=True)).state is BleState.AWAY

    # Adapter goes off then comes back on
    now[0] = 15.0
    unavail = tracker.record(ProbeReading(available=False, reason="Bluetooth adapter is powered off"))
    assert unavail.state is BleState.UNAVAILABLE and unavail.available is False
    now[0] = 20.0
    recovered = tracker.record(ProbeReading(available=True, rssi=-63, paired=True))
    assert recovered.state is BleState.NEAR and recovered.available is True


def test_background_poller_starts_polls_handles_errors_and_stops_cleanly():
    polled = threading.Event()

    class CountingBackend:
        def __init__(self):
            self.count = 0

        def probe(self, mac: str) -> ProbeReading:
            self.count += 1
            if self.count == 1:
                raise RuntimeError("transient dbus glitch")
            polled.set()
            return ProbeReading(available=True, rssi=-60, paired=True)

    cfg = BleSettings(enabled=True, device_mac="AA:BB:CC:DD:EE:FF", poll_seconds=0.02)
    tracker = BleProximityTracker(cfg, backend=CountingBackend())
    assert tracker.start() is True
    assert tracker.start() is True  # idempotent
    try:
        assert polled.wait(timeout=2.0)
        deadline = time.monotonic() + 1.0
        while tracker.snapshot().state is not BleState.NEAR and time.monotonic() < deadline:
            time.sleep(0.01)
        assert tracker.snapshot().state is BleState.NEAR
    finally:
        tracker.stop()
    assert tracker.running is False


# --- Practice-first unlock integration in DeskPresence (app.py) ---


def _make_ble_tracker(reading: ProbeReading, cfg: BleSettings | None = None) -> tuple[BleProximityTracker, FakeBackend]:
    cfg = cfg or BleSettings(enabled=True, device_mac="AA:BB:CC:DD:EE:FF")
    backend = FakeBackend(reading)
    tracker = BleProximityTracker(cfg, backend=backend)
    tracker.poll_once()
    return tracker, backend


def test_practice_mode_logs_ble_phone_near_and_unlock_confirmed(tmp_path):
    ble_cfg = BleSettings(enabled=True, device_mac="AA:BB:CC:DD:EE:FF", practice_mode=True)
    s, engine, fp = _desk_parts(tmp_path, practice_mode=True, ble=ble_cfg)
    ble_tracker, _ = _make_ble_tracker(ProbeReading(available=True, rssi=-62, paired=True), ble_cfg)
    helper = FakeHelper()
    app = DeskPresence(
        s, PracticeKeyboard(), helper, EventLog(s.event_log),
        face_engine=engine, faceprint=fp, ble=ble_tracker,
    )
    t = _play(app, 0, 2, [person()])
    t = _play(app, t, 8, [])
    _play(app, t, 5, [person()])

    events = _events_in(tmp_path / "events.jsonl")
    names = [e["event"] for e in events]
    assert names.count("ble_phone_near") == 1
    assert names.count("ble_unlock_confirmed") == 1
    assert "would_block_unlock_no_phone" not in names
    assert names.count("would_unlock") == 1
    # Privacy: MAC address must never appear in events.jsonl
    raw_log = (tmp_path / "events.jsonl").read_text(encoding="utf-8")
    assert "AA:BB:CC:DD:EE:FF" not in raw_log


def test_practice_mode_logs_would_block_unlock_no_phone_when_phone_away(tmp_path):
    ble_cfg = BleSettings(enabled=True, device_mac="AA:BB:CC:DD:EE:FF", require_for_unlock=True, practice_mode=True)
    s, engine, fp = _desk_parts(tmp_path, practice_mode=True, ble=ble_cfg)
    ble_tracker, _ = _make_ble_tracker(ProbeReading(available=True, rssi=-85, paired=True), ble_cfg)
    helper = FakeHelper()
    app = DeskPresence(
        s, PracticeKeyboard(), helper, EventLog(s.event_log),
        face_engine=engine, faceprint=fp, ble=ble_tracker,
    )
    t = _play(app, 0, 2, [person()])
    t = _play(app, t, 8, [])
    _play(app, t, 5, [person()])

    names = [e["event"] for e in _events_in(tmp_path / "events.jsonl")]
    assert "ble_phone_away" in names
    assert names.count("would_block_unlock_no_phone") == 1
    assert "unlock_blocked_no_phone" not in names
    assert names.count("would_unlock") == 1


@pytest.mark.parametrize(
    "global_practice,ble_practice,require_for_unlock",
    [
        (False, True, True),   # BLE still in practice mode -> must NOT block live face unlock
        (False, False, False), # require_for_unlock is false -> must NOT block live face unlock
    ],
)
def test_live_face_unlock_not_blocked_unless_all_ble_live_flags_set(
    tmp_path, global_practice, ble_practice, require_for_unlock
):
    ble_cfg = BleSettings(
        enabled=True,
        device_mac="AA:BB:CC:DD:EE:FF",
        require_for_unlock=require_for_unlock,
        practice_mode=ble_practice,
    )
    s, engine, fp = _desk_parts(
        tmp_path, practice_mode=global_practice, unlock=UnlockSettings(mode="on"), ble=ble_cfg
    )
    ble_tracker, _ = _make_ble_tracker(ProbeReading(available=True, rssi=-85, paired=True), ble_cfg)
    pc = LivePC("2468")
    app = DeskPresence(
        s, pc, pc, EventLog(s.event_log),
        face_engine=engine, faceprint=fp, sleep=lambda _: None, ble=ble_tracker,
    )
    t = _play(app, 0, 2, [person()])
    app.receive_pin("2468")
    t = _play(app, t, 8, [])
    assert pc.status == protocol.LOCK_SCREEN
    _play(app, t, 5, [person()])
    assert pc.status == protocol.UNLOCKED
    assert "PIN" in pc.pressed
    names = [e["event"] for e in _events_in(tmp_path / "events.jsonl")]
    assert names.count("would_block_unlock_no_phone") == 1
    assert "unlock_blocked_no_phone" not in names


def test_live_ble_gate_blocks_when_phone_away_and_allows_when_near(tmp_path):
    ble_cfg = BleSettings(
        enabled=True,
        device_mac="AA:BB:CC:DD:EE:FF",
        require_for_unlock=True,
        practice_mode=False,
    )
    s, engine, fp = _desk_parts(tmp_path, practice_mode=False, unlock=UnlockSettings(mode="on"), ble=ble_cfg)
    ble_tracker, backend = _make_ble_tracker(ProbeReading(available=True, rssi=-86, paired=True), ble_cfg)
    pc = LivePC("2468")
    app = DeskPresence(
        s, pc, pc, EventLog(s.event_log),
        face_engine=engine, faceprint=fp, sleep=lambda _: None, ble=ble_tracker,
    )
    t = _play(app, 0, 2, [person()])
    app.receive_pin("2468")
    t = _play(app, t, 8, [])
    assert pc.status == protocol.LOCK_SCREEN

    # Face matches while phone is AWAY -> must block PIN typing!
    t = _play(app, t, 5, [person()])
    assert pc.status == protocol.LOCK_SCREEN
    assert "PIN" not in pc.pressed
    assert app._face_result[0] == "PHONE NOT NEAR"
    names = [e["event"] for e in _events_in(tmp_path / "events.jsonl")]
    assert names.count("unlock_blocked_no_phone") == 1
    assert "unlocked" not in names

    # Now phone arrives near desk, manual unlock then new lock cycle -> face unlock succeeds!
    pc.status = protocol.UNLOCKED
    t = _play(app, t, 1, [person()])
    backend.reading = ProbeReading(available=True, rssi=-60, paired=True)
    ble_tracker.poll_once()
    t = _play(app, t, 8, [])
    assert pc.status == protocol.LOCK_SCREEN
    _play(app, t, 5, [person()])
    assert pc.status == protocol.UNLOCKED
    assert "PIN" in pc.pressed
    raw_log = (tmp_path / "events.jsonl").read_text(encoding="utf-8")
    assert "2468" not in raw_log
    assert "AA:BB:CC:DD:EE:FF" not in raw_log
    names = [e["event"] for e in _events_in(tmp_path / "events.jsonl")]
    assert "ble_unlock_confirmed" in names
    assert "unlocked" in names


def test_live_ble_unavailable_respects_fail_open_setting(tmp_path):
    for fail_open, expect_unlocked in ((True, True), (False, False)):
        sub = tmp_path / f"fail_open_{fail_open}"
        sub.mkdir()
        ble_cfg = BleSettings(
            enabled=True,
            device_mac="AA:BB:CC:DD:EE:FF",
            require_for_unlock=True,
            practice_mode=False,
            fail_open_if_unavailable=fail_open,
        )
        s, engine, fp = _desk_parts(sub, practice_mode=False, unlock=UnlockSettings(mode="on"), ble=ble_cfg)
        ble_tracker, _ = _make_ble_tracker(
            ProbeReading(available=False, reason="Bluetooth adapter is powered off"), ble_cfg
        )
        pc = LivePC("2468")
        app = DeskPresence(
            s, pc, pc, EventLog(s.event_log),
            face_engine=engine, faceprint=fp, sleep=lambda _: None, ble=ble_tracker,
        )
        t = _play(app, 0, 2, [person()])
        app.receive_pin("2468")
        t = _play(app, t, 8, [])
        _play(app, t, 5, [person()])

        names = [e["event"] for e in _events_in(sub / "events.jsonl")]
        assert "ble_unavailable" in names
        if expect_unlocked:
            assert pc.status == protocol.UNLOCKED
            assert "unlocked" in names
        else:
            assert pc.status == protocol.LOCK_SCREEN
            assert "PIN" not in pc.pressed
            assert "unlock_blocked_ble_unavailable" in names


def test_desk_presence_run_starts_and_stops_ble_tracker(tmp_path):
    events_seen = []

    class StubBle:
        def start(self):
            events_seen.append("start")

        def stop(self):
            events_seen.append("stop")

        def snapshot(self):
            return BleSnapshot(state=BleState.NEAR, available=True, rssi=-62, paired=True)

    s = Settings(
        event_log=str(tmp_path / "events.jsonl"),
        ble=BleSettings(enabled=True, device_mac="AA:BB:CC:DD:EE:FF"),
    )
    app = DeskPresence(s, PracticeKeyboard(), FakeHelper(), EventLog(s.event_log), ble=StubBle())
    app.run([frame(0.0, [person()])])
    assert events_seen == ["start", "stop"]


def test_live_ble_allows_unlock_during_stationary_grace_window_and_handles_empty_mac(tmp_path):
    # Stationary phone inside grace window still confirms live face unlock
    now = [10.0]
    ble_cfg = BleSettings(
        enabled=True,
        device_mac="AA:BB:CC:DD:EE:FF",
        require_for_unlock=True,
        practice_mode=False,
        stale_grace_seconds=180.0,
    )
    sub1 = tmp_path / "grace"
    sub1.mkdir()
    s, engine, fp = _desk_parts(sub1, practice_mode=False, unlock=UnlockSettings(mode="on"), ble=ble_cfg)
    ble_tracker = BleProximityTracker(ble_cfg, backend=FakeBackend(), clock=lambda: now[0])
    ble_tracker.record(ProbeReading(available=True, rssi=-62, paired=True))
    now[0] = 90.0
    ble_tracker.record(ProbeReading(available=True, rssi=None, connected=False, paired=True))
    assert ble_tracker.snapshot().state is BleState.NEAR and ble_tracker.snapshot().in_grace is True

    pc = LivePC("2468")
    app = DeskPresence(
        s, pc, pc, EventLog(s.event_log),
        face_engine=engine, faceprint=fp, sleep=lambda _: None, ble=ble_tracker,
    )
    t = _play(app, 0, 2, [person()])
    app.receive_pin("2468")
    t = _play(app, t, 8, [])
    _play(app, t, 5, [person()])
    assert pc.status == protocol.UNLOCKED
    events = _events_in(sub1 / "events.jsonl")
    confirmed = [e for e in events if e["event"] == "ble_unlock_confirmed"]
    assert len(confirmed) == 1 and confirmed[0]["in_grace"] is True

    # Global practice_mode=True never blocks even if require_for_unlock=True and ble.practice_mode=False
    sub2 = tmp_path / "global_practice"
    sub2.mkdir()
    ble_cfg2 = BleSettings(
        enabled=True, device_mac="AA:BB:CC:DD:EE:FF", require_for_unlock=True, practice_mode=False
    )
    s2, engine2, fp2 = _desk_parts(sub2, practice_mode=True, unlock=UnlockSettings(mode="on"), ble=ble_cfg2)
    away_tracker, _ = _make_ble_tracker(ProbeReading(available=True, rssi=-88, paired=True), ble_cfg2)
    kb2 = PracticeKeyboard()
    app2 = DeskPresence(
        s2, kb2, FakeHelper(), EventLog(s2.event_log),
        face_engine=engine2, faceprint=fp2, ble=away_tracker,
    )
    t = _play(app2, 0, 2, [person()])
    t = _play(app2, t, 8, [])
    _play(app2, t, 5, [person()])
    names2 = [e["event"] for e in _events_in(sub2 / "events.jsonl")]
    assert "would_block_unlock_no_phone" in names2 and "unlock_blocked_no_phone" not in names2

    # enabled=True with empty device_mac degrades gracefully via ble_unavailable
    sub3 = tmp_path / "empty_mac"
    sub3.mkdir()
    ble_cfg3 = BleSettings(
        enabled=True, device_mac="", require_for_unlock=True, practice_mode=False, fail_open_if_unavailable=True
    )
    assert ble_presence.build(ble_cfg3) is None
    s3, engine3, fp3 = _desk_parts(sub3, practice_mode=False, unlock=UnlockSettings(mode="on"), ble=ble_cfg3)
    pc3 = LivePC("2468")
    app3 = DeskPresence(
        s3, pc3, pc3, EventLog(s3.event_log),
        face_engine=engine3, faceprint=fp3, sleep=lambda _: None, ble=None,
    )
    t = _play(app3, 0, 2, [person()])
    app3.receive_pin("2468")
    t = _play(app3, t, 8, [])
    _play(app3, t, 5, [person()])
    assert pc3.status == protocol.UNLOCKED
    assert "ble_unavailable" in [e["event"] for e in _events_in(sub3 / "events.jsonl")]


# --- ble-test CLI ---


def test_ble_test_cli_modes_and_validation():
    lines: list[str] = []
    # Missing MAC -> exit 2
    code = ble_test(BleSettings(), once=True, out=lines.append)
    assert code == 2
    assert any("desk-ble-pair" in line for line in lines)

    # Invalid MAC -> exit 2
    lines.clear()
    code = ble_test(BleSettings(), mac="bad-mac", once=True, out=lines.append)
    assert code == 2

    # Valid MAC, phone near -> exit 0
    lines.clear()
    code = ble_test(
        BleSettings(),
        mac="aa:bb:cc:dd:ee:ff",
        once=True,
        backend=FakeBackend(ProbeReading(available=True, rssi=-61, connected=True, paired=True)),
        out=lines.append,
    )
    assert code == 0
    joined = "\n".join(lines)
    assert "AA:BB:CC:DD:EE:FF" in joined
    assert "NEAR" in joined and "-61 dBm" in joined

    # Unavailable -> exit 1
    lines.clear()
    code = ble_test(
        BleSettings(device_mac="AA:BB:CC:DD:EE:FF"),
        once=True,
        backend=FakeBackend(ProbeReading(available=False, reason="Bluetooth adapter is powered off")),
        out=lines.append,
    )
    assert code == 1
    assert "UNAVAILABLE" in "\n".join(lines)


def test_main_dispatches_ble_test_subcommand(monkeypatch, tmp_path):
    import desk_presence.__main__ as cli_main

    called = {}

    def fake_ble_test(settings, *, mac=None, once=False):
        called["mac"] = mac
        called["once"] = once
        called["enter_rssi"] = settings.enter_rssi
        return 0

    cfg = tmp_path / "c.toml"
    cfg.write_text("[ble]\nenter_rssi = -65\nleave_rssi = -79\n", encoding="utf-8")
    monkeypatch.setattr(ble_presence, "ble_test", fake_ble_test)
    monkeypatch.setattr(
        sys, "argv", ["desk_presence", "--config", str(cfg), "ble-test", "--mac", "AA:BB:CC:DD:EE:FF", "--once"]
    )
    with pytest.raises(SystemExit) as exc:
        cli_main.main()
    assert exc.value.code == 0
    assert called == {"mac": "AA:BB:CC:DD:EE:FF", "once": True, "enter_rssi": -65}


def test_format_status_grace_and_unavailable():
    grace = BleSnapshot(
        state=BleState.NEAR, available=True, rssi=None, last_rssi=-62,
        connected=False, paired=True, in_grace=True, age_seconds=45.0,
    )
    line = format_status(grace, stamp="12:00:00")
    assert "NEAR (grace)" in line and "age=45.0s" in line

    unavail = BleSnapshot(state=BleState.UNAVAILABLE, available=False, reason="adapter off")
    assert "UNAVAILABLE" in format_status(unavail, stamp="12:00:00")


# --- pi/setup/desk-ble-pair: Windows core.autocrlf=true-safe LF + mode + bash -n + stub tests ---


def _read_desk_ble_pair_canonical_bytes() -> tuple[bytes, str | None]:
    """Read pi/setup/desk-ble-pair from the git index blob when tracked & clean
    (safe under Windows core.autocrlf=true), else from disk.

    Also returns the git index mode (e.g. '100755') when tracked in git.
    """
    rel = "pi/setup/desk-ble-pair"
    git = shutil.which("git")
    if git:
        tracked = subprocess.run(
            [git, "ls-files", "--error-unmatch", "--stage", "--", rel],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        if tracked.returncode == 0 and tracked.stdout.strip():
            mode = tracked.stdout.strip().split()[0]
            dirty = subprocess.run(
                [git, "diff", "--name-only", "--", rel],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
            )
            if dirty.returncode == 0 and not dirty.stdout.strip():
                blob = subprocess.run(
                    [git, "show", f":{rel}"],
                    cwd=str(REPO_ROOT),
                    capture_output=True,
                    check=True,
                )
                return blob.stdout, mode
            return DESK_BLE_PAIR.read_bytes(), mode
    return DESK_BLE_PAIR.read_bytes(), None


def test_desk_ble_pair_is_lf_only_executable_and_explains_irk_and_af_bluetooth():
    raw, git_mode = _read_desk_ble_pair_canonical_bytes()
    assert raw.startswith(b"#!/bin/bash\n")
    assert b"\r" not in raw, "pi/setup/desk-ble-pair must use LF-only line endings"
    if git_mode is not None:
        assert git_mode == "100755", f"expected executable git mode 100755, got {git_mode}"
    elif os.name != "nt":
        assert bool(DESK_BLE_PAIR.stat().st_mode & stat.S_IXUSR)

    text = raw.decode("utf-8")
    assert "IRK" in text
    assert "AF_BLUETOOTH" in text
    assert "[ble]" in text
    assert "practice_mode = true" in text
    assert "curl" not in text and "wget" not in text


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_desk_ble_pair_bash_syntax_and_guided_flow(tmp_path):
    raw, _ = _read_desk_ble_pair_canonical_bytes()
    assert b"\r" not in raw
    lf_script = tmp_path / "desk-ble-pair"
    lf_script.write_bytes(raw)
    lf_script.chmod(lf_script.stat().st_mode | stat.S_IXUSR)

    # Syntax check on guaranteed-LF script (safe even when Windows core.autocrlf=true)
    syntax = subprocess.run([BASH, "-n", str(lf_script)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    # Stub bluetoothctl so the script can be exercised completely offline
    stub_bt = tmp_path / "fake-bluetoothctl"
    paired_marker = tmp_path / "paired"
    stub_bt.write_text(
        "#!/bin/bash\n"
        'cmd="${1:-}"\n'
        'case "$cmd" in\n'
        '  show) echo "Controller 11:22:33:44:55:66 (public)"; echo "  Powered: yes";;\n'
        '  pairable|trust|scan) exit 0;;\n'
        f'  pair) touch "{paired_marker.as_posix()}"; echo "Pairing successful";;\n'
        '  info)\n'
        f'    if [ -f "{paired_marker.as_posix()}" ]; then\n'
        '      echo "Device $2 (public)"; echo "  Paired: yes"; echo "  Bonded: yes"\n'
        '    else\n'
        '      echo "Device $2 not available"\n'
        '    fi;;\n'
        'esac\n',
        encoding="utf-8",
        newline="\n",
    )
    stub_bt.chmod(stub_bt.stat().st_mode | stat.S_IXUSR)

    env = dict(os.environ, DESK_BLUETOOTHCTL=stub_bt.as_posix(), DESK_CONFIG="/tmp/test-config.toml")

    # Help flag
    help_res = subprocess.run([BASH, str(lf_script), "--help"], env=env, capture_output=True, text=True)
    assert help_res.returncode == 0
    assert "desk-ble-pair" in help_res.stdout

    # Rejects invalid / injection MAC
    bad_res = subprocess.run(
        [BASH, str(lf_script), "--mac", "AA:BB:CC:DD:EE:FF; id"], env=env, capture_output=True, text=True
    )
    assert bad_res.returncode == 2
    assert not paired_marker.exists()

    # Happy path bonds lowercase MAC, prints normalized config snippet & AF_BLUETOOTH note
    ok_res = subprocess.run(
        [BASH, str(lf_script), "--mac", "aa:bb:cc:dd:ee:ff"], env=env, capture_output=True, text=True
    )
    assert ok_res.returncode == 0, ok_res.stdout + ok_res.stderr
    assert paired_marker.exists()
    assert 'device_mac = "AA:BB:CC:DD:EE:FF"' in ok_res.stdout
    assert "AF_UNIX AF_NETLINK" in ok_res.stdout
    assert "AF_BLUETOOTH" in ok_res.stdout
    assert "ble-test" in ok_res.stdout


def test_ble_audit_mac_redaction_and_edge_cases(caplog, tmp_path):
    # Multiple controllers: first powered on, second powered off -> still ready
    ready, reason = parse_bluetoothctl_show(
        "Controller 11:22:33:44:55:66 (public)\n\tPowered: yes\n"
        "Controller 66:55:44:33:22:11 (public)\n\tPowered: no\n"
    )
    assert ready is True and reason == ""

    # Device literally named "Not Available" must still parse as paired & available
    r_named = parse_bluetoothctl_info(
        "Device AA:BB:CC:DD:EE:FF (public)\n"
        "\tName: Not Available Phone\n"
        "\tPaired: yes\n"
        "\tRSSI: -64\n"
    )
    assert r_named == ProbeReading(available=True, rssi=-64, connected=False, paired=True, resolved_rpa=True)

    # Direct BleProximityTracker rejects out-of-range RSSI bounds
    for bad_enter, bad_leave in ((5, -78), (-68, -128)):
        with pytest.raises(ValueError):
            BleProximityTracker(
                BleSettings(enabled=True, device_mac="AA:BB:CC:DD:EE:FF", enter_rssi=bad_enter, leave_rssi=bad_leave),
                backend=FakeBackend(),
            )

    # Exception strings containing raw MAC or D-Bus device path are redacted from logs/events
    dbus_err = BluezDbusBackend(
        get_objects=lambda: (_ for _ in ()).throw(
            RuntimeError("no access to /org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF (AA:BB:CC:DD:EE:FF)")
        )
    )
    r_err = dbus_err.probe("AA:BB:CC:DD:EE:FF")
    assert r_err.available is False
    assert "AA:BB:CC:DD:EE:FF" not in r_err.reason
    assert "AA_BB_CC_DD_EE_FF" not in r_err.reason
    assert "[redacted-mac]" in r_err.reason

    failing_backend = FakeBackend()
    failing_backend.error = RuntimeError("probe failed for AA:BB:CC:DD:EE:FF at dev_aa_bb_cc_dd_ee_ff")
    cfg = BleSettings(enabled=True, device_mac="AA:BB:CC:DD:EE:FF")
    tracker = BleProximityTracker(cfg, backend=failing_backend)
    with caplog.at_level("WARNING"):
        snap = tracker.poll_once()
    assert snap.state is BleState.UNAVAILABLE
    assert "AA:BB:CC:DD:EE:FF" not in snap.reason
    assert "aa_bb_cc_dd_ee_ff" not in snap.reason.lower()
    assert "AA:BB:CC:DD:EE:FF" not in caplog.text
    assert "aa_bb_cc_dd_ee_ff" not in caplog.text.lower()


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_desk_ble_pair_accepts_already_bonded_device(tmp_path):
    raw, _ = _read_desk_ble_pair_canonical_bytes()
    lf_script = tmp_path / "desk-ble-pair"
    lf_script.write_bytes(raw)
    lf_script.chmod(lf_script.stat().st_mode | stat.S_IXUSR)

    pair_called = tmp_path / "pair_called"
    stub_bt = tmp_path / "fake-bt-bonded"
    stub_bt.write_text(
        "#!/bin/bash\n"
        'case "${1:-}" in\n'
        '  show) echo "Controller 11:22:33:44:55:66 (public)"; echo "  Powered: yes";;\n'
        '  trust|scan) exit 0;;\n'
        f'  pair) touch "{pair_called.as_posix()}"; exit 1;;\n'
        '  info) echo "Device $2 (public)"; echo "  Paired: no"; echo "  Bonded: yes";;\n'
        'esac\n',
        encoding="utf-8",
        newline="\n",
    )
    stub_bt.chmod(stub_bt.stat().st_mode | stat.S_IXUSR)
    env = dict(os.environ, DESK_BLUETOOTHCTL=stub_bt.as_posix(), DESK_CONFIG="/tmp/test-config.toml")
    res = subprocess.run([BASH, str(lf_script), "--mac", "AA:BB:CC:DD:EE:FF"], env=env, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert not pair_called.exists()
    assert "already paired" in res.stdout
