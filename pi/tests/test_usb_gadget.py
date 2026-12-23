"""Runs setup/usb-gadget.sh against a fake folder instead of the Pi's real one."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from desk_presence import media_hid

SETUP_DIR = Path(__file__).resolve().parents[1] / "setup"
SCRIPT = SETUP_DIR / "usb-gadget.sh"
UDEV_RULES = SETUP_DIR / "99-desk-presence.rules"
REPO_ROOT = Path(__file__).resolve().parents[2]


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
pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash")
POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="needs POSIX symlinks")


def run(tmp_path, *args, controller=True):
    udc = tmp_path / "udc"
    udc.mkdir(exist_ok=True)
    if controller:
        (udc / "fe980000.usb").mkdir(exist_ok=True)
    env = dict(os.environ, DESK_CONFIGFS=str(tmp_path / "config"), DESK_UDC_CLASS=str(udc), DESK_UDC_WAIT="1")
    return subprocess.run([BASH, str(SCRIPT), *args], env=env, capture_output=True, text=True)


def gadget(tmp_path):
    return tmp_path / "config" / "usb_gadget" / "deskpresence"


def parse_hid_descriptor(raw: bytes) -> list[tuple[str, int]]:
    """Minimal USB HID 1.11 short-item parser for verifying report descriptors."""
    names = {
        (0, 8): "input",
        (0, 9): "output",
        (0, 10): "collection",
        (0, 11): "feature",
        (0, 12): "end_collection",
        (1, 0): "usage_page",
        (1, 1): "logical_min",
        (1, 2): "logical_max",
        (1, 7): "report_size",
        (1, 8): "report_id",
        (1, 9): "report_count",
        (2, 0): "usage",
        (2, 1): "usage_min",
        (2, 2): "usage_max",
    }
    signed_items = {"logical_min", "logical_max"}
    size_map = {0: 0, 1: 1, 2: 2, 3: 4}
    items: list[tuple[str, int]] = []
    i = 0
    while i < len(raw):
        prefix = raw[i]
        assert prefix != 0xFE, "unexpected long HID item"
        size = size_map[prefix & 0x03]
        item_type = (prefix >> 2) & 0x03
        tag = (prefix >> 4) & 0x0F
        data = raw[i + 1 : i + 1 + size]
        assert len(data) == size, "truncated HID descriptor item"
        name = names.get((item_type, tag), f"t{item_type}_tag{tag}")
        val = int.from_bytes(data, "little", signed=name in signed_items) if size else 0
        items.append((name, val))
        i += 1 + size
    return items


@POSIX_ONLY
def test_sets_up_keyboard_media_and_data_line(tmp_path):
    done = run(tmp_path)
    assert done.returncode == 0, done.stderr
    g = gadget(tmp_path)
    assert (g / "UDC").read_text().strip() == "fe980000.usb"
    assert (g / "idProduct").read_text().strip() == "0x0104"
    assert (g / "bDeviceClass").read_text().strip() == "0xEF"
    assert (g / "configs/c.1/hid.usb0").is_symlink()
    assert (g / "configs/c.1/hid.usb1").is_symlink()
    assert (g / "configs/c.1/acm.usb0").is_symlink()

    # Boot keyboard (/dev/hidg0) reclaims 1 OUT EP on dwc2 while keeping boot settings.
    assert (g / "functions/hid.usb0/protocol").read_text().strip() == "1"
    assert (g / "functions/hid.usb0/subclass").read_text().strip() == "1"
    assert (g / "functions/hid.usb0/report_length").read_text().strip() == "8"
    assert (g / "functions/hid.usb0/no_out_endpoint").read_text().strip() == "1"
    assert len((g / "functions/hid.usb0/report_desc").read_bytes()) == 63

    # Consumer Control media keys (/dev/hidg1): 1 IN EP only, 2-byte 16-bit usage report.
    assert (g / "functions/hid.usb1/protocol").read_text().strip() == "0"
    assert (g / "functions/hid.usb1/subclass").read_text().strip() == "0"
    assert (g / "functions/hid.usb1/report_length").read_text().strip() == "2"
    assert (g / "functions/hid.usb1/no_out_endpoint").read_text().strip() == "1"

    media_desc = (g / "functions/hid.usb1/report_desc").read_bytes()
    assert media_desc == media_hid.CONSUMER_REPORT_DESC
    items = parse_hid_descriptor(media_desc)
    assert items == [
        ("usage_page", 0x0C),
        ("usage", 0x01),
        ("collection", 0x01),
        ("logical_min", 0),
        ("logical_max", 0x03FF),
        ("usage_min", 0x0000),
        ("usage_max", 0x03FF),
        ("report_count", 1),
        ("report_size", 16),
        ("input", 0x00),
        ("end_collection", 0),
    ]
    # Every Consumer usage defined in media_hid fits cleanly in the descriptor range.
    for code in media_hid.USAGES.values():
        assert 0 < code <= 0x03FF


def test_fails_clearly_when_no_controller(tmp_path):
    done = run(tmp_path, controller=False)
    assert done.returncode != 0
    assert "dwc2" in done.stderr
    assert not gadget(tmp_path).exists()


@POSIX_ONLY
def test_finishes_a_half_made_gadget(tmp_path):
    # As if the power went (or the controller was late) after the links were made.
    assert run(tmp_path).returncode == 0
    (gadget(tmp_path) / "UDC").write_text("")
    done = run(tmp_path)
    assert done.returncode == 0, done.stderr
    assert (gadget(tmp_path) / "UDC").read_text().strip() == "fe980000.usb"
    assert (gadget(tmp_path) / "configs/c.1/hid.usb1").is_symlink()


@POSIX_ONLY
def test_leaves_a_working_link_alone(tmp_path):
    assert run(tmp_path).returncode == 0
    kb_report = gadget(tmp_path) / "functions/hid.usb0/report_desc"
    media_report = gadget(tmp_path) / "functions/hid.usb1/report_desc"
    before_kb = kb_report.read_bytes()
    before_media = media_report.read_bytes()
    done = run(tmp_path)
    assert done.returncode == 0, done.stderr
    assert "already set up and connected" in done.stdout
    assert kb_report.read_bytes() == before_kb
    assert media_report.read_bytes() == before_media


@POSIX_ONLY
def test_upgrades_older_gadget_missing_media_hid(tmp_path):
    # Simulate an older bound gadget that only had hid.usb0 (no no_out_endpoint) and acm.usb0.
    g = gadget(tmp_path)
    (g / "functions/hid.usb0").mkdir(parents=True)
    (g / "functions/hid.usb0/protocol").write_text("1\n")
    (g / "functions/hid.usb0/subclass").write_text("1\n")
    (g / "functions/hid.usb0/report_length").write_text("8\n")
    (g / "functions/hid.usb0/report_desc").write_bytes(b"\x05\x01\x09\x06\xc0")
    (g / "functions/acm.usb0").mkdir(parents=True)
    (g / "configs/c.1").mkdir(parents=True)
    os.symlink("functions/hid.usb0", g / "configs/c.1/hid.usb0")
    os.symlink("functions/acm.usb0", g / "configs/c.1/acm.usb0")
    (g / "UDC").write_text("fe980000.usb\n")

    done = run(tmp_path)
    assert done.returncode == 0, done.stderr
    assert "Upgrading" in done.stdout
    assert (g / "UDC").read_text().strip() == "fe980000.usb"
    assert (g / "functions/hid.usb0/no_out_endpoint").read_text().strip() == "1"
    assert (g / "functions/hid.usb1/no_out_endpoint").read_text().strip() == "1"
    assert (g / "functions/hid.usb1/report_desc").read_bytes() == media_hid.CONSUMER_REPORT_DESC
    assert (g / "configs/c.1/hid.usb1").is_symlink()


@POSIX_ONLY
def test_repairs_half_made_hid_functions_with_wrong_report_desc_or_length(tmp_path):
    # Simulate a half-created gadget where hid.usb0 has default report_length=0
    # and hid.usb1 has a truncated/empty report_desc (e.g., power cut after mkdir).
    g = gadget(tmp_path)
    (g / "functions/hid.usb0").mkdir(parents=True)
    (g / "functions/hid.usb0/protocol").write_text("0\n")
    (g / "functions/hid.usb0/subclass").write_text("0\n")
    (g / "functions/hid.usb0/report_length").write_text("0\n")
    (g / "functions/hid.usb0/no_out_endpoint").write_text("1\n")
    (g / "functions/hid.usb0/report_desc").write_bytes(b"")
    (g / "functions/hid.usb1").mkdir(parents=True)
    (g / "functions/hid.usb1/protocol").write_text("0\n")
    (g / "functions/hid.usb1/subclass").write_text("0\n")
    (g / "functions/hid.usb1/report_length").write_text("2\n")
    (g / "functions/hid.usb1/no_out_endpoint").write_text("1\n")
    (g / "functions/hid.usb1/report_desc").write_bytes(b"\x05\x0c")  # wrong size (!= 23)
    (g / "configs/c.1").mkdir(parents=True)
    os.symlink("functions/hid.usb0", g / "configs/c.1/hid.usb0")
    os.symlink("functions/hid.usb1", g / "configs/c.1/hid.usb1")

    done = run(tmp_path)
    assert done.returncode == 0, done.stderr
    assert (g / "UDC").read_text().strip() == "fe980000.usb"
    assert (g / "functions/hid.usb0/protocol").read_text().strip() == "1"
    assert (g / "functions/hid.usb0/subclass").read_text().strip() == "1"
    assert (g / "functions/hid.usb0/report_length").read_text().strip() == "8"
    assert len((g / "functions/hid.usb0/report_desc").read_bytes()) == 63
    assert (g / "functions/hid.usb1/report_length").read_text().strip() == "2"
    assert (g / "functions/hid.usb1/report_desc").read_bytes() == media_hid.CONSUMER_REPORT_DESC
    assert (g / "configs/c.1/hid.usb0").is_symlink()
    assert (g / "configs/c.1/hid.usb1").is_symlink()
    assert (g / "configs/c.1/acm.usb0").is_symlink()


@POSIX_ONLY
def test_teardown_and_rebind_are_idempotent(tmp_path):
    assert run(tmp_path).returncode == 0
    assert gadget(tmp_path).exists()

    first = run(tmp_path, "teardown")
    assert first.returncode == 0, first.stderr
    assert not gadget(tmp_path).exists()

    # Second teardown without a gadget or controller still succeeds cleanly.
    second = run(tmp_path, "teardown", controller=False)
    assert second.returncode == 0, second.stderr

    # Rebind creates and binds a fresh complete gadget.
    rebound = run(tmp_path, "rebind")
    assert rebound.returncode == 0, rebound.stderr
    g = gadget(tmp_path)
    assert (g / "UDC").read_text().strip() == "fe980000.usb"
    assert (g / "configs/c.1/hid.usb1").is_symlink()
    assert (g / "functions/hid.usb1/no_out_endpoint").read_text().strip() == "1"

    bad = run(tmp_path, "bogus-action")
    assert bad.returncode == 2
    assert "Usage:" in bad.stderr


def test_udev_rules_grant_plugdev_access_to_hidg1():
    rules = UDEV_RULES.read_text(encoding="utf-8")
    assert 'KERNEL=="hidg[0-9]*"' in rules
    assert 'GROUP="plugdev"' in rules
    assert 'MODE="0660"' in rules


def test_usb_gadget_script_syntax_lf_and_mode():
    syntax = subprocess.run([BASH, "-n", str(SCRIPT)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    if os.name == "nt":
        # Windows CI uses core.autocrlf=true, so check the committed git blob for LF and mode.
        blob = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "show", "HEAD:pi/setup/usb-gadget.sh"],
            capture_output=True,
        )
        if blob.returncode == 0:
            assert b"\r" not in blob.stdout
        mode = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "ls-files", "-s", "pi/setup/usb-gadget.sh"],
            capture_output=True, text=True,
        )
        if mode.returncode == 0 and mode.stdout.strip():
            assert mode.stdout.startswith("100755 ")
    else:
        assert b"\r" not in SCRIPT.read_bytes()
        assert os.access(SCRIPT, os.X_OK)
