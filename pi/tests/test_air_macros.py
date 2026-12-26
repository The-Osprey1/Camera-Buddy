"""Finger-count "air macro pad" engine, practice-first dispatcher, config, and CLI tests."""

import ast
import json
import math
import sys
import textwrap
import time
from pathlib import Path

import numpy as np
import pytest

from desk_presence import air_macros, config, hands, protocol
from desk_presence.__main__ import format_hands_status, format_macro_status, macro_test
from desk_presence.air_macros import (
    ALLOWED_ACTIONS,
    AirMacroDetector,
    AirMacroDispatcher,
    MacroProgress,
    MacroTrigger,
    action_caption,
    format_progress_bar,
    hold_caption,
)
from desk_presence.app import DeskPresence
from desk_presence.config import AirMacroSettings
from desk_presence.events import EventLog
from desk_presence.hands import Hand, HandReading, HandTracker
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.pose import Frame
from test_gestures import body, events, frames, sent
from test_hands import no_wrists
from test_parts import FakeHelper


def mk_hand(
    fingers: int | None = 3,
    *,
    x: float = 0.72,
    y: float = 0.38,
    sign: str | None = None,
    score: float = 0.0,
) -> Hand:
    return Hand(x, y, x, min(1.0, y + 0.06), 0.09, sign, score, fingers=fingers)


def mk_reading(*hs: Hand, fps: float = 10.0) -> HandReading:
    return HandReading(hands=tuple(hs), fingers=tuple(h.fingers for h in hs), fps=fps)


def run_steps(detector: AirMacroDetector, steps, *, start: float = 0.0, step: float = 0.1, **kwargs):
    fired = []
    for i, reading in enumerate(steps):
        t = round(start + i * step, 3)
        tr = detector.update(reading, t, **kwargs)
        if tr is not None:
            fired.append((t, tr))
    return fired


# --- 1. Steady held finger counts, progress bar, re-arm & cooldown ---


def test_three_and_four_finger_steady_holds_fire_with_live_progress():
    det = AirMacroDetector(AirMacroSettings())
    three = mk_reading(mk_hand(3))

    # 11 frames at 0.1s (t=0.0..1.0 -> held 1.0s < 1.2s): not yet fired, progress reported.
    for i in range(11):
        t = round(i * 0.1, 3)
        assert det.update(three, t) is None
    prog = det.progress(1.0)
    assert prog is not None
    assert prog.fingers == 3 and prog.action == "mic_mute"
    assert math.isclose(prog.progress, 1.0 / 1.2, abs_tol=1e-3)
    assert math.isclose(prog.held_seconds, 1.0, abs_tol=1e-3)
    bar = format_progress_bar(prog, width=10)
    assert bar.startswith("[") and "3f->mic_mute" in bar and "83%" in bar

    # Frame at t=1.1s (held 1.1s < 1.2s) -> still holding.
    assert det.update(three, 1.1) is None
    # Frame at t=1.2s (held 1.2s) -> fires!
    trig = det.update(three, 1.2)
    assert trig is not None
    assert trig.fingers == 3 and trig.action == "mic_mute"
    assert trig.practice is True
    assert math.isclose(trig.held_seconds, 1.2, abs_tol=1e-3)
    assert det.progress(1.2) is None
    assert det.cooling_down(1.3)

    # Holding the same 3 fingers continuously past the 3.0s cooldown must NOT double-fire.
    for i in range(13, 60):
        assert det.update(three, round(i * 0.1, 3)) is None

    # Lowering hand re-arms; then holding 4 fingers for 1.2s fires media_next!
    empty = mk_reading()
    for i in range(60, 65):
        assert det.update(empty, round(i * 0.1, 3)) is None

    four = mk_reading(mk_hand(4))
    got = run_steps(det, [four] * 13, start=6.5, step=0.1)
    assert len(got) == 1
    t_fire, tr = got[0]
    assert math.isclose(t_fire, 7.7, abs_tol=1e-3)
    assert tr.fingers == 4 and tr.action == "media_next"


def test_ieee754_timestamp_step_boundary_fires_at_exact_hold_seconds():
    # Hold starting at t=0.2 with 0.1s steps hits 1.4 - 0.2 = 1.1999999999999997 in float64.
    det = AirMacroDetector(AirMacroSettings(hold_seconds=1.2))
    got = run_steps(det, [mk_reading(mk_hand(3))] * 13, start=0.2, step=0.1)
    assert len(got) == 1
    assert math.isclose(got[0][0], 1.4, abs_tol=1e-9)


