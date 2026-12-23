"""Rock, paper, scissors with Buddy, played with hand signs.

Start a game by holding up a fist for a moment (`start_hold_seconds`). Buddy counts
"ROCK... PAPER... SCISSORS... SHOOT!" on its screen, picks its own throw at SHOOT (at
random, before it looks at yours), then reads your hand: a fist is rock, an open palm
is paper, a peace sign is scissors (or zero, five and two raised fingers when the
recognizer isn't sure of the sign). It shows both throws and who won, then plays the
next round, until one of you has `first_to` wins. It stops early if it sees no hand
in two rounds running, or if you leave.

While a game is on, the other hand signs (palm to pause, peace sign for music, a
finger up to lock) do nothing, so a throw can never pause Buddy or lock the PC.

Everything here works on hand signs only (numbers and short labels): no pictures.
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass

from .gestures import _measure

THROWS = ("rock", "paper", "scissors")
BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}
SIGN_THROWS = {"fist": "rock", "palm": "paper", "victory": "scissors"}
FINGER_THROWS = {0: "rock", 5: "paper", 2: "scissors"}

# The count: each word shows this long, then SHOOT.
COUNT_WORDS = ("ROCK...", "PAPER...", "SCISSORS...")
WORD_SECONDS = 0.6
# After SHOOT: your throw is read between these times, and the last part counts most
# (people pump a fist on the count, then change it on SHOOT).
READ_FROM, READ_UNTIL, SETTLED_FROM = 0.2, 1.4, 0.6
# How long the result of a round shows before the next count.
RESULT_SECONDS = 2.6
# The final score shows this long.
OVER_SECONDS = 4.0
# A fist that drops out for up to this long still counts as held, while starting.
GRACE_SECONDS = 0.4


@dataclass(frozen=True)
class GameView:
    """What the screen needs: labels and numbers only."""

    phase: str  # "count", "shoot", "result", "over"
    caption: str
    buddy: str | None = None  # Buddy's throw, once shown
    you: str | None = None  # your throw, once read
    outcome: str = ""  # "you", "buddy", "draw", "none" (no hand seen)
    you_score: int = 0
    buddy_score: int = 0
    beat: int = 0  # which count word (0 to 2), for a fist pump on each
    beat_progress: float = 0.0  # 0.0 to 1.0 progress within the current count word


def throw_of(hand, min_score: float) -> str | None:
    """The throw a hand makes, or None."""
    if hand.sign in SIGN_THROWS and hand.score >= min_score:
        return SIGN_THROWS[hand.sign]
    if hand.sign is None and hand.fingers in FINGER_THROWS:
        return FINGER_THROWS[hand.fingers]
    return None


def winner(you: str, buddy: str) -> str:
    if you == buddy:
        return "draw"
    return "you" if BEATS[you] == buddy else "buddy"


class RockPaperScissors:
    """One game at a time. update() each frame with the hands (or None while hand
    tracking isn't running); it returns the moments the app acts on:
    "start", "round" (a round decided), "over" (the game finished)."""

    def __init__(self, settings, min_pose_score: float, min_sign_score: float, rng: random.Random | None = None):
        self.s = settings
        self.min_pose_score = min_pose_score
        self.min_sign = min_sign_score
        self.rng = rng or random.SystemRandom()
        self.active = False
        self._fist_since: float | None = None
        self._fist_seen: float = float("-inf")
        self._reset_game(0.0)
        self.last_round: tuple[str | None, str, str] | None = None  # (you, buddy, outcome)
        self.quiet_until = float("-inf")  # after a game, other gestures wait a moment

    def _reset_game(self, now: float) -> None:
        self.you_score = self.buddy_score = 0
        self.misses = 0
        self.round_start = now
        self.buddy_throw: str | None = None
        self.you_throw: str | None = None
        self.outcome = ""
        self.samples: list[tuple[float, str]] = []
        self.over_at: float | None = None

    @property
    def shoot_at(self) -> float:
        return self.round_start + WORD_SECONDS * len(COUNT_WORDS)

    def holding(self, now: float) -> float | None:
        """How far along holding up a fist to start is (0 to 1), or None."""
        if self.active or self._fist_since is None or not self.s.enabled:
            return None
        return min(1.0, (now - self._fist_since) / max(self.s.start_hold_seconds, 0.01))

    def stop(self, now: float) -> None:
        self.active = False
        self._fist_since = None
        self.quiet_until = now + 1.5

    def update(self, person, hands, now: float, present: bool = True) -> list[str]:
        if not self.s.enabled:
            return []
        if not self.active:
            return self._watch_for_start(person, hands, now)
        if not present:
            self.stop(now)
            return ["over"]
        if self.over_at is not None:
            if now - self.over_at >= OVER_SECONDS:
                self.stop(now)
            return []
        out: list[str] = []
        shoot = self.shoot_at
        if now < shoot:
            return out
        if self.buddy_throw is None:
            self.buddy_throw = self.rng.choice(THROWS)  # picked before it reads yours
        if now - shoot < READ_UNTIL:
            if now - shoot >= READ_FROM and hands:
                throws = [t for t in (throw_of(h, self.min_sign) for h in hands) if t]
                if len(set(throws)) == 1:  # two hands showing different throws: no call
                    self.samples.append((now - shoot, throws[0]))
            return out
        if not self.outcome:
            settled = [t for when, t in self.samples if when >= SETTLED_FROM] or [t for _, t in self.samples]
            if settled:
                self.you_throw = Counter(settled).most_common(1)[0][0]
                self.outcome = winner(self.you_throw, self.buddy_throw)
                self.misses = 0
                if self.outcome == "you":
                    self.you_score += 1
                elif self.outcome == "buddy":
                    self.buddy_score += 1
            else:
                self.outcome = "none"
                self.misses += 1
            self.last_round = (self.you_throw, self.buddy_throw, self.outcome)
            out.append("round")
            if max(self.you_score, self.buddy_score) >= self.s.first_to or self.misses >= 2:
                self.over_at = now + RESULT_SECONDS  # the round's result shows first
                out.append("over")
            return out
        if now - shoot >= READ_UNTIL + RESULT_SECONDS:
            self.round_start = now
            self.buddy_throw = self.you_throw = None
            self.outcome = ""
            self.samples = []
        return out

    def _watch_for_start(self, person, hands, now: float) -> list[str]:
        if now < self.quiet_until or person is None or not hands:
            if self._fist_since is not None and now - self._fist_seen > GRACE_SECONDS:
                self._fist_since = None
            return []
        measure = _measure(person, self.min_pose_score)
        raised_fist = measure is not None and any(
            h.sign == "fist" and h.score >= self.min_sign and h.y < measure[1] for h in hands
        )
        if raised_fist:
            self._fist_seen = now
            if self._fist_since is None:
                self._fist_since = now
            if now - self._fist_since >= self.s.start_hold_seconds:
                self.active = True
                self._fist_since = None
                self._reset_game(now)
                return ["start"]
        elif now - self._fist_seen > GRACE_SECONDS:
            self._fist_since = None
        return []

    def view(self, now: float) -> GameView | None:
        if not self.active:
            return None
        score = dict(you_score=self.you_score, buddy_score=self.buddy_score)
        if self.over_at is not None and now >= self.over_at:
            if self.misses >= 2:
                caption = "NO HAND? BYE!"
                outcome = "none"
            elif self.you_score > self.buddy_score:
                caption, outcome = f"YOU WIN {self.you_score}-{self.buddy_score}!", "you"
            else:
                caption, outcome = f"I WIN {self.buddy_score}-{self.you_score}!", "buddy"
            return GameView("over", caption, self.buddy_throw, self.you_throw, outcome, **score)
        into = now - self.round_start
        beat = int(into // WORD_SECONDS)
        if beat < len(COUNT_WORDS):
            beat_progress = (into % WORD_SECONDS) / WORD_SECONDS
            return GameView("count", COUNT_WORDS[beat], beat=beat, beat_progress=beat_progress, **score)
        if not self.outcome or self.buddy_throw is None:
            return GameView("shoot", "SHOOT!", self.buddy_throw, **score)
        caption = {
            "you": f"YOU WIN! {self.you_score}-{self.buddy_score}",
            "buddy": f"I WIN! {self.buddy_score}-{self.you_score}",
            "draw": "DRAW!",
            "none": "I DIDN'T SEE",
        }[self.outcome]
        return GameView("result", caption, self.buddy_throw, self.you_throw, self.outcome, **score)
