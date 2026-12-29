"""Read-only Linux runtime telemetry and optional systemd notification helpers.

Uses the Python standard library only, performs no network calls or mutations,
never opens biometric files such as ``face.npz``, and returns ``None`` / ``{}`` /
``False`` cleanly on non-Linux systems so tests pass on Windows and macOS too.
"""

from __future__ import annotations

import math
import os
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any, Callable

from . import check
from .config import Settings

DEFAULT_SYS_ROOT = Path("/")
DEFAULT_DEST = Path("/opt/desk-presence")


def sd_notify(message: str, socket_path: str | None = None) -> bool:
    """Send a datagram to systemd's NOTIFY_SOCKET if available.

    Supports both filesystem paths (``/run/systemd/notify``) and Linux abstract
    sockets (``@name``). Returns ``False`` silently when unset, invalid, empty,
    or unsupported on the current platform (for example Windows).
    """
    if not message:
        return False
    path = os.environ.get("NOTIFY_SOCKET", "") if socket_path is None else socket_path
    if not path:
        return False
    af_unix = getattr(socket, "AF_UNIX", None)
    if af_unix is None:
        return False
    if path.startswith("@"):
        if len(path) == 1:
            return False
        address: str | bytes = b"\x00" + path[1:].encode("utf-8")
    elif path.startswith("/"):
        address = path
    else:
        return False
    try:
        with socket.socket(af_unix, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.5)
            sock.sendto(message.encode("utf-8"), address)
        return True
    except (OSError, ValueError):
        return False


# What Linux calls a network connection that isn't connected to anything.
NOT_CONNECTED = frozenset({"down", "dormant", "lowerlayerdown", "notpresent"})


def networks_up(sys_root: str | Path = DEFAULT_SYS_ROOT) -> list[str]:
    """The network connections the Pi is on now, such as ``["wlan0"]``; ``[]`` when offline.

    Anything that can't be read counts as connected, because face unlock relies on this.
    """
    folder = Path(sys_root) / "sys" / "class" / "net"
    try:
        names = sorted(entry.name for entry in folder.iterdir())
    except OSError:
        return ["unknown"]
    return [
        name for name in names
        if name != "lo" and (folder / name).is_dir()
        and _read_text(folder / name / "operstate") not in NOT_CONNECTED
    ]


def _read_text(path: str | Path) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None


def _path_is_file(path: str | Path) -> bool:
    try:
        return Path(path).expanduser().is_file()
    except OSError:
        return False


def _path_is_dir(path: str | Path) -> bool:
    try:
        return Path(path).expanduser().is_dir()
    except OSError:
        return False


def _path_exists(path: str | Path) -> bool:
    try:
        return Path(path).expanduser().exists()
    except OSError:
        return False


def read_cpu_temp_c(path: str | Path = "/sys/class/thermal/thermal_zone0/temp") -> float | None:
    """Read Linux thermal zone millidegrees and return degrees Celsius."""
    text = _read_text(path)
    if not text:
        return None
    try:
        millidegrees = float(text)
    except ValueError:
        return None
    if not math.isfinite(millidegrees):
        return None
    return millidegrees / 1000.0


def read_meminfo(path: str | Path = "/proc/meminfo") -> dict[str, int] | None:
    """Parse MemTotal and MemAvailable from /proc/meminfo as bytes."""
    text = _read_text(path)
    if not text:
        return None
    key_map = {"MemTotal": "total", "MemAvailable": "available"}
    result: dict[str, int] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        raw_key, raw_rest = line.split(":", 1)
        out_key = key_map.get(raw_key.strip())
        if out_key is None:
            continue
        parts = raw_rest.split()
        if not parts:
            continue
        try:
            amount = int(parts[0])
        except ValueError:
            continue
        if amount < 0:
            continue
        unit = parts[1].lower() if len(parts) > 1 else "kb"
        if unit == "kb":
            result[out_key] = amount * 1024
        elif unit == "b":
            result[out_key] = amount
    return result or None


