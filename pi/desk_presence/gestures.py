"""Hand gestures, read from the same body points the camera already reports.

The pose model has no finger points, only wrists, elbows, shoulders and the head, so
every gesture is a whole-arm one. Sizes are measured in shoulder widths, so they work
near or far from the camera (the PosePIE project does the same). To keep a stray
stretch or a scratch from setting one off:

- each pose has to be held for a moment (a wave has to swing back and forth),
- only the person nearest the camera counts,
- a point that flickers out for a moment (the camera often loses a wrist or a shoulder
  for a frame or two) is taken as still where it was, for `grace_seconds`,
- after a gesture, nothing fires for `cooldown_seconds`, and the same gesture can't fire
  again until you've lowered your hands.

Gestures:
- wave: a raised hand swinging side to side. Buddy waves back and shows what it can do.
  When the camera reports no raised wrist (common on the desk robot, which looks up
  at you), a hand moving back and forth beside your head counts too (motion.py).
- hands_up: both hands above your head, held for a second. Pauses or resumes.
- phone: a hand at your ear, held for a second (as when you take a call). Play/pause.
- lock: one hand raised straight up and kept still for two seconds. Locks the PC now.
"""

from __future__ import annotations

import math
from collections import deque

from .config import GestureSettings
from .motion import MotionWave
from .pose import LEFT_EAR, LEFT_SHOULDER, NOSE, RIGHT_EAR, RIGHT_SHOULDER, Person

LEFT_ELBOW, RIGHT_ELBOW, LEFT_WRIST, RIGHT_WRIST = 7, 8, 9, 10
ARMS = (LEFT_ELBOW, RIGHT_ELBOW, LEFT_WRIST, RIGHT_WRIST)
SIDES = ((LEFT_WRIST, LEFT_ELBOW, LEFT_SHOULDER, LEFT_EAR), (RIGHT_WRIST, RIGHT_ELBOW, RIGHT_SHOULDER, RIGHT_EAR))

# A wave: this many changes of direction, each a swing of at least WAVE_SWING shoulder
# widths, within WAVE_SECONDS.
WAVE_TURNS = 2
WAVE_SWING = 0.25
WAVE_SECONDS = 3.0
# A hand at your ear: wrist within this many shoulder widths of an ear.
EAR_REACH = 0.4
# A still raised hand moves less than this many shoulder widths while held.
STILL = 0.3
# A wrist must stay raised this long before replacing motion-based wave tracking,
# so a single noisy wrist guess doesn't wipe out a wave in progress.
WRIST_TAKEOVER_SECONDS = 0.2
# Shoulder width is about this many times the distance between the ears, and the
# shoulders sit about this many shoulder widths below the nose. Used when the camera
# misses a shoulder (sitting close, they're often at the picture's bottom edge).
EARS_TO_SHOULDERS = 2.5
NOSE_TO_SHOULDERS = 0.67


def _point(p: Person, i: int, score: float) -> tuple[float, float] | None:
    x, y, s = p.keypoints[i]
    return (x, y) if s >= score else None


