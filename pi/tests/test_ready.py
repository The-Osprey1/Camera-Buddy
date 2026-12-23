"""desk-ready, played on the virtual desk: the real helper link, the real USB keyboard
writing to a file, the real PC helper and a pretend Windows."""

from __future__ import annotations

from desk_presence import ready
from desk_presence.keyboard import UsbKeyboard

from virtual_desk import START, VirtualDesk


def _ready(tmp_path, monkeypatch, answer="n", unlock_after_lock=True, start_helper=True, typing_until=0.0,
           **settings):
    desk = VirtualDesk(tmp_path, monkeypatch, **settings)
    desk.link.start = lambda: None  # the pretend cable is already connected
    if typing_until > 0:
        desk.pc.person_types()
    if start_helper:
        desk.helper.send_time()
        desk.pump()
    else:
        desk.pump = lambda: None  # nothing answers on the PC

    def sleep(seconds):
        if desk.now - START < typing_until:
            desk.pc.person_types()
        if unlock_after_lock and desk.pc.lock_screen and desk.now - START > 1:
            desk.pc.unlock_by_hand()
        if start_helper:
            desk.sleep(seconds)
        else:
            desk.now = round(desk.now + seconds, 3)

    said: list[str] = []
    asked: list[str] = []

    def ask(question):
        asked.append(question)
        return answer

    code = ready.run(
        desk.settings, desk.link, UsbKeyboard(str(desk.keyboard_file)), say=said.append, ask=ask,
        clock=desk.clock, sleep=sleep, exists=lambda path: True,
    )
    return code, "\n".join(said), asked, desk


def test_ready_proves_the_pc_gets_the_pis_keys_and_presses_nothing_else(tmp_path, monkeypatch):
    code, said, asked, desk = _ready(tmp_path, monkeypatch, answer="")
    assert code == 0
    assert "OK: PC helper talking to the Pi" in said
    assert "OK: The PC receives the Pi's keys" in said
    assert "SKIPPED: Windows+L" in said
    assert len(asked) == 1
    # One Shift tap (recorded with the other modifier-only presses), and nothing else.
    assert desk.pc.keys_from_pi == ["Ctrl"]
    assert not desk.pc.locked
    assert "practice_mode = true" in said and "To turn on real locking" in said


def test_ready_locks_only_when_you_say_yes_and_sees_you_unlock(tmp_path, monkeypatch):
    code, said, _, desk = _ready(tmp_path, monkeypatch, answer="y")
    assert code == 0
    assert desk.pc.keys_from_pi == ["Ctrl", "Windows+L"]
    assert "OK: Windows+L locks the PC" in said
    assert not desk.pc.locked


def test_ready_says_what_to_do_when_the_helper_is_silent(tmp_path, monkeypatch):
    code, said, asked, desk = _ready(tmp_path, monkeypatch, start_helper=False)
    assert code == 1
    assert "PROBLEM: PC helper talking to the Pi" in said and "COM port" in said
    assert asked == [] and desk.pc.keys_from_pi == []
    assert "Fix the PROBLEM" in said


def test_ready_waits_for_hands_off_before_tapping_shift(tmp_path, monkeypatch):
    code, said, _, desk = _ready(tmp_path, monkeypatch, typing_until=3.0)
    # The Shift tap waits for 5 quiet seconds after you stop typing, so the reading then
    # dropping under 3 seconds proves the PC really saw the Pi's key.
    assert code == 0 and "OK: The PC receives the Pi's keys" in said
    assert desk.now - START >= 3.0 + ready.HANDS_OFF_SECONDS


def test_ready_gives_up_politely_if_you_keep_typing(tmp_path, monkeypatch):
    code, said, _, desk = _ready(tmp_path, monkeypatch, typing_until=999.0)
    assert code == 0 and "WARNING: The PC receives the Pi's keys" in said
    assert desk.pc.keys_from_pi == []


def test_ready_stops_at_missing_devices(tmp_path, monkeypatch):
    from desk_presence.config import Settings

    said = []
    code = ready.run(Settings(), link=None, keyboard=None, say=said.append, ask=lambda q: "y",
                     exists=lambda path: False)
    text = "\n".join(said)
    assert code == 1 and "PROBLEM: USB keyboard" in text and "/dev/hidg0" in text