def read_loadavg(path: str | Path = "/proc/loadavg") -> tuple[float, float, float] | None:
    """Parse 1-, 5-, and 15-minute load averages from /proc/loadavg."""
    text = _read_text(path)
    if not text:
        return None
    parts = text.split()
    if len(parts) < 3:
        return None
    values: list[float] = []
    for token in parts[:3]:
        try:
            value = float(token)
        except ValueError:
            return None
        if not math.isfinite(value) or value < 0:
            return None
        values.append(value)
    return (values[0], values[1], values[2])


def read_uptime_seconds(path: str | Path = "/proc/uptime") -> float | None:
    """Parse system uptime in seconds from /proc/uptime."""
    text = _read_text(path)
    if not text:
        return None
    parts = text.split()
    if not parts:
        return None
    try:
        seconds = float(parts[0])
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def _parse_proc_stat_cpu(text: str) -> tuple[int, int] | None:
    """Parse ``(total, idle_plus_iowait)`` from the first ``cpu `` line."""
    for line in text.splitlines():
        if not line.startswith("cpu "):
            continue
        parts = line.split()[1:]
        if len(parts) < 4:
            return None
        values: list[int] = []
        # Sum up to 8 fields (user..steal); guest/guest_nice are already in user/nice.
        for token in parts[:8]:
            try:
                value = int(token)
            except ValueError:
                return None
            if value < 0:
                return None
            values.append(value)
        total = sum(values)
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        return (total, idle)
    return None


class CpuPercentSampler:
    """Sample overall CPU busy percentage from successive ``/proc/stat`` reads.

    Pure standard library, caches only the previous ``(total, idle)`` counters in
    memory, and returns ``None`` on the first call, non-Linux/missing/unreadable
    files, malformed input, or zero/negative total deltas.
    """

    def __init__(self, path: str | Path = "/proc/stat") -> None:
        self.path = Path(path)
        self._prev: tuple[int, int] | None = None

    def sample(self) -> float | None:
        text = _read_text(self.path)
        if not text:
            return None
        counters = _parse_proc_stat_cpu(text)
        if counters is None:
            return None
        total, idle = counters
        prev = self._prev
        self._prev = counters
        if prev is None:
            return None
        total_delta = total - prev[0]
        idle_delta = idle - prev[1]
        if total_delta <= 0:
            return None
        pct = (total_delta - idle_delta) / total_delta * 100.0
        if not math.isfinite(pct):
            return None
        return max(0.0, min(100.0, pct))


def read_disk_usage(path: str | Path) -> dict[str, int] | None:
    """Return total, used, and free bytes for the filesystem containing ``path``."""
    try:
        usage = shutil.disk_usage(Path(path).expanduser())
    except (OSError, ValueError):
        return None
    return {"total": usage.total, "used": usage.used, "free": usage.free}


def read_radios(rfkill_dir: str | Path = "/sys/class/rfkill") -> dict[str, bool]:
    """Return whether each rfkill radio type is currently unblocked.

    Reads ``<rfkill_dir>/*/type`` and ``state`` directly without subprocesses
    or mutations. A radio type is ``True`` if any entry of that type has
    ``state == "1"`` (unblocked), and ``False`` when soft- or hard-blocked.
    """
    root = Path(rfkill_dir)
    radios: dict[str, bool] = {}
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return radios
    for entry in entries:
        try:
            if not entry.is_dir():
                continue
        except OSError:
            continue
        kind = _read_text(entry / "type")
        state = _read_text(entry / "state")
        if not kind or state not in ("0", "1", "2"):
            continue
        name = kind.lower()
        unblocked = state == "1"
        radios[name] = radios.get(name, False) or unblocked
    return radios


def read_udc_state(udc_dir: str | Path = "/sys/class/udc") -> str | None:
    """Read the first USB device controller state under ``udc_dir``."""
    try:
        states = sorted(Path(udc_dir).glob("*/state"))
    except OSError:
        return None
    if not states:
        return None
    text = _read_text(states[0])
    return text or None


