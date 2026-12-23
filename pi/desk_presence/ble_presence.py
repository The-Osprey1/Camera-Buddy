"""Offline Bluetooth 5.0 phone-nearby check using local BlueZ readings only.

Why one-time pairing matters:
Modern iPhones and Android phones rotate their Bluetooth Low Energy (BLE) address
every few minutes for privacy. When you pair/bond your phone once with the Pi
(via `pi/setup/desk-ble-pair`), BlueZ stores the phone's Identity Resolving Key
(IRK) locally in `/var/lib/bluetooth` (root-only) and resolves the rotating
address back to the phone's identity MAC inside the Bluetooth stack.

This module never reads `/var/lib/bluetooth`, never logs link keys/IRKs/PINs,
and makes zero network calls. It queries only local BlueZ status (RSSI,
Connected, Paired/Bonded) through a pluggable backend (`BluezCliBackend` via
`bluetoothctl`/`hcitool`, or `BluezDbusBackend` via local D-Bus).

To handle stationary phones that throttle BLE advertisements with the screen
off, proximity uses:
- Hysteresis (`enter_rssi` vs `leave_rssi`) so readings near the desk edge do
  not rapidly flap between near and away.
- A configurable `stale_grace_seconds` window once seen near (or actively
  `Connected: yes`), while an explicit weak reading (`<= leave_rssi`) marks the
  phone away immediately.
"""

from __future__ import annotations

import json
import logging
import math
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Protocol

from .config import BleSettings, validate_ble_mac

log = logging.getLogger(__name__)

validate_mac = validate_ble_mac

# Strip ANSI terminal escapes that interactive BlueZ tools occasionally emit.
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_RSSI_PAREN_RE = re.compile(r"\((-?\d+)\)")
_RSSI_PLAIN_RE = re.compile(r"\A(-?\d+)\Z")
_RSSI_HEX_RE = re.compile(r"\A0[xX]([0-9A-Fa-f]+)\Z")
_HCITOOL_RSSI_RE = re.compile(r"RSSI\s+return\s+value\s*:\s*(-?\d+)", re.IGNORECASE)

# Bluetooth Core Spec valid RSSI range in dBm (127 / 0x7f means unavailable).
MIN_VALID_RSSI = -127
MAX_VALID_RSSI = 20
DEFAULT_SUBPROCESS_TIMEOUT = 3.0

_MAC_IN_TEXT_RE = re.compile(r"\b[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}\b")
_DBUS_DEV_MAC_RE = re.compile(r"dev_[0-9A-Fa-f]{2}(?:_[0-9A-Fa-f]{2}){5}", re.IGNORECASE)


def _scrub_macs(text: str) -> str:
    """Redact raw Bluetooth MAC addresses and D-Bus device paths from log/event reasons."""
    return _DBUS_DEV_MAC_RE.sub("dev_[redacted-mac]", _MAC_IN_TEXT_RE.sub("[redacted-mac]", text))


class BleState(str, Enum):
    NEAR = "near"
    AWAY = "away"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ProbeReading:
    """Single local BlueZ probe result for a bonded phone."""

    available: bool
    rssi: int | None = None
    connected: bool = False
    paired: bool = False
    resolved_rpa: bool = False
    reason: str = ""


@dataclass(frozen=True)
class BleSnapshot:
    """Current proximity judgment held in memory."""

    state: BleState
    available: bool
    rssi: int | None = None
    last_rssi: int | None = None
    connected: bool = False
    paired: bool = False
    resolved_rpa: bool = False
    in_grace: bool = False
    age_seconds: float | None = None
    reason: str = ""


class BleBackend(Protocol):
    def probe(self, mac: str) -> ProbeReading: ...


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text).replace("\r", "")


def _valid_rssi(value: int | None) -> int | None:
    if value is None or isinstance(value, bool) or not isinstance(value, int):
        return None
    if MIN_VALID_RSSI <= value <= MAX_VALID_RSSI:
        return value
    return None


def _parse_rssi_field(val: str) -> int | None:
    """Parse BlueZ RSSI values: `0xffffffc2 (-62)`, `-62`, or signed hex `0xffffffc2`."""
    match = _RSSI_PAREN_RE.search(val) or _RSSI_PLAIN_RE.fullmatch(val)
    if match:
        try:
            return _valid_rssi(int(match.group(1)))
        except ValueError:
            return None
    hex_match = _RSSI_HEX_RE.fullmatch(val)
    if hex_match:
        digits = hex_match.group(1)
        raw = int(digits, 16)
        bits = 8 if len(digits) <= 2 else 16 if len(digits) <= 4 else 32
        if raw >= (1 << (bits - 1)):
            raw -= 1 << bits
        return _valid_rssi(raw)
    return None