def test_rearm_during_cooldown_respects_full_refractory_window():
    det = AirMacroDetector(AirMacroSettings(hold_seconds=1.0, cooldown_seconds=3.0))
    three = mk_reading(mk_hand(3))
    empty = mk_reading()

    # Fire at t=1.0 -> cooldown until t=4.0.
    got1 = run_steps(det, [three] * 11, start=0.0, step=0.1)
    assert len(got1) == 1 and math.isclose(got1[0][0], 1.0)

    # Lower hand immediately for 0.5s (re-arms), then raise 3 fingers at t=2.0 (inside cooldown).
    # Hold must NOT accumulate before t=4.0, so it fires at t=5.0 (4.0 + 1.0), not earlier!
    assert run_steps(det, [empty] * 5, start=1.1, step=0.1) == []
    got2 = run_steps(det, [three] * 35, start=2.0, step=0.1)
    assert len(got2) == 1
    assert math.isclose(got2[0][0], 5.0, abs_tol=1e-3)


# --- 2. Single-frame glitch tolerance & switching ---


def test_brief_single_frame_glitches_do_not_reset_hold_and_never_fire_on_glitch():
    det = AirMacroDetector(AirMacroSettings(hold_seconds=1.2, grace_seconds=0.25))
    three = mk_reading(mk_hand(3))
    empty = mk_reading()
    unknown = mk_reading(mk_hand(None))
    flicker = mk_reading(mk_hand(4))

    # Inject brief single-frame glitches at t=0.3 (empty), t=0.6 (None), t=0.9 (4f),
    # and ALSO at t=1.2 (empty) to prove a glitch frame itself never triggers a fire!
    steps = [three] * 14
    steps[3] = empty
    steps[6] = unknown
    steps[9] = flicker
    steps[12] = empty  # t=1.2 would complete hold, but hand is absent on this frame!
    got = run_steps(det, steps, start=0.0, step=0.1)
    assert len(got) == 1
    assert math.isclose(got[0][0], 1.3, abs_tol=1e-3)  # fires on t=1.3 when 3f returns!
    assert got[0][1].fingers == 3


def test_long_dropout_resets_hold_and_sustained_switch_starts_new_hold():
    det = AirMacroDetector(AirMacroSettings(hold_seconds=1.2, grace_seconds=0.25))
    three = mk_reading(mk_hand(3))
    four = mk_reading(mk_hand(4))
    empty = mk_reading()

    # Hold 3f for 0.6s, drop for 0.4s (> 0.25s grace), hold 3f for 0.6s -> must NOT fire.
    assert run_steps(det, [three] * 7 + [empty] * 4 + [three] * 7, start=0.0, step=0.1) == []

    # Default grace_seconds (0.45) bridges a 3-frame (0.3s) dim-light dropout cleanly
    # and still re-arms after a 0.5s empty window.
    det_default = AirMacroDetector(AirMacroSettings())
    assert det_default.s.grace_seconds == 0.45
    assert det_default.s.hold_seconds == 1.2
    dim_steps = [three] * 6 + [empty] * 3 + [three] * 6
    got_dim = run_steps(det_default, dim_steps, start=0.0, step=0.1)
    assert len(got_dim) == 1 and got_dim[0][1].fingers == 3

    # Now switch cleanly from 3f to sustained 4f: transitions after grace and fires 4f.
    det2 = AirMacroDetector(AirMacroSettings(hold_seconds=1.0, grace_seconds=0.2))
    got = run_steps(det2, [three] * 5 + [four] * 15, start=0.0, step=0.1)
    assert len(got) == 1
    assert got[0][1].fingers == 4 and got[0][1].action == "media_next"


# --- 3. Desk height, multi-hand, stillness & malformed input guards ---


def test_resting_hands_on_desk_never_trigger_and_boundary_is_exact():
    det = AirMacroDetector(AirMacroSettings(min_hand_y_above_desk=0.30, hold_seconds=1.0))
    # y=0.85 (0.15 above desk), y=0.80 (0.20), y=0.71 (0.29) -> all below 0.30 threshold.
    for low_y in (0.85, 0.80, 0.71):
        assert run_steps(det, [mk_reading(mk_hand(3, y=low_y))] * 20, start=0.0, step=0.1) == []
        det.reset()

    # IEEE-754 boundary: min_hand_y_above_desk=0.20 with y=0.80 (1.0 - 0.80 = 0.19999999999999996).
    det_edge = AirMacroDetector(AirMacroSettings(min_hand_y_above_desk=0.20, hold_seconds=0.5))
    got = run_steps(det_edge, [mk_reading(mk_hand(3, y=0.80))] * 7, start=0.0, step=0.1)
    assert len(got) == 1 and got[0][1].action == "mic_mute"


def test_one_resting_plus_one_raised_fires_but_two_raised_hands_do_not():
    det = AirMacroDetector(AirMacroSettings(hold_seconds=1.0, min_hand_y_above_desk=0.30))
    # Two raised hands (stretching / talking) -> ignored.
    both_up = mk_reading(mk_hand(3, x=0.3, y=0.35), mk_hand(4, x=0.7, y=0.35))
    assert run_steps(det, [both_up] * 20, start=0.0, step=0.1) == []

    # One resting near keyboard (y=0.85) + one raised (y=0.35) -> fires!
    one_up = mk_reading(mk_hand(5, x=0.3, y=0.85), mk_hand(3, x=0.7, y=0.35))
    got = run_steps(det, [one_up] * 12, start=3.0, step=0.1)
    assert len(got) == 1 and got[0][1].action == "mic_mute"


