"""Modular 128x64 1-bit OLED desk HUD screens beyond animated eyes.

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
    (7, 9, 3, 1),
    (21, 5, 5, 2),
    (38, 17, 2, 1),
    (54, 8, 4, 2),
    (71, 14, 3, 1),
    (93, 6, 6, 2),
    (112, 11, 2, 1),
    (12, 46, 4, 1),
    (29, 55, 3, 2),
    (49, 49, 5, 1),
    (68, 57, 2, 2),
    (87, 47, 4, 1),
    (104, 54, 3, 2),
    (119, 43, 5, 1),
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
        media_track="LOFI STUDY BEATS",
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
    from . import oled_art
    from .display import _text, text_width

    t_now = _fin(now, 0.0)
    date_txt = _safe_text(data.date_label, "TODAY")
    oled_art.draw_icon(d, 4, 2, "clock")
    _text(d, date_txt, 17, 3, width=106)
    d.line((4, 13, 123, 13), fill=1)

    hh = _safe_int(data.hour, 0) % 24
    mm = _safe_int(data.minute, 0) % 60
    sep = ":" if int(abs(t_now)) % 2 == 0 else " "
    time_txt = f"{hh:02d}{sep}{mm:02d}"
    tw = text_width(time_txt, scale=3)
    _text(d, time_txt, max(4, (SCREEN_W - tw) // 2), 19, scale=3, width=124)

    limit = max(1, _safe_int(data.stretch_limit_minutes, 50))
    stretch = max(0, _safe_int(data.stretch_minutes, 0))
    label = f"DESK {stretch}/{limit}M"
    _text(d, label, 4, 46, width=120)
    oled_art.draw_progress_bar(d, 4, 56, 120, 6, stretch / limit)


def _draw_pomodoro(d, data: ScreenData, now: float) -> None:
    from . import oled_art
    from .display import _text, text_width

    t_now = _fin(now, 0.0)
    rem = max(0, _safe_int(data.focus_remaining_seconds, 0))
    total = max(1, _safe_int(data.focus_total_seconds, 1))
    cycle = max(1, _safe_int(data.focus_cycle, 1))

    # Left animated hourglass framed nicely
    d.rectangle((4, 4, 31, 47), outline=1)
    oled_art.draw_hourglass(d, 13, 18, t_now)

    pill = "BREAK" if data.focus_is_break else "FOCUS"
    pw = text_width(pill) + 6
    d.rectangle((38, 4, 38 + pw, 14), fill=1)
    _text(d, pill, 41, 6, fill=0, width=pw)

    cycle_txt = f"R{cycle}"
    _text(d, cycle_txt, 124 - text_width(cycle_txt), 6, width=28)

    mins, secs = divmod(rem, 60)
    mins = min(999, mins)
    clock_txt = f"{mins:02d}:{secs:02d}"
    _text(d, clock_txt, 38, 22, scale=2, width=88)

    status = "RESTING" if data.focus_is_break else ("ACTIVE" if data.focus_active else "READY")
    _text(d, status, 38, 40, width=86)

    done = _clamp((total - rem) / total, 0.0, 1.0, 0.0)
    oled_art.draw_progress_bar(d, 4, 54, 120, 7, done)


def _draw_week(d, data: ScreenData, _now: float) -> None:
    from .display import _text, text_width

    _text(d, "WEEKLY", 4, 2, width=56)
    streak = max(0, _safe_int(data.streak_days, 0))
    st_txt = f"{streak}D STRK"
    _text(d, st_txt, 124 - text_width(st_txt), 2, width=64)
    d.line((4, 11, 123, 11), fill=1)

    raw_days = tuple(data.week_minutes) if data.week_minutes else ()
    days = [_clamp(raw_days[i] if i < len(raw_days) else 0.0, 0.0, 1440.0, 0.0) for i in range(7)]
    peak = max(max(days), 60.0)

    base = 52
    d.line((4, base, 78, base), fill=1)
    max_h = 34
    for i, mins in enumerate(days):
        x = 6 + i * 10
        h = 0 if mins <= 0.0 else max(2, round(max_h * mins / peak))
        if h:
            d.rectangle((x, base - h, x + 6, base - 1), fill=1)
        _text(d, _DAY_LETTERS[i], x + 1, 55, width=6)

    d.line((83, 16, 83, 60), fill=1)
    total_h = sum(days) / 60.0
    hrs_txt = f"{total_h:.1f}H" if total_h < 100.0 else f"{round(total_h)}H"
    _text(d, "TOTAL", 88, 17, width=38)
    _text(d, hrs_txt, 88, 27, width=38)
    _text(d, "UPRGHT", 88, 41, width=38)
    up_txt = "--" if data.week_upright_pct is None else f"{int(_clamp(data.week_upright_pct, 0, 100))}%"
    _text(d, up_txt, 88, 51, width=38)


def _draw_posture(d, data: ScreenData, _now: float) -> None:
    from . import oled_art
    from .display import _text, text_width

    _text(d, "POSTURE", 4, 2, width=54)
    state = _safe_text(data.posture_state, "UPRIGHT")
    if len(state) > 8:
        state = state[:8]
    sw = text_width(state) + 6
    if state in ("SLOUCH", "LEAN"):
        d.rectangle((124 - sw, 1, 124, 10), fill=1)
        _text(d, state, 127 - sw, 2, fill=0, width=sw)
    else:
        _text(d, state, 124 - text_width(state), 2, width=60)
    d.line((4, 12, 123, 12), fill=1)

    # Spirit-level bubble gauge (-20 deg .. +20 deg)
    tilt = _clamp(data.posture_tilt_deg, -20.0, 20.0, 0.0)
    d.rounded_rectangle((10, 18, 117, 32), radius=5, outline=1)
    cx = 64
    d.line((cx - 8, 18, cx - 8, 32), fill=1)
    d.line((cx + 8, 18, cx + 8, 32), fill=1)
    bx = round(cx + (tilt / 20.0) * 44.0)
    bx = max(16, min(111, bx))
    d.ellipse((bx - 4, 21, bx + 4, 29), fill=1)

    tilt_txt = f"TILT {abs(round(tilt))} DEG"
    _text(d, tilt_txt, max(4, (SCREEN_W - text_width(tilt_txt)) // 2), 36, width=120)

    pct = _clamp(data.posture_height_pct, 0.0, 150.0, 100.0)
    _text(d, f"HT {round(pct)}%", 4, 45, width=60)
    _text(d, "GOAL", 92, 45, width=28)
    oled_art.draw_progress_bar(d, 4, 55, 120, 7, min(1.0, pct / 120.0))
    # Upright reference tick at 100 / 120
    tick_x = 4 + round(120 * (100.0 / 120.0))
    d.line((tick_x, 54, tick_x, 63), fill=1)


def _draw_breathe(d, data: ScreenData, now: float) -> None:
    from . import oled_art
    from .display import _text

    t_now = _fin(now, 0.0)
    phase_t = t_now % 12.0
    if phase_t < 4.0:
        phase = "INHALE"
        frac = phase_t / 4.0
        radius = 8 + round(15 * frac)
        secs = 4 - int(phase_t)
    elif phase_t < 8.0:
        phase = "HOLD"
        frac = (phase_t - 4.0) / 4.0
        radius = 23
        secs = 4 - int(phase_t - 4.0)
    else:
        phase = "EXHALE"
        frac = 1.0 - (phase_t - 8.0) / 4.0
        radius = 8 + round(15 * frac)
        secs = 4 - int(phase_t - 8.0)

    cx, cy = 32, 29
    d.ellipse((cx - 24, cy - 24, cx + 24, cy + 24), outline=1)
    d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=1)
    if radius > 12:
        d.ellipse((cx - radius + 3, cy - radius + 3, cx + radius - 3, cy + radius - 3), fill=0)

    if data.breathe_is_eye_rest:
        _text(d, "EYE REST", 64, 6, width=60)
        _text(d, "LOOK 20FT", 64, 18, width=60)
        rem = max(0, _safe_int(data.eye_rest_remaining_s, 20))
        _text(d, f"{rem}S", 64, 32, scale=2, width=60)
        oled_art.draw_progress_bar(d, 64, 54, 60, 6, min(1.0, (20 - min(20, rem)) / 20.0))
    else:
        _text(d, "BREATHE", 64, 6, width=60)
        _text(d, phase, 64, 19, width=60)
        _text(d, f"{max(1, secs)}S", 64, 32, scale=2, width=60)
        oled_art.draw_progress_bar(d, 64, 54, 60, 6, phase_t / 12.0)


def _draw_environment(d, data: ScreenData, _now: float) -> None:
    from . import oled_art
    from .display import _text, text_width

    _text(d, "DESK LIGHT", 4, 2, width=72)
    lux = None if data.lux is None else _clamp(data.lux, 0.0, 99999.0, 0.0)
    if lux is None:
        band, lux_txt, lux_frac = "?", "? LUX", 0.0
    else:
        band = "DIM" if lux < 35.0 else ("GLARE" if lux > 900.0 else "GOOD")
        lux_txt = f"{round(lux)} LUX"
        lux_frac = min(1.0, lux / 400.0)
    _text(d, band, 124 - text_width(band), 2, width=40)
    d.line((4, 11, 123, 11), fill=1)

    _text(d, lux_txt, 4, 15, width=64)
    if data.colour_temp_k is not None:
        k = _clamp(data.colour_temp_k, 1000.0, 12000.0, 4500.0)
        tone = "WARM" if k < 3400 else ("COOL" if k > 5400 else "NEUT")
        kt_txt = f"{round(k)}K {tone}"
        _text(d, kt_txt, 124 - text_width(kt_txt), 15, width=66)
    oled_art.draw_progress_bar(d, 4, 25, 120, 7, lux_frac)

    d.line((4, 38, 123, 38), fill=1)
    blinks = "--" if data.blinks_per_min is None else f"{round(_clamp(data.blinks_per_min, 0.0, 120.0))}"
    _text(d, f"BLINKS/M: {blinks}", 4, 43, width=120)
    rest = "--" if data.eye_rest_in_min is None else f"{max(0, _safe_int(data.eye_rest_in_min, 0))}M"
    _text(d, f"EYE REST: {rest}", 4, 54, width=120)


def _draw_hud(d, data: ScreenData, _now: float) -> None:
    from .display import _text, text_width

    _text(d, "LIVE HUD", 4, 2, width=56)
    fps = _clamp(data.hand_fps, 0.0, 999.0, 0.0)
    fps_txt = f"{fps:.1f} FPS"
    _text(d, fps_txt, 124 - text_width(fps_txt), 2, width=58)
    d.line((4, 11, 123, 11), fill=1)

    d.rectangle((4, 15, 123, 38), outline=1)
    sign = _safe_text(data.hand_sign)
    if sign:
        sc = _clamp(data.hand_score, 0.0, 1.0, 0.0)
        _text(d, f"SIGN:{sign}", 8, 18, width=112)
        f_txt = "-" if data.hand_fingers is None else str(int(_clamp(data.hand_fingers, 0, 5)))
        _text(d, f"F:{f_txt}  CONF:{sc:.2f}", 8, 28, width=112)
    else:
        _text(d, "HAND: NONE", 8, 18, width=112)
        f_txt = "-" if data.hand_fingers is None else str(int(_clamp(data.hand_fingers, 0, 5)))
        _text(d, f"FINGERS: {f_txt}", 8, 28, width=112)

    cpu_txt = "--" if data.pi_cpu_pct is None else f"{round(_clamp(data.pi_cpu_pct, 0, 100))}%"
    tmp_txt = "--" if data.pi_temp_c is None else f"{round(_clamp(data.pi_temp_c, 0, 120))}C"
    lux_txt = "--" if data.lux is None else f"{round(_clamp(data.lux, 0, 99999))}"
    pwr_txt = "THROT!" if data.pi_throttled else "PWR OK"
    _text(d, f"CPU:{cpu_txt} TMP:{tmp_txt}", 4, 43, width=120)
    _text(d, f"LUX:{lux_txt}  {pwr_txt}", 4, 54, width=120)


def _draw_on_call(d, data: ScreenData, now: float) -> None:
    from .display import _text, text_width

    t_now = _fin(now, 0.0)
    d.rectangle((0, 0, 127, 29), fill=1)
    # Animated recording dot
    if int(t_now * 2.0) % 2 == 0:
        d.ellipse((5, 9, 15, 19), fill=0)
    else:
        d.ellipse((5, 9, 15, 19), outline=0)
    title = "ON CALL"
    _text(d, title, 22, 8, scale=2, fill=0, width=102)

    mic_txt = "MIC MUTED" if data.mic_muted else "MIC LIVE"
    if data.mic_muted:
        d.rectangle((6, 36, 121, 47), outline=1)
        _text(d, mic_txt, max(8, (SCREEN_W - text_width(mic_txt)) // 2), 38, width=112)
    else:
        _text(d, mic_txt, max(4, (SCREEN_W - text_width(mic_txt)) // 2), 38, width=120)

    mins = max(0, _safe_int(data.call_minutes, 0))
    foot = f"DO NOT DISTURB {mins}M"
    _text(d, foot, max(4, (SCREEN_W - text_width(foot)) // 2), 54, width=120)


def _draw_pc_vitals(d, data: ScreenData, now: float) -> None:
    from . import oled_art
    from .display import _text, text_width

    t_now = _fin(now, 0.0)
    _text(d, "PC VITALS", 4, 2, width=68)
    status = "LINKED" if data.pc_connected else "WAIT"
    _text(d, status, 124 - text_width(status), 2, width=48)
    d.line((4, 11, 123, 11), fill=1)

    if not data.pc_connected:
        _text(d, "PC LINK WAIT", 28, 22, width=96)
        _text(d, "CONNECT USB-C DATA", 10, 35, width=112)
        _text(d, "SPLITTER FOR STATS", 10, 46, width=112)
        return

    rows = (
        ("CPU", _clamp(data.pc_cpu_pct, 0, 100, 0)),
        ("GPU", _clamp(data.pc_gpu_pct, 0, 100, 0)),
        ("RAM", _clamp(data.pc_ram_pct, 0, 100, 0)),
        ("TMP", _clamp(data.pc_temp_c, 0, 100, 0)),
    )
    for idx, (label, val) in enumerate(rows):
        y = 14 + idx * 9
        _text(d, label, 4, y, width=22)
        oled_art.draw_progress_bar(d, 26, y + 1, 70, 5, val / 100.0)
        suffix = "C" if label == "TMP" else "%"
        val_txt = f"{round(val)}{suffix}"
        _text(d, val_txt, 124 - text_width(val_txt), y, width=26)

    d.line((4, 51, 123, 51), fill=1)
    # Crisp 4x5 play triangle icon (no '>' glyph in 5x7 _FONT)
    d.polygon(((4, 55), (4, 61), (9, 58)), fill=1)
    track = _safe_text(data.media_track, "NO MEDIA")
    if len(track) > 13:
        scroll = track + "   "
        offset = int(max(0.0, t_now) * 2.5) % len(scroll)
        shown = (scroll + scroll)[offset : offset + 13]
    else:
        shown = track
    _text(d, shown, 12, 55, width=80)
    vol = _clamp(data.media_volume, 0, 100, 50)
    oled_art.draw_progress_bar(d, 96, 56, 28, 5, vol / 100.0)


def _draw_pet(d, data: ScreenData, now: float) -> None:
    from . import oled_art
    from .display import _text, text_width

    t_now = _fin(now, 0.0)
    # Mini Buddy portrait card on left
    d.rounded_rectangle((4, 4, 48, 46), radius=5, outline=1)
    mood = _safe_text(data.pet_mood, "HAPPY")
    if mood == "SLEEPY":
        d.line((12, 22, 22, 22), fill=1, width=2)
        d.line((30, 22, 40, 22), fill=1, width=2)
        oled_art.draw_zzz(d, 34, 6, t_now)
    elif mood == "FOCUSED":
        d.rounded_rectangle((12, 18, 22, 28), radius=2, fill=1)
        d.rounded_rectangle((30, 18, 40, 28), radius=2, fill=1)
        d.rectangle((10, 15, 42, 19), fill=0)
    else:
        d.rounded_rectangle((12, 15, 22, 28), radius=3, fill=1)
        d.rounded_rectangle((30, 15, 40, 28), radius=3, fill=1)
        d.ellipse((10, 23, 24, 33), fill=0)
        d.ellipse((28, 23, 42, 33), fill=0)
        oled_art.draw_sparkle(d, 20, 6, t_now)
    d.arc((20, 31, 32, 39), start=0, end=180, fill=1, width=2)

    lvl = max(1, _safe_int(data.pet_level, 1))
    lvl_txt = f"LV {lvl}"
    _text(d, lvl_txt, 4 + (44 - text_width(lvl_txt)) // 2, 51, width=44)

    _text(d, "BUDDY STATS", 56, 4, width=68)
    d.line((56, 13, 123, 13), fill=1)
    stats = (
        ("FOC", _clamp(data.pet_focus, 0, 100, 50)),
        ("POS", _clamp(data.pet_posture, 0, 100, 50)),
        ("BRK", _clamp(data.pet_breaks, 0, 100, 50)),
    )
    for idx, (label, pct) in enumerate(stats):
        y = 19 + idx * 14
        _text(d, label, 56, y, width=20)
        oled_art.draw_progress_bar(d, 77, y + 1, 46, 6, pct / 100.0)


def _draw_screensaver(d, data: ScreenData, now: float) -> None:
    from .display import _text, text_width

    t_now = _fin(now, 0.0)
    # Sparse drifting 1-bit starfield (burn-in safe)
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
    # Slowly wander across the entire canvas so no pixel stays lit continuously.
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
