"""Animated eyes for the OLED, the "eyes" display style.

Buddy looks at you while you sit, looks up when you stand, glances about when nobody is
there, looks worried at the door during the lock countdown, and sleeps while the PC is
locked.

Expressions are made from a few eyelid settings (a Shape) rather than fixed pictures: how
far the top lids come down and how they slant, how far the cheeks push up from below, the
eyes' size, and a lean to one side. The animator eases every setting toward the mood's
values on a springy curve, so moods blend into each other and sizes overshoot a touch
(squash and stretch). On top of that it adds life: slow breathing, blinks (sometimes
double), small glances while you sit, looking toward a cause before reacting to it, and
a mood that drifts: cheerier after you come back or wave, sleepier late at night. The idea of simple pupil-less eyes with moods comes
from the FluxGarage RoboEyes library for these screens; the drawing here is our own.

Everything here works from a display Snapshot (numbers and short labels only), so the
eyes can never see a picture, a faceprint or a PIN. A short caption under the eyes still
says what's happening when it matters (a countdown, a held lock, a problem).
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, replace

from .presence import State

# Where the eyes sit on the 128 x 64 screen, and how far they can look.
LEFT_X, RIGHT_X, EYES_Y = 46, 82, 22
EYE_W, EYE_H, RADIUS = 25, 30, 7
REACH_X, REACH_Y = 13, 6
# The mouth sits centred under the eyes; it follows the gaze a little less than they do.
MOUTH_Y = 44
MOUTH_FOLLOW = 0.7
CAPTION_Y = 55
BLINK_SECONDS = 0.16
# A new mood waits this long while the eyes turn toward its cause: look first, then react.
REACT_SECONDS = 0.25


@dataclass(frozen=True)
class Shape:
    """Eyelid settings, all in eye-sized units so they blend smoothly."""

    w: float = EYE_W  # width in pixels
    h: float = EYE_H  # height in pixels
    top: float = 0.0  # top lids down this share of the eye (0 open, 1 shut)
    slant: float = 0.0  # lids lower at the outside (+, sad or worried) or inside (-, cross)
    bottom: float = 0.0  # cheeks push up this share from below (a smile)
    closed: float = 0.0  # 1: a shut line (asleep)
    lean: float = 0.0  # the eye on the side looked at grows by this share, the other shrinks
    tilt: float = 0.0  # pixels the left eye sits higher than the right (a head tilt)
    smile: float = 0.45  # the mouth: 1 a smile, 0 straight, -1 a frown
    gape: float = 0.0  # how open the mouth is (0 shut, 1 a round "o")
    mw: float = 14.0  # mouth width in pixels


SHAPES = {
    "calm": Shape(),
    "happy": Shape(bottom=0.5, smile=1.0, gape=0.6, mw=18),
    "worried": Shape(top=0.12, slant=0.35, h=EYE_H - 2, smile=-0.35, gape=0.0, mw=11),
    "sleepy": Shape(top=0.62, slant=0.12, smile=0.0, mw=10),
    "sleep": Shape(closed=1.0, smile=0.0, gape=0.3, mw=6),
    "surprised": Shape(w=EYE_W + 3, h=EYE_H + 4, smile=0.0, gape=1.0, mw=9),
    "focused": Shape(top=0.3, bottom=0.22, smile=0.0, mw=10),
    "curious": Shape(lean=0.16, tilt=4.0, smile=0.25, gape=0.3, mw=9),
    "annoyed": Shape(top=0.38, slant=-0.5, smile=-0.6, mw=12),
    # You're looking straight at Buddy: soft smiling eyes and a closed smile.
    "pleased": Shape(bottom=0.28, smile=1.0, gape=0.0, mw=16),
    "sad": Shape(top=0.25, slant=0.55, h=EYE_H - 4, bottom=0.0, smile=-1.0, mw=14),
}
FIELDS = ("w", "h", "top", "slant", "bottom", "closed", "lean", "tilt", "smile", "gape", "mw")


@dataclass(frozen=True)
class Look:
    mood: str  # one of SHAPES: calm, happy, worried, sleepy, sleep, surprised, focused, ...
    x: float = 0.0  # -1 (the viewer's left) to 1 (the viewer's right)
    y: float = 0.0  # -1 up to 1 down
    caption: str = ""
    alert: bool = False  # caption on a lit bar, for problems
    wander: bool = False  # nobody to look at: glance about
    # A little drawing beside the eyes: "hand" (waving), "note" (music), "heart", "sweat",
    # "question", "bang" (!) or "zzz".
    extra: str = ""
    progress: float | None = None  # a bar above the caption, for a gesture being held
    bounce: bool = False  # the eyes hop, for joy
    wink: bool = False  # the eye on the viewer's left shuts in a happy curve
    game: object = None  # rock, paper, scissors (games.GameView): throws drawn either side


# After a wave: Buddy waves back for HELLO_WAVE seconds, then shows the gesture guide,
# a line at a time. HELLO_SECONDS must match the app's.
HELLO_SECONDS = 11.0
HELLO_WAVE = 3.0
GUIDE = ("WAVE: SAY HI", "BOTH HANDS UP: PAUSE", "HAND AT EAR: MUSIC", "HOLD HAND UP: LOCK")
GUIDE_LINE_SECONDS = 2.0
HOLDING = {"hands_up": "HOLD FOR PAUSE", "phone": "HOLD FOR MUSIC", "lock": "HOLD TO LOCK",
           "game": "HOLD TO PLAY"}


def toward(look_x: float | None, mirror: bool = False) -> float:
    """Where on the screen to look for a person at picture position look_x (0 to 1).

    The camera sees from Buddy's side, so someone on the left of the picture is on
    Buddy's left, which is the viewer's right. `mirror` flips this, for a camera
    that flips its picture."""
    if look_x is None:
        return 0.0
    x = (0.5 - look_x) * 2.5
    return max(-1.0, min(1.0, -x if mirror else x))


def _with_on_air(look: Look, s) -> Look:
    """Always display an unmistakable ON AIR alert bar when live USB webcam is active."""
    if not getattr(s, "webcam_live", False):
        return look
    from .display import text_width

    caption = "ON AIR"
    if look.caption:
        combined = f"ON AIR: {look.caption}"
        if text_width(combined) <= 120:
            caption = combined
    return replace(look, caption=caption, alert=True)


def choose(s, now: float, mirror: bool = False) -> Look:
    """The mood, gaze and caption for a watching-phase snapshot. Pure: no animation."""
    return _with_on_air(_choose(s, now, mirror), s)


def _choose(s, now: float, mirror: bool = False) -> Look:
    from .display import _FACE_LABELS

    face = s.face_result if s.face_result and now < s.face_until else s.face
    action = s.action if s.action and now < s.action_until else ""
    paused = s.pause_until is not None and now < s.pause_until
    you = toward(s.look_x, mirror)
    locked = s.pc_status in ("LOCKED", "LOCK_SCREEN")

    game = getattr(s, "game", None)
    if game is not None:
        return _game_look(game, you)
    if s.holding == "hands_up" or (s.holding in HOLDING and not paused):
        caption = "HOLD TO RESUME" if s.holding == "hands_up" and paused else HOLDING[s.holding]
        return Look("focused", you, caption=caption, progress=s.hold)
    if action == "HELLO" and now - (s.action_until - HELLO_SECONDS) < HELLO_WAVE:
        return Look("happy", you, caption="HI THERE!", extra="hand", bounce=True)
    if paused:
        return Look("happy", caption=f"PAUSED {math.ceil((s.pause_until - now) / 60)} MIN")
    if face in ("FACE REFUSED", "UNLOCK FAILED", "MANUAL UNLOCK NEEDED", "UNLOCK SKIPPED"):
        mood = {"FACE REFUSED": "annoyed", "UNLOCK FAILED": "sad"}.get(face, "worried")
        return Look(mood, you, caption=_FACE_LABELS.get(face, face), alert=True)
    if action == "LOCK FAILED":
        return Look("worried", caption="LOCK FAILED", alert=True)
    if s.second_person:
        return Look("surprised", 0.0, -0.3, caption="SOMEONE BEHIND YOU", alert=True, extra="bang")
    if s.lock_seconds is not None:
        word = "TEST LOCK" if s.practice else "LOCK"
        return Look("worried", -1.0, 0.2, caption=f"{word} IN {max(0.0, s.lock_seconds):.1f}S", extra="sweat")
    if action == "HELLO":
        elapsed = now - (s.action_until - HELLO_SECONDS)
        line = GUIDE[int((elapsed - HELLO_WAVE) // GUIDE_LINE_SECONDS) % len(GUIDE)]
        return Look("calm", you, caption=line)
    if action == "THUMBS UP":
        return Look("happy", you, caption="THANKS!", extra="heart", bounce=True)
    if action == "WINK":
        return Look("happy", you, caption="WINK!", wink=True)
    if action == "SMILE BACK":
        return Look("happy", you, caption="YOU SMILED!", extra="heart", bounce=True)
    if action == "BREAK TIME":
        return Look("sleepy", you, -0.2, caption="TIME FOR A BREAK?", extra="zzz")
    if action == "SIT UP":
        return Look("curious", you, -0.6, caption="SIT UP TALL", extra="question")
    if action == "RESUMED":
        return Look("happy", you, caption="WATCHING AGAIN", bounce=True)
    if action == "PLAY/PAUSE":
        return Look("happy", you, caption="PLAY / PAUSE", extra="note")
    if face in ("WOULD UNLOCK", "UNLOCKED", "UNLOCKING"):
        return Look("happy", you, caption=_FACE_LABELS.get(face, face), extra="heart", bounce=True)
    if s.state is State.TOO_DARK:
        return Look("sleepy", caption="TOO DARK TO SEE", extra="zzz")
    if action == "HELD: TYPING":
        return Look("curious", you, caption="TYPING: LOCK HELD", extra="question")
    if action == "HELD: ON CALL":
        return Look("calm", you, caption="CALL: LOCK HELD")
    if action == "FOCUS DONE":
        return Look("happy", you, caption="FOCUS DONE!", bounce=True)
    if action == "BREAK DONE":
        return Look("happy", you, caption="BREAK OVER", bounce=True)
    if action in ("WOULD LOCK", "LOCK SENT"):
        return Look("sleep", caption="TEST: WOULD LOCK" if action == "WOULD LOCK" else "LOCKED", extra="zzz")
    if locked:
        if "MATCH" in face or "CHECKING" in face:
            return Look("focused", you, caption="LOOKING FOR YOU")
        return Look("sleep", extra="zzz")
    if s.wave_hint:
        return Look("curious", you, 0.0)
    progress = s.focus_progress if (s.focus_progress is not None and math.isfinite(s.focus_progress)) else None
    wander = s.state is State.AWAY
    gx = 0.0 if wander else you
    gy = 0.0 if wander else (-0.9 if s.state is State.STOOD_UP else 0.1)
    if s.on_call:
        caption = f"ON CALL / {s.focus_label}" if s.focus_label else "ON CALL"
        return Look("calm", gx, gy, caption=caption, wander=wander, progress=progress if s.focus_label else None)
    if s.focus_label:
        if wander:
            return Look("calm", wander=True, caption=s.focus_label, progress=progress)
        mood = "happy" if s.focus_label.startswith("BREAK") else "focused"
        return Look(mood, gx, gy, caption=s.focus_label, progress=progress)
    if s.state is State.STOOD_UP:
        return Look("calm", you, -0.9)
    if s.state is State.AWAY:
        return Look("calm", wander=True)
    if getattr(s, "looking", False):
        return Look("pleased", you, 0.1)  # you're looking right at Buddy: it smiles at you
    return Look("calm", you, 0.1)


def _game_look(g, you: float) -> Look:
    """Rock, paper, scissors: Buddy's face for each part of a round."""
    if g.phase == "count":
        return Look("focused", you, caption=g.caption, game=g)
    if g.phase == "shoot":
        return Look("surprised", you, caption=g.caption, game=g)
    if g.phase == "over":
        if g.outcome == "you":
            return Look("happy", you, caption=g.caption, extra="heart", game=g)
        if g.outcome == "buddy":
            return Look("happy", you, caption=g.caption, bounce=True, game=g)
        return Look("sleepy", you, caption=g.caption, game=g)
    mood = {"you": "surprised", "buddy": "happy", "draw": "curious"}.get(g.outcome, "curious")
    return Look(mood, you, caption=g.caption, bounce=g.outcome == "buddy", game=g)