def test_waving_or_moving_hand_resets_hold_and_never_fires():
    det = AirMacroDetector(AirMacroSettings(hold_seconds=1.2))
    waving = [
        mk_reading(mk_hand(3, x=0.55 + 0.12 * math.sin(2 * math.pi * 1.5 * i * 0.1), y=0.35))
        for i in range(30)
    ]
    assert run_steps(det, waving, start=0.0, step=0.1) == []


def test_non_finite_and_out_of_order_inputs_are_safely_ignored():
    det = AirMacroDetector(AirMacroSettings(hold_seconds=0.5))
    bad_hands = [
        mk_reading(mk_hand(3, x=float("nan"), y=0.3)),
        mk_reading(mk_hand(3, x=0.5, y=float("inf"))),
        mk_reading(mk_hand(6, x=0.5, y=0.3)),
        mk_reading(mk_hand(-1, x=0.5, y=0.3)),
        mk_reading(mk_hand(True, x=0.5, y=0.3)),  # type: ignore[arg-type]
    ]
    for i, r in enumerate(bad_hands):
        assert det.update(r, float(i) * 0.1) is None
    assert det.update(mk_reading(mk_hand(3)), float("nan")) is None
    assert det.update(mk_reading(mk_hand(3)), float("inf")) is None
    assert det.progress(float("nan")) is None

    # Advance forward then step backward -> resets safely, does not crash or fire early.
    det.update(mk_reading(mk_hand(3)), 10.0)
    det.update(mk_reading(mk_hand(3)), 10.3)
    assert det.update(mk_reading(mk_hand(3)), 9.5) is None
    assert det.progress(10.4) is None


# --- 4. Typing grace, pause, PC locked & disabled guards ---


def test_typing_blocks_new_holds_and_cancels_in_progress_hold():
    det = AirMacroDetector(AirMacroSettings(hold_seconds=1.0, typing_grace_seconds=2.0))
    three = mk_reading(mk_hand(3))

    # Actively typing (input_age=0.5 < 2.0): never fires.
    assert run_steps(det, [three] * 20, start=0.0, step=0.1, input_age=0.5) == []

    # Hold for 0.8s without typing, then user presses a key -> cancels immediately!
    for i in range(9):
        assert det.update(three, round(3.0 + i * 0.1, 3), input_age=5.0) is None
    assert det.progress(3.8) is not None
    assert det.update(three, 3.9, input_age=0.1) is None
    assert det.progress(3.9) is None

    # After typing stops (input_age >= 2.0), a fresh full hold succeeds.
    got = run_steps(det, [three] * 12, start=5.0, step=0.1, input_age=2.1)
    assert len(got) == 1 and got[0][1].action == "mic_mute"

    # Explicit typing=True also suppresses; typing_grace_seconds=0 disables input_age check.
    assert run_steps(det, [three] * 15, start=10.0, step=0.1, typing=True) == []
    det_no_guard = AirMacroDetector(AirMacroSettings(hold_seconds=0.5, typing_grace_seconds=0.0))
    got2 = run_steps(det_no_guard, [three] * 7, start=0.0, step=0.1, input_age=0.1)
    assert len(got2) == 1


def test_paused_pc_locked_and_disabled_suppress_macros():
    three = mk_reading(mk_hand(3))
    for kwargs in (dict(paused=True), dict(pc_locked=True)):
        det = AirMacroDetector(AirMacroSettings(hold_seconds=0.5))
        # Start holding, then pause/lock -> immediately clears progress and never fires.
        det.update(three, 0.0)
        det.update(three, 0.3)
        assert det.progress(0.3) is not None
        assert det.update(three, 0.4, **kwargs) is None
        assert det.progress(0.4) is None
        assert run_steps(det, [three] * 10, start=0.5, step=0.1, **kwargs) == []

    det_off = AirMacroDetector(AirMacroSettings(enabled=False, hold_seconds=0.5))
    assert run_steps(det_off, [three] * 10, start=0.0, step=0.1) == []
    assert det_off.progress(0.5) is None


# --- 5. Non-conflict with built-in gestures & shared cooldown ---


