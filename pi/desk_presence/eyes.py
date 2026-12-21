"""Animated eyes for the OLED, the "eyes" display style.

Buddy looks at you while you sit, looks up when you stand, glances about when nobody is
there, looks worried at the door during the lock countdown, and sleeps while the PC is
locked. It blinks every few seconds. The idea of simple pupil-less eyes with moods comes
from the FluxGarage RoboEyes library for these screens; the drawing here is our own.

Everything here works from a display Snapshot (numbers and short labels only), so the
eyes can never see a picture, a faceprint or a PIN. A short caption under the eyes still
says what's happening when it matters (a countdown, a held lock, a problem).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from .presence import State

# Where the eyes sit on the 128 x 64 screen, and how far they can look.
LEFT_X, RIGHT_X, EYES_Y = 40, 88, 25
EYE_W, EYE_H, RADIUS = 34, 34, 8
REACH_X, REACH_Y = 13, 7
CAPTION_Y = 55
# How quickly the eyes turn to a new target (share of the way per second).
TURN_SPEED = 8.0
BLINK_SECONDS = 0.18


@dataclass(frozen=True)
class Look:
    mood: str  # calm, happy, worried, sleepy, sleep, surprised, focused, curious
    x: float = 0.0  # -1 (the viewer's left) to 1 (the viewer's right)
    y: float = 0.0  # -1 up to 1 down
    caption: str = ""
    alert: bool = False  # caption on a lit bar, for problems
    wander: bool = False  # nobody to look at: glance about
    extra: str = ""  # a little drawing beside the eyes: "hand" (waving) or "note" (music)
    progress: float | None = None  # a bar above the caption, for a gesture being held
    bounce: bool = False  # the eyes hop, for joy


# After a wave: Buddy waves back for HELLO_WAVE seconds, then shows the gesture guide,
# a line at a time. HELLO_SECONDS must match the app's.
HELLO_SECONDS = 11.0
HELLO_WAVE = 3.0
GUIDE = ("WAVE: SAY HI", "BOTH HANDS UP: PAUSE", "HAND AT EAR: MUSIC", "HOLD HAND UP: LOCK")
GUIDE_LINE_SECONDS = 2.0
HOLDING = {"hands_up": "HOLD FOR PAUSE", "phone": "HOLD FOR MUSIC", "lock": "HOLD TO LOCK"}


def toward(look_x: float | None, mirror: bool = False) -> float:
    """Where on the screen to look for a person at picture position look_x (0 to 1).

    The camera sees from Buddy's side, so someone on the left of the picture is on
    Buddy's left, which is the viewer's right. `mirror` flips this, for a camera
    that flips its picture."""
    if look_x is None:
        return 0.0
    x = (0.5 - look_x) * 2.5
    return max(-1.0, min(1.0, -x if mirror else x))


def choose(s, now: float, mirror: bool = False) -> Look:
    """The mood, gaze and caption for a watching-phase snapshot. Pure: no animation."""
    from .display import _FACE_LABELS

    face = s.face_result if s.face_result and now < s.face_until else s.face
    action = s.action if s.action and now < s.action_until else ""
    paused = s.pause_until is not None and now < s.pause_until
    you = toward(s.look_x, mirror)
    locked = s.pc_status in ("LOCKED", "LOCK_SCREEN")

    if s.holding == "hands_up" or (s.holding in HOLDING and not paused):
        caption = "HOLD TO RESUME" if s.holding == "hands_up" and paused else HOLDING[s.holding]
        return Look("focused", you, caption=caption, progress=s.hold)
    if action == "HELLO" and now - (s.action_until - HELLO_SECONDS) < HELLO_WAVE:
        return Look("happy", you, caption="HI THERE!", extra="hand", bounce=True)
    if paused:
        return Look("happy", caption=f"PAUSED {math.ceil((s.pause_until - now) / 60)} MIN")
    if face in ("FACE REFUSED", "UNLOCK FAILED", "MANUAL UNLOCK NEEDED", "UNLOCK SKIPPED"):
        return Look("worried", you, caption=_FACE_LABELS.get(face, face), alert=True)
    if action == "LOCK FAILED":
        return Look("worried", caption="LOCK FAILED", alert=True)
    if s.second_person:
        return Look("surprised", caption="SOMEONE BEHIND YOU", alert=True)
    if s.lock_seconds is not None:
        word = "TEST LOCK" if s.practice else "LOCK"
        return Look("worried", -1.0, 0.2, caption=f"{word} IN {max(0.0, s.lock_seconds):.1f}S")
    if action == "HELLO":
        elapsed = now - (s.action_until - HELLO_SECONDS)
        line = GUIDE[int((elapsed - HELLO_WAVE) // GUIDE_LINE_SECONDS) % len(GUIDE)]
        return Look("calm", you, caption=line)
    if action == "RESUMED":
        return Look("happy", you, caption="WATCHING AGAIN", bounce=True)
    if action == "PLAY/PAUSE":
        return Look("happy", you, caption="PLAY / PAUSE", extra="note")
    if face in ("WOULD UNLOCK", "UNLOCKED", "UNLOCKING"):
        return Look("happy", you, caption=_FACE_LABELS.get(face, face))
    if s.state is State.TOO_DARK:
        return Look("sleepy", caption="TOO DARK TO SEE")
    if action == "HELD: TYPING":
        return Look("curious", you, caption="TYPING: LOCK HELD")
    if action in ("WOULD LOCK", "LOCK SENT"):
        return Look("sleep", caption="TEST: WOULD LOCK" if action == "WOULD LOCK" else "LOCKED")
    if locked:
        if "MATCH" in face or "CHECKING" in face:
            return Look("focused", you, caption="LOOKING FOR YOU")
        return Look("sleep")
    if s.wave_hint:
        return Look("curious", you, 0.0)
    if s.state is State.STOOD_UP:
        return Look("calm", you, -0.9)
    if s.state is State.AWAY:
        return Look("calm", wander=True)
    return Look("calm", you, 0.1)


class EyeAnimator:
    """Turns Looks into frames: smooth turns, blinks, and idle glances. Numbers only."""

    def __init__(self, rng: random.Random | None = None, mirror: bool = False):
        self.rng = rng or random.Random()
        self.mirror = mirror
        self.x = self.y = 0.0
        self.last: float | None = None
        self.next_blink: float | None = None
        self.next_glance = 0.0
        self.glance = (0.0, 0.0)

    def render(self, snapshot, now: float):
        look = choose(snapshot, now, self.mirror)
        dt = 0.0 if self.last is None else max(0.0, min(1.0, now - self.last))
        self.last = now

        tx, ty = look.x, look.y
        if look.wander:
            if now >= self.next_glance:
                self.glance = (self.rng.uniform(-1, 1), self.rng.uniform(-0.6, 0.6))
                self.next_glance = now + self.rng.uniform(1.5, 4.0)
            tx, ty = self.glance
        share = min(1.0, dt * TURN_SPEED) if dt else 1.0
        self.x += (tx - self.x) * share
        self.y += (ty - self.y) * share

        if self.next_blink is None:
            self.next_blink = now + self.rng.uniform(2.0, 6.0)
        openness = 1.0
        if now >= self.next_blink:
            into = now - self.next_blink
            if into >= BLINK_SECONDS:
                self.next_blink = now + self.rng.uniform(2.5, 6.5)
            else:
                openness = abs(into / BLINK_SECONDS * 2 - 1)  # 1 to 0 and back to 1
        return draw(look, self.x, self.y, openness, now)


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


def draw(look: Look, x: float, y: float, openness: float = 1.0, now: float = 0.0):
    """A new 128 x 64 one-bit Pillow image of the eyes and caption."""
    from PIL import Image, ImageDraw

    from .display import _text, text_width

    image = Image.new("1", (128, 64))
    d = ImageDraw.Draw(image)
    dx, dy = round(x * REACH_X), round(y * REACH_Y)
    if look.bounce:
        dy -= round(4 * abs(math.sin(now * math.pi * 3)))
    if look.extra:
        dx -= 8  # make room at the right edge
    mood = look.mood

    for side, cx in ((-1, LEFT_X), (1, RIGHT_X)):
        cx, cy = cx + dx, EYES_Y + dy
        w, h = EYE_W, EYE_H
        if mood == "surprised":
            w, h = EYE_W + 6, EYE_H + 6
        elif mood == "sleepy":
            h = 10
        elif mood == "focused":
            h = 16
        elif mood == "curious":
            # The eye on the side it looks toward opens wider.
            h = EYE_H + 4 if side * x > 0.2 else EYE_H - 8
        if mood == "sleep":
            d.rectangle((cx - w // 2, cy + 6, cx + w // 2, cy + 8), fill=1)
            continue
        h = max(2, round(h * openness))
        box = (cx - w // 2, cy - h // 2, cx + w // 2, cy + h // 2)
        d.rounded_rectangle(box, radius=min(RADIUS, h // 2), fill=1)
        if mood == "happy" and h > 8:
            # Cheeks push up from below, leaving smiling arches.
            d.ellipse((box[0] - 6, cy - h // 6, box[2] + 6, box[3] + h), fill=0)
        elif mood == "worried" and h > 8:
            # Eyelids sloping down toward the outside, like raised inner brows.
            inner, outer = (box[2], box[0]) if side < 0 else (box[0], box[2])
            d.polygon([(outer, box[1] + h // 3), (outer, box[1] - 1), (inner, box[1] - 1)], fill=0)

    if mood == "sleep":
        _text(d, "Z", 108 + dx // 2, 8)
        _text(d, "Z", 116 + dx // 2, 2)

    if look.extra == "hand":
        _hand(d, now)
    elif look.extra == "note":
        _note(d, now)
    if look.progress is not None:
        d.rectangle((14, CAPTION_Y - 5, 113, CAPTION_Y - 3), outline=1)
        d.rectangle((14, CAPTION_Y - 5, 14 + round(99 * max(0.0, min(1.0, look.progress))), CAPTION_Y - 3), fill=1)
    if look.caption:
        width = text_width(look.caption)
        left = max(0, (128 - min(width, 124)) // 2)
        if look.alert:
            d.rectangle((0, CAPTION_Y - 2, 127, 63), fill=1)
        _text(d, look.caption, left, CAPTION_Y, fill=0 if look.alert else 1, width=124)
    return image
