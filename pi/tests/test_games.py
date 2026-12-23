"""Rock, paper, scissors: starting with a raised fist, reading throws, scoring, and
keeping throws from firing other gestures."""

import random
from types import SimpleNamespace

from desk_presence import config, protocol
from desk_presence.app import DeskPresence
from desk_presence.events import EventLog
from desk_presence.eyes import EyeAnimator, choose, draw_shape, SHAPES
from desk_presence.games import (COUNT_WORDS, READ_UNTIL, RESULT_SECONDS, WORD_SECONDS, GameView,
                                 RockPaperScissors, throw_of, winner)
from desk_presence.hands import Hand
from desk_presence.keyboard import PracticeKeyboard
from test_gestures import SHOULDER_Y, body, events, frames, sent
from test_hands import FakeHands
from test_parts import FakeHelper

SHOOT = WORD_SECONDS * len(COUNT_WORDS)
ROUND = SHOOT + READ_UNTIL + RESULT_SECONDS


def hand(sign=None, y=SHOULDER_Y - 0.1, score=0.9, fingers=None):
    return Hand(x=0.6, y=y, wrist_x=0.6, wrist_y=y + 0.05, size=0.05, sign=sign, score=score, fingers=fingers)


class Fixed(random.Random):
    """Buddy's picks, in order."""

    def __init__(self, picks):
        super().__init__(0)
        self.picks = list(picks)

    def choice(self, seq):
        return self.picks.pop(0)


def game(picks=("rock",) * 9, **settings):
    s = config.GameSettings(**settings)
    return RockPaperScissors(s, 0.3, 0.6, rng=Fixed(picks))


def run(g, hands_at, start, seconds, step=0.1, person=None):
    """Feed the game; hands_at(t) gives the hands each step. Returns (t, moment) list."""
    person = person or body()
    out, t = [], start
    while t < start + seconds - 1e-9:
        out += [(round(t, 2), m) for m in g.update(person, hands_at(t), round(t, 3))]
        t += step
    return out


def start(g, at=0.0):
    moments = run(g, lambda t: [hand("fist")], at, 1.7)
    assert [m for _, m in moments] == ["start"]
    return round(moments[0][0], 2)


def test_signs_and_finger_counts_make_throws():
    assert throw_of(hand("fist"), 0.6) == "rock"
    assert throw_of(hand("palm"), 0.6) == "paper"
    assert throw_of(hand("victory"), 0.6) == "scissors"
    assert throw_of(hand("victory", score=0.3), 0.6) is None
    assert throw_of(hand(None, fingers=2), 0.6) == "scissors"
    assert throw_of(hand(None, fingers=0), 0.6) == "rock"
    assert throw_of(hand("thumbs_up"), 0.6) is None
    assert [winner(a, b) for a, b in (("rock", "scissors"), ("rock", "paper"), ("paper", "paper"))] == [
        "you", "buddy", "draw"]


def test_a_raised_fist_held_starts_a_game():
    g = game()
    assert run(g, lambda t: [hand("fist", y=SHOULDER_Y + 0.1)], 0, 3) == []  # resting on the desk
    assert run(g, lambda t: [hand("fist")] if t < 0.8 else [], 3, 3) == []  # let go too soon
    assert g.holding(6.0) is None
    t0 = start(g, 10.0)
    assert t0 >= 11.5 and g.active


def test_a_round_reads_the_throw_after_shoot_not_the_pumping_fist():
    g = game(picks=["rock"])
    t0 = start(g)
    # Fist pumped through the count, then paper on SHOOT.
    moments = run(g, lambda t: [hand("fist")] if t < t0 + SHOOT + 0.3 else [hand("palm")], t0 + 0.1, ROUND - 0.2)
    assert ("round" in [m for _, m in moments])
    assert g.last_round == ("paper", "rock", "you")
    assert (g.you_score, g.buddy_score) == (1, 0)
    assert g.view(t0 + SHOOT + READ_UNTIL + 0.5).caption == "YOU WIN! 1-0"


def test_buddy_picks_before_it_looks():
    g = game(picks=["scissors"])
    t0 = start(g)
    run(g, lambda t: [], t0 + 0.1, SHOOT + 0.05)
    assert g.buddy_throw == "scissors" and g.samples == []


def test_first_to_three_wins_then_stops():
    g = game(picks=["scissors"] * 5)
    t0 = start(g)
    moments = run(g, lambda t: [hand("fist")], t0 + 0.1, 3 * ROUND + 1)
    assert [m for _, m in moments].count("round") == 3 and "over" in [m for _, m in moments]
    assert (g.you_score, g.buddy_score) == (3, 0)
    later = t0 + 3 * ROUND + 1
    assert g.view(later).phase == "over" and g.view(later).caption == "YOU WIN 3-0!"
    run(g, lambda t: [hand("fist")], later, 5)
    assert not g.active


def test_no_hand_twice_ends_the_game():
    g = game()
    t0 = start(g)
    moments = run(g, lambda t: [], t0 + 0.1, 2 * ROUND)
    assert [m for _, m in moments] == ["round", "round", "over"]
    assert g.view(t0 + 2 * ROUND).caption == "NO HAND? BYE!"