def test_builtin_hand_signs_never_conflict_and_gesture_fire_sets_cooldown():
    # Default config leaves 0, 1, 2, 5 unmapped.
    det = AirMacroDetector(AirMacroSettings(hold_seconds=0.5))
    for count, sign in ((0, "fist"), (1, "point"), (1, "thumbs_up"), (2, "victory"), (5, "palm")):
        r = mk_reading(mk_hand(count, sign=sign, score=0.9))
        assert run_steps(det, [r] * 10, start=0.0, step=0.1) == []
        det.reset()

    # Even if 2 fingers IS explicitly mapped, confident "victory" sign is blocked by default!
    det_map2 = AirMacroDetector(AirMacroSettings(hold_seconds=0.5, two_fingers="volume_up"))
    assert run_steps(
        det_map2, [mk_reading(mk_hand(2, sign="victory", score=0.85))] * 10, start=0.0, step=0.1,
    ) == []
    # Low-confidence sign (< min_sign_score=0.6) does NOT block the mapped finger count.
    got_low = run_steps(
        det_map2, [mk_reading(mk_hand(2, sign="victory", score=0.3))] * 7, start=2.0, step=0.1,
    )
    assert len(got_low) == 1 and got_low[0][1].action == "volume_up"

    # When "victory" is excluded from blocked_signs (e.g. [gestures] victory = false), 2f fires.
    det_unblocked = AirMacroDetector(
        AirMacroSettings(hold_seconds=0.5, two_fingers="volume_up"),
        blocked_signs=("thumbs_up", "palm", "point"),
    )
    got_ok = run_steps(
        det_unblocked, [mk_reading(mk_hand(2, sign="victory", score=0.9))] * 7, start=0.0, step=0.1,
    )
    assert len(got_ok) == 1 and got_ok[0][1].action == "volume_up"

    # gesture_in_progress or wave_active cancels holds immediately.
    det3 = AirMacroDetector(AirMacroSettings(hold_seconds=0.5))
    det3.update(mk_reading(mk_hand(3)), 0.0)
    det3.update(mk_reading(mk_hand(3)), 0.3)
    assert det3.update(mk_reading(mk_hand(3)), 0.4, gesture_in_progress=True) is None
    assert det3.progress(0.4) is None
    det3.update(mk_reading(mk_hand(3)), 1.0)
    assert det3.update(mk_reading(mk_hand(3)), 1.2, wave_active=True) is None
    assert det3.progress(1.2) is None

    # gesture_fired enters shared refractory cooldown (3.0s).
    det4 = AirMacroDetector(AirMacroSettings(hold_seconds=0.5, cooldown_seconds=3.0))
    assert det4.update(mk_reading(mk_hand(3)), 1.0, gesture_fired=True) is None
    assert det4.cooling_down(2.5)
    got_after = run_steps(det4, [mk_reading(mk_hand(3))] * 40, start=1.1, step=0.1)
    assert len(got_after) == 1
    assert math.isclose(got_after[0][0], 4.5, abs_tol=1e-3)  # cooldown ends at 4.0 + 0.5 hold


# --- 6. Practice mode first, allowlist & live dispatcher ---


def test_dispatcher_enforces_both_practice_flags_and_allowlist(tmp_path):
    trig = MacroTrigger(fingers=3, action="mic_mute", held_seconds=1.22, at=5.0, practice=False)

    # Global practice=True OR section practice=True -> strictly practice mode, handler NEVER called.
    for global_p, section_p in ((True, True), (True, False), (False, True)):
        called = []
        ev_path = tmp_path / f"ev_{global_p}_{section_p}.jsonl"
        ev = EventLog(str(ev_path))
        disp = AirMacroDispatcher(
            AirMacroSettings(practice_mode=section_p),
            global_practice_mode=global_p,
            handler=lambda a: called.append(a),
        )
        res = disp.dispatch(trig, events=ev)
        assert res.status == "would_macro" and res.transport == "practice"
        assert res.trigger.practice is True
        assert called == []
        logged = [json.loads(line) for line in ev_path.read_text().splitlines()]
        assert len(logged) == 1
        assert logged[0]["event"] == "would_macro"
        assert logged[0]["fingers"] == 3
        assert logged[0]["action"] == "mic_mute"
        assert logged[0]["held_seconds"] == 1.22
        assert action_caption(res) == "TEST: MIC MUTE"

    # Defense-in-depth: dispatcher refuses unallowlisted or blank actions.
    live_disp = AirMacroDispatcher(AirMacroSettings(practice_mode=False), global_practice_mode=False)
    for bad_action in ("", "rm -rf /", "ctrl+alt+del", "MIC_MUTE"):
        with pytest.raises(ValueError, match="allowlist"):
            live_disp.dispatch(MacroTrigger(3, bad_action, 1.2, 1.0, False))


