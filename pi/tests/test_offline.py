"""Buddy only unlocks for real while the Pi is off every network."""

from desk_presence import config, linux_runtime
from desk_presence.config import UnlockSettings
from test_virtual_desk import LIVE
from virtual_desk import VirtualDesk

import pytest


def _network(root, **states):
    for name, state in states.items():
        folder = root / "sys" / "class" / "net" / name
        folder.mkdir(parents=True)
        (folder / "operstate").write_text(state + "\n")
    return root


def test_a_connected_network_is_named(tmp_path):
    root = _network(tmp_path, lo="unknown", eth0="down", wlan0="up")
    assert linux_runtime.networks_up(root) == ["wlan0"]


def test_wifi_off_and_no_cable_counts_as_offline(tmp_path):
    root = _network(tmp_path, lo="unknown", eth0="down", wlan0="down")
    assert linux_runtime.networks_up(root) == []


def test_a_network_that_cannot_say_counts_as_connected(tmp_path):
    root = _network(tmp_path, lo="unknown", usb0="unknown")
    (tmp_path / "sys" / "class" / "net" / "tun0").mkdir()
    assert linux_runtime.networks_up(root) == ["tun0", "usb0"]


def test_not_being_able_to_look_counts_as_connected(tmp_path):
    assert linux_runtime.networks_up(tmp_path) == ["unknown"]


def _desk(tmp_path, monkeypatch, networks, **settings):
    desk = VirtualDesk(tmp_path, monkeypatch, **{**LIVE, **settings})
    desk.app.networks_up = lambda: list(networks)
    return desk


def test_it_does_not_ask_for_your_pin_while_on_a_network(tmp_path, monkeypatch):
    desk = _desk(tmp_path, monkeypatch, ["wlan0"])
    desk.sit(5)
    assert desk.pin_asked == 0
    assert not desk.app.unlock.pin
    waiting = [e for e in desk.events() if e["event"] == "unlock_waits"]
    assert len(waiting) == 1 and waiting[0]["networks"] == ["wlan0"]


def test_it_still_locks_on_a_network_but_does_not_unlock(tmp_path, monkeypatch):
    desk = _desk(tmp_path, monkeypatch, ["wlan0"])
    desk.sit(5)
    desk.leave(20)
    assert desk.pc.locked
    desk.sit(20)
    assert desk.pc.locked
    assert "key" not in desk.pc.keys_from_pi


def test_joining_a_network_makes_it_forget_your_pin(tmp_path, monkeypatch):
    networks: list[str] = []
    desk = VirtualDesk(tmp_path, monkeypatch, **LIVE)
    desk.app.networks_up = lambda: list(networks)
    desk.sit(5)
    assert desk.app.unlock.pin == "2468"
    networks.append("eth0")
    desk.sit(5)
    assert desk.app.unlock.pin is None
    networks.clear()
    desk.sit(70)
    assert desk.app.unlock.pin == "2468"  # asked again, now that it's offline
    assert desk.pin_asked == 2


def test_a_network_that_appears_just_before_typing_stops_the_pin(tmp_path, monkeypatch):
    networks: list[str] = []
    desk = VirtualDesk(tmp_path, monkeypatch, **LIVE)
    desk.app.networks_up = lambda: list(networks)
    desk.sit(5)
    networks.append("wlan0")
    desk.app.type_pin({})
    assert desk.app.unlock.pin is None
    assert "key" not in desk.pc.keys_from_pi


def test_the_screen_says_why(tmp_path, monkeypatch):
    desk = _desk(tmp_path, monkeypatch, ["wlan0"])
    desk.sit(5)
    assert desk.app.face_status(desk.app.last_obs, False) == "FACE NEED OFFLINE"


def test_practice_does_not_mind_a_network(tmp_path, monkeypatch):
    desk = VirtualDesk(tmp_path, monkeypatch)
    desk.app.networks_up = lambda: ["wlan0"]
    desk.sit(5)
    desk.leave(20)
    desk.sit(20)
    names = [e["event"] for e in desk.events()]
    assert "would_unlock" in names and "unlock_waits" not in names


def test_you_can_turn_the_rule_off(tmp_path, monkeypatch):
    desk = _desk(tmp_path, monkeypatch, ["wlan0"], unlock=UnlockSettings(mode="on", require_offline=False))
    desk.sit(5)
    desk.leave(20)
    assert desk.pc.locked
    desk.sit(20)
    assert not desk.pc.locked


def test_the_setting_must_be_true_or_false(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[unlock]\nrequire_offline = "yes"\n')
    with pytest.raises(ValueError, match="unlock.require_offline"):
        config.load(path)


def test_offline_label_fits_the_small_screen():
    from desk_presence.display import layout, text_width
    from test_display import watching

    footer = layout(watching(practice=False, face="FACE NEED OFFLINE"), 10).footer
    assert footer == "TURN OFF PI WI-FI"
    assert text_width(footer) <= 120


def test_the_eyes_say_why_you_have_to_unlock_by_hand():
    from desk_presence.eyes import choose
    from test_eyes import seen

    back = seen(practice=False, pc_status="LOCK_SCREEN", face="FACE NEED OFFLINE")
    assert choose(back, 10.0).caption == "TURN OFF PI WI-FI"
    open_pc = seen(practice=False, pc_status="UNLOCKED", face="FACE NEED OFFLINE")
    assert choose(open_pc, 10.0).caption != "TURN OFF PI WI-FI"


def test_desk_ready_lists_the_networks_and_how_to_leave_them(monkeypatch):
    from desk_presence import ready

    monkeypatch.setattr(linux_runtime, "networks_up", lambda *root: ["wlan0"])
    text = "\n".join(ready.settings_summary(config.Settings()))
    assert "On a network: yes (wlan0)" in text and "desk-secure" in text
    monkeypatch.setattr(linux_runtime, "networks_up", lambda *root: [])
    assert "On a network: no" in "\n".join(ready.settings_summary(config.Settings()))
    assert "desk-secure" in ready.GO_LIVE


def test_the_waiting_reason_is_in_the_log_summary():
    from desk_presence.events import SHOWN

    assert "unlock_waits" in SHOWN
