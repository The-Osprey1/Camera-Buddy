"""Validates systemd units, journald config, and udev rules without needing systemd."""

from __future__ import annotations

import configparser
import re
from pathlib import Path

from desk_presence.config import Settings

PI_DIR = Path(__file__).resolve().parents[1]
SETUP = PI_DIR / "setup"
APP_SERVICE = SETUP / "desk-presence.service"
GADGET_SERVICE = SETUP / "desk-presence-gadget.service"
UDEV_RULES = SETUP / "99-desk-presence.rules"
JOURNALD_CONF = SETUP / "journald-desk-presence.conf"
INSTALL_SH = SETUP / "install.sh"
USB_GADGET_SH = SETUP / "usb-gadget.sh"

_SIZE_UNITS = {"K": 1024, "M": 1024**2, "G": 1024**3}
_DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "week": 7 * 86400, "month": 30 * 86400}
_UDEV_TOKEN_RE = re.compile(r'^(?:[A-Z_]+(?:\{[^}]+\})?)(?:==|!=|\+=|:=|-=|=)"[^"]*"$')


def _parse_ini(path: Path) -> tuple[configparser.ConfigParser, dict[str, list[tuple[str, str]]]]:
    """Parse an INI-style systemd/journald file while preserving repeated keys and checking syntax."""
    text = path.read_text(encoding="utf-8")
    seen_sections: set[str] = set()
    multi: dict[str, list[tuple[str, str]]] = {}
    current: str | None = None

    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            assert section and section not in seen_sections, f"{path.name}:{lineno}: bad or duplicate section {line!r}"
            seen_sections.add(section)
            current = section
            multi[section] = []
            continue
        assert current is not None, f"{path.name}:{lineno}: option outside section: {raw!r}"
        assert "=" in line, f"{path.name}:{lineno}: missing '=': {raw!r}"
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        assert key and re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", key), f"{path.name}:{lineno}: bad key {key!r}"
        # systemd does not strip inline comments from option values.
        assert " #" not in value and "\t#" not in value, f"{path.name}:{lineno}: inline comment in value: {raw!r}"
        multi[current].append((key, value))

    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str  # preserve systemd key casing
    parser.read_string(text)
    return parser, multi


def _parse_bytes(value: str) -> int:
    match = re.fullmatch(r"(\d+)([KMG]?)", value)
    assert match, f"invalid byte size: {value!r}"
    return int(match.group(1)) * _SIZE_UNITS.get(match.group(2), 1)


def _parse_seconds(value: str) -> int:
    match = re.fullmatch(r"(\d+)(s|m|h|d|week|month)?", value)
    assert match, f"invalid duration: {value!r}"
    return int(match.group(1)) * _DURATION_UNITS[match.group(2) or "s"]


def _env_map(multi: dict[str, list[tuple[str, str]]], section: str) -> dict[str, str]:
    env: dict[str, str] = {}
    for key, value in multi[section]:
        if key == "Environment":
            assert "=" in value, f"bad Environment= entry: {value!r}"
            ek, ev = value.split("=", 1)
            env[ek] = ev
    return env


def _udev_entries(path: Path) -> list[dict[str, tuple[str, str]]]:
    entries: list[dict[str, tuple[str, str]]] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        tokens = [tok.strip() for tok in line.split(",")]
        assert all(tokens), f"{path.name}:{lineno}: empty token or trailing comma: {raw!r}"
        parsed: dict[str, tuple[str, str]] = {}
        for tok in tokens:
            assert _UDEV_TOKEN_RE.fullmatch(tok), f"{path.name}:{lineno}: invalid udev token: {tok!r}"
            match = re.match(r'^([A-Z_]+(?:\{[^}]+\})?)(==|!=|\+=|:=|-=|=)"([^"]*)"$', tok)
            assert match is not None
            key, op, val = match.groups()
            parsed[key] = (op, val)
        entries.append(parsed)
    return entries


