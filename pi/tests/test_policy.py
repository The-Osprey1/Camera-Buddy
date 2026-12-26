from desk_presence.config import PresenceSettings, SecondPersonSettings
from desk_presence.policy import LockPolicy
from desk_presence.presence import Observation, State

SEATED, STOOD, AWAY, DARK = State.SEATED, State.STOOD_UP, State.AWAY, State.TOO_DARK


def run(states, policy=None, pc_locked=None, paused=False, step=0.5, second=False):
    """Feed one observation every `step` seconds; return [(time, action)]."""
    policy = policy or LockPolicy(PresenceSettings(), SecondPersonSettings())
    out = []
    for i, s in enumerate(states):
        t = i * step
        for d in policy.step(Observation(t, s, second and s is not AWAY), pc_locked, paused):
            out.append((t, d.action))
    return out


def test_locks_after_five_seconds_away():
    actions = run([SEATED] * 4 + [AWAY] * 12)
    assert actions == [(7.0, "lock")]  # away from 2.0, locks at 7.0


def test_locks_only_once_per_absence():
    assert len(run([SEATED] * 4 + [AWAY] * 60)) == 1


def test_locks_again_after_coming_back_and_leaving():
    actions = run([SEATED] * 4 + [AWAY] * 12 + [SEATED] * 20 + [AWAY] * 12)
    assert [a for _, a in actions] == ["lock", "lock"]


def test_locks_are_at_least_fifteen_seconds_apart():
    # Back for 1 second, away again: the second lock waits until 15 s after the first.
    actions = run([SEATED] * 4 + [AWAY] * 12 + [SEATED] * 2 + [AWAY] * 30)
    assert actions == [(7.0, "lock"), (22.0, "lock")]


def test_standing_and_stretching_never_lock():
    assert run([SEATED] * 4 + [STOOD] * 100) == []


def test_short_absence_does_not_lock():
    assert run([SEATED] * 4 + [AWAY] * 8 + [SEATED] * 4 + [AWAY] * 8) == []


def test_one_frame_flicker_while_away_does_not_restart_countdown():
    actions = run([SEATED] * 4 + [AWAY] * 5 + [SEATED] + [AWAY] * 10)
    assert actions == [(7.0, "lock")]


def test_never_locks_before_seeing_you_seated():
    assert run([AWAY] * 40) == []
    assert run([STOOD] * 4 + [AWAY] * 40) == []


def test_darkness_restarts_the_countdown():
    actions = run([SEATED] * 4 + [AWAY] * 6 + [DARK] * 20 + [AWAY] * 12)
    assert actions == [(20.0, "lock")]  # light back at 15.0, locks 5 seconds later


def test_no_lock_while_paused():
    assert run([SEATED] * 4 + [AWAY] * 20, paused=True) == []


def test_no_key_press_when_pc_already_locked():
    assert run([SEATED] * 4 + [AWAY] * 20, pc_locked=True) == []


def test_locks_without_the_pc_helper():
    assert run([SEATED] * 4 + [AWAY] * 12, pc_locked=None) == [(7.0, "lock")]


def test_second_person_warns_once_by_default():
    actions = run([SEATED] * 20, second=True)
    assert actions == [(2.0, "warn_second_person")]


def test_second_person_can_lock_if_turned_on():
    policy = LockPolicy(PresenceSettings(), SecondPersonSettings(action="lock"))
    actions = run([SEATED] * 20, policy=policy, second=True)
    assert actions == [(2.0, "warn_second_person"), (2.0, "lock")]


def test_second_person_off():
    policy = LockPolicy(PresenceSettings(), SecondPersonSettings(action="off"))
    assert run([SEATED] * 20, policy=policy, second=True) == []


def test_second_person_does_not_disarm_or_spend_cooldown_while_paused_or_locked():
    for kwargs in ({"paused": True}, {"pc_locked": True}):
        policy = LockPolicy(PresenceSettings(), SecondPersonSettings(action="lock"))
        # See you seated first while unlocked and unpaused so the policy is armed.
        assert policy.step(Observation(0.0, SEATED), pc_locked=False, paused=False) == []
        assert policy.step(Observation(0.5, SEATED), pc_locked=False, paused=False) == []
        assert policy.armed
        for i in range(6):
            obs = Observation(1.0 + i * 0.5, SEATED, second_person=True)
            assert policy.step(obs, pc_locked=kwargs.get("pc_locked", False), paused=kwargs.get("paused", False)) == []
        assert policy.armed
        assert policy.last_warning is None
        assert policy.second_since is None
        # Returning to active watching must still wait the full dwell before warning/locking.
        assert policy.step(Observation(4.0, SEATED, second_person=True), pc_locked=False, paused=False) == []
        actions = [
            d.action
            for d in policy.step(Observation(6.0, SEATED, second_person=True), pc_locked=False, paused=False)
        ]
        assert actions == ["warn_second_person", "lock"]
        assert policy.last_lock == 6.0


