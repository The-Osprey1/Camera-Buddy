"""Decides when to lock. All the safeguards against accidental locks live here.

- It only locks after it has seen you seated (so starting the Pi in an empty room does nothing).
- Standing up, stretching or turning around never locks; your body has to leave the
  picture and stay gone for `away_seconds`.
- A body has to be seen for `return_confirm_seconds` before it counts as back, so a
  one-frame flicker while you're away doesn't restart the countdown.
- Too dark to judge means do nothing, and the countdown starts over once it's light.
- One lock per absence. If the PC helper says the PC is already locked, it doesn't press anything.
- Paused means no actions at all.
- Typing check: no lock while the keyboard or mouse was used in the last
  `typing_grace_seconds` (the PC helper reports this). The camera can lose you while
  you lean in or slouch, but your hands on the keys prove you're there. Like Dell's
  walk-away lock and Windows' dynamic lock, the camera alone never locks a PC in use.
- Dim, then lock: `dim_seconds` after you leave, the PC helper dims the screen as a
  warning. Coming back, or any key press or mouse move, undims it.
- Locks are at least `min_seconds_between_locks` apart, as in Windows' own presence
  locking, so rocking in and out of view can't lock, unlock and lock again.
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import PresenceSettings, SecondPersonSettings
from .presence import Observation, State


@dataclass
class Decision:
    action: str  # "lock", "dim", "undim", "lock_held" or "warn_second_person"
    reason: str


class LockPolicy:
    def __init__(self, presence: PresenceSettings, second: SecondPersonSettings):
        self.p = presence
        self.s = second
        self.armed = False  # seen you seated since the last lock
        self.absent_since: float | None = None
        self.present_since: float | None = None
        self.second_since: float | None = None
        self.last_warning: float | None = None
        self.last_lock: float | None = None
        self.dimmed = False  # told the helper to dim, and not yet to undim
        self.dimmed_at: float | None = None
        self.held = False  # said, this absence, that typing held the lock
        self._present_accum: float = 0.0
        self._last_time: float | None = None
        self._last_state: State | None = None
        self._away_streak_since: float | None = None

    def typing(self, input_age: float | None) -> bool:
        """Whether the keyboard or mouse was used recently enough to rule out locking."""
        grace = self.p.typing_grace_seconds
        return grace > 0 and input_age is not None and input_age < grace

    def step(
        self, obs: Observation, pc_locked: bool | None, paused: bool, input_age: float | None = None
    ) -> list[Decision]:
        """input_age: seconds since a person last used the PC's keyboard or mouse, or None
        if the PC helper doesn't say (an older helper, or none running)."""
        now = obs.time
        dt = 0.0 if self._last_time is None else max(0.0, now - self._last_time)

        if obs.state is State.TOO_DARK:
            self.absent_since = None
            self.present_since = None
            self.second_since = None
            self._present_accum = 0.0
            self._away_streak_since = None
            self._last_time = now
            self._last_state = obs.state
            return self._undim(pc_locked, paused, input_age)

        decisions: list[Decision] = []

        if obs.state is State.AWAY:
            self.present_since = None
            self.second_since = None
            if self.absent_since is None:
                self.absent_since = now
                self._present_accum = 0.0
            if self._away_streak_since is None:
                self._away_streak_since = now
            elif now - self._away_streak_since >= 2.0:
                self._present_accum = 0.0
        else:
            self._away_streak_since = None
            if self.present_since is None:
                self.present_since = now
            if self.absent_since is not None and self._last_state in (State.SEATED, State.STOOD_UP):
                self._present_accum += dt
            confirmed = (
                now - self.present_since >= self.p.return_confirm_seconds
                or (
                    self.p.return_confirm_seconds > 0
                    and self._present_accum >= 2.0 * self.p.return_confirm_seconds
                )
            )
            if confirmed:
                self.absent_since = None
                self.held = False
                self._present_accum = 0.0
                if obs.state is State.SEATED and pc_locked is not True:
                    self.armed = True
            decisions += self._second_person(obs, now, pc_locked, paused)

        decisions += self._undim(pc_locked, paused, input_age)
        away_for = now - self.absent_since if obs.state is State.AWAY and self.absent_since is not None else None
        if away_for is not None and self.armed and pc_locked is not True and not paused:
            typing = self.typing(input_age)
            dim = self.p.dim_seconds
            dims = 0 < dim < self.p.away_seconds and pc_locked is False
            if dims and away_for >= dim and not self.dimmed and not typing:
                self.dimmed, self.dimmed_at = True, now
                decisions.append(Decision("dim", f"away for {away_for:.1f} seconds"))
            # The dimming always gets its full warning time, even after typing held the lock.
            warned = not dims or (self.dimmed and now - self.dimmed_at >= self.p.away_seconds - dim)
            if away_for >= self.p.away_seconds and (typing or warned):
                if typing:
                    if not self.held:
                        self.held = True
                        decisions.append(Decision(
                            "lock_held", f"away for {away_for:.1f} seconds, but keys or mouse used {input_age:.1f} seconds ago"
                        ))
                elif self.last_lock is not None and now - self.last_lock < self.p.min_seconds_between_locks:
                    pass  # too soon after the last one: wait
                else:
                    self.armed = False  # one lock per absence
                    self.dimmed = False  # locking takes the dimming away
                    self.last_lock = now
                    decisions.append(Decision("lock", f"away for {away_for:.1f} seconds"))
        elif away_for is not None and away_for >= self.p.away_seconds and pc_locked is True:
            self.armed = False  # you locked it yourself

        self._last_time = now
        self._last_state = obs.state
        if paused:
            return [d for d in decisions if d.action == "undim"]
        if pc_locked is True:
            return [d for d in decisions if d.action != "lock"]
        return decisions

    def _undim(self, pc_locked: bool | None, paused: bool, input_age: float | None) -> list[Decision]:
        """Undims once you're confirmed back, you use the PC, or it's paused. A locked PC needs nothing."""
        if not self.dimmed:
            return []
        if self.absent_since is not None and not paused and pc_locked is False and not self.typing(input_age):
            return []
        self.dimmed = False
        if pc_locked is not False:
            return []
        reason = "paused" if paused else "you're back" if self.absent_since is None else "keys or mouse used"
        return [Decision("undim", reason)]

    def _second_person(
        self, obs: Observation, now: float, pc_locked: bool | None, paused: bool
    ) -> list[Decision]:
        if paused or pc_locked is True or not obs.second_person or self.s.action == "off":
            self.second_since = None
            return []
        if self.second_since is None:
            self.second_since = now
        if now - self.second_since < self.s.seconds:
            return []
        if self.last_warning is not None and now - self.last_warning < self.s.cooldown_seconds:
            return []
        self.last_warning = now
        out = [Decision("warn_second_person", "a second person is in view")]
        if self.s.action == "lock":
            self.armed = False
            self.dimmed = False
            self.last_lock = now
            out.append(Decision("lock", "a second person is in view"))
        return out
