"""Splitter-day rehearsal: the real Pi program and the real PC helper, end to end,
through a pretend cable and a pretend Windows (see virtual_desk.py)."""

from desk_presence import config, protocol
from helpers import person
from virtual_desk import VirtualDesk, desk_helper

LIVE = dict(practice_mode=False, unlock=config.UnlockSettings(mode="on"))


def test_live_day_locks_when_you_leave_and_types_your_pin_when_you_come_back(tmp_path, monkeypatch):
    desk = VirtualDesk(tmp_path, monkeypatch, **LIVE)
    desk.sit(3)
    # The Pi asks for your PIN once; the helper's box hands it over.
    assert desk.pin_asked == 1
    assert desk.app.unlock.pin == "2468"
    assert protocol.PIN_OK in desk.pi_said()

    desk.leave(25)
    assert desk.pc.locked and desk.pc.lock_screen
    assert desk.helper.dimmer.times_shown == 1 and not desk.helper.dimmer.showing
    assert desk.link.status == protocol.LOCK_SCREEN

    desk.sit(6)
    assert not desk.pc.locked
    # Windows saw: Windows+L, two Ctrl presses to wake the lock screen, then the PIN (no Enter).
    assert desk.pc.keys_from_pi == ["Windows+L", "Ctrl", "Ctrl", "key", "key", "key", "key"]
    said = desk.pi_said()
    assert said.index(protocol.DIM) < said.index(protocol.LOCKING) < said.index(protocol.UNLOCKING)
    names = [e["event"] for e in desk.events()]
    assert names.count("locked") == 1 and names.count("unlocked") == 1
    # The PIN is never written down, by either program.
    locks = [h for h in desk.history() if h["kind"] == "lock"]
    assert len(locks) == 1 and not locks[0]["practice"] and not locks[0]["wrong"]
    assert "2468" not in (tmp_path / "events.jsonl").read_text()
    assert "2468" not in (tmp_path / "history.jsonl").read_text()


def test_live_pin_with_letters_presses_enter(tmp_path, monkeypatch):
    desk = VirtualDesk(tmp_path, monkeypatch, pin="Desk42", **LIVE)
    desk.sit(3)
    desk.leave(8)
    desk.sit(6)
    assert not desk.pc.locked
    assert desk.pc.keys_from_pi[-1] == "Enter"


def test_live_wrong_pin_is_tried_once_then_cleared_and_waits_for_you(tmp_path, monkeypatch):
    desk = VirtualDesk(tmp_path, monkeypatch, pin="2468", typed_pin="1357", **LIVE)
    desk.sit(3)
    desk.leave(8)
    desk.sit(12)
    assert desk.pc.locked and desk.pc.pin_box == ""  # cleared for you to type
    assert protocol.UNLOCK_FAILED in desk.pi_said()
    assert desk.pc.keys_from_pi.count("Backspace") == 4
    # You unlock by hand; within a minute the helper's box asks for your PIN again.
    desk.pc.unlock_by_hand()
    desk.sit(65)
    assert desk.pin_asked == 2


def test_no_lock_while_you_type_with_the_camera_blind(tmp_path, monkeypatch):
    desk = VirtualDesk(tmp_path, monkeypatch, **LIVE)
    desk.sit(3)
    desk.leave(10, typing=True)  # the camera lost you, but you're typing
    assert not desk.pc.locked
    assert protocol.LOCK_HELD in desk.pi_said()
    assert protocol.LOCKING not in desk.pi_said()


def test_never_types_a_pin_into_an_admin_prompt(tmp_path, monkeypatch):
    desk = VirtualDesk(tmp_path, monkeypatch, **LIVE)
    desk.sit(3)
    desk.leave(8)
    assert desk.pc.locked
    desk.pc.admin_prompt(True)  # say Windows shows an "allow changes?" prompt instead
    desk.sit(6)
    assert "key" not in desk.pc.keys_from_pi
    assert desk.link.status == protocol.LOCKED