def test_dispatcher_live_handler_fallback_no_sink_and_failure(tmp_path):
    trig = MacroTrigger(fingers=3, action="mic_mute", held_seconds=1.25, at=10.0, practice=False)

    # 1. Custom handler succeeds -> status "macro".
    seen = []
    ev1 = EventLog(str(tmp_path / "live.jsonl"))
    d1 = AirMacroDispatcher(
        AirMacroSettings(practice_mode=False),
        global_practice_mode=False,
        handler=lambda a: seen.append(a) or True,
    )
    r1 = d1.dispatch(trig, events=ev1)
    assert r1.status == "macro" and r1.transport == "handler"
    assert seen == ["mic_mute"]
    assert action_caption(r1) == "MIC MUTE"

    # 2. Custom handler declines (returns False), fallback handles -> status "macro".
    d2 = AirMacroDispatcher(
        AirMacroSettings(practice_mode=False),
        global_practice_mode=False,
        handler=lambda _a: False,
        fallback_handler=lambda _a: "helper",
    )
    r2 = d2.dispatch(trig)
    assert r2.status == "macro" and r2.transport == "helper"

    # 3. No live transport configured -> gracefully logs macro_no_sink.
    ev3_path = tmp_path / "nosink.jsonl"
    d3 = AirMacroDispatcher(AirMacroSettings(practice_mode=False), global_practice_mode=False)
    r3 = d3.dispatch(trig, events=EventLog(str(ev3_path)))
    assert r3.status == "macro_no_sink" and r3.transport == "none"
    assert action_caption(r3) == "MACRO NO SINK"
    entry = json.loads(ev3_path.read_text().splitlines()[0])
    assert entry["event"] == "macro_no_sink" and entry["action"] == "mic_mute"

    # 4. Handler raises -> caught cleanly, logs macro_failed, never crashes.
    ev4_path = tmp_path / "fail.jsonl"

    def boom(_a):
        raise OSError("cable unplugged")

    d4 = AirMacroDispatcher(
        AirMacroSettings(practice_mode=False), global_practice_mode=False, handler=boom,
    )
    r4 = d4.dispatch(trig, events=EventLog(str(ev4_path)))
    assert r4.status == "macro_failed" and "cable unplugged" in r4.error
    assert action_caption(r4) == "MACRO FAILED"
    entry4 = json.loads(ev4_path.read_text().splitlines()[0])
    assert entry4["event"] == "macro_failed" and "cable unplugged" in entry4["error"]


# --- 7. Full DeskPresence (app.py) integration ---


class FakeReadingHands:
    """Fake hand tracker implementing PR #29's reading() interface."""

    def __init__(self):
        self.current: list[Hand] | None = []
        self.running = True
        self.starts = 1
        self.why_not = ""
        self.stopped = False

    def show(self, image, now=None, person=None):
        pass

    def reading(self, now=None) -> HandReading | None:
        if self.current is None:
            return None
        return HandReading(
            hands=tuple(self.current),
            fingers=tuple(h.fingers for h in self.current),
            fps=10.0,
        )

    def hands(self, now=None):
        return self.current

    def stop(self):
        self.stopped = True


def make_buddy(tmp_path, *, practice_mode=True, air_macros_cfg=None, macro_handler=None, gestures_cfg=None):
    settings = config.Settings(
        practice_mode=practice_mode,
        event_log=str(tmp_path / "events.jsonl"),
    )
    if air_macros_cfg is not None:
        settings.air_macros = air_macros_cfg
    if gestures_cfg is not None:
        settings.gestures = gestures_cfg
    helper = FakeHelper()
    helper.pc_locked = False
    kb = PracticeKeyboard()
    tracker = FakeReadingHands()
    now = [100.0]
    app = DeskPresence(
        settings, kb, helper, EventLog(settings.event_log),
        clock=lambda: now[0], hands=tracker, macro_handler=macro_handler,
    )
    for f in frames([body()], 0.0, 1.0):
        app.handle(f)
    return app, helper, kb, tracker, now


def test_app_practice_mode_logs_would_macro_and_never_sends_or_touches_typed_at(tmp_path):
    called = []
    app, helper, kb, tracker, _ = make_buddy(
        tmp_path, practice_mode=True, macro_handler=lambda a: called.append(a),
    )
    tracker.current = [mk_hand(3, y=0.35)]
    for f in frames([no_wrists()], 1.0, 1.5):
        app.handle(f)
    ev = [e for e in events(tmp_path) if e["event"] == "would_macro"]
    assert len(ev) == 1
    assert ev[0]["fingers"] == 3 and ev[0]["action"] == "mic_mute"
    assert ev[0]["held_seconds"] >= 1.2
    assert called == []
    assert sent(helper) == []
    assert kb.would_have_pressed == []
    assert app.typed_at == float("-inf")
    assert app._display_action[0] == "TEST: MIC MUTE"


