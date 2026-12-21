"""Keyboard safety tests that do not need USB gadget hardware."""

import os
import time

import pytest

from desk_presence import keyboard
from desk_presence.keyboard import KEY_L, LEFT_GUI, RELEASE, UsbKeyboard


def test_press_releases_key_when_hold_is_interrupted(tmp_path, monkeypatch):
    dev = tmp_path / "hidg0"
    dev.write_bytes(b"")
    sent = []
    real_send = UsbKeyboard._send

    def recording_send(fd, data, timeout=0.5):
        sent.append(data)
        real_send(fd, data, timeout)

    def interrupt(_seconds):
        raise SystemExit(0)

    monkeypatch.setattr(UsbKeyboard, "_send", staticmethod(recording_send))
    monkeypatch.setattr(time, "sleep", interrupt)
    with pytest.raises(SystemExit):
        UsbKeyboard(str(dev)).press(LEFT_GUI, KEY_L)
    assert len(sent) == 2
    assert sent[0] == keyboard.report(LEFT_GUI, KEY_L)
    assert sent[1] == RELEASE


def test_press_skips_release_if_initial_write_fails(tmp_path, monkeypatch):
    dev = tmp_path / "hidg0"
    dev.write_bytes(b"")
    calls = []

    def fail_send(_fd, data, _timeout=0.5):
        calls.append(data)
        raise OSError("cable unplugged")

    monkeypatch.setattr(UsbKeyboard, "_send", staticmethod(fail_send))
    with pytest.raises(OSError, match="cable unplugged"):
        UsbKeyboard(str(dev)).press(LEFT_GUI, KEY_L)
    assert len(calls) == 1
    assert os.path.exists(dev)
