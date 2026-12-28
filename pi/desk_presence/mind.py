"""Buddy's mind: the small inner life that makes the eyes seem to think.

The eyes (eyes.py) already breathe, blink and follow you. The mind adds the parts that
make Buddy seem to notice, remember and have moods of its own:

- Greets you by how long you were gone: a soft look after a short step away, a happy
  hop after a break, a surprised then delighted welcome after hours or first thing in
  the day. Learns when you usually arrive (from habit history) and notices early/late
  arrivals or late-night returns.
- Dozes while you're away: sleepy lids after a few minutes, asleep after longer.
- Glances at things that turn up on the desk (a phone, a cup), then back at you.
- Slow-blinks back when you look at it for a while, the way a cat does.
- Daydreams now and then in long quiet spells, and does small idle quirks without
  repeating the same one twice in a row.
- Tilts its head with a "?" while it's unsure who you are.

The mind only changes the eyes when nothing more important is on screen: a caption,
countdown, alert, gesture, or game always wins. It never presses a key or changes a lock.
Everything here works from numbers and short labels only: no pictures, no faceprints,
no PIN, and no network access.
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass
from statistics import median

from .presence import State

# Greeting tiers, by how long you were gone.
BREAK_SECONDS = 10 * 60
LONG_SECONDS = 2 * 60 * 60
# New things on the desk: at most one glance this often.
THING_GAP_SECONDS = 5.0
# You have to look at Buddy this long before it slow-blinks back.
GAZE_SECONDS = 1.4
SLOW_BLINK_SECONDS = 1.3
QUIRKS = ("grin", "tilt", "look_down", "squint", "curious_peek")
UNSURE = ("FACE NOT FOUND", "FACE OFF BODY", "FACE NO MATCH")
HERE = (State.SEATED, State.STOOD_UP)


@dataclass(frozen=True)
class Nudge:
    """A small change to what the eyes would otherwise show."""

    mood: str = ""  # a mood to show instead ("" keeps the eyes' own)
    glance: tuple[float, float] | None = None  # look here instead (-1 to 1 each way)
    caption: str = ""
    extra: str = ""  # a drawing beside the eyes, as in eyes.Look
    bounce: bool = False
    tilt: float = 0.0  # extra head tilt in pixels
    blink_from: float | None = None  # a slow blink that started at this time
    wander_slow: bool = False  # glance about less often (dozing)


NOTHING = Nudge()


def _is_finite(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def slow_blink_openness(into: float) -> float:
    """1 open, 0 shut: lids close softly, rest a moment, then open slowly."""
    if not _is_finite(into) or into < 0 or into >= SLOW_BLINK_SECONDS:
        return 1.0
    if into < 0.45:
        return 1.0 - into / 0.45
    if into < 0.7:
        return 0.0
    return (into - 0.7) / (SLOW_BLINK_SECONDS - 0.7)


def _minutes(hhmm: str) -> float | None:
    if not isinstance(hhmm, str):
        return None
    try:
        hours, mins = hhmm.split(":")
        value = int(hours) * 60 + int(mins)
    except ValueError:
        return None
    return float(value) if 0 <= value < 24 * 60 else None


def usual_arrival(tracker, days: int = 14, min_days: int = 3) -> float | None:
    """When you usually first sit down (minutes after midnight), from habit history.

    Median of the last ``days`` saved days, excluding today. Returns None until there
    are at least ``min_days`` valid entries.
    """
    try:
        today = getattr(getattr(tracker, "today", None), "date", "")
        names = [d for d in tracker.days() if d != today][-days:]
    except Exception:
        return None
    times: list[float] = []
    for name in names:
        try:
            stats = tracker.load_day(name)
        except Exception:
            continue
        value = _minutes(getattr(stats, "first_at", "")) if stats is not None else None
        if value is not None:
            times.append(value)
    return float(median(times)) if len(times) >= min_days else None


class Mind:
    """Remembers what just happened and decides on small touches for the eyes."""

    def __init__(
        self,
        settings,
        rng: random.Random | None = None,
        clock=time.localtime,
        mirror: bool = False,
    ):
        self.s = settings
        self.rng = rng or random.Random()
        self.clock = clock
        self.mirror = mirror
        self.away_since: float | None = None
        self.plan: list[tuple[float, Nudge]] = []  # (end time, nudge), played in order
        self.seen: dict[str, float] = {}  # thing on the desk -> when last seen
        self.next_thing = 0.0
        self.looking_since: float | None = None
        self.next_slow_blink = 0.0
        self.quiet_since: float | None = None
        self.next_daydream: float | None = None
        self.next_quirk: float | None = None
        self.last_quirk = ""
        self.last_pick: dict[str, int] = {}
        self._last_now: float | None = None
        self._saw_countdown_at: float | None = None
        self._last_posture_fixed: float = 0.0
        self._last_state = None
        self._next_second_person_glance: float = 0.0
        self._was_looking: bool = False
        self._next_eye_contact_pulse: float = 0.0
        self._next_gaze_follow: float = 0.0

    def _play(self, now: float, steps: list[tuple[float, Nudge]], replace: bool = False) -> None:
        if self.plan and not replace:
            return
        self.plan, at = [], now
        for seconds, nudge in steps:
            at += max(0.0, float(seconds))
            self.plan.append((at, nudge))

    def _current(self, now: float) -> Nudge | None:
        while self.plan and now >= self.plan[0][0]:
            self.plan.pop(0)
        return self.plan[0][1] if self.plan else None

    def _pick(self, kind: str, options: list):
        choices = [i for i in range(len(options)) if i != self.last_pick.get(kind)] or [0]
        i = self.rng.choice(choices)
        self.last_pick[kind] = i
        return options[i]

    def _busy(self, now: float) -> None:
        self.quiet_since = now
        self.next_daydream = None

    def step(self, snapshot, look, now: float) -> Nudge:
        if not getattr(self.s, "enabled", False) or snapshot is None or look is None or not _is_finite(now):
            return NOTHING
        now = float(now)
        # Guard against backward clock jumps so plans/timers/memory never lock up.
        if self._last_now is not None and now < self._last_now:
            if self.away_since is not None and now < self.away_since:
                self.away_since = now
            if self.quiet_since is not None and now < self.quiet_since:
                self.quiet_since = now
            if self.looking_since is not None and now < self.looking_since:
                self.looking_since = now
            if self._saw_countdown_at is not None and now < self._saw_countdown_at:
                self._saw_countdown_at = None
            if self._last_posture_fixed > now:
                self._last_posture_fixed = 0.0
            self.plan.clear()
            self.seen.clear()
            self.next_thing = min(self.next_thing, now)
            self.next_slow_blink = min(self.next_slow_blink, now)
            self._next_second_person_glance = min(self._next_second_person_glance, now)
            self._next_eye_contact_pulse = min(self._next_eye_contact_pulse, now)
            self._next_gaze_follow = min(self._next_gaze_follow, now)
            self._was_looking = False
            self.next_daydream = None
            self.next_quirk = None
        self._last_now = now

        if getattr(snapshot, "lock_seconds", None) is not None:
            self._saw_countdown_at = now

        state = getattr(snapshot, "state", None)
        self._arrivals(snapshot, now)
        self._things(snapshot, now)
        free = (
            not getattr(look, "caption", "")
            and not getattr(look, "alert", False)
            and getattr(look, "mood", "") in ("calm", "pleased")
            and getattr(look, "game", None) is None
            and getattr(look, "progress", None) is None
        )
        if not free:
            self._busy(now)
            self.looking_since = None
            self._was_looking = False
            return NOTHING
        raw_fixed = getattr(snapshot, "posture_fixed_at", 0.0)
        if _is_finite(raw_fixed):
            fixed_at = float(raw_fixed)
            if fixed_at > 0.0 and fixed_at > self._last_posture_fixed:
                self._last_posture_fixed = fixed_at
                if state is State.SEATED:
                    self._play(now, [(1.1, Nudge(mood="happy", extra="sparkle", bounce=True))], replace=True)
        looking = bool(getattr(snapshot, "looking", False))
        rising_looking = looking and not self._was_looking
        self._was_looking = looking
        if looking:
            if self.looking_since is None:
                self.looking_since = now
        else:
            self.looking_since = None
        current = self._current(now)
        if current is not None:
            return current
        if state is State.AWAY:
            return self._doze(now)
        if state not in HERE:
            return NOTHING
        face_until = getattr(snapshot, "face_until", 0.0)
        face_result = getattr(snapshot, "face_result", "")
        face = face_result if face_result and _is_finite(face_until) and now < float(face_until) else getattr(snapshot, "face", "")
        if face in UNSURE:
            return Nudge(mood="curious", tilt=4.0, extra="question")
        if self._second_person_glance(snapshot, now):
            return self._current(now) or NOTHING
        if self._eye_contact_pulse(snapshot, now, rising_looking):
            return self._current(now) or NOTHING
        for idea in (self._slow_blink, self._gaze_follow, self._daydream, self._quirk):
            if idea(snapshot, now):
                return self._current(now) or NOTHING
        return NOTHING

    def _arrivals(self, s, now: float) -> None:
        state = getattr(s, "state", None)
        prev_state = self._last_state
        self._last_state = state
        if state is State.AWAY:
            if self.away_since is None:
                self.away_since = now
        elif state in HERE and self.away_since is not None:
            gone = max(0.0, now - self.away_since)
            self.away_since = None
            self._busy(now)
            phew = (
                self._saw_countdown_at is not None
                and 0.0 <= now - self._saw_countdown_at <= 2.0
                and gone < BREAK_SECONDS
            )
            self._saw_countdown_at = None
            if getattr(self.s, "greet_by_absence", False):
                if phew:
                    self._play(
                        now,
                        [
                            (0.35, Nudge(mood="surprised")),
                            (1.0, Nudge(mood="happy", bounce=True, extra="sparkle")),
                        ],
                        replace=True,
                    )
                else:
                    self._greet(s, gone, now)
        elif prev_state is State.SEATED and state is State.STOOD_UP:
            from .eyes import toward

            self._play(
                now,
                [(1.0, Nudge(mood="pleased", glance=(toward(getattr(s, "look_x", None), self.mirror), -0.85)))],
            )

    def _greet(self, s, gone: float, now: float) -> None:
        t = self.clock()
        today = getattr(s, "today_minutes", None)
        first_today = _is_finite(today) and float(today) < 1.0
        if gone < self.s.notice_seconds:
            steps = [(0.7, Nudge(mood="pleased"))]
        elif (t.tm_hour >= 23 or t.tm_hour < 5) and gone >= BREAK_SECONDS:
            steps = [
                (0.45, Nudge(mood="surprised")),
                (2.2, Nudge(mood="sleepy", caption="STILL UP?", extra="zzz")),
            ]
        elif first_today or gone >= LONG_SECONDS:
            usual = getattr(s, "usual_arrival", None)
            usual_val = float(usual) if _is_finite(usual) else None
            words = self._hello_words(t, usual_val, first_today)
            steps = [
                (0.45, Nudge(mood="surprised", extra="bang")),
                (2.4, Nudge(mood="happy", bounce=True, extra="heart", caption=words)),
            ]
        elif gone >= BREAK_SECONDS:
            steps = [(1.8, self._pick("back", [
                Nudge(mood="happy", bounce=True, extra="heart"),
                Nudge(mood="happy", bounce=True, extra="hand"),
                Nudge(mood="pleased", extra="heart"),
            ]))]
        else:
            steps = [(1.0, self._pick("short", [
                Nudge(mood="happy", bounce=True),
                Nudge(mood="pleased"),
                Nudge(mood="happy", tilt=3.0),
            ]))]
        self._play(now, steps, replace=True)

    def _hello_words(self, t, usual: float | None, first_today: bool) -> str:
        minute = t.tm_hour * 60 + t.tm_min
        if first_today and usual is not None:
            if minute < usual - self.s.early_minutes:
                return "EARLY TODAY!"
            if minute > usual + self.s.early_minutes:
                return "THERE YOU ARE!"
        if not first_today:
            return "WELCOME BACK!"
        if t.tm_hour < 12:
            return "GOOD MORNING!"
        if t.tm_hour < 17:
            return "GOOD AFTERNOON!"
        return "GOOD EVENING!"

    def _doze(self, now: float) -> Nudge:
        if self.away_since is None:
            return NOTHING
        gone = max(0.0, now - self.away_since) / 60.0
        sleep_after = getattr(self.s, "sleep_after_minutes", 0.0)
        doze_after = getattr(self.s, "doze_after_minutes", 0.0)
        if _is_finite(sleep_after) and 0 < float(sleep_after) <= gone:
            return Nudge(mood="sleep", extra="zzz")
        if _is_finite(doze_after) and 0 < float(doze_after) <= gone:
            return Nudge(mood="sleepy", wander_slow=True)
        return NOTHING

    def _things(self, s, now: float) -> None:
        if not getattr(self.s, "glance_at_things", False):
            return
        forget = getattr(self.s, "forget_seconds", 60.0)
        forget_s = float(forget) if _is_finite(forget) else 60.0
        raw_things = getattr(s, "things", ())
        if not isinstance(raw_things, (tuple, list)):
            return
        new = None
        for item in raw_things:
            if not isinstance(item, (tuple, list)) or len(item) != 3:
                continue
            label, x, y = item
            if not isinstance(label, str) or not _is_finite(x) or not _is_finite(y):
                continue
            last = self.seen.get(label)
            self.seen[label] = now
            if (last is None or now - last > forget_s) and new is None:
                new = (label, float(x), float(y))
        if new is None or self.away_since is not None or getattr(s, "state", None) not in HERE or now < self.next_thing:
            return
        from .eyes import toward

        label, x, y = new
        spot = (toward(max(0.0, min(1.0, x)), self.mirror), max(-1.0, min(1.0, (y - 0.5) * 2.0)))
        if label == "cell phone":
            after = Nudge(mood="curious", tilt=3.0, extra="question")
        elif label == "cup":
            after = Nudge(mood="pleased", extra="cup")
        else:
            after = Nudge(mood="pleased")
        self._play(now, [(0.9, Nudge(glance=spot)), (0.7, after)])
        self.next_thing = now + THING_GAP_SECONDS

    def _second_person_glance(self, s, now: float) -> bool:
        if getattr(s, "state", None) not in HERE or getattr(s, "second_person", False):
            return False
        sp_x = getattr(s, "second_person_x", None)
        if not _is_finite(sp_x) or not (0.0 <= float(sp_x) <= 1.0):
            return False
        if now < self._next_second_person_glance:
            return False
        from .eyes import toward

        self._next_second_person_glance = now + 4.0
        self._play(
            now,
            [(1.1, Nudge(mood="curious", glance=(toward(float(sp_x), self.mirror), -0.2), tilt=3.0))],
        )
        return True

    def _eye_contact_pulse(self, s, now: float, rising: bool) -> bool:
        if not rising or now < self._next_eye_contact_pulse:
            return False
        self._next_eye_contact_pulse = now + 15.0
        self._play(now, [(0.55, Nudge(mood="pleased", extra="sparkle"))])
        return True

    def _gaze_follow(self, s, now: float) -> bool:
        if getattr(s, "state", None) is not State.SEATED or getattr(s, "looking", False):
            return False
        raw_gaze = getattr(s, "user_gaze", None)
        if not isinstance(raw_gaze, tuple) or len(raw_gaze) != 2:
            return False
        gx, gy = raw_gaze
        if not _is_finite(gx) or not _is_finite(gy):
            return False
        gx, gy = float(gx), float(gy)
        if abs(gx) < 0.16 or now < self._next_gaze_follow:
            return False
        from .eyes import toward

        self._next_gaze_follow = now + self.rng.uniform(20.0, 35.0)
        spot_x = toward(max(0.0, min(1.0, 0.5 + gx)), self.mirror)
        spot_y = max(-0.6, min(0.6, gy * 1.5))
        self._play(now, [(1.1, Nudge(glance=(spot_x, spot_y)))])
        return True

    def _slow_blink(self, s, now: float) -> bool:
        if not self.s.slow_blink or not getattr(s, "looking", False):
            self.looking_since = None
            return False
        if self.looking_since is None:
            self.looking_since = now
        if now - self.looking_since < GAZE_SECONDS or now < self.next_slow_blink:
            return False
        self.next_slow_blink = now + self.rng.uniform(25.0, 45.0)
        self._play(now, [(SLOW_BLINK_SECONDS, Nudge(mood="pleased", blink_from=now))])
        return True

    def _daydream(self, s, now: float) -> bool:
        daydream_min = getattr(self.s, "daydream_after_minutes", 0.0)
        if not _is_finite(daydream_min):
            return False
        after = float(daydream_min) * 60.0
        if after <= 0 or getattr(s, "state", None) is not State.SEATED:
            return False
        if self.quiet_since is None:
            self.quiet_since = now
        if self.next_daydream is None:
            self.next_daydream = self.quiet_since + after
        if now < self.next_daydream:
            return False
        self.next_daydream = now + self.rng.uniform(0.5, 1.2) * after
        side = self.rng.choice((-1.0, 1.0))
        self._play(now, [(1.8, Nudge(glance=(0.7 * side, -0.8))), (0.5, Nudge(mood="pleased"))])
        return True

    def _quirk(self, s, now: float) -> bool:
        quirk_s = getattr(self.s, "quirk_seconds", 0.0)
        if not _is_finite(quirk_s) or float(quirk_s) <= 0:
            return False
        if self.next_quirk is None:
            self.next_quirk = now + self._gap()
        if now < self.next_quirk:
            return False
        self.next_quirk = now + self._gap()
        quirk = self.rng.choice([q for q in QUIRKS if q != self.last_quirk])
        self.last_quirk = quirk
        if quirk == "grin":
            steps = [(0.9, Nudge(mood="happy"))]
        elif quirk == "tilt":
            steps = [(1.3, Nudge(mood="curious", tilt=self.rng.choice((-4.0, 4.0))))]
        elif quirk == "look_down":
            steps = [(0.8, Nudge(glance=(self.rng.uniform(-0.3, 0.3), 0.85))), (0.4, Nudge(mood="pleased"))]
        elif quirk == "curious_peek":
            side = self.rng.choice((-1.0, 1.0))
            steps = [(1.2, Nudge(mood="curious", glance=(0.85 * side, 0.0), tilt=3.5 * side))]
        else:
            steps = [(1.0, Nudge(mood="pleased"))]
        self._play(now, steps)
        return True

    def _gap(self) -> float:
        from .eyes import energy_at

        t = self.clock()
        energy = max(0.4, energy_at(t.tm_hour + t.tm_min / 60))
        return self.rng.uniform(0.55, 1.55) * self.s.quirk_seconds / energy
