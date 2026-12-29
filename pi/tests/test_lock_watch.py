"""A lock isn't done until the PC says it's locked: Buddy checks, tries again, and says so
when it can't. Played out on the virtual desk (see virtual_desk.py)."""

import pytest

from desk_presence import config, protocol
from virtual_desk import VirtualDesk

ALWAYS = 10_000


@pytest.fixture
def desk(tmp_path, monkeypatch):
    desk = VirtualDesk(tmp_path, monkeypatch, practice_mode=False, unlock=config.UnlockSettings(mode="on"))
    desk.sit(5)
    return desk


def named(desk, name):
    return [e for e in desk.events() if e["event"] == name]


def break_the_cable(desk, times=ALWAYS):
    """The next `times` presses of Windows+L don't get through the cable."""
    real, tries = desk.app.keyboard.lock_pc, []

    def lock_pc():
        tries.append(desk.now)
        if len(tries) <= times:
            raise OSError("the PC isn't reading the keyboard")
        real()

    desk.app.keyboard.lock_pc = lock_pc
    return tries


def test_a_lock_that_works_is_pressed_once_and_confirmed(desk):
    desk.leave(600)
    assert desk.pc.keys_from_pi == ["Windows+L"]
    assert desk.pc.helper_lock_asks == 0
    assert len(named(desk, "lock_confirmed")) == 1
    assert named(desk, "lock_retry") == [] and named(desk, "lock_failed") == []


def test_a_key_press_that_fails_is_tried_again(desk):
    desk.pc.helper_can_lock = False
    tries = break_the_cable(desk, times=1)
    desk.leave(15)
    assert desk.pc.locked
    assert len(tries) == 2


def test_a_lock_windows_ignores_is_tried_again(desk):
    desk.pc.helper_can_lock = False
    desk.pc.ignore_windows_l = 1
    desk.leave(15)
    assert desk.pc.locked
    assert desk.pc.keys_from_pi == ["Windows+L", "Windows+L"]
    assert named(desk, "lock_confirmed")[0]["tries"] == 2


def test_the_helper_locks_the_pc_when_the_keys_dont(desk):
    desk.pc.ignore_windows_l = ALWAYS
    desk.leave(15)
    assert desk.pc.locked
    assert desk.pc.helper_lock_asks == 1


def test_it_sounds_the_alarm_once_and_keeps_trying_when_nothing_works(desk):
    desk.pc.ignore_windows_l = ALWAYS
    desk.pc.helper_can_lock = False
    desk.leave(300)
    assert not desk.pc.locked
    assert desk.pi_said().count(protocol.LOCK_FAILED) == 1
    assert [e["reason"] for e in named(desk, "lock_failed")] == ["the PC is still open after 3 tries"]
    desk.pc.helper_can_lock = True  # whatever was wrong clears up
    desk.leave(40)
    assert desk.pc.locked


def test_retries_slow_down_so_they_dont_flood_the_pc_or_the_log(desk):
    desk.pc.ignore_windows_l = ALWAYS
    desk.pc.helper_can_lock = False
    desk.leave(3600)
    assert 100 < len(desk.pc.keys_from_pi) < 130  # about every 30 seconds
    assert len(named(desk, "lock_retry")) <= 3


def test_coming_back_stops_the_retries(desk):
    desk.pc.ignore_windows_l = ALWAYS
    desk.pc.helper_can_lock = False
    desk.leave(10)
    before = len(desk.pc.keys_from_pi)
    desk.sit(60)
    assert len(desk.pc.keys_from_pi) == before
    assert not desk.pc.locked


def test_the_next_absence_still_locks_after_a_lock_that_never_worked(desk):
    desk.pc.ignore_windows_l = ALWAYS
    desk.pc.helper_can_lock = False
    desk.leave(10)
    desk.sit(60)
    desk.pc.ignore_windows_l = 0
    desk.leave(10)
    assert desk.pc.locked


def test_using_the_pc_holds_the_retries(desk):
    desk.pc.ignore_windows_l = ALWAYS
    desk.pc.helper_can_lock = False
    desk.leave(6)  # the camera lost you, and the first try didn't work
    before = len(desk.pc.keys_from_pi)
    desk.leave(60, typing=True)
    assert len(desk.pc.keys_from_pi) == before
    assert not desk.pc.locked


def test_pausing_stops_the_retries(desk):
    desk.pc.ignore_windows_l = ALWAYS
    desk.pc.helper_can_lock = False
    desk.leave(6)
    before = len(desk.pc.keys_from_pi)
    desk.helper.request_pause()
    desk.leave(120)
    assert len(desk.pc.keys_from_pi) == before


def test_unlocking_by_hand_after_a_lock_isnt_taken_for_a_failed_lock(desk):
    desk.leave(12)
    assert desk.pc.locked
    desk.pc.unlock_by_hand()  # from where the camera can't see you
    desk.leave(120)
    assert not desk.pc.locked


def test_a_lock_that_never_worked_never_leads_to_a_face_unlock(desk):
    desk.pc.ignore_windows_l = ALWAYS
    desk.pc.helper_can_lock = False
    desk.leave(10)
    desk.sit(20)
    desk.pc.lock_by_hand()  # your own lock: only you undo it
    desk.sit(20)
    assert desk.pc.locked
    assert named(desk, "unlocked") == []


def test_a_lock_that_worked_late_still_unlocks_when_you_come_back(desk):
    desk.pc.helper_can_lock = False
    break_the_cable(desk, times=1)
    desk.leave(15)
    assert desk.pc.locked
    desk.sit(10)
    assert not desk.pc.locked


def test_without_the_helper_a_press_that_got_through_isnt_repeated(desk):
    desk.helper.send_status = lambda *a: None  # the helper stopped
    desk.helper.send_input = lambda *a: None
    desk.leave(30)
    assert desk.pc.keys_from_pi == ["Windows+L"]
    assert len(named(desk, "lock_unconfirmed")) == 1


def test_without_the_helper_a_press_that_failed_is_repeated(desk):
    desk.helper.send_status = lambda *a: None
    desk.helper.send_input = lambda *a: None
    break_the_cable(desk, times=2)
    desk.leave(40)
    assert desk.pc.locked


def test_a_raised_hand_that_doesnt_lock_the_pc_is_tried_three_times(desk):
    desk.pc.ignore_windows_l = ALWAYS
    desk.pc.helper_can_lock = False
    desk.app.press_lock("hand raised", desk.now, False, face_unlock=False)
    desk.sit(120)
    assert len(desk.pc.keys_from_pi) == 3
    assert desk.pi_said().count(protocol.LOCK_FAILED) == 1


def test_practice_mode_asks_for_nothing(tmp_path, monkeypatch):
    desk = VirtualDesk(tmp_path, monkeypatch)
    desk.sit(5)
    desk.leave(60)
    assert desk.pc.keys_from_pi == [] and desk.pc.helper_lock_asks == 0
    assert protocol.LOCK_NOW not in desk.pi_said()
    assert not desk.pc.locked
