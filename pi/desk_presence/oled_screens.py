"""Modular 128x64 1-bit OLED desk HUD screens beyond animated eyes.

Designed specifically for a real 0.96" monochrome SSD1306 viewed at arm's length:
one bold hero element per screen (scale=2/3 type or chunky graphics), max 2-3 visual
elements total, and generous black breathing room.

Pure Python stdlib at import time (no top-level Pillow, luma, or network imports).
All screens take a ``ScreenData`` snapshot containing numbers and short labels only
(never camera pictures, faceprints, or credentials) and handle ``None`` / ``NaN`` /
``inf`` / negative timestamps gracefully.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

SCREEN_W = 128
SCREEN_H = 64

ALL_SCREENS: tuple[str, ...] = (
    "clock",
    "pomodoro",
    "week",
    "posture",
    "breathe",
    "environment",
    "hud",
    "on_call",
    "pc_vitals",
    "pet",
    "screensaver",
)

_DAY_LETTERS = ("M", "T", "W", "T", "F", "S", "S")
_STAR_SEEDS: tuple[tuple[int, int, int, int], ...] = (
    (11, 10, 3, 1),
    (36, 7, 5, 2),
    (68, 12, 4, 1),
    (108, 9, 6, 2),
    (15, 50, 4, 1),
    (52, 56, 3, 2),
    (89, 51, 5, 1),
    (116, 44, 4, 2),
)


@dataclass(frozen=True)
class ScreenData:
    """Display-safe numbers and short uppercase labels for modular OLED screens."""

    # Clock & stretch
    date_label: str = "THU DEC 25"
    hour: int = 11
    minute: int = 21
    stretch_minutes: int = 0
    stretch_limit_minutes: int = 50
    # Pomodoro
    focus_active: bool = False
    focus_is_break: bool = False
    focus_remaining_seconds: int = 1500
    focus_total_seconds: int = 1500
    focus_cycle: int = 1
    # Weekly habits (Mon..Sun minutes)
    week_minutes: tuple[float, ...] = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    week_upright_pct: int | None = None
    streak_days: int = 0
    # Posture
    posture_state: str = "UPRIGHT"  # UPRIGHT, SLOUCH, LEAN, CALIBRATING
    posture_height_pct: float = 100.0
    posture_tilt_deg: float = 0.0
    # Breathe / 20-20-20 eye rest
    breathe_is_eye_rest: bool = False
    eye_rest_remaining_s: int = 20
    # Desk environment & wellness
    lux: float | None = None
    colour_temp_k: float | None = None
    blinks_per_min: float | None = None
    eye_rest_in_min: int | None = None
    # Live gesture & Pi HUD
    hand_fps: float = 0.0
    hand_sign: str = ""
    hand_score: float = 0.0
    hand_fingers: int | None = None
    pi_cpu_pct: float | None = None
    pi_temp_c: float | None = None
    pi_throttled: bool = False
    # On-call placard
    on_call: bool = False
    mic_muted: bool = False
    call_minutes: int = 0
    # PC vitals & media
    pc_connected: bool = False
    pc_cpu_pct: float = 0.0
    pc_gpu_pct: float = 0.0
    pc_ram_pct: float = 0.0
    pc_temp_c: float = 0.0
    media_track: str = ""
    media_volume: int = 50
    # Desk pet stats (0..100)
    pet_mood: str = "happy"  # happy, focused, sleepy
    pet_level: int = 1
    pet_focus: int = 50
    pet_posture: int = 50
    pet_breaks: int = 50


@dataclass(frozen=True)
class ScreenCard:
    """Wrapper so ``display.card_showing()`` renders and auto-expires modular screens."""

    kind: str
    data: ScreenData | None = None


def _fin(value: object, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default
    return num if math.isfinite(num) else default


def _clamp(value: object, lo: float, hi: float, default: float = 0.0) -> float:
    v = _fin(value, default)
    return lo if v < lo else hi if v > hi else v


def _safe_int(value: object, default: int = 0) -> int:
    return round(_fin(value, float(default)))


def _safe_text(value: object, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip().upper()


def _center_x(text: str, scale: int = 1) -> int:
    from .display import text_width

    return max(2, (SCREEN_W - text_width(text, scale=scale)) // 2)


def sample_data(kind: str | None = None) -> ScreenData:
    """Realistic sample values for previews and ``oled-showcase``."""
    return ScreenData(
        date_label="THU DEC 25",
        hour=23,
        minute=32,
        stretch_minutes=32,
        stretch_limit_minutes=50,
        focus_active=True,
        focus_is_break=False,
        focus_remaining_seconds=18 * 60 + 42,
        focus_total_seconds=25 * 60,
        focus_cycle=2,
        week_minutes=(310, 420, 390, 465, 285, 110, 140),
        week_upright_pct=84,
        streak_days=5,
        posture_state="UPRIGHT",
        posture_height_pct=102.0,
        posture_tilt_deg=-2.0,
        breathe_is_eye_rest=(kind == "eye_rest"),
        eye_rest_remaining_s=14,
        lux=168.0,
        colour_temp_k=4450.0,
        blinks_per_min=14.0,
        eye_rest_in_min=12,
        hand_fps=14.8,
        hand_sign="THUMBS UP",
        hand_score=0.88,
        hand_fingers=1,
        pi_cpu_pct=34.0,
        pi_temp_c=61.4,
        pi_throttled=False,
        on_call=True,
        mic_muted=False,
        call_minutes=18,
        pc_connected=True,
        pc_cpu_pct=38.0,
        pc_gpu_pct=62.0,
        pc_ram_pct=54.0,
        pc_temp_c=61.0,
        media_track="LOFI BEATS",
        media_volume=65,
        pet_mood="happy",
        pet_level=4,
        pet_focus=82,
        pet_posture=76,
        pet_breaks=64,
    )


def _new_canvas():
    from PIL import Image, ImageDraw

    image = Image.new("1", (SCREEN_W, SCREEN_H))
    return image, ImageDraw.Draw(image)


def _draw_clock(d, data: ScreenData, now: float) -> None:
    """Huge centered clock + single stretch progress bar."""
    from . import oled_art
    from .display import _text

    t_now = _fin(now, 0.0)
    hh = _safe_int(data.hour, 0) % 24
    mm = _safe_int(data.minute, 0) % 60
    sep = ":" if int(abs(t_now)) % 2 == 0 else " "
    time_txt = f"{hh:02d}{sep}{mm:02d}"
    _text(d, time_txt, _center_x(time_txt, scale=3), 8, scale=3, width=124)

    limit = max(1, _safe_int(data.stretch_limit_minutes, 50))
    stretch = max(0, _safe_int(data.stretch_minutes, 0))
    label = f"DESK {stretch}/{limit}M"
    _text(d, label, _center_x(label), 38, width=120)
    oled_art.draw_progress_bar(d, 8, 50, 112, 9, stretch / limit)


def _draw_pomodoro(d, data: ScreenData, _now: float) -> None:
    """Bold pill + huge MM:SS timer + chunky bottom bar."""
    from . import oled_art
    from .display import _text, text_width

    rem = max(0, _safe_int(data.focus_remaining_seconds, 0))
    total = max(1, _safe_int(data.focus_total_seconds, 1))
    cycle = max(1, _safe_int(data.focus_cycle, 1))

    pill = "BREAK" if data.focus_is_break else "FOCUS"
    pw = text_width(pill) + 8
    d.rectangle((8, 2, 8 + pw, 12), fill=1)
    _text(d, pill, 12, 4, fill=0, width=pw)

    cycle_txt = f"R{cycle}"
    _text(d, cycle_txt, 120 - text_width(cycle_txt), 4, width=28)

    mins, secs = divmod(rem, 60)
    mins = min(999, mins)
    clock_txt = f"{mins:02d}:{secs:02d}"
    scale = 3 if len(clock_txt) <= 5 else 2
    _text(d, clock_txt, _center_x(clock_txt, scale=scale), 19, scale=scale, width=124)

    done = _clamp((total - rem) / total, 0.0, 1.0, 0.0)
    oled_art.draw_progress_bar(d, 8, 49, 112, 10, done)


def _draw_week(d, data: ScreenData, _now: float) -> None:
    """Full-width chunky 7-day bar chart with total hours."""
    from .display import _text, text_width

    raw_days = tuple(data.week_minutes) if data.week_minutes else ()
    days = [_clamp(raw_days[i] if i < len(raw_days) else 0.0, 0.0, 1440.0, 0.0) for i in range(7)]
    peak = max(max(days), 60.0)

    _text(d, "WEEK", 8, 2, width=48)
    total_h = sum(days) / 60.0
    hrs_txt = f"{total_h:.1f}H" if total_h < 100.0 else f"{round(total_h)}H"
    _text(d, hrs_txt, 120 - text_width(hrs_txt), 2, width=48)

    base = 52
    d.line((8, base, 119, base), fill=1)
    max_h = 34
    for i, mins in enumerate(days):
        x = 10 + i * 16
        h = 0 if mins <= 0.0 else max(3, round(max_h * mins / peak))
        if h:
            d.rectangle((x, base - h, x + 11, base - 1), fill=1)
        _text(d, _DAY_LETTERS[i], x + 3, 55, width=8)


def _draw_posture(d, data: ScreenData, _now: float) -> None:
    """Huge posture status + chunky spirit-level bubble tube."""
    from .display import _text

    state = _safe_text(data.posture_state, "UPRIGHT")
    if state in ("SLOUCH", "SLOUCHED"):
        hero, invert = "SLOUCH!", True
    elif state in ("LEAN", "LEANING"):
        hero, invert = "LEANING", True
    elif state == "CALIBRATING":
        hero, invert = "CALIB.", False
    else:
        hero, invert = "UPRIGHT", False

    if invert:
        d.rectangle((6, 4, 121, 26), fill=1)
        _text(d, hero, _center_x(hero, scale=2), 8, scale=2, fill=0, width=116)
    else:
        _text(d, hero, _center_x(hero, scale=2), 8, scale=2, width=120)

    # Big chunky spirit-level tube (-20 deg .. +20 deg)
    tilt = _clamp(data.posture_tilt_deg, -20.0, 20.0, 0.0)
    d.rounded_rectangle((8, 34, 119, 54), radius=8, outline=1)
    cx = 64
    d.line((cx - 11, 34, cx - 11, 54), fill=1)
    d.line((cx + 11, 34, cx + 11, 54), fill=1)
    bx = round(cx + (tilt / 20.0) * 44.0)
    bx = max(18, min(109, bx))
    d.ellipse((bx - 6, 38, bx + 6, 50), fill=1)


def _draw_breathe(d, data: ScreenData, now: float) -> None:
    """Big expanding ring + single bold cue & huge countdown."""
    from .display import _text

    t_now = _fin(now, 0.0)
    phase_t = t_now % 12.0
    if phase_t < 4.0:
        phase = "INHALE"
        frac = phase_t / 4.0
        radius = 8 + round(17 * frac)
        secs = 4 - int(phase_t)
    elif phase_t < 8.0:
        phase = "HOLD"
        radius = 25
        secs = 4 - int(phase_t - 4.0)
    else:
        phase = "EXHALE"
        frac = 1.0 - (phase_t - 8.0) / 4.0
        radius = 8 + round(17 * frac)
        secs = 4 - int(phase_t - 8.0)

    cx, cy = 32, 32
    d.ellipse((cx - 26, cy - 26, cx + 26, cy + 26), outline=1)
    d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=1)
    if radius > 12:
        d.ellipse((cx - radius + 4, cy - radius + 4, cx + radius - 4, cy + radius - 4), fill=0)

    if data.breathe_is_eye_rest:
        _text(d, "LOOK AWAY", 66, 12, width=58)
        rem = max(0, _safe_int(data.eye_rest_remaining_s, 20))
        _text(d, f"{rem}S", 66, 28, scale=2, width=58)
    else:
        _text(d, phase, 66, 11, width=58)
        _text(d, f"{max(1, secs)}S", 66, 26, scale=3, width=58)


def _draw_environment(d, data: ScreenData, _now: float) -> None:
    """Room brightness band pill + huge LUX readout + single bar."""
    from . import oled_art
    from .display import _text, text_width

    _text(d, "LIGHT", 8, 4, width=42)
    lux = None if data.lux is None else _clamp(data.lux, 0.0, 99999.0, 0.0)
    if lux is None:
        band, hero, frac = "?", "? LUX", 0.0
    else:
        band = "DIM" if lux < 35.0 else ("GLARE" if lux > 900.0 else "GOOD")
        hero = f"{round(lux)} LUX"
        frac = min(1.0, lux / 400.0)

    bw = text_width(band) + 8
    d.rectangle((120 - bw, 2, 120, 12), fill=1)
    _text(d, band, 124 - bw, 4, fill=0, width=bw)

    scale = 2 if len(hero) <= 9 else 1
    _text(d, hero, _center_x(hero, scale=scale), 22 if scale == 2 else 28, scale=scale, width=124)
    oled_art.draw_progress_bar(d, 8, 48, 112, 10, frac)


def _draw_hud(d, data: ScreenData, _now: float) -> None:
    """Big live hand sign hero + bold Pi temp & power status."""
    from .display import _text

    sign = _safe_text(data.hand_sign)
    if sign:
        hero = sign[:10]
    elif data.hand_fingers is not None:
        f = int(_clamp(data.hand_fingers, 0, 5))
        hero = f"{f} FINGERS" if f != 1 else "1 FINGER"
    else:
        hero = "NO HAND"

    scale = 2 if len(hero) <= 10 else 1
    _text(d, hero, _center_x(hero, scale=scale), 10 if scale == 2 else 16, scale=scale, width=124)

    d.line((12, 34, 115, 34), fill=1)

    tmp_txt = "--" if data.pi_temp_c is None else f"{round(_clamp(data.pi_temp_c, 0, 120))}C"
    pwr_txt = "THROT" if data.pi_throttled else "OK"
    bottom = f"{tmp_txt} {pwr_txt}"
    _text(d, bottom, _center_x(bottom, scale=2), 42, scale=2, width=124)


def _draw_on_call(d, data: ScreenData, now: float) -> None:
    """Doorway-readable inverted ON CALL banner + huge MIC status."""
    from .display import _text

    t_now = _fin(now, 0.0)
    d.rectangle((0, 0, 127, 30), fill=1)
    if int(t_now * 2.0) % 2 == 0:
        d.ellipse((6, 9, 17, 20), fill=0)
    else:
        d.ellipse((6, 9, 17, 20), outline=0)
    _text(d, "ON CALL", 24, 8, scale=2, fill=0, width=100)

    mic_txt = "MUTED" if data.mic_muted else "MIC LIVE"
    _text(d, mic_txt, _center_x(mic_txt, scale=2), 40, scale=2, width=124)


def _draw_pc_vitals(d, data: ScreenData, _now: float) -> None:
    """Just 2 roomy chunky bars (CPU & GPU) or big link-wait notice."""
    from . import oled_art
    from .display import _text, text_width

    if not data.pc_connected:
        _text(d, "NO PC LINK", _center_x("NO PC LINK", scale=2), 14, scale=2, width=124)
        _text(d, "USB-C WAIT", _center_x("USB-C WAIT"), 44, width=120)
        return

    cpu = _clamp(data.pc_cpu_pct, 0, 100, 0)
    gpu = _clamp(data.pc_gpu_pct, 0, 100, 0)

    _text(d, "CPU", 8, 6, width=32)
    cpu_txt = f"{round(cpu)}%"
    _text(d, cpu_txt, 120 - text_width(cpu_txt), 6, width=36)
    oled_art.draw_progress_bar(d, 8, 17, 112, 9, cpu / 100.0)

    _text(d, "GPU", 8, 36, width=32)
    gpu_txt = f"{round(gpu)}%"
    _text(d, gpu_txt, 120 - text_width(gpu_txt), 36, width=36)
    oled_art.draw_progress_bar(d, 8, 47, 112, 9, gpu / 100.0)


def _draw_pet(d, data: ScreenData, now: float) -> None:
    """Clean Buddy face + big level + single chunky energy bar."""
    from . import oled_art
    from .display import _text

    t_now = _fin(now, 0.0)
    d.rounded_rectangle((6, 8, 54, 56), radius=7, outline=1)
    mood = _safe_text(data.pet_mood, "HAPPY")
    if mood == "SLEEPY":
        d.line((15, 29, 25, 29), fill=1, width=2)
        d.line((35, 29, 45, 29), fill=1, width=2)
        oled_art.draw_zzz(d, 38, 10, t_now)
    elif mood == "FOCUSED":
        d.rounded_rectangle((15, 24, 25, 34), radius=2, fill=1)
        d.rounded_rectangle((35, 24, 45, 34), radius=2, fill=1)
        d.rectangle((13, 21, 47, 25), fill=0)
    else:
        d.rounded_rectangle((15, 21, 25, 34), radius=3, fill=1)
        d.rounded_rectangle((35, 21, 45, 34), radius=3, fill=1)
        d.ellipse((13, 29, 27, 40), fill=0)
        d.ellipse((33, 29, 47, 40), fill=0)
    d.arc((23, 37, 37, 47), start=0, end=180, fill=1, width=2)

    lvl = max(1, _safe_int(data.pet_level, 1))
    _text(d, f"LV {lvl}", 64, 12, scale=2, width=60)

    avg = (_clamp(data.pet_focus, 0, 100, 50)
           + _clamp(data.pet_posture, 0, 100, 50)
           + _clamp(data.pet_breaks, 0, 100, 50)) / 3.0
    _text(d, f"HP {round(avg)}%", 64, 34, width=60)
    oled_art.draw_progress_bar(d, 64, 45, 56, 10, avg / 100.0)


def _draw_screensaver(d, data: ScreenData, now: float) -> None:
    """Burn-in-safe sparse drifting stars + slowly wandering clock."""
    from .display import _text, text_width

    t_now = _fin(now, 0.0)
    for sx, sy, period, size in _STAR_SEEDS:
        drift_x = (sx + int(t_now * 2.0)) % SCREEN_W
        drift_y = (sy + int(math.sin(t_now * 0.35 + sx) * 2.0)) % SCREEN_H
        if int(t_now * 1.5 + sx) % max(2, period) != 0:
            if size == 1:
                d.point((drift_x, drift_y), fill=1)
            else:
                d.line((drift_x - 1, drift_y, drift_x + 1, drift_y), fill=1)
                d.line((drift_x, drift_y - 1, drift_x, drift_y + 1), fill=1)

    hh = _safe_int(data.hour, 0) % 24
    mm = _safe_int(data.minute, 0) % 60
    sep = ":" if int(abs(t_now)) % 2 == 0 else " "
    time_txt = f"{hh:02d}{sep}{mm:02d}"
    tw = text_width(time_txt, scale=2)
    max_x = max(4, SCREEN_W - tw - 8)
    max_y = max(4, SCREEN_H - 18)
    x = 4 + round((0.5 + 0.5 * math.sin(t_now * 0.23)) * (max_x - 4))
    y = 4 + round((0.5 + 0.5 * math.cos(t_now * 0.17)) * (max_y - 4))
    d.rectangle((x - 2, y - 2, x + tw + 2, y + 16), fill=0)
    _text(d, time_txt, x, y, scale=2, width=tw + 4)


_RENDERERS = {
    "clock": _draw_clock,
    "pomodoro": _draw_pomodoro,
    "week": _draw_week,
    "posture": _draw_posture,
    "breathe": _draw_breathe,
    "environment": _draw_environment,
    "hud": _draw_hud,
    "on_call": _draw_on_call,
    "pc_vitals": _draw_pc_vitals,
    "pet": _draw_pet,
    "screensaver": _draw_screensaver,
}


def render_screen(kind: str, data: ScreenData | None = None, now: float = 0.0):
    """Render one modular 128x64 mode '1' screen; unknown ``kind`` falls back to ``clock``."""
    image, draw = _new_canvas()
    renderer = _RENDERERS.get(kind, _draw_clock)
    payload = sample_data(kind) if data is None else data
    renderer(draw, payload, _fin(now, 0.0))
    return image