def test_leaving_ends_the_game():
    g = game()
    t0 = start(g)
    assert g.update(None, [], t0 + 0.5, present=False) == ["over"]
    assert not g.active


def test_switched_off():
    g = game(enabled=False)
    assert run(g, lambda t: [hand("fist")], 0, 3) == []


# With the rest of Buddy.

def buddy(tmp_path, picks=("rock",) * 9):
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    helper = FakeHelper()
    helper.pc_locked = False
    kb = PracticeKeyboard()
    tracker = FakeHands()
    app = DeskPresence(settings, kb, helper, EventLog(settings.event_log), clock=lambda: 0, hands=tracker,
                       display=SimpleNamespace(publish=lambda snapshot: None))
    app.game.rng = Fixed(picks)
    for f in frames([body()], 0, 1.0):
        app.handle(f)
    return app, helper, kb, tracker


def play(app, tracker, sign_at, start, seconds):
    t = start
    for f in frames([body()], start, seconds):
        tracker.now = sign_at(f.time)
        app.handle(f)


def test_a_game_with_buddy_never_pauses_plays_music_or_locks(tmp_path):
    app, helper, kb, tracker = buddy(tmp_path, picks=["rock", "paper", "scissors", "rock"])
    play(app, tracker, lambda t: [hand("fist")], 1.0, 1.8)
    assert app.game.active
    assert app._display_snapshot.game is not None
    # Round 1: paper beats rock. Round 2: point and peace signs are mixed in: no lock.
    r1 = app.game.round_start
    play(app, tracker, lambda t: [hand("palm")] if t > r1 + SHOOT else [hand("fist")], 2.8, ROUND)
    play(app, tracker, lambda t: [hand("victory")], 2.8 + ROUND, ROUND)
    play(app, tracker, lambda t: [hand("point", y=SHOULDER_Y - 0.2)], 2.8 + 2 * ROUND, 3.0)
    assert kb.would_have_pressed == []
    assert app.pause.until is None
    assert protocol.MEDIA_PLAY_PAUSE not in sent(helper)
    assert sent(helper)[:2] == [protocol.GAME_YOU_WIN, protocol.GAME_YOU_WIN]
    rounds = [e for e in events(tmp_path) if e["event"] == "game" and e["stage"] == "round"]
    assert [(e["you"], e["buddy"], e["outcome"]) for e in rounds][:2] == [
        ("paper", "rock", "you"), ("scissors", "paper", "you")]


def test_holding_a_fist_shows_a_bar_and_gestures_work_again_after(tmp_path):
    app, helper, kb, tracker = buddy(tmp_path)
    play(app, tracker, lambda t: [hand("fist")], 1.0, 0.8)
    assert app._display_snapshot.holding == "game"
    assert choose(app._display_snapshot, 1.8).caption == "HOLD TO PLAY"
    play(app, tracker, lambda t: [hand("fist")], 1.8, 1.0)
    assert app.game.active
    app.game.stop(3.0)
    play(app, tracker, lambda t: [], 3.0, 2.0)
    play(app, tracker, lambda t: [hand("thumbs_up")], 5.0, 1.5)
    assert app._display_action[0] == "THUMBS UP"


def test_no_game_while_paused_or_locked(tmp_path):
    app, helper, kb, tracker = buddy(tmp_path)
    app.toggle_pause()
    play(app, tracker, lambda t: [hand("fist")], 1.0, 3.0)
    assert not app.game.active
    app.toggle_pause()
    helper.pc_locked = True
    play(app, tracker, lambda t: [hand("fist")], 4.0, 3.0)
    assert not app.game.active


# The screen.

def test_every_game_screen_draws():
    views = [GameView("count", "ROCK...", beat=0), GameView("shoot", "SHOOT!", "paper"),
             GameView("result", "YOU WIN! 1-0", "rock", "paper", "you", 1, 0),
             GameView("result", "I WIN! 1-0", "paper", "rock", "buddy", 0, 1),
             GameView("result", "DRAW!", "rock", "rock", "draw"),
             GameView("result", "I DIDN'T SEE", "rock", None, "none"),
             GameView("over", "I WIN 3-2!", "rock", "scissors", "buddy", 2, 3)]
    base = SimpleNamespace(face_result="", face="FACE OFF", action="", action_until=0, pause_until=None,
                           look_x=0.5, pc_status="UNLOCKED", holding="", game=None)
    for v in views:
        look = choose(SimpleNamespace(**{**base.__dict__, "game": v}), 1.0)
        assert look.game is v and look.caption == v.caption
        image = draw_shape(look, SHAPES[look.mood], look.x, look.y, now=0.3)
        assert image.size == (128, 64)
        # Buddy's throw sits at the right edge once it has picked.
        if v.buddy:
            assert image.crop((100, 10, 128, 40)).getbbox() is not None