def test_app_live_mode_dispatches_handler_helper_fallback_and_no_sink(tmp_path):
    # A. Injected handler runs when BOTH global & air_macros practice_mode are False.
    dispatched = []
    app, helper, kb, tracker, now = make_buddy(
        tmp_path,
        practice_mode=False,
        air_macros_cfg=AirMacroSettings(practice_mode=False, hold_seconds=1.2),
        macro_handler=lambda a: dispatched.append(a) or True,
    )
    tracker.current = [mk_hand(4, y=0.35)]
    for f in frames([no_wrists()], 1.0, 1.5):
        app.handle(f)
    assert dispatched == ["media_next"]
    ev = [e for e in events(tmp_path) if e["event"] == "macro"]
    assert len(ev) == 1 and ev[0]["action"] == "media_next" and ev[0]["transport"] == "handler"
    assert app.typed_at == now[0]
    assert app._display_action[0] == "NEXT TRACK"
    assert kb.would_have_pressed == []

    # B. No injected handler for mic_mute -> gracefully logs macro_no_sink.
    sub_b = tmp_path / "nosink"
    sub_b.mkdir()
    app_b, helper_b, kb_b, tracker_b, _ = make_buddy(
        sub_b,
        practice_mode=False,
        air_macros_cfg=AirMacroSettings(practice_mode=False, hold_seconds=1.2),
    )
    tracker_b.current = [mk_hand(3, y=0.35)]
    for f in frames([no_wrists()], 1.0, 1.5):
        app_b.handle(f)
    ev_b = [e for e in events(sub_b) if e["event"] == "macro_no_sink"]
    assert len(ev_b) == 1 and ev_b[0]["action"] == "mic_mute"
    assert sent(helper_b) == [] and kb_b.would_have_pressed == []

    # C. No injected handler for media_play_pause with connected helper -> uses protocol.MEDIA_PLAY_PAUSE!
    sub_c = tmp_path / "helper_fb"
    sub_c.mkdir()
    app_c, helper_c, _, tracker_c, _ = make_buddy(
        sub_c,
        practice_mode=False,
        air_macros_cfg=AirMacroSettings(practice_mode=False, hold_seconds=1.2, three_fingers="media_play_pause"),
    )
    tracker_c.current = [mk_hand(3, y=0.35)]
    for f in frames([no_wrists()], 1.0, 1.5):
        app_c.handle(f)
    assert sent(helper_c) == [protocol.MEDIA_PLAY_PAUSE]
    ev_c = [e for e in events(sub_c) if e["event"] == "macro"]
    assert len(ev_c) == 1 and ev_c[0]["transport"] == "helper"


def test_app_guards_typing_pause_locked_dark_and_shared_gesture_cooldown(tmp_path):
    # Typing suppresses macro in app.
    app, helper, _, tracker, _ = make_buddy(tmp_path)
    helper.input_age = 0.5
    tracker.current = [mk_hand(3, y=0.35)]
    for f in frames([no_wrists()], 1.0, 2.0):
        app.handle(f)
    assert [e for e in events(tmp_path) if e["event"] == "would_macro"] == []

    # Paused suppresses macro.
    helper.input_age = None
    app.toggle_pause()
    for f in frames([no_wrists()], 3.0, 2.0):
        app.handle(f)
    assert [e for e in events(tmp_path) if e["event"] == "would_macro"] == []
    app.toggle_pause()

    # PC locked suppresses macro.
    helper.pc_locked = True
    for f in frames([no_wrists()], 5.0, 2.0):
        app.handle(f)
    assert [e for e in events(tmp_path) if e["event"] == "would_macro"] == []
    helper.pc_locked = False

    # Too dark suppresses macro.
    for f in frames([no_wrists()], 7.0, 2.0):
        f.lux = 0.5
        app.handle(f)
    assert [e for e in events(tmp_path) if e["event"] == "would_macro"] == []

    # Built-in victory gesture (2f) fires cleanly AND blocks an immediate 3f macro during 3s cooldown!
    tracker.current = [mk_hand(2, y=0.35, sign="victory", score=0.9)]
    for f in frames([no_wrists()], 10.0, 1.3):
        app.handle(f)
    assert protocol.MEDIA_PLAY_PAUSE in sent(helper)
    # Immediately switch to 3f for 2.0s (still within 3.0s cooldown from ~11.0s -> 14.0s).
    tracker.current = [mk_hand(3, y=0.35)]
    for f in frames([no_wrists()], 11.4, 2.0):
        app.handle(f)
    assert [e for e in events(tmp_path) if e["event"] == "would_macro"] == []

    # After cooldown expires (14.0s+), 3f fires cleanly AND puts gestures into cooldown too!
    for f in frames([no_wrists()], 14.2, 1.5):
        app.handle(f)
    ev = [e for e in events(tmp_path) if e["event"] == "would_macro"]
    assert len(ev) == 1 and ev[0]["action"] == "mic_mute"
    assert app.gestures.quiet_until >= 15.4 + 3.0 - 0.2


# --- 8. Config backward compatibility, example config & strict validation ---