def pose_of(p: Person, score: float) -> tuple[str | None, float | None, list]:
    """The held pose ("hands_up", "phone", "lock" or None), the shoulder width, and for
    each side the raised wrist's x (or None), for the wave."""
    ls, rs = _point(p, LEFT_SHOULDER, score), _point(p, RIGHT_SHOULDER, score)
    le, re = _point(p, LEFT_EAR, score), _point(p, RIGHT_EAR, score)
    nose = _point(p, NOSE, score)
    if ls is not None and rs is not None:
        width = math.dist(ls, rs)
        shoulder_y = (ls[1] + rs[1]) / 2
    elif le is not None and re is not None and (ls or rs or nose):
        width = EARS_TO_SHOULDERS * math.dist(le, re)
        shoulder_y = (ls or rs)[1] if (ls or rs) else nose[1] + NOSE_TO_SHOULDERS * width
    else:
        return None, None, [None, None]
    if width < 0.03:
        return None, None, [None, None]  # side-on, or too far away to judge
    head_y = nose[1] if nose else shoulder_y - 0.6 * width

    raised, above_head, at_ear = [], [], 0
    for wrist_i, elbow_i, _shoulder_i, _ear_i in SIDES:
        wrist, elbow = _point(p, wrist_i, score), _point(p, elbow_i, score)
        up = wrist is not None and wrist[1] < shoulder_y - 0.2 * width and (elbow is None or wrist[1] < elbow[1])
        raised.append(wrist[0] if up else None)
        # Well above the head, so hands resting on or behind your head don't count.
        above_head.append(wrist is not None and wrist[1] < head_y - 0.6 * width)
        if wrist is not None and wrist[1] < shoulder_y - 0.2 * width:
            for ear_i in (LEFT_EAR, RIGHT_EAR):
                ear = _point(p, ear_i, score)
                if ear is not None and math.dist(wrist, ear) < EAR_REACH * width:
                    at_ear += 1
                    break
    if all(above_head):
        pose = "hands_up"
    elif at_ear == 1:
        pose = "phone"  # one hand only: both hands by your head is leaning back
    elif sum(above_head) == 1 and nose is not None and any(
        up and abs(_point(p, wrist_i, score)[0] - nose[0]) > 0.35 * width
        for up, (wrist_i, *_rest) in zip(above_head, SIDES)
    ):
        pose = "lock"  # an arm straight up beside your head, not a hand on top of it
    else:
        pose = None
    return pose, width, raised