class Spring:
    """A value that chases a target on a springy curve. ratio under 1 overshoots a little."""

    def __init__(self, value: float, stiffness: float, ratio: float):
        self.value, self.speed = value, 0.0
        self.k, self.c = stiffness, 2 * math.sqrt(stiffness) * ratio

    def step(self, target: float, dt: float) -> float:
        while dt > 1e-6:
            h = min(dt, 0.02)
            self.speed += (self.k * (target - self.value) - self.c * self.speed) * h
            self.value += self.speed * h
            dt -= h
        return self.value


def energy_at(hour: float) -> float:
    """How awake Buddy is at this hour of the day (1 awake, lower is drowsy)."""
    if 7 <= hour < 21:
        return 1.0
    if 21 <= hour < 24:
        return 1.0 - 0.6 * (hour - 21) / 3
    if hour < 6:
        return 0.4
    return 0.4 + 0.6 * (hour - 6)  # waking up between 6 and 7


class EyeAnimator:
    """Turns Looks into frames, with springy blends, blinks, breathing, glances and a
    drifting mood. Works on numbers only: no pictures."""

    def __init__(self, rng: random.Random | None = None, mirror: bool = False, clock=time.localtime,
                 mouth: bool = True, mind=None):
        self.rng = rng or random.Random()
        self.mirror = mirror
        self.mouth = mouth
        self.mind = None
        if mind is not None and getattr(mind, "enabled", False):
            from .mind import Mind

            self.mind = Mind(mind, rng=self.rng, clock=clock, mirror=mirror)
        self.next_grin = 0.0
        self.clock = clock  # for the hour of the day
        self.last: float | None = None
        self.parts = {f: Spring(getattr(SHAPES["calm"], f), 140.0, 0.62) for f in FIELDS}
        self.gaze = (Spring(0.0, 260.0, 0.8), Spring(0.0, 260.0, 0.8))
        self.mood = "calm"  # the mood shown
        self.wanted = "calm"
        self.react_at = 0.0
        self.next_blink: float | None = None
        self.blink_at = float("-inf")
        self._blink_length = BLINK_SECONDS
        self.next_glance = 0.0
        self.glance = (0.0, 0.0)
        self.glance_until = 0.0
        self.cheer = 0.5  # drifts back to 0.5; up when you come back or wave
        self.last_state = None
        self.last_action = ""
        self.greet_until = 0.0

    def feel(self, snapshot, look: Look, now: float, dt: float) -> None:
        """Mood drift: cheer rises when you come back or wave, falls on face problems."""
        self.cheer += (0.5 - self.cheer) * min(1.0, dt / 120.0)
        state = snapshot.state
        if self.mind is None and self.last_state is State.AWAY and state is State.SEATED:
            self.cheer = min(1.0, self.cheer + 0.35)
            self.greet_until = now + 1.6  # a happy hop to welcome you back
        self.last_state = state
        action = snapshot.action if snapshot.action and now < snapshot.action_until else ""
        if action != self.last_action and action == "HELLO":
            self.cheer = 1.0
        self.last_action = action
        if look.mood in ("annoyed", "sad"):
            self.cheer = max(0.1, self.cheer - 0.3 * dt)

    def target(self, look: Look, now: float, react: bool = True) -> tuple[str, Shape, bool]:
        """The mood to show (after the react pause) and its shape, tuned by the drift.
        react=False: change straight away (the mind already timed it)."""
        if look.mood != self.wanted:
            self.wanted = look.mood
            # Look toward the cause first, unless it's falling asleep.
            self.react_at = now + (0.0 if look.mood in ("sleep", "sleepy") or not react else REACT_SECONDS)
        if now >= self.react_at:
            self.mood = self.wanted
        mood, bounce = self.mood, look.bounce
        if mood == "calm" and now < self.greet_until:
            mood, bounce = "happy", True
        elif self.mind is None and mood == "calm" and self.cheer > 0.65 and now >= self.next_grin:
            # In a good mood: a quick grin now and then.
            if self.next_grin:
                self.greet_until = now + 0.8
            self.next_grin = now + self.rng.uniform(8.0, 16.0)
        shape = SHAPES.get(mood, SHAPES["calm"])
        if mood == "calm":
            t = self.clock()
            energy = energy_at(t.tm_hour + t.tm_min / 60)
            shape = replace(shape, bottom=max(0.0, (self.cheer - 0.5) * 0.6), top=(1 - energy) * 0.55,
                            smile=0.2 + 0.6 * self.cheer)
        return mood, shape, bounce

    def render(self, snapshot, now: float):
        look = choose(snapshot, now, self.mirror)
        dt = 0.0 if self.last is None else max(0.0, min(0.5, now - self.last))
        self.last = now
        self.feel(snapshot, look, now, dt)
        nudge = self.mind.step(snapshot, look, now) if self.mind is not None else None
        if nudge is not None and nudge == type(nudge)():
            nudge = None
        if nudge is not None:
            look = replace(
                look,
                mood=nudge.mood or look.mood,
                caption=nudge.caption or look.caption,
                extra=nudge.extra or look.extra,
                bounce=look.bounce or nudge.bounce,
            )
            if nudge.glance is not None:
                look = replace(look, x=nudge.glance[0], y=nudge.glance[1], wander=False)
            if look.mood == "sleep":
                look = replace(look, x=0.0, y=0.3, wander=False)
        mood, goal, bounce = self.target(look, now, react=nudge is None)
        if nudge is not None and nudge.tilt:
            goal = replace(goal, tilt=goal.tilt + nudge.tilt)
        if dt == 0.0:  # first frame: start there
            for f in FIELDS:
                self.parts[f].value = getattr(goal, f)
        shape = Shape(**{f: self.parts[f].step(getattr(goal, f), dt) for f in FIELDS})

        # Where to look: the Look's target, wandering when nobody is there, and small
        # glances now and then while you sit with a calm face.
        tx, ty = look.x, look.y
        steered = nudge is not None and nudge.glance is not None
        if not steered and (look.wander or (mood == "calm" and not look.caption)):
            if now >= self.next_glance:
                if look.wander:
                    slow = 3.0 if nudge is not None and nudge.wander_slow else 1.0
                    self.glance = (self.rng.uniform(-1, 1), self.rng.uniform(-0.6, 0.6))
                    self.glance_until = self.next_glance = now + self.rng.uniform(1.5, 4.0) * slow
                else:
                    self.glance = (self.rng.uniform(-0.45, 0.45), self.rng.uniform(-0.3, 0.25))
                    self.glance_until = now + self.rng.uniform(0.5, 1.1)
                    self.next_glance = now + self.rng.uniform(3.0, 8.0)
            if now < self.glance_until:
                if look.wander:
                    tx, ty = self.glance
                else:
                    tx, ty = tx + self.glance[0], ty + self.glance[1]
        x = self.gaze[0].step(tx, dt) if dt else tx
        y = self.gaze[1].step(ty, dt) if dt else ty
        if not dt:
            self.gaze[0].value, self.gaze[1].value = tx, ty
        # Fast eye moves stretch the eyes along the move a little.
        stretch = min(4.0, 0.0625 * math.hypot(self.gaze[0].speed * REACH_X, self.gaze[1].speed * REACH_Y))

        openness = self._blink(now, shape)
        if nudge is not None and nudge.blink_from is not None:
            from .mind import slow_blink_openness

            openness = min(openness, slow_blink_openness(now - nudge.blink_from))
        breath = math.sin(now * 2 * math.pi / 4.0)  # one slow breath in 4 s
        shape = replace(shape, h=shape.h * (1.0 + 0.03 * breath))
        if look.extra == "hand":  # saying hi: the mouth chatters
            shape = replace(shape, gape=0.25 + 0.6 * abs(math.sin(now * 11)))
        return draw_shape(look, shape, x, y + 0.08 * breath, openness, now, stretch=stretch, bounce=bounce,
                          mouth=self.mouth)

    def _blink(self, now: float, shape: Shape) -> float:
        """1 open, 0 shut. Shuts quickly, opens a little slower; sometimes blinks twice."""
        if self.next_blink is None:
            self.next_blink = now + self.rng.uniform(2.0, 5.0)
        if now >= self.next_blink:
            self.blink_at = self.next_blink
            t = self.clock()
            tired = 1.0 / max(0.4, energy_at(t.tm_hour + t.tm_min / 60))
            if self.rng.random() < 0.22:
                self.next_blink = now + BLINK_SECONDS + 0.12  # a double blink
            else:
                self.next_blink = now + self.rng.uniform(2.5, 6.5)
            self._blink_length = BLINK_SECONDS * (1.6 if tired > 1.5 else 1.0)
        into = now - self.blink_at
        if into >= self._blink_length or shape.closed > 0.9:
            return 1.0
        shut = self._blink_length * 0.35
        if into < shut:
            return 1.0 - (into / shut) ** 2
        u = (into - shut) / (self._blink_length - shut)
        return 1.0 - (1.0 - u) ** 2


