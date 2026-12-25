"""Reusable strict validators for settings and pure-Python domain modules.

Pure standard library only. Rejects bool-as-int/float, NaN/Inf, out-of-range
values, invalid choices, and control characters uniformly.
"""

from __future__ import annotations

import math
import re
from typing import Collection

_BLE_MAC_RE = re.compile(r"\A[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}\Z")
_BLE_INVALID_MACS = frozenset({"00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"})


def require_bool(name: str, value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a bool, got {value!r}")
    return value


def require_int(
    name: str,
    value: object,
    *,
    low: int | None = None,
    high: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an int, got {value!r}")
    if low is not None and value < low:
        if high is not None:
            raise ValueError(f"{name} must be between {low} and {high}, got {value!r}")
        raise ValueError(f"{name} must be at least {low}, got {value!r}")
    if high is not None and value > high:
        if low is not None:
            raise ValueError(f"{name} must be between {low} and {high}, got {value!r}")
        raise ValueError(f"{name} must be at most {high}, got {value!r}")
    return value


def require_float(
    name: str,
    value: object,
    *,
    low: float | None = None,
    high: float | None = None,
    low_open: bool = False,
    high_open: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    num = float(value)
    if low is not None and (num <= low if low_open else num < low):
        op = ">" if low_open else ">="
        if high is not None:
            hi_op = "<" if high_open else "<="
            raise ValueError(f"{name} must be {op} {low} and {hi_op} {high}, got {value!r}")
        raise ValueError(f"{name} must be {op} {low}, got {value!r}")
    if high is not None and (num >= high if high_open else num > high):
        hi_op = "<" if high_open else "<="
        if low is not None:
            op = ">" if low_open else ">="
            raise ValueError(f"{name} must be {op} {low} and {hi_op} {high}, got {value!r}")
        raise ValueError(f"{name} must be {hi_op} {high}, got {value!r}")
    return num


def require_choice(name: str, value: object, allowed: Collection[object]):
    if value not in allowed:
        raise ValueError(f"{name} must be one of {tuple(allowed)!r}, got {value!r}")
    return value


def require_nonempty_path(name: str, value: object) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or any(ch in value for ch in ("\x00", "\n", "\r"))
    ):
        raise ValueError(f"{name} must be a non-empty path without control characters")
    return value


def validate_ble_mac(mac: str) -> str:
    """Validate and normalize a Bluetooth MAC address (AA:BB:CC:DD:EE:FF)."""
    if not isinstance(mac, str) or not _BLE_MAC_RE.fullmatch(mac):
        raise ValueError(
            "ble.device_mac must be a Bluetooth MAC address like AA:BB:CC:DD:EE:FF"
        )
    normalized = mac.upper()
    if normalized in _BLE_INVALID_MACS:
        raise ValueError(f"ble.device_mac {normalized!r} is not a valid device address")
    return normalized