class GestureDetector:
    def __init__(self, settings: GestureSettings, min_score: float = 0.3):
        self.s = settings
        self.score = min_score
        self.pose: str | None = None
        self.pose_since = 0.0
        self.pose_xs: list[float] = []  # the raised wrist's x while holding "lock"
        self.fired_pose: str | None = None  # held pose that already fired; lower hands to rearm
        self.quiet_until = float("-inf")
        self.pose_seen = float("-inf")  # last frame the held pose was really seen
        self.person_seen = float("-inf")
        self.wrist_since: float | None = None
        self.points: dict[int, tuple[float, float, float]] = {}  # index: (x, y, when seen)
        self.motion = MotionWave(min_score)
        # For the wave, per side: recent turns, the swing in progress, and last frame raised.
        self.turns: list[deque[float]] = [deque(), deque()]
        self.extreme: list[float | None] = [None, None]
        self.heading: list[int] = [0, 0]
        self.wave_seen: list[float] = [float("-inf"), float("-inf")]

    def update(self, person: Person | None, now: float, image=None) -> str | None:
        """The gesture made in this frame, if one was completed. image: the camera's
        picture, when there is one, for the wave seen as movement."""
        if not self.s.enabled:
            return None
        if person is None:
            if now - self.person_seen > self.s.grace_seconds:
                self._reset_pose(None, now)
                self.fired_pose = None
                self.wrist_since = None
                self.points.clear()
                self.motion.reset()
                for side in (0, 1):
                    self._reset_wave(side)
            return None
        self.person_seen = now
        steady = self._steady(person, now)
        pose, width, raised = pose_of(steady, self.score)
        if width is None:
            self.wrist_since = None
            self.motion.reset()
            return None
        if pose == self.pose:
            self.pose_seen = now
        elif pose is None and now - self.pose_seen <= self.s.grace_seconds:
            pose = self.pose  # dropped out for a frame or two: still holding

        if any(x is not None for x in raised):
            if self.wrist_since is None:
                self.wrist_since = now
        else:
            self.wrist_since = None
        wrist_active = self.wrist_since is not None and now - self.wrist_since >= WRIST_TAKEOVER_SECONDS

        waved = any([self._swing(side, x, width, now) for side, x in enumerate(raised)])
        if not self.s.motion_wave or wrist_active:
            self.motion.reset()  # reliable wrists are in view: follow those instead
        elif self.motion.update(image, steady, width, now):
            waved = True
        if now < self.quiet_until:
            return None
        if waved:
            return self._fire("wave", now)

        if pose != self.pose:
            self._reset_pose(pose, now)
        if pose is None:
            self.fired_pose = None
            return None
        if pose == "lock":
            x = next((x for x in raised if x is not None), None)
            if x is not None:
                self.pose_xs.append(x)
            if self.pose_xs and max(self.pose_xs) - min(self.pose_xs) > STILL * width:
                self._reset_pose(pose, now)  # moving: maybe the start of a wave
                return None
            if any(self.turns[side] for side in (0, 1)):
                return None
        if pose == self.fired_pose or not getattr(self.s, pose):
            return None
        hold = self.s.lock_hold_seconds if pose == "lock" else self.s.hold_seconds
        if now - self.pose_since >= hold:
            self.fired_pose = pose
            return self._fire(pose, now)
        return None

    def wave_started(self, now: float) -> bool:
        """True once the first swing of a wave is in progress (early eye feedback)."""
        if not self.s.enabled or now < self.quiet_until:
            return False
        for turns in self.turns:
            while turns and now - turns[0] > WAVE_SECONDS:
                turns.popleft()
        return any(self.turns) or (self.s.motion_wave and self.motion.turning(now))

    def progress(self, now: float) -> tuple[str, float] | None:
        """The pose being held and how far along it is (0 to 1), for feedback on the screen."""
        if (
            self.pose is None
            or self.pose == self.fired_pose
            or not getattr(self.s, self.pose)
            or now < self.quiet_until
        ):
            return None
        hold = self.s.lock_hold_seconds if self.pose == "lock" else self.s.hold_seconds
        return self.pose, min(1.0, (now - self.pose_since) / hold)

    def _steady(self, person: Person, now: float) -> Person:
        """The person with the points the camera just lost for a moment put back where
        they were last seen, and arm points counted from the lower arm score."""
        points = []
        for i, (x, y, s) in enumerate(person.keypoints):
            needed = self.s.min_arm_score if i in ARMS else self.score
            if s >= needed:
                self.points[i] = (x, y, now)
                points.append((x, y, max(s, self.score)))
            elif i in self.points and now - self.points[i][2] <= self.s.grace_seconds:
                points.append((self.points[i][0], self.points[i][1], self.score))
            else:
                points.append((x, y, 0.0))
        return Person(points)

    def _fire(self, gesture: str, now: float) -> str:
        self.quiet_until = now + self.s.cooldown_seconds
        for side in (0, 1):
            self._reset_wave(side)
            self.motion._reset_side(side)
        self._reset_pose(self.pose, now)
        return gesture

    def _reset_pose(self, pose: str | None, now: float) -> None:
        self.pose, self.pose_since, self.pose_xs, self.pose_seen = pose, now, [], now

    def _reset_wave(self, side: int) -> None:
        self.turns[side].clear()
        self.extreme[side] = None
        self.heading[side] = 0
        self.wave_seen[side] = float("-inf")

    def _swing(self, side: int, x: float | None, width: float, now: float) -> bool:
        """Follows one raised hand; True once it has swung back and forth enough."""
        turns = self.turns[side]
        while turns and now - turns[0] > WAVE_SECONDS:
            turns.popleft()
        if x is None:
            if now - self.wave_seen[side] > self.s.grace_seconds:
                self._reset_wave(side)
            return False
        self.wave_seen[side] = now
        if self.extreme[side] is None:
            self.extreme[side] = x
            return False
        moved = x - self.extreme[side]
        heading = self.heading[side]
        if heading == 0:
            if abs(moved) >= WAVE_SWING * width:
                self.heading[side] = 1 if moved > 0 else -1
                self.extreme[side] = x
        elif (moved > 0) == (heading > 0):
            self.extreme[side] = x  # still swinging the same way: further
        elif abs(moved) >= WAVE_SWING * width:
            self.heading[side] = -heading
            self.extreme[side] = x
            turns.append(now)
        return len(turns) >= WAVE_TURNS