def _hand(d, now: float) -> None:
    """A small hand at the right edge, waving about its wrist."""
    angle = math.radians(25 * math.sin(now * 2 * math.pi * 2.0))  # two waves a second
    wx, wy = 117, 30

    def at(px, py):  # a point on the upright hand, turned about the wrist
        return (wx + px * math.cos(angle) - py * math.sin(angle), wy + px * math.sin(angle) + py * math.cos(angle))

    d.polygon([at(-5, 0), at(5, 0), at(5, -9), at(-5, -9)], fill=1)  # palm
    for fx, length in ((-4, 7), (-1, 9), (2, 8), (5, 6)):
        d.line([at(fx, -9), at(fx, -9 - length)], fill=1, width=2)  # fingers
    d.line([at(-5, -4), at(-9, -8)], fill=1, width=2)  # thumb


def _note(d, now: float) -> None:
    """A music note hopping at the right edge."""
    top = 8 + round(3 * abs(math.sin(now * math.pi * 2)))
    d.ellipse((110, top + 12, 117, top + 17), fill=1)
    d.line((116, top, 116, top + 15), fill=1, width=2)
    d.line((116, top, 122, top + 4), fill=1, width=2)


def _heart(d, now: float) -> None:
    """A heart beating at the top right."""
    beat = 1.0 + 0.25 * max(0.0, math.sin(now * 2 * math.pi * 1.6)) ** 4
    cx, cy, r = 117, 9, 3.2 * beat
    d.ellipse((cx - 2 * r, cy - r, cx, cy + r), fill=1)
    d.ellipse((cx, cy - r, cx + 2 * r, cy + r), fill=1)
    d.polygon([(cx - 2 * r + 0.3, cy + 0.6), (cx + 2 * r - 0.3, cy + 0.6), (cx, cy + 2.6 * r)], fill=1)