def test_practice_week_presses_nothing_and_the_helper_grades_it(tmp_path, monkeypatch):
    desk = VirtualDesk(tmp_path, monkeypatch)  # the defaults: practice mode
    desk.sit(3)
    desk.leave(25)
    desk.sit(6)
    assert desk.pc.keys_from_pi == []
    assert not desk.pc.locked
    said = desk.pi_said()
    assert protocol.WOULD_LOCK in said and protocol.WOULD_UNLOCK in said
    assert desk.pin_asked == 0  # practice never asks for your PIN
    locks = [h for h in desk.history() if h["kind"] == "lock"]
    assert len(locks) == 1 and locks[0]["practice"] and not locks[0]["wrong"]


def test_a_pause_from_the_pc_hotkey_stops_locking(tmp_path, monkeypatch):
    desk = VirtualDesk(tmp_path, monkeypatch, **LIVE)
    desk.sit(3)
    desk.helper.request_pause()
    desk.pump()
    assert protocol.PAUSED in desk.pi_said()
    desk.leave(10)
    assert not desk.pc.locked


def test_scorecard_counts_a_lock_you_undo_by_hand_as_wrong(tmp_path, monkeypatch):
    # The camera lost you while you sat still reading: it locks, and you unlock at once.
    desk = VirtualDesk(tmp_path, monkeypatch, **LIVE)
    desk.sit(3)
    desk.leave(8)
    assert desk.pc.locked
    desk.pc.unlock_by_hand()
    desk.leave(3)
    locks = [h for h in desk.history() if h["kind"] == "lock"]
    assert len(locks) == 1 and locks[0]["wrong"]


def test_scorecard_ignores_the_pis_own_windows_l(tmp_path, monkeypatch):
    # Windows counts the Pi's Windows+L as keyboard use; the grade must look before it.
    desk = VirtualDesk(tmp_path, monkeypatch, **LIVE)
    desk.sit(3)
    desk.leave(8)
    desk.leave(20)
    locks = [h for h in desk.history() if h["kind"] == "lock"]
    assert len(locks) == 1 and not locks[0]["wrong"] and locks[0]["input_age"] > 3


def test_scorecard_counts_locks_while_you_sat_reading_as_wrong(tmp_path, monkeypatch):
    # The camera keeps losing you for a few seconds, and you never touch the keyboard.
    desk = VirtualDesk(tmp_path, monkeypatch)
    desk.sit(20)
    for _ in range(20):
        desk.leave(7)
        desk.sit(35)
    locks = [h for h in desk.history() if h["kind"] == "lock"]
    assert len(locks) == 20 and all(h["wrong"] for h in locks)
    card = desk_helper.scorecard(desk.history(), desk.now)
    assert "Wrong locks    20 of 20" in card
    assert "Ready for real locking: not yet" in card


def test_scorecard_still_counts_real_trips_as_right(tmp_path, monkeypatch):
    desk = VirtualDesk(tmp_path, monkeypatch)
    desk.sit(20)
    for _ in range(20):
        desk.leave(30)
        desk.pc.person_types()
        desk.sit(35)
    locks = [h for h in desk.history() if h["kind"] == "lock"]
    assert len(locks) == 20 and not any(h["wrong"] for h in locks)
    assert "Ready for real locking: yes" in desk_helper.scorecard(desk.history(), desk.now)


def test_a_lock_for_someone_behind_you_isnt_wrong_because_youre_still_there(tmp_path, monkeypatch):
    desk = VirtualDesk(
        tmp_path, monkeypatch, second_person=config.SecondPersonSettings(action="lock", seconds=1.0)
    )
    desk.sit(5)
    desk.run(5, [person(x=0.35), person(x=0.8)])
    desk.sit(40)
    locks = [h for h in desk.history() if h["kind"] == "lock"]
    assert locks and not any(h["wrong"] for h in locks)
