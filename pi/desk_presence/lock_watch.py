"""Makes sure a lock really happened.

Pressing Windows+L only asks for a lock. The cable can drop the keys and Windows can ignore
them, and then the PC would sit open for as long as you're gone. So after each real lock,
Buddy waits for the PC helper to say the PC is locked, and tries again if it isn't.

- While you're away it never stops trying, but it slows down to a try every 30 seconds.
- After TRIES_BEFORE_ALARM tries it raises the alarm, once.
- It stops as soon as you're back or pause Buddy, and waits while the PC is being used.
- A lock you asked for with your hand is tried that many times and no more: you're there.
- Without the helper, nobody can say whether it worked. Keys that got through count as a
  lock, and keys that didn't are pressed again.
"""

from __future__ import annotations

# Long enough for Windows to lock and for the helper to say so (it reports every 2 seconds).
CONFIRM_SECONDS = 3.0
# Without word from the helper for this long, nobody can say whether it worked.
UNCONFIRMED_SECONDS = 15.0
# The wait after each try; the last one repeats.
WAITS = (CONFIRM_SECONDS, CONFIRM_SECONDS, 10.0, 30.0)
TRIES_BEFORE_ALARM = 3


class LockWatch:
    def __init__(self) -> None:
        self.stop()

    @property
    def watching(self) -> bool:
        return self.started_at is not None

    def start(self, now: float, away: bool, face_unlock: bool, pressed: bool) -> None:
        """A lock was just asked for. `pressed`: whether the keys got through."""
        self.started_at: float | None = now
        self.away = away  # you'd left, rather than asked for it
        self.face_unlock = face_unlock
        self.tries = 0
        self.alarmed = False
        self.tried(now, pressed)

    def tried(self, now: float, pressed: bool) -> None:
        self.tries += 1
        self.last_try = now
        self.pressed = pressed

    def stop(self) -> None:
        self.started_at = None

    def step(
        self, now: float, pc_locked: bool | None, helper_silent_for: float | None,
        back: bool, using_pc: bool, paused: bool,
    ) -> str | None:
        """What to do now: "confirmed" (it's locked), "unconfirmed" (nobody can say),
        "stopped" (you're back or paused it, and the PC is open), "alarm" or "retry"."""
        if not self.watching:
            return None
        if pc_locked is True:
            self.stop()
            return "confirmed"
        waited = now - self.last_try
        if paused:
            self.stop()
            return "stopped"
        if waited < CONFIRM_SECONDS:
            return None
        if pc_locked is False and helper_silent_for is not None and helper_silent_for >= waited:
            return None  # that's from before the last try
        if pc_locked is None and self.pressed:
            if waited < UNCONFIRMED_SECONDS:
                return None
            self.stop()
            return "unconfirmed"
        if back if self.away else using_pc:
            self.stop()
            return "stopped"
        if self.tries >= TRIES_BEFORE_ALARM and not self.alarmed:
            self.alarmed = True
            return "alarm"
        if not self.away and self.alarmed:
            self.stop()
            return "stopped"
        if using_pc or waited < WAITS[min(self.tries, len(WAITS)) - 1]:
            return None
        return "retry"