def _parse_throttle_flags(reader: Callable[[], int | None]) -> dict[str, Any]:
    try:
        flags = reader()
    except (OSError, subprocess.SubprocessError):
        flags = None
    if flags is None or isinstance(flags, bool) or not isinstance(flags, int) or flags < 0:
        return {
            "flags": None,
            "hex": None,
            "under_voltage_now": None,
            "under_voltage_since_boot": None,
            "too_hot_or_throttled": None,
        }
    return {
        "flags": flags,
        "hex": hex(flags),
        "under_voltage_now": bool(flags & check.UNDER_VOLTAGE_NOW),
        "under_voltage_since_boot": bool(flags & check.UNDER_VOLTAGE_SINCE_START),
        "too_hot_or_throttled": bool(flags & check.TOO_HOT),
    }


def collect_health(
    settings: Settings,
    *,
    sys_root: str | Path = DEFAULT_SYS_ROOT,
    dest: str | Path = DEFAULT_DEST,
    throttle_reader: Callable[[], int | None] | None = None,
) -> dict[str, Any]:
    """Collect a read-only runtime health and readiness snapshot.

    Never reads biometric contents (``face.npz`` is stat-only via ``is_file``),
    never touches camera frames or PINs, and performs zero network calls.
    """
    root = Path(sys_root)
    dest_path = Path(dest)
    version = _read_text(dest_path / "version") or None
    branch = _read_text(dest_path / "branch") or None
    load = read_loadavg(root / "proc" / "loadavg")
    event_parent = Path(settings.event_log).expanduser().parent
    reader = check.read_throttled if throttle_reader is None else throttle_reader
    return {
        "version": version,
        "branch": branch,
        "installed": check.installed_version(dest_path),
        "practice_mode": settings.practice_mode,
        "unlock_mode": settings.unlock.mode,
        "hand_tracking": settings.gestures.hand_tracking,
        "mind_enabled": settings.mind.enabled,
        "cpu_temp_c": read_cpu_temp_c(root / "sys" / "class" / "thermal" / "thermal_zone0" / "temp"),
        "loadavg": list(load) if load is not None else None,
        "uptime_seconds": read_uptime_seconds(root / "proc" / "uptime"),
        "memory": read_meminfo(root / "proc" / "meminfo"),
        "disk": {
            "event_log": read_disk_usage(event_parent),
            "var_log": read_disk_usage(root / "var" / "log"),
        },
        "usb": {
            "udc_state": read_udc_state(root / "sys" / "class" / "udc"),
            "keyboard_device": _path_exists(settings.keyboard_device),
            "helper_device": _path_exists(settings.helper_device),
            "i2c_device": _path_exists(root / "dev" / f"i2c-{settings.display.i2c_bus}"),
        },
        "throttled": _parse_throttle_flags(reader),
        "radios": read_radios(root / "sys" / "class" / "rfkill"),
        "readiness": {
            "face_file_exists": _path_is_file(settings.unlock.face_file),
            "face_models_dir_exists": _path_is_dir(settings.unlock.models_dir),
            "hand_python_exists": _path_is_file(settings.gestures.hand_python),
            "hand_model_exists": _path_is_file(settings.gestures.hand_model),
            "objects_model_exists": _path_is_file(settings.objects.model),
            "expressions_model_exists": _path_is_file(settings.expressions.model),
            "habits_dir_exists": _path_is_dir(settings.habits.folder),
        },
    }


def _yes_no(value: bool | None) -> str:
    if value is None:
        return "unknown"
    return "yes" if value else "no"


def _format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    total = int(seconds)
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def _format_bytes(num_bytes: int) -> str:
    gib = num_bytes / (1024 ** 3)
    if gib >= 1.0:
        return f"{gib:.1f} GB"
    return f"{num_bytes / (1024 ** 2):.0f} MB"


def _format_disk(usage: dict[str, int] | None) -> str:
    if not usage or "free" not in usage or "total" not in usage:
        return "unknown"
    return f"{_format_bytes(usage['free'])} free / {_format_bytes(usage['total'])} total"