def test_desk_presence_service_structure_and_placeholders():
    cfg, multi = _parse_ini(APP_SERVICE)
    assert set(cfg.sections()) == {"Unit", "Service", "Install"}

    # install.sh substitutes __USER__ and __HOME__ with sed without /g, so at most one per line.
    for lineno, line in enumerate(APP_SERVICE.read_text(encoding="utf-8").splitlines(), start=1):
        if line.lstrip().startswith("#"):
            continue
        assert line.count("__USER__") <= 1, f"line {lineno}: multiple __USER__ placeholders"
        assert line.count("__HOME__") <= 1, f"line {lineno}: multiple __HOME__ placeholders"

    assert cfg.get("Service", "User") == "__USER__"
    assert cfg.get("Service", "Type") == "simple"
    assert cfg.get("Service", "WorkingDirectory") == "/opt/desk-presence"
    assert cfg.get("Service", "RuntimeDirectory") == "desk-presence"
    assert cfg.get("Service", "ExecStart") == (
        "/usr/bin/python3 -m desk_presence --config __HOME__/desk-presence/config.toml run"
    )
    assert "desk-presence-gadget.service" in cfg.get("Unit", "After").split()
    assert "desk-presence-gadget.service" in cfg.get("Unit", "Wants").split()
    assert cfg.get("Install", "WantedBy") == "multi-user.target"

    env = _env_map(multi, "Service")
    assert env["PYTHONUNBUFFERED"] == "1"
    assert env["OPENCV_LOG_LEVEL"] == "ERROR"
    assert env["OMP_NUM_THREADS"] == "4"
    # Keep caches in PrivateTmp rather than read-only HOME, and never override HOME.
    assert "HOME" not in env
    assert env["MPLCONFIGDIR"].startswith("/tmp/")
    assert env["XDG_CACHE_HOME"].startswith("/tmp/")


def test_desk_presence_service_offline_hardening_and_safety():
    cfg, multi = _parse_ini(APP_SERVICE)
    svc = cfg["Service"]
    unit = cfg["Unit"]

    families = set(svc["RestrictAddressFamilies"].split())
    assert families == {"AF_UNIX", "AF_NETLINK"}
    assert families.isdisjoint({"AF_INET", "AF_INET6", "AF_BLUETOOTH", "AF_PACKET"})

    assert svc["NoNewPrivileges"] == "yes"
    assert svc["PrivateTmp"] == "yes"
    assert svc["ProtectSystem"] == "strict"
    assert svc["ProtectHome"] == "read-only"
    assert svc["ReadWritePaths"] == "__HOME__/desk-presence"
    assert svc["ProtectKernelLogs"] == "yes"
    assert svc["RestrictNamespaces"] == "yes"
    assert svc["LockPersonality"] == "yes"
    assert svc["RestrictSUIDSGID"] == "yes"
    assert svc["CapabilityBoundingSet"] == ""
    assert svc["UMask"] == "0077"

    # Guard against directives known to risk breaking IMX500/libcamera/MediaPipe/GPIO.
    for forbidden in (
        "PrivateDevices",
        "MemoryDenyWriteExecute",
        "PrivateUsers",
        "SystemCallFilter",
        "DeviceAllow",
        "DevicePolicy",
        "ProtectKernelTunables",
    ):
        assert forbidden not in svc, f"{forbidden} should stay omitted for Pi hardware compatibility"

    # Start limit directives belong in [Unit], not [Service] (systemd >= 230).
    assert "StartLimitIntervalSec" in unit and "StartLimitIntervalSec" not in svc
    assert "StartLimitBurst" in unit and "StartLimitBurst" not in svc
    assert _parse_seconds(unit["StartLimitIntervalSec"]) >= 60
    assert 3 <= int(unit["StartLimitBurst"]) <= 10

    assert svc["Restart"] == "on-failure"
    assert 5 <= _parse_seconds(svc["RestartSec"]) <= 60
    assert svc["KillMode"] == "mixed"
    assert svc["KillSignal"] == "SIGTERM"
    assert 10 <= _parse_seconds(svc["TimeoutStopSec"]) <= 60

    mem_high = _parse_bytes(svc["MemoryHigh"])
    mem_max = _parse_bytes(svc["MemoryMax"])
    assert 1024**3 <= mem_high < mem_max <= 4 * 1024**3

    # Verify default event log and face file reside inside ReadWritePaths.
    defaults = Settings()
    assert defaults.event_log.startswith("~/desk-presence/")
    assert defaults.unlock.face_file.startswith("~/desk-presence/")
    assert any(k == "ReadWritePaths" and v == "__HOME__/desk-presence" for k, v in multi["Service"])


