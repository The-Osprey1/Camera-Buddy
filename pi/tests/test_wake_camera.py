"""setup/wake-camera.sh: asks for the camera's helper chip again when it missed its turn at power-on."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

SETUP = Path(__file__).resolve().parent.parent / "setup"
posix = pytest.mark.skipif(sys.platform == "win32", reason="needs a Linux shell")


def bus(tmp_path, bound, compatible=b"raspberrypi,rp2040-gpio-bridge\0"):
    driver = tmp_path / "drivers" / "rp2040-gpio-bridge"
    driver.mkdir(parents=True)
    device = tmp_path / "devices" / "10-0040"
    (device / "of_node").mkdir(parents=True)
    (device / "of_node" / "compatible").write_bytes(compatible)
    if bound:
        (device / "driver").symlink_to(driver)
    return driver / "bind"


def run(root):
    env = dict(os.environ, I2C_ROOT=str(root), WAKE_WAIT="0")
    return subprocess.run(["bash", str(SETUP / "wake-camera.sh")], env=env, capture_output=True, text=True, timeout=20)


@posix
def test_asks_again_when_the_chip_is_missing(tmp_path):
    bind = bus(tmp_path, bound=False)
    done = run(tmp_path)
    assert done.returncode == 0 and bind.read_text() == "10-0040\n"
    assert "(try 5)" in done.stdout  # it never came up here: give up quietly and let Buddy say so


@posix
def test_leaves_a_working_camera_and_other_chips_alone(tmp_path):
    for name, args in (("fine", {"bound": True}), ("other", {"bound": False, "compatible": b"sony,imx500\0"})):
        bind = bus(tmp_path / name, **args)
        done = run(tmp_path / name)
        assert (done.returncode, done.stdout) == (0, "") and not bind.exists()


@posix
def test_keeps_the_chip_on_so_it_is_awake_when_the_camera_opens(tmp_path):
    bind = bus(tmp_path, bound=True)
    control = tmp_path / "devices" / "10-0040" / "power" / "control"
    control.parent.mkdir()
    control.write_text("auto\n")
    done = run(tmp_path)
    assert done.returncode == 0 and control.read_text() == "on\n" and not bind.exists()
    assert "Keeping" in done.stdout
    assert run(tmp_path).stdout == ""  # already on: nothing to do or wait for


@posix
def test_a_chip_that_never_woke_is_not_switched_on(tmp_path):
    bus(tmp_path, bound=False)
    control = tmp_path / "devices" / "10-0040" / "power" / "control"
    control.parent.mkdir()
    control.write_text("auto\n")
    assert run(tmp_path).returncode == 0 and control.read_text() == "auto\n"


@posix
def test_without_an_ai_camera_it_does_nothing(tmp_path):
    assert run(tmp_path).returncode == 0


def test_the_service_runs_it_first():
    unit = (SETUP / "desk-presence.service").read_text(encoding="utf-8")
    line = "ExecStartPre=+/opt/desk-presence/setup/wake-camera.sh"
    assert unit.index(line) < unit.index("\nExecStart=")