def _format_memory(memory: dict[str, int] | None) -> str:
    if not memory:
        return "unknown"
    avail = memory.get("available")
    total = memory.get("total")
    if avail is not None and total is not None:
        return f"{avail / (1024 ** 2):.0f} MB free / {total / (1024 ** 2):.0f} MB total"
    if total is not None:
        return f"{total / (1024 ** 2):.0f} MB total"
    if avail is not None:
        return f"{avail / (1024 ** 2):.0f} MB free"
    return "unknown"


def _format_throttled(throttled: dict[str, Any] | None) -> str:
    if not throttled or throttled.get("hex") is None:
        return "unknown"
    issues = []
    if throttled.get("under_voltage_now"):
        issues.append("under-voltage now")
    elif throttled.get("under_voltage_since_boot"):
        issues.append("under-voltage since boot")
    if throttled.get("too_hot_or_throttled"):
        issues.append("throttled/hot")
    note = ", ".join(issues) if issues else "ok"
    return f"{throttled['hex']} ({note})"


def format_health(data: dict[str, Any]) -> str:
    """Format a ``collect_health`` dict as a concise plain-text summary."""
    installed = data.get("installed") or ""
    if not installed:
        version = data.get("version") or ""
        branch = data.get("branch") or ""
        if version and branch:
            installed = f"{version} ({branch})"
        else:
            installed = version or branch or "unknown"

    practice = data.get("practice_mode")
    mode = "unknown" if practice is None else ("practice" if practice else "live")
    unlock_mode = data.get("unlock_mode") or "unknown"
    hands = data.get("hand_tracking")
    hands_text = "unknown" if hands is None else ("on" if hands else "off")

    temp = data.get("cpu_temp_c")
    temp_text = "unknown" if temp is None else f"{temp:.1f} C"

    load = data.get("loadavg")
    load_text = "unknown" if not load or len(load) < 3 else f"{load[0]:.2f}, {load[1]:.2f}, {load[2]:.2f}"

    disk = data.get("disk") or {}
    usb = data.get("usb") or {}
    radios = data.get("radios") or {}
    radio_text = (
        ", ".join(f"{name}: {'unblocked' if on else 'blocked'}" for name, on in sorted(radios.items()))
        if radios
        else "none reported"
    )
    readiness = data.get("readiness") or {}
    lines = [
        "Camera Buddy health",
        f"  Version:         {installed}",
        f"  Mode:            {mode} (unlock: {unlock_mode}, hand tracking: {hands_text})",
        f"  CPU temp:        {temp_text}",
        f"  Load (1/5/15):   {load_text}",
        f"  Uptime:          {_format_duration(data.get('uptime_seconds'))}",
        f"  Memory:          {_format_memory(data.get('memory'))}",
        f"  Disk (events):   {_format_disk(disk.get('event_log'))}",
        f"  Disk (/var/log): {_format_disk(disk.get('var_log'))}",
        f"  Power flags:     {_format_throttled(data.get('throttled'))}",
        (
            f"  USB gadget:      {usb.get('udc_state') or 'unknown'} "
            f"(keyboard: {_yes_no(usb.get('keyboard_device'))}, "
            f"helper: {_yes_no(usb.get('helper_device'))}, "
            f"i2c: {_yes_no(usb.get('i2c_device'))})"
        ),
        f"  Radios:          {radio_text}",
        (
            "  Readiness:       "
            f"face enrolled: {_yes_no(readiness.get('face_file_exists'))}, "
            f"face models: {_yes_no(readiness.get('face_models_dir_exists'))}, "
            f"hand python: {_yes_no(readiness.get('hand_python_exists'))}, "
            f"hand model: {_yes_no(readiness.get('hand_model_exists'))}, "
            f"objects model: {_yes_no(readiness.get('objects_model_exists'))}, "
            f"expressions model: {_yes_no(readiness.get('expressions_model_exists'))}, "
            f"habits dir: {_yes_no(readiness.get('habits_dir_exists'))}"
        ),
    ]
    return "\n".join(lines)
