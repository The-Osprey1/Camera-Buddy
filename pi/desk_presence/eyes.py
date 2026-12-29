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
LEFT_X, RIGHT_X, EYES_Y = 46, 82, 21
EYE_W, EYE_H, RADIUS = 25, 30, 7
REACH_X, REACH_Y = 16, 9
# The mouth sits centred under the eyes; it follows the gaze a little less than they do.
MOUTH_Y = 44
MOUTH_FOLLOW = 0.7
CAPTION_Y = 55
BLINK_SECONDS = 0.16
# A new mood waits this long while the eyes turn toward its cause: look first, then react.
REACT_SECONDS = 0.08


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
    "sleepy": Shape(top=0.60, slant=0.16, bottom=0.08, smile=0.0, mw=10),
    "sleep": Shape(closed=1.0, smile=0.0, gape=0.28, mw=6),
    "surprised": Shape(w=EYE_W + 3, h=EYE_H + 4, smile=0.0, gape=1.0, mw=9),
    "focused": Shape(top=0.28, slant=-0.10, bottom=0.20, smile=0.05, mw=10),
    "tired": Shape(top=0.48, slant=0.22, bottom=0.10, smile=-0.15, mw=10),
    "curious": Shape(lean=0.16, tilt=4.0, smile=0.25, gape=0.3, mw=9),
    "annoyed": Shape(top=0.36, slant=-0.52, smile=-0.6, mw=12),
    # You're looking straight at Buddy: soft smiling eyes and a closed smile.
    "pleased": Shape(bottom=0.30, smile=1.0, gape=0.0, mw=16),
    "sad": Shape(top=0.24, slant=0.56, h=EYE_H - 4, bottom=0.0, smile=-1.0, mw=14),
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
    # "question", "bang" (!), "zzz", "cup", "sparkle", "crown", or "hourglass".
    extra: str = ""
    progress: float | None = None  # a bar above the caption, for a gesture being held
    bounce: bool = False  # the eyes hop, for joy
    wink: bool = False  # the eye on the viewer's left shuts in a happy curve
    shake: bool = False  # brief horizontal confused eye-shake
    game: object = None  # rock, paper, scissors (games.GameView): throws drawn either side


# After a wave: Buddy waves back for HELLO_WAVE seconds, then shows the gesture guide,
# a line at a time. HELLO_SECONDS must match the app's.
HELLO_SECONDS = 11.0
HELLO_WAVE = 3.0
GUIDE = ("WAVE: SAY HI", "BOTH HANDS UP: PAUSE", "HAND AT EAR: MUSIC", "HOLD HAND UP: LOCK")
GUIDE_LINE_SECONDS = 2.0
HOLDING = {"hands_up": "HOLD FOR PAUSE", "phone": "HOLD FOR MUSIC", "lock": "HOLD TO LOCK",
           "game": "HOLD TO PLAY"}