def test_config_backward_compat_example_and_strict_validation(tmp_path):
    # Older config without [air_macros] loads cleanly with safe practice defaults.
    old = tmp_path / "old.toml"
    old.write_text("practice_mode = false\n[gestures]\nhand_tracking = true\n")
    loaded = config.load(old)
    assert loaded.air_macros.enabled is True
    assert loaded.air_macros.practice_mode is True  # safe practice default!
    assert loaded.air_macros.hold_seconds == 1.2
    assert loaded.air_macros.cooldown_seconds == 3.0
    assert loaded.air_macros.three_fingers == "mic_mute"
    assert loaded.air_macros.four_fingers == "media_next"
    assert loaded.air_macros.one_finger == ""
    assert loaded.air_macros.two_fingers == ""
    assert loaded.air_macros.five_fingers == ""

    # Example config loads cleanly and matches defaults.
    example = config.load(Path(__file__).resolve().parents[1] / "config.example.toml")
    assert example.air_macros == AirMacroSettings()

    # Every allowlisted action is accepted in TOML.
    cfg = tmp_path / "good.toml"
    for action in ALLOWED_ACTIONS:
        cfg.write_text(f'[air_macros]\nthree_fingers = "{action}"\n')
        assert config.load(cfg).air_macros.three_fingers == action

    # Reject bool, nan, inf, out-of-range, unknown keys, and unallowlisted actions in TOML.
    bad_tomls = (
        "[air_macros]\nenabled = 1\n",
        "[air_macros]\npractice_mode = 'no'\n",
        "[air_macros]\nhold_seconds = true\n",
        "[air_macros]\nhold_seconds = nan\n",
        "[air_macros]\nhold_seconds = inf\n",
        "[air_macros]\nhold_seconds = 0.05\n",
        "[air_macros]\nhold_seconds = 20.0\n",
        "[air_macros]\ncooldown_seconds = false\n",
        "[air_macros]\ncooldown_seconds = -0.1\n",
        "[air_macros]\ncooldown_seconds = 90.0\n",
        "[air_macros]\ncooldown_seconds = nan\n",
        "[air_macros]\ngrace_seconds = true\n",
        "[air_macros]\ngrace_seconds = -0.1\n",
        "[air_macros]\ngrace_seconds = 3.0\n",
        "[air_macros]\ngrace_seconds = inf\n",
        "[air_macros]\nmin_hand_y_above_desk = true\n",
        "[air_macros]\nmin_hand_y_above_desk = -0.1\n",
        "[air_macros]\nmin_hand_y_above_desk = 1.2\n",
        "[air_macros]\nmin_hand_y_above_desk = nan\n",
        "[air_macros]\ntyping_grace_seconds = true\n",
        "[air_macros]\ntyping_grace_seconds = -1.0\n",
        "[air_macros]\ntyping_grace_seconds = 120.0\n",
        "[air_macros]\ntyping_grace_seconds = inf\n",
        "[air_macros]\nthree_fingers = 'ctrl+alt+del'\n",
        "[air_macros]\nfour_fingers = 'MIC_MUTE'\n",
        "[air_macros]\none_finger = 'lock'\n",
        "[air_macros]\ntwo_fingers = 'exec:ls'\n",
        "[air_macros]\nfive_fingers = 123\n",
        "[air_macros]\nunknown_key = true\n",
    )
    bad_file = tmp_path / "bad.toml"
    for text in bad_tomls:
        bad_file.write_text(text)
        with pytest.raises(ValueError):
            config.load(bad_file)

    # Direct Python construction also validates strictly (bool, nan, inf, range, allowlist).
    for kw in (
        dict(enabled=1),
        dict(practice_mode="false"),
        dict(hold_seconds=True),
        dict(hold_seconds=float("nan")),
        dict(hold_seconds=0.01),
        dict(cooldown_seconds=float("inf")),
        dict(cooldown_seconds=-1.0),
        dict(grace_seconds=-0.5),
        dict(min_hand_y_above_desk=1.5),
        dict(typing_grace_seconds=False),
        dict(three_fingers="arbitrary_key"),
    ):
        with pytest.raises(ValueError):
            AirMacroDetector(AirMacroSettings(**kw))  # type: ignore[arg-type]


# --- 9. CLI formatters & macro-test subcommand without hardware ---


def test_formatters_and_macro_test_cli_without_hardware(tmp_path, capsys):
    # format_hands_status stays backward compatible AND prints macro progress/fire when given.
    r = mk_reading(mk_hand(3, y=0.35), fps=11.5)
    prog = MacroProgress(fingers=3, action="mic_mute", progress=0.5, held_seconds=0.6, hold_seconds=1.2)
    trig = MacroTrigger(fingers=3, action="mic_mute", held_seconds=1.2, at=1.2, practice=True)
    assert "macro=" not in format_hands_status(r)
    assert "macro=3f:mic_mute(50%)" in format_hands_status(r, macro_progress=prog)
    assert "WOULD_MACRO=3f:mic_mute" in format_hands_status(r, macro_fired=trig)

    # format_macro_status covers warm-up, idle, hold bar, and WOULD_MACRO.
    assert "warming up" in format_macro_status(None)
    assert "idle" in format_macro_status(mk_reading())
    line_hold = format_macro_status(r, prog)
    assert "3f@y=0.35" in line_hold and "3f->mic_mute" in line_hold and "50%" in line_hold
    line_fire = format_macro_status(r, None, trig)
    assert "WOULD_MACRO 3f -> mic_mute" in line_fire

    # End-to-end macro_test CLI using a tiny fake hand worker (zero camera / MediaPipe).
    worker = tmp_path / "three_finger_worker.py"
    worker.write_text(textwrap.dedent("""
        import sys
        from desk_presence.hands import Hand, encode_hands, read_frame
        print('{"ready": true}', flush=True)
        while True:
            got = read_frame(sys.stdin.buffer)
            if got is None:
                break
            _image, millis = got
            print(encode_hands(millis, [
                Hand(0.7, 0.35, 0.7, 0.42, 0.1, None, 0.0, fingers=3, box=(0.62, 0.25, 0.78, 0.45))
            ]), flush=True)
    """))
    settings = config.Settings()
    settings.air_macros.hold_seconds = 0.4
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    created: list[HandTracker] = []
    orig_build = hands.build

    def ready_build(_g, min_pose_score=0.3):
        t = HandTracker(
            [sys.executable, str(worker)], fps=50.0, min_pose_score=min_pose_score,
            pose_gate=False, roi_enabled=False, smooth_window=1,
        )
        t.start()
        assert t._ready.wait(timeout=10)
        created.append(t)
        return t

    class FakeCamera:
        def frames(self, wants_images=lambda: True):
            for step in range(6):
                yield Frame(round(step * 0.15, 2), [no_wrists()], 100.0, image=img)
                if step == 0:
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        rd = created[0].reading()
                        if rd is not None and rd.frames_processed >= 1:
                            break
                        time.sleep(0.01)

    hands.build = ready_build
    try:
        macro_test(settings, FakeCamera())
    finally:
        hands.build = orig_build
    assert created and not created[0].running
    out = capsys.readouterr().out
    assert "3f=mic_mute" in out
    assert "WOULD_MACRO 3f -> mic_mute" in out