def _sweat(d, now: float, right: int, top: int) -> None:
    """A drop sliding down beside the right eye."""
    fall = (now * 6) % 14
    x, y = right + 4, top + 2 + fall
    d.polygon([(x, y - 4), (x - 2.5, y + 1), (x + 2.5, y + 1)], fill=1)
    d.ellipse((x - 2.5, y - 1, x + 2.5, y + 3), fill=1)


def _zzz(d, now: float) -> None:
    """Little Z's drifting up and away at the top right."""
    from .display import _text

    for i in range(2):
        rise = ((now * 0.8 + i * 0.5) % 1.0)
        _text(d, "Z", 106 + round(10 * rise), 14 - round(14 * rise))


def _throw(d, throw: str, cx: float, cy: float, mirror: bool = False) -> None:
    """A small rock (fist), paper (flat hand) or scissors (two fingers) about 18 pixels
    tall, centred on (cx, cy). mirror: the thumb on the other side."""
    side = -1 if mirror else 1
    if throw == "rock":
        d.rounded_rectangle((cx - 7, cy - 3, cx + 7, cy + 8), radius=3, fill=1)
        for k in (-5, -2, 1, 4):  # four knuckles along the top
            d.ellipse((cx + k - 2, cy - 7, cx + k + 2, cy - 2), fill=1)
        for k in (-3, 0, 3):  # gaps between the curled fingers
            d.line((cx + k, cy - 6, cx + k, cy), fill=0)
        d.line((cx - 6 * side, cy + 3, cx + 2 * side, cy + 3), fill=0)  # the thumb across
    elif throw == "paper":
        d.rectangle((cx - 6, cy - 1, cx + 6, cy + 8), fill=1)
        for fx, length in ((-5, 6), (-2, 8), (1, 8), (4, 6)):
            d.line((cx + fx * side, cy - 1, cx + fx * side, cy - 1 - length), fill=1, width=2)
        d.line((cx - 6 * side, cy + 3, cx - 10 * side, cy - 1), fill=1, width=2)  # thumb
    elif throw == "scissors":
        d.rounded_rectangle((cx - 6, cy + 1, cx + 6, cy + 9), radius=3, fill=1)
        d.line((cx - 2, cy + 1, cx - 7, cy - 9), fill=1, width=3)
        d.line((cx + 2, cy + 1, cx + 7, cy - 9), fill=1, width=3)