def _is_finite(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def toward(look_x: float | None, mirror: bool = False) -> float:
    """Where on the screen to look for a person at picture position look_x (0 to 1).

    The camera sees from Buddy's side, so someone on the left of the picture is on
    Buddy's left, which is the viewer's right. `mirror` flips this, for a camera
    that flips its picture."""
    if look_x is None or not _is_finite(look_x):
        return 0.0
    x = (0.5 - float(look_x)) * 3.0
    return max(-1.0, min(1.0, -x if mirror else x))


def toward_y(look_y: float | None, state) -> float:
    """Vertical gaze toward a person at picture position look_y (0 to 1)."""
    if state is State.STOOD_UP:
        return -0.9
    if look_y is None or not _is_finite(look_y):
        return 0.1
    y = max(0.0, min(1.0, float(look_y)))
    return max(-0.75, min(0.75, (y - 0.45) * 2.0))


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
    raw_progress = getattr(s, "focus_progress", None)
    progress = raw_progress if (raw_progress is not None and math.isfinite(raw_progress)) else None

    game = getattr(s, "game", None)
    if game is not None:
        return _game_look(game, you)
    if s.holding == "hands_up" or (s.holding in HOLDING and not paused):
        caption = "HOLD TO RESUME" if s.holding == "hands_up" and paused else HOLDING[s.holding]
        return Look("focused", you, caption=caption, progress=s.hold)
    macro_holding = getattr(s, "macro_holding", "")
    if macro_holding and not paused:
        raw_macro = getattr(s, "macro_progress", None)
        macro_prog = float(raw_macro) if _is_finite(raw_macro) else None
        return Look("focused", you, caption=macro_holding, progress=macro_prog)
    if action == "HELLO" and now - (s.action_until - HELLO_SECONDS) < HELLO_WAVE:
        return Look("happy", you, caption="HI THERE!", extra="hand", bounce=True)
    if paused:
        return Look("happy", caption=f"PAUSED {math.ceil((s.pause_until - now) / 60)} MIN")
    if getattr(s, "quiet_hours", False):
        return Look("sleep", extra="zzz")
    if face in (
        "FACE REFUSED",
        "UNLOCK FAILED",
        "MANUAL UNLOCK NEEDED",
        "UNLOCK SKIPPED",
        "FACE NO MATCH",
        "FACE OFF BODY",
    ):
        mood = {"FACE REFUSED": "annoyed", "UNLOCK FAILED": "sad"}.get(face, "worried")
        shake = face in ("FACE NO MATCH", "FACE OFF BODY")
        return Look(mood, you, caption=_FACE_LABELS.get(face, face), alert=True, shake=shake)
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
        return Look("happy", you, caption="WINK!", wink=True, extra="sparkle")
    if action == "SMILE BACK":
        return Look("happy", you, caption="YOU SMILED!", extra="heart", bounce=True)
    if action == "BREAK TIME":
        return Look("sleepy", you, -0.2, caption="TIME FOR A BREAK?", extra="zzz")
    if action == "SIT UP URGENT":
        return Look("worried", you, -0.5, caption="SIT UP NOW!", extra="sweat", alert=True, shake=True)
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
        return Look("happy", you, caption="FOCUS DONE!", extra="sparkle", bounce=True)
    if action == "BREAK DONE":
        return Look("happy", you, caption="BREAK OVER", bounce=True)
    if action == "DRINK WATER":
        return Look("curious", you, caption="DRINK WATER", extra="cup")
    if action == "REST EYES 20S":
        return Look("pleased", you, caption="REST EYES 20S", extra="sparkle")
    if action == "BEDTIME":
        return Look("sleepy", you, caption="BEDTIME", extra="zzz")
    if action in ("FOCUS 25M", "FOCUS 45M"):
        return Look("focused", you, caption=action, extra="hourglass", progress=progress)
    if action == "SUMMARY":
        return Look("pleased", you, caption="SUMMARY")
    if action in ("WOULD LOCK", "LOCK SENT"):
        return Look("sleep", caption="TEST: WOULD LOCK" if action == "WOULD LOCK" else "LOCKED", extra="zzz")
    if locked:
        if face == "FACE NEED OFFLINE" and s.state is State.SEATED:
            return Look("worried", you, caption=_FACE_LABELS[face])
        if "MATCH" in face or "CHECKING" in face:
            return Look("focused", you, caption="LOOKING FOR YOU")
        return Look("sleep", extra="zzz")
    if s.wave_hint:
        return Look("curious", you, 0.0)
    raw_hand_x = getattr(s, "hand_x", None)
    if _is_finite(raw_hand_x) and 0.0 <= float(raw_hand_x) <= 1.0:
        hx = toward(float(raw_hand_x), mirror)
        hy = toward_y(getattr(s, "hand_y", None), State.SEATED)
        return Look("curious", hx, hy)
    wander = s.state is State.AWAY
    gx = 0.0 if wander else you
    gy = 0.0 if wander else toward_y(getattr(s, "look_y", None), s.state)
    posture_extra = "sweat" if getattr(s, "posture_warning", False) else ""
    if s.on_call:
        caption = f"ON CALL / {s.focus_label}" if s.focus_label else "ON CALL"
        return Look("calm", gx, gy, caption=caption, wander=wander, extra=posture_extra,
                    progress=progress if s.focus_label else None)
    if s.focus_label:
        if wander:
            return Look("calm", wander=True, caption=s.focus_label, extra=posture_extra, progress=progress)
        mood = "happy" if s.focus_label.startswith("BREAK") else "focused"
        return Look(mood, gx, gy, caption=s.focus_label,
                    extra=posture_extra if mood == "focused" else "", progress=progress)
    if s.state is State.STOOD_UP:
        return Look("calm", you, -0.9, extra=posture_extra)
    if s.state is State.AWAY:
        return Look("calm", wander=True, extra=posture_extra)
    if getattr(s, "looking", False):
        return Look("pleased", you, gy, extra=posture_extra)  # you're looking right at Buddy: it smiles at you
    return Look("calm", you, gy, extra=posture_extra)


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
        self.parts = {f: Spring(getattr(SHAPES["calm"], f), 240.0, 0.68) for f in FIELDS}
        self.gaze = (Spring(0.0, 420.0, 0.78), Spring(0.0, 420.0, 0.78))
        self.mood = "calm"  # the mood shown
        self.wanted = "calm"
        self.react_at = 0.0
        self.next_blink: float | None = None
        self.blink_at = float("-inf")
        self._blink_length = BLINK_SECONDS
        self._next_blink_length: float | None = None
        self._last_target = (0.0, 0.0)
        self.next_glance = 0.0
        self.glance = (0.0, 0.0)
        self.glance_until = 0.0
        self.cheer = 0.5  # drifts back to 0.5; up when you come back or wave
        self.activity_boost = 0.0  # 0..1; decays ~90s during stillness, boosts late-night wakefulness
        self._area_baseline: float | None = None
        self._near_engaged = 0.0
        self._last_look_xy: tuple[float, float] | None = None
        self._last_user_xy: tuple[float, float] | None = None
        self._last_looking = False
        self.last_state = None
        self.last_action = ""
        self.greet_until = 0.0

    def feel(self, snapshot, look: Look, now: float, dt: float) -> None:
        """Mood drift: cheer rises when you come back or wave, falls on face problems.
        Also tracks activity-aware wakefulness and seated proximity lean-in."""
        self.cheer += (0.5 - self.cheer) * min(1.0, dt / 120.0)
        if dt > 0.0:
            self.activity_boost *= math.exp(-dt / 90.0)
        state = snapshot.state
        if self.mind is None and self.last_state is State.AWAY and state is State.SEATED:
            self.cheer = min(1.0, self.cheer + 0.35)
            self.greet_until = now + 1.6  # a happy hop to welcome you back
        if self.last_state is State.AWAY and state in (State.SEATED, State.STOOD_UP):
            self.activity_boost = 1.0
        self.last_state = state
        action = snapshot.action if snapshot.action and now < snapshot.action_until else ""
        if action != self.last_action and action:
            self.activity_boost = min(1.0, self.activity_boost + 0.6)
            if action == "HELLO":
                self.cheer = 1.0
        self.last_action = action
        looking = bool(getattr(snapshot, "looking", False))
        if looking:
            self.activity_boost = max(self.activity_boost, 0.85 if not self._last_looking else 0.75)
        self._last_looking = looking
        raw_lx = getattr(snapshot, "look_x", None)
        raw_ly = getattr(snapshot, "look_y", None)
        if _is_finite(raw_lx):
            lx = float(raw_lx)
            ly = float(raw_ly) if _is_finite(raw_ly) else 0.45
            if self._last_look_xy is not None:
                shift = math.hypot(lx - self._last_look_xy[0], ly - self._last_look_xy[1])
                if shift >= 0.12:
                    self.activity_boost = min(1.0, self.activity_boost + 0.45)
            self._last_look_xy = (lx, ly)
        else:
            self._last_look_xy = None
        raw_area = getattr(snapshot, "person_area", None)
        area = float(raw_area) if _is_finite(raw_area) and float(raw_area) > 0.0 else None
        close = False
        if state is State.SEATED and area is not None:
            if self._area_baseline is None:
                self._area_baseline = area
            threshold = max(0.28, self._area_baseline * 1.35)
            close = area >= threshold
            if dt > 0.0:
                tau = 180.0 if close else 30.0
                self._area_baseline += (area - self._area_baseline) * min(1.0, dt / tau)
        target_near = 1.0 if close else 0.0
        if dt == 0.0:
            self._near_engaged = target_near
        else:
            self._near_engaged += (target_near - self._near_engaged) * min(1.0, dt / 0.25)
        if close:
            self.activity_boost = min(1.0, max(self.activity_boost, 0.5))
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
            energy = min(1.0, energy + (1.0 - energy) * 0.75 * self.activity_boost)
            shape = replace(shape, bottom=max(0.0, (self.cheer - 0.5) * 0.6), top=(1 - energy) * 0.55,
                            smile=0.2 + 0.6 * self.cheer)
        if self._near_engaged > 0.01 and mood not in ("sleep", "sleepy", "sad", "annoyed"):
            boost = 2.2 * self._near_engaged
            new_w = min(29.0, shape.w + boost)
            new_h = min(34.0, shape.h + boost)
            if mood == "calm":
                shape = replace(
                    shape,
                    w=new_w,
                    h=new_h,
                    bottom=min(0.45, shape.bottom + 0.12 * self._near_engaged),
                    smile=min(1.0, shape.smile + 0.15 * self._near_engaged),
                )
            else:
                shape = replace(shape, w=new_w, h=new_h)
        return mood, shape, bounce

    def render(self, snapshot, now: float):
        if not isinstance(now, (int, float)) or isinstance(now, bool) or not math.isfinite(now):
            now = 0.0 if self.last is None else self.last
        now = float(now)
        if self.last is not None and now < self.last:
            self.last = now
            self.blink_at = float("-inf")
            self.next_blink = None
            self.next_glance = now
            self.glance_until = now
            self.react_at = min(self.react_at, now)
            self.greet_until = min(self.greet_until, now)
            self.next_grin = 0.0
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

        # Cancel any random idle glance immediately when the user moves.
        if not look.wander and _is_finite(look.x) and _is_finite(look.y):
            ux, uy = float(look.x), float(look.y)
            if self._last_user_xy is not None:
                user_shift = math.hypot(ux - self._last_user_xy[0], uy - self._last_user_xy[1])
                if user_shift > 0.05:
                    self.glance_until = now
                    self.next_glance = max(self.next_glance, now + 3.0)
                    if user_shift > 0.12:
                        self.activity_boost = min(1.0, self.activity_boost + 0.5)
            self._last_user_xy = (ux, uy)
        else:
            self._last_user_xy = None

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
        # Occasional quick micro-blink after a big saccade for lifelike gaze shifts.
        saccade = math.hypot(tx - self._last_target[0], ty - self._last_target[1])
        self._last_target = (tx, ty)
        if (
            dt > 0.0
            and saccade > 0.65
            and shape.closed < 0.5
            and now - self.blink_at > 0.45
            and self.next_blink is not None
            and self.next_blink - now > 0.4
            and self.rng.random() < 0.25
        ):
            self.next_blink = now + 0.06
            self._next_blink_length = BLINK_SECONDS * 0.78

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
        breath_amp = 0.13 if shape.closed > 0.6 else 0.08
        return draw_shape(look, shape, x, y + breath_amp * breath, openness, now, stretch=stretch, bounce=bounce,
                          mouth=self.mouth)

    def _blink(self, now: float, shape: Shape) -> float:
        """1 open, 0 shut. Fast close, brief soft hold, slower ease-out open."""
        if self.next_blink is None:
            self.next_blink = now + self.rng.uniform(2.0, 5.0)
        if now >= self.next_blink:
            self.blink_at = self.next_blink
            t = self.clock()
            tired = 1.0 / max(0.4, energy_at(t.tm_hour + t.tm_min / 60))
            if self._next_blink_length is not None:
                self._blink_length = self._next_blink_length
                self._next_blink_length = None
                self.next_blink = now + self.rng.uniform(2.5, 6.5)
            elif self.rng.random() < 0.22:
                self._blink_length = BLINK_SECONDS * (1.6 if tired > 1.5 else 1.0)
                self.next_blink = now + BLINK_SECONDS + 0.12  # a double blink
            else:
                self._blink_length = BLINK_SECONDS * (1.6 if tired > 1.5 else 1.0)
                self.next_blink = now + self.rng.uniform(2.5, 6.5)
        into = now - self.blink_at
        if into < 0.0 or into >= self._blink_length or shape.closed > 0.9:
            return 1.0
        shut = self._blink_length * 0.30
        hold = self._blink_length * 0.42
        if into < shut:
            u = into / shut
            return 1.0 - u * u
        if into < hold:
            return 0.0
        u = (into - hold) / (self._blink_length - hold)
        return 1.0 - (1.0 - u) ** 2


def _hand(d, now: float) -> None:
    """Friendly waving palm at the right edge."""
    from . import oled_art

    oled_art.draw_hand(d, 109, 14, now)


def _note(d, now: float) -> None:
    """Bobbing eighth note at the right edge."""
    from . import oled_art

    oled_art.draw_note(d, 112, 6, now)


def _heart(d, now: float) -> None:
    """Pulsing heart at the top right."""
    from . import oled_art

    oled_art.draw_heart(d, 110, 2, now)


def _sweat(d, now: float, right: int, top: int) -> None:
    """A falling sweat drop sliding beside the right eye."""
    from . import oled_art

    oled_art.draw_sweat(d, min(118, right + 3), max(0, top), now)


def _zzz(d, now: float) -> None:
    """Floating staggered Zzz at the top right."""
    from . import oled_art

    oled_art.draw_zzz(d, 108, 1, now)


def _cup(d, now: float) -> None:
    """Steaming cup at the right edge."""
    from . import oled_art

    oled_art.draw_cup(d, 109, 14, now)


def _sparkle(d, now: float) -> None:
    """Twinkling four-point stars at the right edge."""
    from . import oled_art

    oled_art.draw_sparkle(d, 109, 6, now)


def _crown(d, now: float) -> None:
    """Victory crown at the top right."""
    from . import oled_art

    oled_art.draw_crown(d, 109, 2, now)


def _hourglass(d, now: float) -> None:
    """Animated focus hourglass at the right edge."""
    from . import oled_art

    oled_art.draw_hourglass(d, 111, 11, now)


def _throw(d, throw: str, cx: float, cy: float, mirror: bool = False) -> None:
    """Crisp 18x18 RPS gesture sprite centered on (cx, cy)."""
    from . import oled_art

    oled_art.draw_throw(d, round(cx - 9), round(cy - 9), throw, size=18, flip_x=mirror)


def _game(d, g, now: float) -> None:
    """Rock, paper, scissors: Buddy's throw on the right, yours on the left, and the
    score in the top corners. During the count, Buddy pumps a fist strictly by beat_progress."""
    from . import oled_art
    from .display import _text, text_width

    if g.phase == "count":
        into = g.beat_progress if math.isfinite(g.beat_progress) else 0.0
        _throw(d, "rock", 114, 24 + round(5 * math.sin(into * math.pi)))
    elif g.buddy:
        _throw(d, g.buddy, 114, 26 if g.phase == "over" else 24)
    if g.you and g.phase in ("result", "over"):
        _throw(d, g.you, 14, 26 if g.phase == "over" else 24, mirror=True)
    elif g.phase in ("shoot", "result"):
        _text(d, "?", 10, 18)
    _text(d, str(g.you_score), 2, 1)
    buddy_score = str(g.buddy_score)
    _text(d, buddy_score, 126 - text_width(buddy_score), 1)
    if g.phase == "over":
        if g.outcome == "you":
            oled_art.draw_crown(d, 10, 0, now)
            oled_art.draw_sparkle(d, 5, 37, now)
        elif g.outcome == "buddy":
            oled_art.draw_crown(d, 100, 0, now)
            oled_art.draw_sparkle(d, 106, 37, now)
    elif g.phase == "result":
        if g.outcome == "you":
            oled_art.draw_sparkle(d, 5, 35, now)
        elif g.outcome == "buddy":
            oled_art.draw_sparkle(d, 106, 35, now)


def _mark(d, now: float, mark: str) -> None:
    """A bobbing ? or ! at the top right."""
    from . import oled_art

    oled_art.draw_mark(d, 113, 2, now, kind=mark)


def _eye(d, box: tuple[float, float, float, float], shape: Shape, side: int) -> None:
    """One eye: a rounded block with lids, smooth cheeks, and a subtle catchlight notch."""
    left, top, right, bottom = (round(v) for v in box)
    w = right - left
    h = bottom - top
    if shape.closed > 0.6:
        # Soft relaxed sleeping eyelid with gently rounded downward curve.
        mid = bottom - 3
        cx = (left + right) / 2
        half_w = max(4.0, w * 0.44)
        pts = [(cx + (i / 4 - 1.0) * half_w, mid + 1.4 * (1.0 - (i / 4 - 1.0) ** 2)) for i in range(9)]
        d.line(pts, fill=1, width=3)
        for ex, ey in (pts[0], pts[-1]):
            d.ellipse((ex - 1, ey - 1, ex + 1, ey + 1), fill=1)
        return
    if h < 4:
        mid = (top + bottom) // 2
        d.rounded_rectangle((left, mid - 1, right, mid + 1), radius=1, fill=1)
        return
    d.rounded_rectangle((left, top, right, bottom), radius=min(RADIUS, max(1, h // 2), max(1, w // 2)), fill=1)
    # Top lid: a straight edge, lower at the outside for a positive slant.
    lid = shape.top * h
    tilt = shape.slant * h * 0.5
    inner, outer = (right, left) if side < 0 else (left, right)
    lid_inner = max(top - 1.0, min(bottom - 2.0, top + lid - tilt))
    lid_outer = max(top - 1.0, min(bottom - 2.0, top + lid + tilt))
    has_lid = max(lid_inner, lid_outer) > top + 0.5
    if has_lid:
        d.polygon([(inner, top - 2), (outer, top - 2), (outer, lid_outer), (inner, lid_inner)], fill=0)
    # Cheeks: a smooth arch pushed up from below leaves a smiling eye.
    if shape.bottom > 0.02:
        rise = shape.bottom * h
        pad = max(3, round(w * 0.2))
        d.ellipse((left - pad, bottom - rise, right + pad, bottom + max(h, 12)), fill=0)
    # Subtle catchlight notch on awake/open expressive eyes from a unified upper-left light.
    lid_clear = max(lid_inner, lid_outer) if has_lid else float(top)
    cheek_top = (bottom - shape.bottom * h) if shape.bottom > 0.02 else float(bottom)
    if shape.closed < 0.2 and shape.top < 0.25 and w >= 14 and (cheek_top - lid_clear) >= 12:
        hl_size = 1 if w <= 22 else 2  # crisp 2x2 catchlight on narrow/side-turn eyes, 3x3 otherwise
        hl_x = left + 4
        hl_y = round(lid_clear) + 4
        if hl_x + hl_size < right - 3 and hl_y + hl_size < cheek_top - 2:
            d.rectangle((hl_x, hl_y, hl_x + hl_size, hl_y + hl_size), fill=0)


def _winked(d, box) -> None:
    """A shut eye curved up like a cheerful '^', with smooth rounded ends."""
    left, top, right, bottom = box
    cx = (left + right) / 2
    mid = (top + bottom) / 2
    half_w = max(5.0, (right - left) * 0.42)
    arch_h = max(4.0, min(8.0, (bottom - top) * 0.28))
    pts = []
    for i in range(13):
        u = i / 6 - 1.0
        pts.append((cx + u * half_w, mid + arch_h * 0.45 - arch_h * (1.0 - u * u)))
    d.line(pts, fill=1, width=3)
    for ex, ey in (pts[0], pts[-1]):
        d.ellipse((ex - 1, ey - 1, ex + 1, ey + 1), fill=1)


def _mouth(d, shape: Shape, cx: float, cy: float) -> None:
    """A crisp expressive mouth: warm smiles, soft frowns, surprised 'o', and chatter."""
    half = max(2.0, shape.mw / 2)
    depth = 4.0 * shape.smile  # the middle sits this far below the corners
    roundish = max(0.0, 1.0 - abs(shape.smile))  # an open straight mouth is an "o"
    steps = [i / 8 - 1 for i in range(17)]  # -1 to 1 across the mouth

    def bow(u):
        return max(0.0, 1 - u * u)

    lower = [(cx + u * half, cy + depth * bow(u) + 5.5 * shape.gape * bow(u) ** 0.6) for u in steps]
    if shape.gape < 0.15:  # shut: a sleek 2px curved band with rounded tips
        d.polygon(lower + [(px, py - 2.1) for px, py in reversed(lower)], fill=1)
        for ex, ey in (lower[0], lower[-1]):
            d.ellipse((ex - 0.8, ey - 1.9, ex + 0.8, ey - 0.1), fill=1)
        return
    upper = [(cx + u * half, cy + 0.35 * depth * bow(u) - 3 * shape.gape * roundish * bow(u) ** 0.5)
             for u in reversed(steps)]
    d.polygon(lower + upper, fill=1)


_RIGHT_EXTRAS = ("hand", "note", "heart", "question", "bang", "zzz", "cup", "sparkle", "crown", "hourglass")


def draw_shape(look: Look, shape: Shape, x: float, y: float, openness: float = 1.0, now: float = 0.0,
               stretch: float = 0.0, bounce: bool | None = None, mouth: bool = True):
    """A new 128 x 64 one-bit Pillow image of the eyes, extras and caption."""
    from PIL import Image, ImageDraw

    from . import oled_art
    from .display import _text, text_width

    image = Image.new("1", (128, 64))
    d = ImageDraw.Draw(image)
    x, y = max(-1.15, min(1.15, x)), max(-1.15, min(1.15, y))
    dx, dy = x * REACH_X, y * REACH_Y
    if look.shake:
        dx += round(2.5 * math.sin(now * 28.0))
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
    elif extra in _RIGHT_EXTRAS:
        dx -= 8  # make room at the right edge
    right_edge, eye_top = 0, 0
    for side, cx in ((-1, LEFT_X), (1, RIGHT_X)):
        turn = side * x
        persp = 1.0 + (0.03 * abs(x) if turn > 0.15 else -0.05 * abs(x) if turn < -0.15 else 0.0)
        w_persp = 1.0 - (0.05 * abs(x) if turn < -0.15 else 0.0)
        grow = persp + shape.lean * (1 if turn > 0.15 else -1 if turn < -0.15 else 0)
        h_grow = min(1.14, grow)
        if abs(x) > 0.35 and shape.closed < 0.5:
            curiosity = min(1.0, (abs(x) - 0.35) / 0.65)
            if turn > 0:
                h_grow += 0.12 * curiosity
            elif turn < 0:
                h_grow -= 0.04 * curiosity
            h_grow = min(1.22, h_grow)
        w = shape.w * grow * w_persp - stretch * 0.5 + (1 - openness) * 3  # blinks squash wider
        h = shape.h * h_grow * openness + stretch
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
    elif extra == "cup":
        _cup(d, now)
    elif extra == "sparkle":
        _sparkle(d, now)
    elif extra == "crown":
        _crown(d, now)
    elif extra == "hourglass":
        _hourglass(d, now)
    elif extra == "question":
        _mark(d, now, "?")
    elif extra == "bang":
        _mark(d, now, "!")
    if look.game is not None:
        _game(d, look.game, now)
    if look.progress is not None and math.isfinite(look.progress):
        oled_art.draw_progress_bar(d, 14, CAPTION_Y - 6, 100, 4, look.progress)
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