# --- 10. Privacy, pure-stdlib & Python 3.11 AST hygiene ---


def test_hold_caption_covers_all_actions_and_truncates_prefix_over_20_chars():
    for action, label in air_macros.ACTION_LABELS.items():
        prog = MacroProgress(fingers=3, action=action, progress=0.5, held_seconds=0.6, hold_seconds=1.2)
        cap = hold_caption(prog)
        assert cap == cap.upper()
        assert cap == f"HOLD 3F: {label}"
        assert len(cap) <= 20

    # Unknown action falls back to MACRO.
    unknown = MacroProgress(fingers=4, action="unknown", progress=0.25, held_seconds=0.3, hold_seconds=1.2)
    assert hold_caption(unknown) == "HOLD 4F: MACRO"

    # Over-20-char caption drops "HOLD " prefix to fit 128px OLED cleanly.
    long_prog = MacroProgress(fingers=100000, action="media_play_pause", progress=0.5, held_seconds=0.6, hold_seconds=1.2)
    assert hold_caption(long_prog) == "100000F: PLAY/PAUSE"


def test_person_shoulder_y_gates_low_hands_and_handles_invalid_values():
    det = AirMacroDetector(AirMacroSettings(hold_seconds=0.5, min_hand_y_above_desk=0.20))

    # Shoulder at y=0.50 -> hands allowed up to y=0.58; y=0.65 (still above desk min_hand_y=0.80) is blocked.
    low_resting = mk_reading(mk_hand(3, y=0.65))
    assert run_steps(det, [low_resting] * 10, start=0.0, step=0.1, person_shoulder_y=0.50) == []
    det.reset()

    # Hand right at the IEEE-754 boundary (0.60 + 0.08) and clearly raised (0.35) are both allowed.
    at_boundary = mk_reading(mk_hand(3, y=0.68))
    got_edge = run_steps(det, [at_boundary] * 7, start=2.0, step=0.1, person_shoulder_y=0.60)
    assert len(got_edge) == 1 and got_edge[0][1].action == "mic_mute"
    det.reset()

    raised = mk_reading(mk_hand(3, y=0.35))
    got_up = run_steps(det, [raised] * 7, start=6.0, step=0.1, person_shoulder_y=0.50)
    assert len(got_up) == 1 and got_up[0][1].action == "mic_mute"
    det.reset()

    # Shoulder near bottom clamps max_hand_y at 1.0 (never drops hands below 1.0 because of shoulder math).
    near_bottom = mk_reading(mk_hand(3, y=0.80))
    got_bottom = run_steps(det, [near_bottom] * 7, start=10.0, step=0.1, person_shoulder_y=0.96)
    assert len(got_bottom) == 1
    det.reset()

    # None, NaN, inf, -inf, out-of-range, and bool are ignored safely (no filtering or crash).
    for bad_sy in (None, float("nan"), float("inf"), float("-inf"), 0.0, -0.5, 1.2, True):
        det_b = AirMacroDetector(AirMacroSettings(hold_seconds=0.5, min_hand_y_above_desk=0.20))
        got = run_steps(det_b, [mk_reading(mk_hand(3, y=0.65))] * 7, start=0.0, step=0.1, person_shoulder_y=bad_sy)  # type: ignore[arg-type]
        assert len(got) == 1 and got[0][1].action == "mic_mute"


def test_air_macros_module_is_pure_stdlib_offline_and_py311_compatible():
    src_path = Path(__file__).resolve().parents[1] / "desk_presence" / "air_macros.py"
    source = src_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(src_path), feature_version=(3, 11))

    forbidden_imports = {"urllib", "http", "socket", "requests", "subprocess", "numpy", "cv2", "mediapipe"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden_imports
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in forbidden_imports
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {"open", "eval", "exec"}