def parse_bluetoothctl_show(output: str) -> tuple[bool, str]:
    """Parse `bluetoothctl show` output into `(adapter_powered, reason)`."""
    clean = _strip_ansi(output)
    lower = clean.lower()
    if "no default controller available" in lower:
        return False, "no Bluetooth controller available"
    if "waiting to connect" in lower:
        return False, "BlueZ bluetoothd service is not running"
    if "failed to connect" in lower or "org.freedesktop.dbus.error" in lower:
        return False, "BlueZ D-Bus service unavailable"
    if "permission denied" in lower or "accessdenied" in lower:
        return False, "Bluetooth permission denied (check bluetooth group / D-Bus policy)"

    saw_controller = False
    saw_powered = False
    any_powered = False
    for raw_line in clean.splitlines():
        line = raw_line.strip()
        if line.startswith("Controller "):
            saw_controller = True
        elif line.startswith("Powered:"):
            val = line.split(":", 1)[1].strip().lower()
            if val == "yes":
                saw_powered = True
                any_powered = True
            elif val == "no":
                saw_powered = True

    if not saw_controller and not saw_powered:
        return False, "no Bluetooth controller available"
    if any_powered:
        return True, ""
    if saw_powered:
        return False, "Bluetooth adapter is powered off"
    return False, "could not read Bluetooth adapter power state"


def parse_bluetoothctl_info(output: str) -> ProbeReading:
    """Parse `bluetoothctl info <MAC>` output without storing or logging secrets."""
    clean = _strip_ansi(output)
    lower = clean.lower()
    if "no default controller available" in lower:
        return ProbeReading(available=False, reason="no Bluetooth controller available")
    if "failed to connect" in lower or "org.freedesktop.dbus.error" in lower:
        return ProbeReading(available=False, reason="BlueZ D-Bus service unavailable")
    if "permission denied" in lower or "accessdenied" in lower:
        return ProbeReading(available=False, reason="Bluetooth permission denied")
    if any(
        raw_line.strip().lower().startswith("device ") and "not available" in raw_line.lower()
        for raw_line in clean.splitlines()
    ):
        return ProbeReading(available=False, reason="device not paired in BlueZ")

    saw_device = False
    paired = False
    bonded = False
    connected = False
    rssi: int | None = None

    for raw_line in clean.splitlines():
        line = raw_line.strip()
        if line.startswith("Device "):
            saw_device = True
        elif line.startswith("Paired:"):
            paired = line.split(":", 1)[1].strip().lower() == "yes"
        elif line.startswith("Bonded:"):
            bonded = line.split(":", 1)[1].strip().lower() == "yes"
        elif line.startswith("Connected:"):
            connected = line.split(":", 1)[1].strip().lower() == "yes"
        elif line.startswith("RSSI:"):
            val = line.split(":", 1)[1].strip()
            # BlueZ 5.66+ prints `RSSI: 0xffffffc2 (-62)`, `-62`, or hex `0xffffffc2`.
            rssi = _parse_rssi_field(val)

    if not saw_device:
        return ProbeReading(available=False, reason="could not read device info from BlueZ")

    is_bonded = paired or bonded
    if not is_bonded and not connected and rssi is None:
        return ProbeReading(
            available=False,
            paired=False,
            connected=False,
            rssi=None,
            resolved_rpa=False,
            reason="device is not paired in BlueZ",
        )

    return ProbeReading(
        available=True,
        rssi=rssi,
        connected=connected,
        paired=is_bonded,
        resolved_rpa=is_bonded,
    )


def parse_hcitool_rssi(output: str) -> int | None:
    """Parse `hcitool rssi <MAC>` output (e.g. `RSSI return value: -58`)."""
    match = _HCITOOL_RSSI_RE.search(_strip_ansi(output))
    if not match:
        return None
    try:
        return _valid_rssi(int(match.group(1)))
    except ValueError:
        return None