def test_view_beat_progress_tracks_round_start():
    g = game(picks=["rock"])
    t0 = start(g, at=0.37)  # non-aligned start time
    assert g.view(t0).beat == 0
    assert g.view(t0).beat_progress == 0.0
    assert abs(g.view(t0 + WORD_SECONDS * 0.5).beat_progress - 0.5) < 1e-6
    v1 = g.view(t0 + WORD_SECONDS * 1.25)
    assert v1.beat == 1 and abs(v1.beat_progress - 0.25) < 1e-6
    v2 = g.view(t0 + WORD_SECONDS * 2.75)
    assert v2.beat == 2 and abs(v2.beat_progress - 0.75) < 1e-6


def test_game_uses_raw_hands_while_active_and_smoothed_to_start(tmp_path):
    class SplitHands(FakeHands):
        def __init__(self):
            super().__init__()
            self.raw_now = []
            self.raw_calls = 0

        def hands_raw(self, now=None):
            self.raw_calls += 1
            return self.raw_now

    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    helper = FakeHelper()
    helper.pc_locked = False
    tracker = SplitHands()
    app = DeskPresence(settings, PracticeKeyboard(), helper, EventLog(settings.event_log),
                       clock=lambda: 0, hands=tracker,
                       display=SimpleNamespace(publish=lambda snapshot: None))
    app.game.rng = Fixed(["rock"])
    for f in frames([body()], 0, 1.0):
        app.handle(f)

    # While inactive, raw hands alone must not start a game.
    tracker.now = []
    tracker.raw_now = [hand("fist")]
    for f in frames([body()], 1.0, 2.0):
        app.handle(f)
    assert not app.game.active
    assert tracker.raw_calls == 0

    # Smoothed fist starts the game.
    tracker.now = [hand("fist")]
    tracker.raw_now = [hand("fist")]
    for f in frames([body()], 3.0, 1.8):
        app.handle(f)
    assert app.game.active

    # During play, raw "palm" beats rock even if smoothed hands() still lags on "fist".
    r1 = app.game.round_start
    tracker.now = [hand("fist")]
    for f in frames([body()], 4.8, ROUND):
        tracker.raw_now = [hand("palm")] if f.time > r1 + SHOOT else [hand("fist")]
        app.handle(f)
    assert tracker.raw_calls > 0
    assert app.game.last_round == ("paper", "rock", "you")


def test_game_skips_expressions_and_objects_while_active(tmp_path):
    import numpy as np
    from desk_presence.pose import Frame

    class FakeExpressions:
        def __init__(self):
            self.shown = 0
            self.starts = 1
            self.why_not = ""
            self.running = True

        def show(self, image, box, now):
            self.shown += 1

        def reading(self, now):
            return None

    class FakeObjects:
        def __init__(self):
            self.shown = 0
            self.starts = 1
            self.why_not = ""
            self.running = True

        def show(self, image):
            self.shown += 1

        def latest(self):
            return 0, []

    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    helper = FakeHelper()
    helper.pc_locked = False
    tracker = FakeHands()
    expr = FakeExpressions()
    objs = FakeObjects()
    app = DeskPresence(settings, PracticeKeyboard(), helper, EventLog(settings.event_log),
                       clock=lambda: 0, hands=tracker, expressions=expr, objects=objs,
                       display=SimpleNamespace(publish=lambda snapshot: None))
    img = np.zeros((480, 640, 3), dtype=np.uint8)

    # Inactive: both expressions and objects receive frames.
    for i in range(10):
        app.handle(Frame(i * 0.1, [body()], 100.0, image=img))
    assert expr.shown > 0
    assert objs.shown > 0

    # Active game (want_faces=False): both are skipped to free Pi 4 CPU.
    app.game.active = True
    app.game.round_start = 1.0
    expr_before, objs_before = expr.shown, objs.shown
    for i in range(10, 40):
        app.handle(Frame(i * 0.1, [body()], 100.0, image=img))
    assert expr.shown == expr_before
    assert objs.shown == objs_before

    # Active game WITH want_faces=True: objects still runs for phone-in-view safety.
    app.unlock.wants_faces = lambda obs, status: True
    app.handle_objects(Frame(100.0, [body()], 100.0, image=img), app.last_obs, paused=False)
    assert objs.shown == objs_before + 1


def test_gesture_detector_reset_once_not_every_frame_in_cooldown(tmp_path):
    from dataclasses import replace
    from desk_presence.presence import State

    app, helper, kb, tracker = buddy(tmp_path)
    play(app, tracker, lambda t: [hand("fist")], 1.0, 1.8)
    assert app.game.active
    during_game = app.gestures

    # Ending the game via leaving transitions active -> inactive and resets GestureDetector once.
    obs = app.last_obs
    away = replace(obs, state=State.AWAY)
    assert app.handle_game(None, [], 3.0, away, paused=False, pc_locked=False) is True
    assert not app.game.active
    after_stop = app.gestures
    assert after_stop is not during_game

    # Subsequent frames during the 1.5s quiet_until cooldown keep the same GestureDetector instance.
    for t in (3.1, 3.5, 4.0, 4.4):
        assert app.handle_game(body(), [], t, obs, paused=False, pc_locked=False) is True
        assert app.gestures is after_stop

    # After cooldown expires, handle_game returns False.
    assert app.handle_game(body(), [], 5.0, obs, paused=False, pc_locked=False) is False
    assert app.gestures is after_stop
