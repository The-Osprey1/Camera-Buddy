"""The OLED eyes: moods from what the Pi knows, blinking, and fitting the screen."""

import math
import random
from dataclasses import replace

import pytest

from desk_presence import config
from desk_presence.display import Display, Snapshot, observed, render
import time

from desk_presence.eyes import SHAPES, EyeAnimator, Look, choose, draw, energy_at, toward
from desk_presence.presence import PresenceTracker, State
from helpers import frame, person
from test_display import FakeBackend


def seen(**changes):
    return replace(Snapshot(phase="watching", frame_time=10, state=State.SEATED, people=1,
                            upper_points=7, lux=100, pc_status="UNLOCKED", look_x=0.5,
                            face="FACE PRACTICE READY"), **changes)


@pytest.mark.parametrize("changes, mood, caption", [
    ({}, "calm", ""),
    ({"state": State.STOOD_UP}, "calm", ""),
    ({"state": State.AWAY, "look_x": None}, "calm", ""),
    ({"state": State.AWAY, "lock_seconds": 1.24}, "worried", "TEST LOCK IN 1.2S"),
    ({"state": State.AWAY, "lock_seconds": 1.0, "practice": False}, "worried", "LOCK IN 1.0S"),
    ({"action": "HELD: TYPING", "action_until": 20}, "curious", "TYPING: LOCK HELD"),
    ({"action": "WOULD LOCK", "action_until": 20}, "sleep", "TEST: WOULD LOCK"),
    ({"pc_status": "LOCK_SCREEN"}, "sleep", ""),
    ({"pc_status": "LOCK_SCREEN", "face": "TEST MATCH 2/5"}, "focused", "LOOKING FOR YOU"),
    ({"face_result": "WOULD UNLOCK", "face_until": 20}, "happy", "TEST: WOULD UNLOCK"),
    ({"state": State.TOO_DARK}, "sleepy", "TOO DARK TO SEE"),
    ({"second_person": True}, "surprised", "SOMEONE BEHIND YOU"),
    ({"pause_until": 10 + 30 * 60}, "happy", "PAUSED 30 MIN"),
    ({"holding": "hands_up", "hold": 0.5}, "focused", "HOLD FOR PAUSE"),
    ({"holding": "hands_up", "hold": 0.5, "pause_until": 100}, "focused", "HOLD TO RESUME"),
    ({"holding": "phone", "hold": 0.5, "pause_until": 100}, "happy", "PAUSED 2 MIN"),
    ({"action": "HELLO", "action_until": 21.0, "holding": "phone", "hold": 0.4}, "focused", "HOLD FOR MUSIC"),
    ({"action": "HELLO", "action_until": 15.0, "second_person": True}, "surprised", "SOMEONE BEHIND YOU"),
    ({"action": "HELLO", "action_until": 15.0, "lock_seconds": 1.2}, "worried", "TEST LOCK IN 1.2S"),
    ({"action": "HELLO", "action_until": 15.0, "face_result": "FACE REFUSED", "face_until": 20}, "annoyed", "FACE REFUSED"),
    ({"action": "HELLO", "action_until": 21.0, "pause_until": 100}, "happy", "HI THERE!"),
    ({"wave_hint": True}, "curious", ""),
    ({"face": "MANUAL UNLOCK NEEDED"}, "worried", "UNLOCK PC MANUALLY"),
])
def test_moods_follow_what_the_pi_knows(changes, mood, caption):
    look = choose(seen(**changes), 10.0)
    assert (look.mood, look.caption) == (mood, caption)


def test_eyes_look_toward_you():
    assert toward(0.5) == 0
    assert toward(0.1) > 0.5  # left of the picture is Buddy's left: the viewer's right
    assert toward(0.9) < -0.5
    assert toward(0.1, mirror=True) < -0.5
    assert choose(seen(state=State.STOOD_UP), 10).y < -0.5  # up at you
    assert choose(seen(state=State.AWAY, lock_seconds=2.0), 10).x == -1.0  # at the door