def test_gadget_service_ordering_timeouts_and_safety():
    cfg, _ = _parse_ini(GADGET_SERVICE)
    assert set(cfg.sections()) == {"Unit", "Service", "Install"}
    unit = cfg["Unit"]
    svc = cfg["Service"]

    assert "systemd-modules-load.service" in unit["After"].split()
    assert "sys-kernel-config.mount" in unit["After"].split()
    assert "sys-kernel-config.mount" in unit["Wants"].split()
    assert "desk-presence.service" in unit["Before"].split()
    assert unit["StartLimitIntervalSec"] == "0"
    assert "StartLimitIntervalSec" not in svc

    assert svc["Type"] == "oneshot"
    assert svc["RemainAfterExit"] == "yes"
    assert svc["ExecStart"] == "/opt/desk-presence/setup/usb-gadget.sh"
    assert USB_GADGET_SH.is_file()

    # Keep TimeoutStartSec above usb-gadget.sh's default 30 s UDC wait.
    match = re.search(r"DESK_UDC_WAIT:-(\d+)", USB_GADGET_SH.read_text(encoding="utf-8"))
    assert match is not None
    udc_wait = int(match.group(1))
    assert udc_wait < _parse_seconds(svc["TimeoutStartSec"]) <= 120
    assert 5 <= _parse_seconds(svc["TimeoutStopSec"]) <= 30

    assert svc["Restart"] == "on-failure"
    assert _parse_seconds(svc["RestartSec"]) >= 5
    assert svc["NoNewPrivileges"] == "yes"
    assert set(svc["RestrictAddressFamilies"].split()) == {"AF_UNIX", "AF_NETLINK"}
    assert svc["RestrictNamespaces"] == "yes"
    assert svc["LockPersonality"] == "yes"

    # Avoid private mount namespaces so fallback configfs mounts propagate to the host.
    for forbidden in ("PrivateTmp", "ProtectSystem", "ProtectHome"):
        assert forbidden not in svc

    assert cfg.get("Install", "WantedBy") == "multi-user.target"


def test_journald_conf_caps_and_sd_longevity():
    cfg, _ = _parse_ini(JOURNALD_CONF)
    assert cfg.sections() == ["Journal"]
    j = cfg["Journal"]

    assert j["Storage"] == "persistent"
    assert j["Compress"] == "yes"
    assert j["ForwardToSyslog"] == "no"

    max_use = _parse_bytes(j["SystemMaxUse"])
    max_file = _parse_bytes(j["SystemMaxFileSize"])
    keep_free = _parse_bytes(j["SystemKeepFree"])
    runtime_max = _parse_bytes(j["RuntimeMaxUse"])
    assert 10 * 1024**2 <= max_use <= 100 * 1024**2
    assert 1 * 1024**2 <= max_file <= max_use
    assert keep_free >= 100 * 1024**2
    assert 8 * 1024**2 <= runtime_max <= 64 * 1024**2

    assert _parse_seconds(j["MaxRetentionSec"]) <= 90 * 86400
    assert _parse_seconds(j["MaxFileSec"]) <= 30 * 86400
    assert _parse_seconds(j["SyncIntervalSec"]) >= 5 * 60
    assert _parse_seconds(j["RateLimitIntervalSec"]) >= 10
    assert 100 <= int(j["RateLimitBurst"]) <= 5000


def test_udev_rules_syntax_groups_and_permissions():
    entries = _udev_entries(UDEV_RULES)
    assert len(entries) == 3

    by_kernel = {entry["KERNEL"][1]: entry for entry in entries}
    assert set(by_kernel) == {"hidg[0-9]*", "ttyGS[0-9]*", "i2c-1"}

    hid = by_kernel["hidg[0-9]*"]
    assert hid["SUBSYSTEM"] == ("==", "hidg")
    assert hid["GROUP"] == ("=", "plugdev")
    assert hid["MODE"] == ("=", "0660")

    tty = by_kernel["ttyGS[0-9]*"]
    assert tty["SUBSYSTEM"] == ("==", "tty")
    assert tty["GROUP"] == ("=", "dialout")
    assert tty["MODE"] == ("=", "0660")
    assert tty["ENV{ID_MM_DEVICE_IGNORE}"] == ("=", "1")

    i2c = by_kernel["i2c-1"]
    assert i2c["SUBSYSTEM"] == ("==", "i2c-dev")
    assert i2c["GROUP"] == ("=", "i2c")
    assert i2c["MODE"] == ("=", "0660")

    # No rule grants world access (last octal digit must be 0).
    for entry in entries:
        mode = entry["MODE"][1]
        assert re.fullmatch(r"0[0-7]{2}0", mode), f"overly permissive mode {mode!r}"

    # Every group referenced in udev rules must be granted by install.sh.
    install_text = INSTALL_SH.read_text(encoding="utf-8")
    match = re.search(r"usermod\s+-aG\s+([a-z0-9,]+)", install_text)
    assert match is not None
    install_groups = set(match.group(1).split(","))
    rule_groups = {entry["GROUP"][1] for entry in entries}
    assert rule_groups <= install_groups