def _unwrap_dbus_value(val: Any) -> Any:
    """Unwrap plain D-Bus values or `busctl --json=short` `{type, data}` variants."""
    if isinstance(val, dict) and set(val.keys()) == {"type", "data"}:
        return val["data"]
    return val


def parse_bluez_dbus_objects(managed_objects: Any, mac: str) -> ProbeReading:
    """Parse BlueZ ObjectManager `GetManagedObjects` payload for `mac`.

    Accepts either a plain `{path: {iface: {prop: val}}}` dict (e.g. dbus-python)
    or the JSON structure emitted by `busctl --json=short call org.bluez / ...`.
    """
    target_mac = validate_mac(mac)
    if isinstance(managed_objects, dict) and "data" in managed_objects and isinstance(managed_objects["data"], list):
        objects = managed_objects["data"][0] if managed_objects["data"] else {}
    else:
        objects = managed_objects
    if not isinstance(objects, dict):
        return ProbeReading(available=False, reason="unexpected BlueZ D-Bus response")

    saw_adapter = False
    any_powered = False
    device_props: dict[str, Any] | None = None
    suffix = f"/dev_{target_mac.replace(':', '_')}"

    for path, ifaces in objects.items():
        if not isinstance(ifaces, dict):
            continue
        adapter = ifaces.get("org.bluez.Adapter1")
        if isinstance(adapter, dict):
            saw_adapter = True
            if bool(_unwrap_dbus_value(adapter.get("Powered", False))):
                any_powered = True
        device = ifaces.get("org.bluez.Device1")
        if isinstance(device, dict):
            addr = _unwrap_dbus_value(device.get("Address"))
            if (isinstance(addr, str) and addr.upper() == target_mac) or (
                isinstance(path, str) and path.upper().endswith(suffix)
            ):
                device_props = device

    if not saw_adapter:
        return ProbeReading(available=False, reason="no Bluetooth controller available")
    if not any_powered:
        return ProbeReading(available=False, reason="Bluetooth adapter is powered off")
    if device_props is None:
        return ProbeReading(available=False, reason="device not paired in BlueZ")

    paired = bool(_unwrap_dbus_value(device_props.get("Paired", False)))
    bonded = bool(_unwrap_dbus_value(device_props.get("Bonded", False)))
    connected = bool(_unwrap_dbus_value(device_props.get("Connected", False)))
    raw_rssi = _unwrap_dbus_value(device_props.get("RSSI"))
    rssi = _valid_rssi(raw_rssi) if isinstance(raw_rssi, int) else None
    is_bonded = paired or bonded

    if not is_bonded and not connected and rssi is None:
        return ProbeReading(
            available=False,
            paired=False,
            connected=False,
            rssi=None,
            resolved_rpa=False,
            reason="device is not paired in BlueZ",
        )
    return ProbeReading(
        available=True,
        rssi=rssi,
        connected=connected,
        paired=is_bonded,
        resolved_rpa=is_bonded,
    )