def test_every_mood_and_caption_fits_the_screen():
    moods = list(SHAPES)
    for mood in moods:
        for x, y in ((-1, -1), (0, 0), (1, 1)):
            for caption, alert in (("", False), ("SOMEONE BEHIND YOU", True), ("TEST LOCK IN 4.9S", False)):
                image = draw(Look(mood, x, y, caption, alert), x, y)
                assert image.size == (128, 64) and image.mode == "1"
                assert image.getbbox() is not None  # something is drawn


def test_blinks_every_few_seconds():
    eyes = EyeAnimator(rng=random.Random(1))
    lit = []
    for i in range(200):  # 20 seconds at the eyes' 10 frames a second
        lit.append(sum(bin(b).count("1") for b in eyes.render(seen(), 10 + i * 0.1 + 0.03).tobytes()))
    open_eyes = max(lit)
    blinks = sum(1 for a, b in zip(lit, lit[1:]) if b < 0.6 * open_eyes <= a)
    assert 2 <= blinks <= 10


def test_display_shows_eyes_while_watching_and_status_otherwise():
    device = FakeBackend(None)
    d = Display(config.DisplaySettings(), backend=lambda s: device)
    assert d.refresh == pytest.approx(1 / 30)
    d.publish(seen())
    d._tick(10.0)
    assert device.shown[-1].tobytes() != render(seen(), 10.0).tobytes()
    starting = Snapshot()
    d.publish(starting)
    d._tick(10.5)
    assert device.shown[-1].tobytes() == render(starting, 10.5).tobytes()
    d.publish(seen())
    d._tick(40.0)  # results went stale: the status screen says so
    assert device.shown[-1].tobytes() == render(seen(), 40.0).tobytes()


def test_snapshot_says_where_your_head_is():
    tracker = PresenceTracker(config.PresenceSettings(), config.SecondPersonSettings())
    f = frame(1, [person(x=0.3)])
    assert observed(f, tracker.update(f), tracker).look_x == pytest.approx(0.3)
    f = frame(2)
    assert observed(f, tracker.update(f), tracker).look_x is None