def _game(d, g, now: float) -> None:
    """Rock, paper, scissors: Buddy's throw on the right, yours on the left, and the
    score in the top corners. During the count, Buddy pumps a fist."""
    from .display import _text

    if g.phase == "count":
        into = g.beat_progress  # a pump each count word, synced to round_start
        _throw(d, "rock", 114, 24 + round(5 * math.sin(into * math.pi)))
    elif g.buddy:
        _throw(d, g.buddy, 114, 24)
    if g.you and g.phase in ("result", "over"):
        _throw(d, g.you, 13, 24, mirror=True)
    elif g.phase in ("shoot", "result"):
        _text(d, "?", 10, 18)
    _text(d, str(g.you_score), 2, 1)
    _text(d, str(g.buddy_score), 121, 1)


def _mark(d, now: float, mark: str) -> None:
    """A bobbing ? or ! at the top right."""
    from .display import _text

    _text(d, mark, 116, 2 + round(2 * math.sin(now * 2 * math.pi)))


def _eye(d, box: tuple[float, float, float, float], shape: Shape, side: int) -> None:
    """One eye: a rounded block, then lids cut away from above and below."""
    left, top, right, bottom = (round(v) for v in box)
    h = bottom - top
    if h < 4 or shape.closed > 0.6:
        mid = bottom - 3 if shape.closed > 0.6 else (top + bottom) // 2
        d.rounded_rectangle((left, mid - 1, right, mid + 1), radius=1, fill=1)
        return
    d.rounded_rectangle((left, top, right, bottom), radius=min(RADIUS, h // 2), fill=1)
    # Top lid: a straight edge, lower at the outside for a positive slant.
    lid = shape.top * h
    tilt = shape.slant * h * 0.5
    inner, outer = (right, left) if side < 0 else (left, right)
    lid_inner, lid_outer = top + lid - tilt, top + lid + tilt
    if max(lid_inner, lid_outer) > top + 0.5:
        d.polygon([(inner, top - 2), (outer, top - 2), (outer, lid_outer), (inner, lid_inner)], fill=0)
    # Cheeks: an arch pushed up from below leaves a smiling eye.
    if shape.bottom > 0.02:
        rise = shape.bottom * h
        d.ellipse((left - 6, bottom - rise, right + 6, bottom + h), fill=0)


def _winked(d, box) -> None:
    """A shut eye curved up like a happy "^", for a wink."""
    left, top, right, bottom = box
    mid = (top + bottom) / 2
    d.arc((left + 1, mid - 5, right - 1, mid + 13), 200, 340, fill=1, width=4)


def _mouth(d, shape: Shape, cx: float, cy: float) -> None:
    """A small mouth: a curve that smiles or frowns, filled in when it's open."""
    half = max(2.0, shape.mw / 2)
    depth = 4.0 * shape.smile  # the middle sits this far below the corners
    roundish = max(0.0, 1.0 - abs(shape.smile))  # an open straight mouth is an "o"
    steps = [i / 8 - 1 for i in range(17)]  # -1 to 1 across the mouth

    def bow(u):
        return max(0.0, 1 - u * u)

    lower = [(cx + u * half, cy + depth * bow(u) + 5.5 * shape.gape * bow(u) ** 0.6) for u in steps]
    if shape.gape < 0.15:  # shut: a curved band two pixels thick
        d.polygon(lower + [(px, py - 2.2) for px, py in reversed(lower)], fill=1)
        return
    upper = [(cx + u * half, cy + 0.35 * depth * bow(u) - 3 * shape.gape * roundish * bow(u) ** 0.5)
             for u in reversed(steps)]
    d.polygon(lower + upper, fill=1)


def draw_shape(look: Look, shape: Shape, x: float, y: float, openness: float = 1.0, now: float = 0.0,
               stretch: float = 0.0, bounce: bool | None = None, mouth: bool = True):
    """A new 128 x 64 one-bit Pillow image of the eyes, extras and caption."""
    from PIL import Image, ImageDraw

    from .display import _text, text_width

    image = Image.new("1", (128, 64))
    d = ImageDraw.Draw(image)
    x, y = max(-1.15, min(1.15, x)), max(-1.15, min(1.15, y))
    dx, dy = x * REACH_X, y * REACH_Y
    if look.game is not None:
        dx = max(-3.0, min(3.0, dx))  # keep clear of the throws at both edges
    hop = 0.0
    if look.bounce if bounce is None else bounce:
        phase = (now * 1.5) % 1.0
        hop = 5 * math.sin(phase * math.pi)  # up and down, a hop and a half a second
        if phase < 0.12 or phase > 0.88:
            stretch -= 3  # squashed as it lands
        else:
            stretch += 1.5  # stretched in the air
        dy -= hop
    extra = look.extra or ("zzz" if look.mood == "sleep" else "")
    if look.game is not None:
        extra = ""  # the throws use both edges
    elif extra in ("hand", "note", "heart", "question", "bang", "zzz"):
        dx -= 8  # make room at the right edge
    right_edge, eye_top = 0, 0
    for side, cx in ((-1, LEFT_X), (1, RIGHT_X)):
        grow = 1.0 + shape.lean * (1 if side * x > 0.15 else -1 if side * x < -0.15 else 0)
        w = shape.w * grow - stretch * 0.5 + (1 - openness) * 3  # blinks squash wider
        h = shape.h * grow * openness + stretch
        cy = EYES_Y + dy + (-shape.tilt / 2 if side < 0 else shape.tilt / 2)
        box = (cx + dx - w / 2, cy - h / 2, cx + dx + w / 2, cy + h / 2)
        if look.wink and side < 0:
            _winked(d, box)
        else:
            _eye(d, box, shape, side)
        right_edge, eye_top = max(right_edge, round(box[2])), round(box[1])
    if mouth:
        _mouth(d, shape, (LEFT_X + RIGHT_X) / 2 + dx * MOUTH_FOLLOW, MOUTH_Y + dy * MOUTH_FOLLOW - 0.4 * stretch)

    if extra == "hand":
        _hand(d, now)
    elif extra == "note":
        _note(d, now)
    elif extra == "heart":
        _heart(d, now)
    elif extra == "sweat":
        _sweat(d, now, right_edge, eye_top)
    elif extra == "zzz":
        _zzz(d, now)
    elif extra == "question":
        _mark(d, now, "?")
    elif extra == "bang":
        _mark(d, now, "!")
    if look.game is not None:
        _game(d, look.game, now)
    if look.progress is not None and math.isfinite(look.progress):
        d.rectangle((14, CAPTION_Y - 5, 113, CAPTION_Y - 3), outline=1)
        d.rectangle((14, CAPTION_Y - 5, 14 + round(99 * max(0.0, min(1.0, look.progress))), CAPTION_Y - 3), fill=1)
    if look.caption:
        width = text_width(look.caption)
        left = max(0, (128 - min(width, 124)) // 2)
        if look.alert:
            d.rectangle((0, CAPTION_Y - 2, 127, 63), fill=1)
        _text(d, look.caption, left, CAPTION_Y, fill=0 if look.alert else 1, width=124)
    return image


def draw(look: Look, x: float, y: float, openness: float = 1.0, now: float = 0.0):
    """The eyes for a Look, at rest (no animation)."""
    return draw_shape(look, SHAPES.get(look.mood, SHAPES["calm"]), x, y, openness, now)