class BluezCliBackend:
    """Offline local BlueZ probe using `bluetoothctl` (plus optional `hcitool rssi`)."""

    def __init__(
        self,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        bluetoothctl: str = "bluetoothctl",
        hcitool: str = "hcitool",
        timeout: float = DEFAULT_SUBPROCESS_TIMEOUT,
        use_hcitool: bool = True,
    ):
        self.runner = runner
        self.bluetoothctl = bluetoothctl
        self.hcitool = hcitool
        self.timeout = timeout
        self.use_hcitool = use_hcitool

    def _run(self, args: list[str]) -> tuple[subprocess.CompletedProcess | None, str]:
        try:
            proc = self.runner(
                args,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
            return proc, ""
        except FileNotFoundError:
            return None, f"{args[0]} is not installed"
        except subprocess.TimeoutExpired:
            return None, f"{args[0]} timed out"
        except OSError as e:
            return None, _scrub_macs(f"{args[0]} failed: {e}")

    def probe(self, mac: str) -> ProbeReading:
        safe_mac = validate_mac(mac)

        show_proc, err = self._run([self.bluetoothctl, "show"])
        if show_proc is None:
            return ProbeReading(available=False, reason=err)
        show_text = f"{show_proc.stdout or ''}\n{show_proc.stderr or ''}"
        ready, reason = parse_bluetoothctl_show(show_text)
        if not ready:
            return ProbeReading(available=False, reason=reason)

        info_proc, err = self._run([self.bluetoothctl, "info", safe_mac])
        if info_proc is None:
            return ProbeReading(available=False, reason=err)
        info_text = f"{info_proc.stdout or ''}\n{info_proc.stderr or ''}"
        reading = parse_bluetoothctl_info(info_text)

        if reading.available and reading.connected and reading.rssi is None and self.use_hcitool:
            hci_proc, _ = self._run([self.hcitool, "rssi", safe_mac])
            if hci_proc is not None and hci_proc.returncode == 0:
                link_rssi = parse_hcitool_rssi(hci_proc.stdout or "")
                if link_rssi is not None:
                    reading = ProbeReading(
                        available=reading.available,
                        rssi=link_rssi,
                        connected=reading.connected,
                        paired=reading.paired,
                        resolved_rpa=reading.resolved_rpa,
                        reason=reading.reason,
                    )

        return reading


class BluezDbusBackend:
    """Offline local BlueZ D-Bus reader via injectable callback or `busctl`."""

    def __init__(
        self,
        get_objects: Callable[[], Any] | None = None,
        busctl: str = "busctl",
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        timeout: float = DEFAULT_SUBPROCESS_TIMEOUT,
    ):
        self.get_objects = get_objects
        self.busctl = busctl
        self.runner = runner
        self.timeout = timeout

    def probe(self, mac: str) -> ProbeReading:
        safe_mac = validate_mac(mac)
        if self.get_objects is not None:
            try:
                data = self.get_objects()
            except Exception as e:
                return ProbeReading(available=False, reason=_scrub_macs(f"BlueZ D-Bus error: {e}"))
            return parse_bluez_dbus_objects(data, safe_mac)

        try:
            proc = self.runner(
                [
                    self.busctl,
                    "--json=short",
                    "call",
                    "org.bluez",
                    "/",
                    "org.freedesktop.DBus.ObjectManager",
                    "GetManagedObjects",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except FileNotFoundError:
            return ProbeReading(available=False, reason=f"{self.busctl} is not installed")
        except subprocess.TimeoutExpired:
            return ProbeReading(available=False, reason=f"{self.busctl} timed out")
        except OSError as e:
            return ProbeReading(available=False, reason=_scrub_macs(f"{self.busctl} failed: {e}"))

        if proc.returncode != 0:
            err = _strip_ansi((proc.stderr or proc.stdout or "").strip())
            lower = err.lower()
            if "permission" in lower or "accessdenied" in lower:
                return ProbeReading(available=False, reason="Bluetooth D-Bus permission denied")
            return ProbeReading(available=False, reason="BlueZ D-Bus service unavailable")

        try:
            payload = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError:
            return ProbeReading(available=False, reason="invalid JSON from BlueZ D-Bus")
        return parse_bluez_dbus_objects(payload, safe_mac)


class BleProximityTracker:
    """Non-blocking background BLE proximity tracker with hysteresis and grace window."""

    def __init__(
        self,
        settings: BleSettings,
        backend: BleBackend | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.mac = validate_mac(settings.device_mac)
        if isinstance(settings.enter_rssi, bool) or not isinstance(settings.enter_rssi, int):
            raise ValueError("ble.enter_rssi must be an integer")
        if isinstance(settings.leave_rssi, bool) or not isinstance(settings.leave_rssi, int):
            raise ValueError("ble.leave_rssi must be an integer")
        if not (MIN_VALID_RSSI <= settings.enter_rssi <= 0):
            raise ValueError("ble.enter_rssi must be between -127 and 0 dBm")
        if not (MIN_VALID_RSSI <= settings.leave_rssi <= 0):
            raise ValueError("ble.leave_rssi must be between -127 and 0 dBm")
        if settings.leave_rssi >= settings.enter_rssi:
            raise ValueError("ble.leave_rssi must be less than ble.enter_rssi")
        if (
            isinstance(settings.poll_seconds, bool)
            or not isinstance(settings.poll_seconds, (int, float))
            or not math.isfinite(settings.poll_seconds)
            or settings.poll_seconds <= 0
        ):
            raise ValueError("ble.poll_seconds must be a finite positive number")
        if (
            isinstance(settings.stale_grace_seconds, bool)
            or not isinstance(settings.stale_grace_seconds, (int, float))
            or not math.isfinite(settings.stale_grace_seconds)
            or settings.stale_grace_seconds < 0
        ):
            raise ValueError("ble.stale_grace_seconds must be a finite nonnegative number")

        self.settings = settings
        self.backend: BleBackend = backend if backend is not None else BluezCliBackend()
        self.clock = clock

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._last_poll_at: float | None = None
        self._available = False
        self._near = False
        self._last_near_at: float | None = None
        self._current_rssi: int | None = None
        self._last_rssi: int | None = None
        self._connected = False
        self._paired = False
        self._resolved_rpa = False
        self._reason = ""
        self._last_warn_reason = ""

    @property
    def running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def _in_grace_window_locked(self, now: float) -> bool:
        if self._last_near_at is None:
            return False
        age = now - self._last_near_at
        return 0.0 <= age <= self.settings.stale_grace_seconds

    def record(self, reading: ProbeReading, now: float | None = None) -> BleSnapshot:
        """Apply one probe reading to the proximity state machine."""
        now = self.clock() if now is None else now
        with self._lock:
            self._last_poll_at = now
            if not reading.available:
                self._available = False
                self._current_rssi = None
                self._connected = False
                self._paired = reading.paired
                self._resolved_rpa = reading.resolved_rpa
                self._reason = reading.reason or "Bluetooth unavailable"
                if self._reason != self._last_warn_reason:
                    self._last_warn_reason = self._reason
                    log.warning("Bluetooth proximity unavailable: %s", self._reason)
                return self._snapshot_locked(now)

            self._available = True
            self._last_warn_reason = ""
            self._current_rssi = reading.rssi
            if reading.rssi is not None:
                self._last_rssi = reading.rssi
            self._connected = reading.connected
            self._paired = reading.paired
            self._resolved_rpa = reading.resolved_rpa
            self._reason = reading.reason

            if reading.rssi is not None:
                if reading.rssi >= self.settings.enter_rssi:
                    self._near = True
                    self._last_near_at = now
                elif reading.rssi <= self.settings.leave_rssi:
                    # Explicit weak signal overrides any stationary grace window.
                    self._near = False
                    self._last_near_at = None
                else:
                    # Inside hysteresis deadband (leave_rssi < rssi < enter_rssi).
                    if self._near and self._in_grace_window_locked(now):
                        self._last_near_at = now
                    else:
                        self._near = False
                        self._last_near_at = None
            elif reading.connected:
                # Active BlueZ connection without RSSI keeps the phone near.
                self._near = True
                self._last_near_at = now
            else:
                # Stationary advertising dropout or out of range.
                if not (self._near and self._in_grace_window_locked(now)):
                    self._near = False
                    self._last_near_at = None

            return self._snapshot_locked(now)

    def _snapshot_locked(self, now: float) -> BleSnapshot:
        if self._last_poll_at is None:
            return BleSnapshot(
                state=BleState.UNKNOWN,
                available=False,
                reason="waiting for first Bluetooth check",
            )
        age = None if self._last_near_at is None else max(0.0, now - self._last_near_at)
        if not self._available:
            return BleSnapshot(
                state=BleState.UNAVAILABLE,
                available=False,
                rssi=None,
                last_rssi=self._last_rssi,
                connected=False,
                paired=self._paired,
                resolved_rpa=self._resolved_rpa,
                in_grace=False,
                age_seconds=None if age is None else round(age, 1),
                reason=self._reason,
            )
        if self._near and age is not None and age <= self.settings.stale_grace_seconds:
            in_grace = self._last_near_at < self._last_poll_at
            return BleSnapshot(
                state=BleState.NEAR,
                available=True,
                rssi=self._current_rssi,
                last_rssi=self._last_rssi,
                connected=self._connected,
                paired=self._paired,
                resolved_rpa=self._resolved_rpa,
                in_grace=in_grace,
                age_seconds=round(age, 1),
                reason="",
            )
        return BleSnapshot(
            state=BleState.AWAY,
            available=True,
            rssi=self._current_rssi,
            last_rssi=self._last_rssi,
            connected=self._connected,
            paired=self._paired,
            resolved_rpa=self._resolved_rpa,
            in_grace=False,
            age_seconds=None if age is None else round(age, 1),
            reason="",
        )

    def snapshot(self, now: float | None = None) -> BleSnapshot:
        """Read the latest proximity snapshot without blocking on BlueZ."""
        now = self.clock() if now is None else now
        with self._lock:
            return self._snapshot_locked(now)

    def poll_once(self) -> BleSnapshot:
        """Run one local BlueZ probe and update state."""
        try:
            reading = self.backend.probe(self.mac)
        except Exception as e:
            reading = ProbeReading(available=False, reason=_scrub_macs(f"Bluetooth check failed: {e}"))
        return self.record(reading)

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            self.poll_once()
            if self._stop_event.wait(timeout=float(self.settings.poll_seconds)):
                break

    def start(self) -> bool:
        """Start the background polling thread (idempotent)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop_event.clear()
            thread = threading.Thread(target=self._loop, daemon=True, name="ble-presence")
            self._thread = thread
        thread.start()
        return True

    def stop(self) -> None:
        """Stop the background polling thread cleanly."""
        self._stop_event.set()
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)


def build(settings: BleSettings, backend: BleBackend | None = None) -> BleProximityTracker | None:
    """Create a tracker from `[ble]` settings, or None if disabled/unconfigured."""
    if not settings.enabled:
        return None
    if not settings.device_mac:
        log.info("Bluetooth proximity is enabled but [ble] device_mac is empty (run desk-ble-pair)")
        return None
    return BleProximityTracker(settings, backend=backend)


def format_status(snap: BleSnapshot, stamp: str | None = None) -> str:
    """One compact diagnostic line for `ble-test` (no secrets or keys)."""
    ts = time.strftime("%H:%M:%S") if stamp is None else stamp
    if snap.state is BleState.UNAVAILABLE:
        return f"{ts}  UNAVAILABLE  reason={snap.reason or 'Bluetooth unavailable'}"
    if snap.state is BleState.UNKNOWN:
        return f"{ts}  UNKNOWN      reason={snap.reason or 'waiting'}"
    label = "NEAR (grace)" if (snap.state is BleState.NEAR and snap.in_grace) else snap.state.value.upper()
    rssi_text = f"{snap.rssi} dBm" if snap.rssi is not None else "none"
    age_text = f"  age={snap.age_seconds:.1f}s" if snap.age_seconds is not None else ""
    return (
        f"{ts}  {label:<12} rssi={rssi_text:<9} connected={'yes' if snap.connected else 'no':<3} "
        f"paired={'yes' if snap.paired else 'no'}{age_text}"
    )


def ble_test(
    settings: BleSettings,
    *,
    mac: str | None = None,
    once: bool = False,
    backend: BleBackend | None = None,
    sleep: Callable[[float], None] = time.sleep,
    out: Callable[[str], None] = print,
) -> int:
    """Interactive/one-shot CLI check for `[ble]` proximity (`ble-test`)."""
    chosen_mac = (mac if mac is not None else settings.device_mac).strip()
    if not chosen_mac:
        out("No phone Bluetooth address configured yet.")
        out("Run `pi/setup/desk-ble-pair` once to pair your phone, then set [ble] device_mac in config.toml")
        out("(or pass --mac AA:BB:CC:DD:EE:FF to test right away).")
        return 2
    try:
        safe_mac = validate_mac(chosen_mac)
    except ValueError as e:
        out(f"Invalid Bluetooth MAC address: {e}")
        return 2

    effective = BleSettings(
        enabled=True,
        device_mac=safe_mac,
        require_for_unlock=settings.require_for_unlock,
        practice_mode=settings.practice_mode,
        enter_rssi=settings.enter_rssi,
        leave_rssi=settings.leave_rssi,
        poll_seconds=settings.poll_seconds,
        stale_grace_seconds=settings.stale_grace_seconds,
        fail_open_if_unavailable=settings.fail_open_if_unavailable,
    )
    tracker = BleProximityTracker(effective, backend=backend)
    out(
        f"Bluetooth proximity test for {safe_mac} "
        f"(near >= {effective.enter_rssi} dBm, away <= {effective.leave_rssi} dBm, "
        f"grace = {effective.stale_grace_seconds:.0f}s)."
    )
    out("Offline local BlueZ check only: presses no keys, saves nothing, logs no keys.")
    if not once:
        out("Move your phone near and away from the desk. Ctrl+C stops.")
    try:
        while True:
            snap = tracker.poll_once()
            out(format_status(snap))
            if once:
                return 0 if snap.available else 1
            sleep(effective.poll_seconds)
    except KeyboardInterrupt:
        return 0