def test_style_setting_is_checked(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[display]\nstyle = "status"\neyes_mirror = true\n')
    s = config.load(path).display
    assert s.style == "status" and s.eyes_mirror
    path.write_text('[display]\nstyle = "googly"\n')
    with pytest.raises(ValueError):
        config.load(path)



NOON = lambda: time.struct_time((2026, 12, 21, 12, 0, 0, 0, 355, 0))
LATE = lambda: time.struct_time((2026, 12, 21, 23, 40, 0, 0, 355, 0))


def lit(image):
    return sum(bin(b).count("1") for b in image.tobytes())


def test_extras_match_the_moment():
    assert choose(seen(state=State.AWAY, lock_seconds=2.0), 10).extra == "sweat"
    assert choose(seen(action="HELD: TYPING", action_until=20), 10).extra == "question"
    assert choose(seen(second_person=True), 10).extra == "bang"
    assert choose(seen(pc_status="LOCK_SCREEN"), 10).extra == "zzz"
    assert choose(seen(face_result="WOULD UNLOCK", face_until=20), 10).extra == "heart"
    assert choose(seen(face="FACE REFUSED"), 10).mood == "annoyed"
    assert choose(seen(face="UNLOCK FAILED"), 10).mood == "sad"
    assert choose(seen(action="THUMBS UP", action_until=20), 10).extra == "heart"


def test_sleep_without_explicit_extra_still_shifts_eyes_for_zzz():
    with_extra = draw(Look("sleep", extra="zzz"), 0.0, 0.0, now=0.5)
    without_extra = draw(Look("sleep"), 0.0, 0.0, now=0.5)
    assert with_extra.tobytes() == without_extra.tobytes()


def test_looks_first_then_reacts():
    eyes = EyeAnimator(rng=random.Random(1), clock=NOON)
    eyes.render(seen(), 10.0)
    eyes.render(seen(second_person=True), 10.1)
    assert eyes.mood == "calm"  # still turning toward it
    eyes.render(seen(second_person=True), 10.4)
    assert eyes.mood == "surprised"


def test_moods_blend_instead_of_jumping():
    eyes = EyeAnimator(rng=random.Random(1), clock=NOON)
    eyes.render(seen(), 10.0)
    sizes = [eyes.render(seen(second_person=True), 10.0 + i * 0.05) and eyes.parts["h"].value for i in range(1, 30)]
    steps = [b - a for a, b in zip(sizes, sizes[1:])]
    assert max(abs(x) for x in steps) < 4  # no snap
    assert max(sizes) > SHAPES["surprised"].h  # overshoots the surprised size a touch: stretch


def test_buddy_breathes_while_you_sit():
    eyes = EyeAnimator(rng=random.Random(1), clock=NOON)
    eyes.next_blink = eyes.next_glance = 1e9  # no blinks or glances
    heights = [eyes.render(seen(), 10 + i * 0.25).crop((0, 0, 128, 40)).getbbox() for i in range(17)]
    assert len({b[3] - b[1] for b in heights}) > 1


def test_drowsy_late_at_night():
    assert energy_at(12) == 1.0 and energy_at(23.5) < 0.6 and energy_at(3) < 0.6
    day, night = (EyeAnimator(rng=random.Random(1), clock=c) for c in (NOON, LATE))
    for e in (day, night):
        e.next_blink = e.next_glance = 1e9
    assert lit(night.render(seen(), 10)) < 0.8 * lit(day.render(seen(), 10))


def test_a_happy_hop_when_you_come_back():
    eyes = EyeAnimator(rng=random.Random(1), clock=NOON)
    eyes.render(seen(state=State.AWAY, look_x=None), 10.0)
    eyes.render(seen(), 10.1)
    assert eyes.cheer > 0.8
    eyes.render(seen(), 10.5)
    assert eyes.mood == "calm" and eyes.parts["bottom"].value > 0.2  # smiling while it greets you


def test_sometimes_blinks_twice():
    eyes = EyeAnimator(rng=random.Random(4), clock=NOON)
    eyes.next_glance = 1e9
    shut = [lit(eyes.render(seen(), 10 + i * 0.04)) for i in range(1500)]
    full = max(shut)
    starts = [i for i, (a, b) in enumerate(zip(shut, shut[1:])) if b < 0.5 * full <= a]
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert any(g * 0.04 < 0.5 for g in gaps)  # two blinks close together


def mouth_pixels(image):
    return lit(image.crop((30, 38, 98, 54)))


def test_the_mouth_follows_the_mood():
    calm = draw(Look("calm"), 0, 0)
    happy = draw(Look("happy"), 0, 0)
    surprised = draw(Look("surprised"), 0, 0)
    assert 0 < mouth_pixels(calm) < mouth_pixels(happy)  # a line, then an open grin
    assert mouth_pixels(surprised) > mouth_pixels(calm)  # an "o"
    sad, smile = draw(Look("sad"), 0, 0).crop((30, 38, 98, 54)), calm.crop((30, 38, 98, 54))
    # A frown's middle is higher than its corners; a smile's is lower.
    assert sad.getbbox()[1] < smile.getbbox()[1] or sad.getbbox()[3] < smile.getbbox()[3] + 3


def test_the_mouth_can_be_turned_off():
    on, off = (EyeAnimator(rng=random.Random(1), clock=NOON, mouth=m) for m in (True, False))
    assert mouth_pixels(off.render(seen(), 10)) < mouth_pixels(on.render(seen(), 10))


def test_the_mouth_chatters_while_saying_hi():
    eyes = EyeAnimator(rng=random.Random(1), clock=NOON)
    hi = seen(action="HELLO", action_until=20.0)
    sizes = {mouth_pixels(eyes.render(hi, 9.5 + i / 30)) for i in range(30)}
    assert len(sizes) > 3


def test_frame_rate_setting():
    assert Display(config.DisplaySettings(fps=20), backend=lambda s: FakeBackend(None)).refresh == pytest.approx(0.05)
    assert Display(config.DisplaySettings(style="status"), backend=lambda s: FakeBackend(None)).refresh == 0.25


def test_steady_beat_even_when_drawing_is_slow():
    device = FakeBackend(None)
    d = Display(config.DisplaySettings(), backend=lambda s: device)
    d.publish(seen())
    t = 10.0
    for _ in range(90):  # three seconds at 30 a second, each frame landing a little late
        d._tick(t)
        t = d._next_tick + 0.004
    assert d._next_tick - 10.0 == pytest.approx(91 / 30, abs=0.2)


def test_game_fist_pump_uses_beat_progress_not_wall_clock():
    from desk_presence.games import GameView

    def render_fist(beat_progress: float, now: float):
        v = GameView("count", "ROCK...", beat=0, beat_progress=beat_progress)
        look = choose(seen(game=v), now)
        image = draw(look, look.x, look.y, now=now)
        return image.crop((100, 10, 128, 40)).tobytes()

    # Different beat_progress at the same wall-clock `now` moves the fist.
    assert render_fist(0.0, now=1.0) != render_fist(0.5, now=1.0)
    # Same beat_progress at different wall-clock `now` produces identical fist pixels.
    assert render_fist(0.25, now=0.0) == render_fist(0.25, now=0.3)


@pytest.mark.parametrize("action, mood, caption, extra", [
    ("DRINK WATER", "curious", "DRINK WATER", "cup"),
    ("REST EYES 20S", "pleased", "REST EYES 20S", "sparkle"),
    ("BEDTIME", "sleepy", "BEDTIME", "zzz"),
    ("FOCUS 25M", "focused", "FOCUS 25M", "hourglass"),
    ("FOCUS 45M", "focused", "FOCUS 45M", "hourglass"),
    ("SUMMARY", "pleased", "SUMMARY", ""),
    ("FOCUS DONE", "happy", "FOCUS DONE!", "sparkle"),
])
def test_v2_action_looks_and_extras(action, mood, caption, extra):
    look = choose(seen(action=action, action_until=20.0, focus_progress=0.4), 10.0)
    assert (look.mood, look.caption, look.extra) == (mood, caption, extra)
    if action in ("FOCUS 25M", "FOCUS 45M"):
        assert look.progress == pytest.approx(0.4)
    img0 = draw(look, look.x, look.y, now=0.0)
    img1 = draw(look, look.x, look.y, now=0.5)
    assert img0.size == (128, 64) and img0.mode == "1"
    assert img0.getbbox() is not None
    if extra in ("cup", "sparkle", "hourglass"):
        assert img0.crop((100, 0, 128, 40)).tobytes() != img1.crop((100, 0, 128, 40)).tobytes()


def test_new_extras_rps_victory_and_unknown_extra_safety():
    from desk_presence.games import GameView

    for name in ("hand", "heart", "note", "sweat", "zzz", "cup", "sparkle", "crown", "hourglass", "question", "bang"):
        img = draw(Look("calm", extra=name), 0.0, 0.0, now=0.4)
        assert img.size == (128, 64) and img.mode == "1"
        assert img.crop((95, 0, 128, 40)).getbbox() is not None, name

    # Unknown extra and unknown mood never crash
    safe = draw(Look("mystery_mood", extra="mystery_extra"), 0.0, 0.0, now=0.2)
    assert safe.size == (128, 64) and safe.mode == "1"

    # RPS victory draws celebratory crown on the winner's side
    buddy_win = GameView("over", "I WIN 3-1!", "rock", "paper", "buddy", 1, 3)
    you_win = GameView("over", "YOU WIN 3-1!", "paper", "rock", "you", 3, 1)
    b_img = draw(choose(seen(game=buddy_win), 1.0), 0.0, 0.0, now=0.2)
    y_img = draw(choose(seen(game=you_win), 1.0), 0.0, 0.0, now=0.2)
    assert b_img.crop((100, 0, 120, 14)).getbbox() is not None
    assert y_img.crop((8, 0, 28, 14)).getbbox() is not None


def test_animator_handles_nan_and_backward_clock():
    eyes = EyeAnimator(rng=random.Random(1), clock=NOON)
    img1 = eyes.render(seen(), 20.0)
    assert img1.size == (128, 64)
    img2 = eyes.render(seen(), float("nan"))
    assert img2.size == (128, 64)
    img3 = eyes.render(seen(), 5.0)
    assert img3.size == (128, 64)
    assert eyes.last == 5.0


def test_eyes_and_mind_ast_and_import_hygiene():
    import ast
    import subprocess
    import sys
    from pathlib import Path

    pi_dir = Path(__file__).resolve().parents[1]
    banned = {"socket", "ssl", "http", "urllib", "requests", "ftplib", "smtplib"}
    for name in ("eyes.py", "mind.py"):
        src = (pi_dir / "desk_presence" / name).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=name, feature_version=(3, 11))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in banned, (name, alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in banned, (name, node.module)

    check = subprocess.run(
        [
            sys.executable, "-S", "-c",
            "import desk_presence.eyes, desk_presence.mind, sys; "
            "assert 'PIL' not in sys.modules; assert 'luma' not in sys.modules",
        ],
        cwd=pi_dir, capture_output=True, text=True,
    )
    assert check.returncode == 0, check.stderr


def test_toward_y_and_2d_gaze_choose():
    from desk_presence.eyes import toward_y

    assert toward_y(0.5, State.STOOD_UP) == -0.9
    assert toward_y(None, State.STOOD_UP) == -0.9
    assert toward_y(None, State.SEATED) == 0.1
    assert toward_y(float("nan"), State.SEATED) == 0.1
    assert toward_y(float("inf"), State.SEATED) == 0.1
    assert toward_y(0.45, State.SEATED) == pytest.approx(0.0)
    assert toward_y(0.1, State.SEATED) == pytest.approx(-0.7)
    assert toward_y(0.9, State.SEATED) == pytest.approx(0.75)
    assert toward_y(-0.5, State.SEATED) == pytest.approx(-0.75)

    # Early raised-hand eye reaction looks curiously toward hand_x / hand_y
    hand_look = choose(seen(hand_x=0.2, hand_y=0.25), 10.0)
    assert hand_look.mood == "curious"
    assert hand_look.x > 0.5
    assert hand_look.y < -0.3

    # Idle random glance cancels immediately on real user movement
    anim = EyeAnimator(rng=random.Random(1), clock=NOON)
    anim.next_blink = 1e9
    anim.render(seen(look_x=0.5, look_y=0.45), 10.0)
    anim.glance = (0.4, -0.3)
    anim.glance_until = 12.0
    anim.next_glance = 12.0
    anim.render(seen(look_x=0.75, look_y=0.45), 10.2)
    assert anim.glance_until == 10.2
    assert anim.next_glance >= 13.2
    assert anim.activity_boost > 0.0

    # choose() maps look_y cleanly while preserving resting 0.1 for None
    assert choose(seen(look_y=None), 10.0).y == 0.1
    assert choose(seen(look_y=0.1), 10.0).y < -0.3
    assert choose(seen(look_y=0.9), 10.0).y > 0.3
    assert choose(seen(state=State.STOOD_UP, look_y=0.9), 10.0).y == -0.9


def test_proximity_lean_in_boosts_eyes_safely():
    e = EyeAnimator(rng=random.Random(1), clock=NOON)
    e.next_blink = e.next_glance = 1e9
    # Establish normal seated baseline
    base_img = e.render(seen(person_area=0.16), 10.0)
    base_w, base_h = e.parts["w"].value, e.parts["h"].value
    assert e._area_baseline == pytest.approx(0.16)

    # Lean in close (0.38 >= max(0.28, 0.16 * 1.35))
    t = 10.0
    for _ in range(12):
        t += 0.1
        close_img = e.render(seen(person_area=0.38), t)
    assert e.parts["w"].value > base_w + 1.2
    assert e.parts["h"].value > base_h + 1.2
    assert close_img.size == (128, 64) and close_img.mode == "1"
    assert lit(close_img) > lit(base_img)

    # Non-finite and negative person_area are ignored safely
    assert e.render(seen(person_area=float("nan")), t + 0.1).size == (128, 64)
    assert e.render(seen(person_area=-1.0), t + 0.2).size == (128, 64)


def test_activity_aware_late_night_wakefulness_and_decay():
    day = EyeAnimator(rng=random.Random(1), clock=NOON)
    idle_night = EyeAnimator(rng=random.Random(1), clock=LATE)
    active_night = EyeAnimator(rng=random.Random(1), clock=LATE)
    for e in (day, idle_night, active_night):
        e.next_blink = e.next_glance = 1e9

    day_lit = lit(day.render(seen(), 10.0))
    idle_lit = lit(idle_night.render(seen(), 10.0))
    assert idle_night.activity_boost == 0.0
    assert idle_lit < 0.8 * day_lit

    # Boost via AWAY -> HERE return, verify wakefulness opens top lids widely
    active_night.render(seen(state=State.AWAY, look_x=None), 10.0)
    active_night.render(seen(), 10.1)
    assert active_night.activity_boost == pytest.approx(1.0)
    t = 10.1
    for _ in range(30):  # 3.0s -> back in calm mood with high activity_boost
        t += 0.1
        awake_img = active_night.render(seen(), t)
    assert active_night.mood == "calm"
    assert active_night.activity_boost > 0.9
    assert active_night.parts["top"].value < idle_night.parts["top"].value * 0.4
    assert lit(awake_img) > idle_lit
    # Neutral cheer with activity_boost near 1.0 produces dramatically more lit pixels than idle late-night
    active_neutral = EyeAnimator(rng=random.Random(1), clock=LATE)
    active_neutral.next_blink = active_neutral.next_glance = 1e9
    active_neutral.activity_boost = 1.0
    assert lit(active_neutral.render(seen(), 10.0)) > idle_lit * 1.20

    # Exponential decay (~90s time constant) over stillness
    before = active_night.activity_boost
    for _ in range(180):  # 90 seconds in 0.5s steps
        t += 0.5
        active_night.render(seen(), t)
    assert active_night.activity_boost == pytest.approx(before * math.exp(-1.0), rel=0.1)

    # Gaze shift, action firing, and looking=True each boost wakefulness
    g = EyeAnimator(rng=random.Random(1), clock=LATE)
    g.next_blink = g.next_glance = 1e9
    g.render(seen(look_x=0.5, look_y=0.45), 1.0)
    assert g.activity_boost == 0.0
    g.render(seen(look_x=0.75, look_y=0.45), 1.1)
    assert g.activity_boost > 0.4
    g.activity_boost = 0.0
    g.render(seen(action="RESUMED", action_until=5.0), 1.2)
    assert g.activity_boost > 0.5
    g.activity_boost = 0.0
    g.render(seen(looking=True), 1.3)
    assert g.activity_boost >= 0.8


def test_macro_holding_progress_bar_priority_and_safety():
    from desk_presence.games import GameView

    look = choose(seen(macro_holding="HOLD 2F: MUTE", macro_progress=0.6), 10.0)
    assert (look.mood, look.caption, look.progress) == ("focused", "HOLD 2F: MUTE", pytest.approx(0.6))
    img = draw(look, look.x, look.y, now=0.2)
    assert img.size == (128, 64) and img.mode == "1"
    assert img.crop((14, 49, 114, 55)).getbbox() is not None  # progress bar lit

    # Suppressed when paused
    paused_look = choose(seen(macro_holding="HOLD 2F: MUTE", macro_progress=0.6, pause_until=100.0), 10.0)
    assert paused_look.caption.startswith("PAUSED")

    # Yields to active gestures holding and games
    gest_look = choose(seen(holding="phone", hold=0.4, macro_holding="HOLD 2F: MUTE", macro_progress=0.6), 10.0)
    assert gest_look.caption == "HOLD FOR MUSIC"
    game_look = choose(seen(game=GameView("count", "ROCK...", beat=0, beat_progress=0.2),
                            macro_holding="HOLD 2F: MUTE", macro_progress=0.6), 10.0)
    assert game_look.game is not None

    # Non-finite macro_progress becomes None safely
    nan_look = choose(seen(macro_holding="HOLD 3F: LOCK", macro_progress=float("nan")), 10.0)
    assert nan_look.caption == "HOLD 3F: LOCK" and nan_look.progress is None


def test_progress_bar_gap_and_narrow_eye_catchlight():
    from desk_presence.eyes import Shape, draw_shape

    # Progress bar sits at y=49..52 (CAPTION_Y - 6), leaving y=53..54 clear above caption.
    focus_img = draw(Look("focused", caption="FOCUS 25M", progress=0.55), 0.0, 0.0)
    assert focus_img.crop((14, 49, 114, 53)).getbbox() is not None
    assert focus_img.crop((14, 53, 114, 55)).getbbox() is None
    assert focus_img.crop((14, 55, 114, 62)).getbbox() is not None

    # Exact width threshold: w <= 22 uses 2x2 catchlight (4 dark pixels); w > 22 uses 3x3 (9 dark pixels).
    def count_dark(img, box):
        x0, y0, x1, y1 = box
        return sum(1 for y in range(y0, y1) for x in range(x0, x1) if img.getpixel((x, y)) == 0)

    from PIL import Image, ImageDraw
    from desk_presence.eyes import _eye

    for width, expected_dark in ((22, 4), (23, 9)):
        canvas = Image.new("1", (40, 40), 0)
        _eye(ImageDraw.Draw(canvas), (5, 5, 5 + width, 35), Shape(w=width, h=30), side=-1)
        assert count_dark(canvas, (7, 7, 15, 15)) == expected_dark, width

    # Extreme curious side turn gives smaller left eye (w ~ 19) a 2x2 notch, larger right eye a 3x3 notch.
    curious_img = draw(Look("curious"), 1.0, 0.0)
    # Left eye center ~ 46 + 16 = 62, w ~ 18.76 -> left ~ 53, right ~ 71; upper-left region inside eye
    assert curious_img.size == (128, 64) and curious_img.mode == "1"
    # Verify notch dimensions directly on both eyes of the rendered image.
    left_eye_hole = count_dark(curious_img, (55, 10, 62, 16))
    right_eye_hole = count_dark(curious_img, (85, 9, 93, 16))
    assert left_eye_hole == 4
    assert right_eye_hole == 9


def _eye_heights(image):
    """Return (left_height, right_height) for two separated open eyes on a 128x64 frame."""
    band = image.crop((0, 0, 128, 44))
    cols = [any(band.getpixel((x, y)) for y in range(44)) for x in range(128)]
    runs = []
    start = None
    for x, lit_col in enumerate(cols):
        if lit_col and start is None:
            start = x
        elif not lit_col and start is not None:
            runs.append((start, x))
            start = None
    if start is not None:
        runs.append((start, 128))
    assert len(runs) == 2, runs
    left_box = image.crop((runs[0][0], 0, runs[0][1], 44)).getbbox()
    right_box = image.crop((runs[1][0], 0, runs[1][1], 44)).getbbox()
    return left_box[3] - left_box[1], right_box[3] - right_box[1]


def test_roboeyes_curiosity_outer_eye_stretch():
    from desk_presence.eyes import draw_shape

    # Looking far right (x = +0.9): right (outer/looked-toward) eye is taller than left.
    img_right = draw_shape(Look("calm"), SHAPES["calm"], 0.9, 0.0, mouth=False)
    left_h, right_h = _eye_heights(img_right)
    assert right_h > left_h + 3
    assert img_right.size == (128, 64)

    # Looking far left (x = -0.9): left (outer/looked-toward) eye is taller than right.
    img_left = draw_shape(Look("calm"), SHAPES["calm"], -0.9, 0.0, mouth=False)
    left_h, right_h = _eye_heights(img_left)
    assert left_h > right_h + 3

    # Subtle glance (abs(x) <= 0.35) does not trigger curiosity boost.
    mid = draw_shape(Look("calm"), SHAPES["calm"], 0.35, 0.0, mouth=False)
    ml, mr = _eye_heights(mid)
    assert abs(ml - mr) <= 2

    # Closed sleep eyes ignore curiosity stretch.
    slp = draw_shape(Look("sleep"), SHAPES["sleep"], 0.9, 0.0, mouth=False)
    assert slp.size == (128, 64)

    # Surprised eye at full turn stays clipped-free vertically inside 128x64.
    surp = draw_shape(Look("surprised"), SHAPES["surprised"], 1.0, 0.0, mouth=False)
    assert surp.size == (128, 64)
    assert surp.getbbox()[1] >= 0 and surp.getbbox()[3] <= 64


def test_confused_horizontal_eye_shake():
    t_zero = 0.0
    t_pos = math.pi / 56.0  # sin = +1 -> +2px
    t_neg = 3.0 * math.pi / 56.0  # sin = -1 -> -2px

    def center_x(img):
        return (img.crop((0, 0, 128, 43)).getbbox()[0] + img.crop((0, 0, 128, 43)).getbbox()[2]) / 2

    s0 = draw(Look("worried", shake=True), 0.0, 0.0, now=t_zero)
    sp = draw(Look("worried", shake=True), 0.0, 0.0, now=t_pos)
    sn = draw(Look("worried", shake=True), 0.0, 0.0, now=t_neg)
    assert center_x(sp) > center_x(s0) > center_x(sn)

    # Without shake, timestamps do not move the eyes horizontally.
    still_p = draw(Look("worried", shake=False), 0.0, 0.0, now=t_pos)
    still_n = draw(Look("worried", shake=False), 0.0, 0.0, now=t_neg)
    assert still_p.tobytes() == still_n.tobytes()


def test_sit_up_urgent_face_shake_quiet_hours_and_posture_warning():
    from types import SimpleNamespace
    from desk_presence.games import GameView

    def snap_with(**changes):
        return SimpleNamespace(**{**seen().__dict__, **changes})

    # SIT UP URGENT: worried + sweat + shake + alert + SIT UP NOW!
    urgent = choose(seen(action="SIT UP URGENT", action_until=20.0), 10.0)
    assert urgent.mood == "worried"
    assert urgent.caption == "SIT UP NOW!"
    assert urgent.extra == "sweat"
    assert urgent.alert is True
    assert urgent.shake is True
    assert urgent.y == -0.5

    # FACE NO MATCH / FACE OFF BODY: alert + shake + existing labels
    for raw_face, expected_caption in (
        ("FACE NO MATCH", "FACE: NO MATCH"),
        ("FACE OFF BODY", "ALIGN FACE WITH BODY"),
    ):
        look = choose(seen(face_result=raw_face, face_until=20.0), 10.0)
        assert look.mood == "worried"
        assert look.caption == expected_caption
        assert look.alert is True
        assert look.shake is True

    # Quiet hours -> peaceful sleep with zzz, yielding to pause/holding/game and ON AIR.
    q = choose(snap_with(quiet_hours=True), 10.0)
    assert (q.mood, q.extra) == ("sleep", "zzz")
    assert choose(snap_with(quiet_hours=True, pause_until=100.0), 10.0).caption.startswith("PAUSED")
    assert choose(snap_with(quiet_hours=True, holding="phone", hold=0.5), 10.0).caption == "HOLD FOR MUSIC"
    g = GameView("count", "ROCK...", beat=0, beat_progress=0.2)
    assert choose(snap_with(quiet_hours=True, game=g), 10.0).game is not None
    on_air_q = choose(snap_with(quiet_hours=True, webcam_live=True), 10.0)
    assert on_air_q.mood == "sleep" and on_air_q.alert is True and "ON AIR" in on_air_q.caption

    # Quiet posture_warning attaches sweat drop on idle calm / pleased / focused only.
    assert choose(snap_with(posture_warning=True), 10.0).extra == "sweat"
    assert choose(snap_with(posture_warning=True, looking=True), 10.0).extra == "sweat"
    assert choose(snap_with(posture_warning=True, focus_label="FOCUS 25M"), 10.0).extra == "sweat"
    # Break (happy) and explicit action extras keep their own extra.
    assert choose(snap_with(posture_warning=True, focus_label="BREAK 5M"), 10.0).extra == ""
    assert choose(snap_with(posture_warning=True, action="DRINK WATER", action_until=20.0), 10.0).extra == "cup"


