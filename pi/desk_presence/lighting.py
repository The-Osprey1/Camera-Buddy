"""Ambient light OLED auto-contrast and gentle desk lighting ergonomics hints.

Pure Python standard library: reads the camera's free ISP lux and colour-temperature
measurements (never images, never network calls) to keep the SSD1306 OLED comfortable
day and night without I2C flicker, and logs practice-first lighting hints with long
cooldowns.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .config import LightingSettings

LOW_DESK_LIGHT = "low_desk_light"
HARSH_GLARE = "harsh_glare"
WARM_NIGHT_LIGHT = "warm_night_light"
AWAY_DIM_SECONDS = 60.0
AWAY_DIM_SCALE = 0.45


@dataclass(frozen=True)
class LightingHint:
    """One advisory lighting observation to record in events.jsonl."""

    kind: str
    lux: float | None = None
    colour_temperature: float | None = None


@dataclass(frozen=True)
class LightingUpdate:
    """What changed on one frame: an optional new OLED contrast and any hints to log."""

    contrast: int | None = None
    hints: tuple[LightingHint, ...] = ()


def target_contrast(
    lux: float,
    colour_temperature: float | None = None,
    settings: LightingSettings | None = None,
) -> int:
    """Map room brightness (lux) and colour temperature (Kelvin) to SSD1306 contrast (0..255).

    Uses logarithmic lux scaling (matching human brightness perception) and gently trims
    brightness under warm evening/night lighting so the OLED never glares in a warm room.
    """
    s = settings if settings is not None else LightingSettings()
    min_c = max(0, min(255, int(s.min_contrast)))
    max_c = max(min_c, min(255, int(s.max_contrast)))
    if not isinstance(lux, (int, float)) or isinstance(lux, bool) or not math.isfinite(lux):
        return min_c

    dark = max(0.0, float(s.dark_lux)) if math.isfinite(s.dark_lux) else 10.0
    bright = float(s.bright_lux) if math.isfinite(s.bright_lux) else 400.0
    if bright <= dark:
        bright = dark + 1.0

    lo = math.log1p(dark)
    hi = math.log1p(bright)
    x = math.log1p(max(0.0, float(lux)))
    share = max(0.0, min(1.0, (x - lo) / (hi - lo)))
    raw = min_c + share * (max_c - min_c)

    if (
        colour_temperature is not None
        and not isinstance(colour_temperature, bool)
        and isinstance(colour_temperature, (int, float))
        and math.isfinite(colour_temperature)
        and colour_temperature > 0.0
    ):
        warm_k = float(s.warm_night_kelvin) if math.isfinite(s.warm_night_kelvin) else 3200.0
        if colour_temperature < warm_k:
            # Up to 15% softer under warm amber/tungsten light (~2200 K and below).
            span = max(400.0, warm_k - 2200.0)
            frac = min(1.0, (warm_k - float(colour_temperature)) / span)
            raw *= 1.0 - 0.15 * frac

    level = int(round(raw))
    return max(min_c, min(max_c, level))


class LightingMonitor:
    """Smooths ambient light into flicker-free OLED contrast updates and advisory hints."""

    def __init__(self, settings: LightingSettings | None = None):
        self.settings = settings if settings is not None else LightingSettings()
        self.smoothed_lux: float | None = None
        self.smoothed_kelvin: float | None = None
        self.applied_contrast: int | None = None
        self._last_contrast_at: float = float("-inf")
        self._away_since: float | None = None
        self._away_dimmed: bool = False
        self._active_since: dict[str, float | None] = {
            LOW_DESK_LIGHT: None,
            HARSH_GLARE: None,
            WARM_NIGHT_LIGHT: None,
        }
        self._last_logged: dict[str, float] = {
            LOW_DESK_LIGHT: float("-inf"),
            HARSH_GLARE: float("-inf"),
            WARM_NIGHT_LIGHT: float("-inf"),
        }

    def update(
        self,
        now: float,
        *,
        lux: float | None = None,
        colour_temperature: float | None = None,
        present: bool = True,
    ) -> LightingUpdate:
        """Ingest one frame's ISP light readings and return any contrast change or hints."""
        if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
            return LightingUpdate()
        now = float(now)

        s = self.settings
        alpha = float(s.smoothing) if math.isfinite(s.smoothing) else 0.2
        alpha = max(1e-6, min(1.0, alpha))

        if (
            lux is not None
            and not isinstance(lux, bool)
            and isinstance(lux, (int, float))
            and math.isfinite(lux)
            and lux >= 0.0
        ):
            val = float(lux)
            self.smoothed_lux = val if self.smoothed_lux is None else alpha * val + (1.0 - alpha) * self.smoothed_lux

        if (
            colour_temperature is not None
            and not isinstance(colour_temperature, bool)
            and isinstance(colour_temperature, (int, float))
            and math.isfinite(colour_temperature)
            and colour_temperature > 0.0
        ):
            val = float(colour_temperature)
            self.smoothed_kelvin = (
                val if self.smoothed_kelvin is None else alpha * val + (1.0 - alpha) * self.smoothed_kelvin
            )

        contrast = self._next_contrast(now, present)
        hints = self._next_hints(now, present)
        return LightingUpdate(contrast=contrast, hints=hints)

    def _next_contrast(self, now: float, present: bool = True) -> int | None:
        s = self.settings
        if not s.auto_contrast or self.smoothed_lux is None:
            return None
        base_desired = target_contrast(self.smoothed_lux, self.smoothed_kelvin, s)
        min_c = max(0, min(255, int(s.min_contrast)))
        woke_from_away = False
        if present:
            woke_from_away = self._away_dimmed
            self._away_since = None
            self._away_dimmed = False
            desired = base_desired
        else:
            if self._away_since is None:
                self._away_since = now
            if now - self._away_since >= AWAY_DIM_SECONDS:
                self._away_dimmed = True
                desired = max(min_c, int(round(base_desired * AWAY_DIM_SCALE)))
            else:
                desired = base_desired
        if self.applied_contrast is None:
            self.applied_contrast = desired
            self._last_contrast_at = now
            return desired
        elapsed = now - self._last_contrast_at
        if not woke_from_away and elapsed < s.update_interval_seconds:
            return None
        deadband = max(0, int(s.contrast_deadband))
        delta = abs(desired - self.applied_contrast)
        if delta == 0 or (not woke_from_away and delta < deadband):
            return None
        self.applied_contrast = desired
        self._last_contrast_at = now
        return desired

    def _next_hints(self, now: float, present: bool) -> tuple[LightingHint, ...]:
        s = self.settings
        if not s.ergonomics_hints or not present:
            for kind in self._active_since:
                self._active_since[kind] = None
            return ()

        active = {
            LOW_DESK_LIGHT: self.smoothed_lux is not None and self.smoothed_lux < s.low_light_lux,
            HARSH_GLARE: self.smoothed_lux is not None and self.smoothed_lux > s.glare_lux,
            WARM_NIGHT_LIGHT: (
                self.smoothed_kelvin is not None
                and self.smoothed_kelvin <= s.warm_night_kelvin
                and (self.smoothed_lux is None or self.smoothed_lux <= s.bright_lux)
            ),
        }

        emitted: list[LightingHint] = []
        for kind, is_active in active.items():
            if not is_active:
                self._active_since[kind] = None
                continue
            since = self._active_since[kind]
            if since is None:
                self._active_since[kind] = now
                since = now
            if (
                now - since >= s.hint_hold_seconds
                and now - self._last_logged[kind] >= s.hint_cooldown_seconds
            ):
                self._last_logged[kind] = now
                emitted.append(
                    LightingHint(
                        kind=kind,
                        lux=self.smoothed_lux,
                        colour_temperature=self.smoothed_kelvin,
                    )
                )
        return tuple(emitted)