def test_second_person_lock_clears_dimmed_and_records_last_lock():
    policy = LockPolicy(PresenceSettings(), SecondPersonSettings(action="lock"))
    timeline = [(SEATED, None)] * 4 + [(AWAY, None)] * 7 + [(SEATED, None)]
    for i, (s, age) in enumerate(timeline):
        policy.step(Observation(i * 0.5, s, second_person=(s is SEATED and i >= 11)), False, False, age)
    assert policy.dimmed
    actions = [
        d.action
        for d in policy.step(Observation(7.5, SEATED, second_person=True), False, False, None)
    ]
    assert actions == ["warn_second_person", "lock"]
    assert not policy.dimmed
    assert policy.last_lock == 7.5


def feed(policy, timeline, pc_locked=False, paused=False):
    """timeline: (state, seconds since keys or mouse were used or None), one per half second."""
    out = []
    for i, (s, age) in enumerate(timeline):
        for d in policy.step(Observation(i * 0.5, s), pc_locked, paused, age):
            out.append((i * 0.5, d.action))
    return out


def fresh():
    return LockPolicy(PresenceSettings(), SecondPersonSettings())


def test_typing_holds_the_lock_while_the_camera_sees_nobody():
    # The camera loses you at 2.0, but you keep typing until 8.0, then lean back into view.
    timeline = [(SEATED, 0.0)] * 4 + [(AWAY, 0.2)] * 12 + [(SEATED, 0.2)] * 4
    assert feed(fresh(), timeline) == [(7.0, "lock_held")]


def test_lock_follows_once_typing_stops():
    # Typing stops at 3.5 while the camera still sees nobody: 10 seconds later it dims,
    # and locks after the usual 2 seconds of warning.
    timeline = [(SEATED, 0.0)] * 4 + [(AWAY, 0.0)] * 4 + [(AWAY, (i + 1) * 0.5) for i in range(30)]
    assert feed(fresh(), timeline) == [(7.0, "lock_held"), (13.5, "dim"), (15.5, "lock")]


def test_dims_before_locking_and_undims_when_you_come_back():
    timeline = [(SEATED, None)] * 4 + [(AWAY, None)] * 8 + [(SEATED, None)] * 4
    assert feed(fresh(), timeline) == [(5.0, "dim"), (6.5, "undim")]


def test_dim_then_lock():
    timeline = [(SEATED, None)] * 4 + [(AWAY, None)] * 12
    assert feed(fresh(), timeline) == [(5.0, "dim"), (7.0, "lock")]


def test_a_key_press_undims():
    timeline = [(SEATED, 30.0)] * 4 + [(AWAY, 30.0)] * 7 + [(AWAY, 0.1)]
    assert feed(fresh(), timeline) == [(5.0, "dim"), (5.5, "undim")]


def test_no_dimming_without_the_helper_or_when_turned_off():
    timeline = [(SEATED, None)] * 4 + [(AWAY, None)] * 12
    assert feed(fresh(), timeline, pc_locked=None) == [(7.0, "lock")]
    off = LockPolicy(PresenceSettings(dim_seconds=0), SecondPersonSettings())
    assert feed(off, timeline) == [(7.0, "lock")]


def test_typing_check_can_be_turned_off():
    off = LockPolicy(PresenceSettings(typing_grace_seconds=0), SecondPersonSettings())
    timeline = [(SEATED, 0.0)] * 4 + [(AWAY, 0.0)] * 12
    assert feed(off, timeline) == [(5.0, "dim"), (7.0, "lock")]


def test_one_frame_flicker_does_not_undim():
    timeline = [(SEATED, None)] * 4 + [(AWAY, None)] * 7 + [(SEATED, None)] + [(AWAY, None)] * 4
    assert feed(fresh(), timeline) == [(5.0, "dim"), (7.0, "lock")]


def test_seated_with_periodic_low_light_dropouts_does_not_falsely_lock():
    # Reproduces 22:26:25: mostly seated with 1-frame pose dropouts every 0.4s at 0.1s/frame.
    p = LockPolicy(PresenceSettings(), SecondPersonSettings())
    timeline = [SEATED] * 4 + ([AWAY] + [SEATED] * 3) * 15
    actions = []
    for i, state in enumerate(timeline):
        obs = Observation(i * 0.1, state, False)
        actions += [d.action for d in p.step(obs, None, paused=False)]
    assert "lock" not in actions


def test_isolated_ghost_frames_during_walk_away_still_lock():
    # Single 1-frame and 2-frame isolated ghosts surrounded by AWAY still lock on schedule.
    timeline = [SEATED] * 4 + [AWAY] * 4 + [SEATED] + [AWAY] * 6 + [SEATED] * 2 + [AWAY] * 6
    assert [a for _, a in run(timeline)] == ["lock"]
