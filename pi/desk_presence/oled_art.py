"""Crisp 1-bit pixel-art primitives and animated sprites for the 128x64 SSD1306 OLED.

This module is pure Python stdlib at import time (no Pillow, luma, or network imports).
All drawing helpers accept a PIL ImageDraw-compatible object operating on mode "1"
images (pixel values 0/1) and gracefully handle edge inputs (NaN, inf, negative t,
unknown names, out-of-range progress).

Coordinate convention: ``(x, y)`` is the top-left corner of every sprite, icon, and
progress bar so callers can position art reliably against screen margins.
"""

from __future__ import annotations

import math
from typing import Sequence

__all__ = [
    "blit_sprite",
    "draw_hand",
    "draw_heart",
    "draw_note",
    "draw_sweat",
    "draw_zzz",
    "draw_cup",
    "draw_sparkle",
    "draw_mark",
    "draw_crown",
    "draw_hourglass",
    "draw_throw",
    "draw_icon",
    "draw_progress_bar",
]

# ---------------------------------------------------------------------------
# Internal validation helpers
# ---------------------------------------------------------------------------


def _finite_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(num):
        return default
    return num


def _safe_xy(x: object, y: object) -> tuple[int, int] | None:
    if isinstance(x, bool) or isinstance(y, bool):
        return None
    try:
        fx, fy = float(x), float(y)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return None
    if not (math.isfinite(fx) and math.isfinite(fy)):
        return None
    return round(fx), round(fy)


def _safe_scale(scale: object) -> int:
    if isinstance(scale, bool):
        return 0
    try:
        fs = float(scale)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(fs) or fs < 1.0:
        return 0
    return int(fs)


def _safe_time(t: object) -> float:
    return _finite_float(t, 0.0)


def _clamp_fraction(fraction: object) -> float:
    if isinstance(fraction, bool):
        return 0.0
    try:
        val = float(fraction)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if math.isnan(val):
        return 0.0
    if val <= 0.0:
        return 0.0
    if val >= 1.0:
        return 1.0
    return val


def _normalize_pattern(pattern: str | Sequence[str]) -> list[str]:
    if isinstance(pattern, str):
        lines = pattern.splitlines()
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()
        return lines
    return [str(row) for row in pattern]


# ---------------------------------------------------------------------------
# Core blitter
# ---------------------------------------------------------------------------


def blit_sprite(
    draw,
    x: int,
    y: int,
    pattern: str | Sequence[str],
    fill: int = 1,
    scale: int = 1,
    flip_x: bool = False,
    clear_bg: bool = False,
) -> None:
    """Blit an ASCII pixel-art pattern onto ``draw`` at top-left ``(x, y)``.

    Characters:
    - ``'#'``: lit pixel (``fill``)
    - ``'0'``: explicit clear/hole (``0 if fill else 1``)
    - ``'.'`` or ``' '``: transparent (or cleared when ``clear_bg=True``)
    """
    origin = _safe_xy(x, y)
    px_scale = _safe_scale(scale)
    if origin is None or px_scale <= 0 or draw is None:
        return
    rows = _normalize_pattern(pattern)
    if not rows:
        return
    width = max((len(r) for r in rows), default=0)
    if width <= 0:
        return

    ox, oy = origin
    ink = 1 if fill else 0
    bg = 0 if ink else 1

    if clear_bg:
        draw.rectangle(
            (ox, oy, ox + width * px_scale - 1, oy + len(rows) * px_scale - 1),
            fill=bg,
        )

    for r_idx, row in enumerate(rows):
        padded = row.ljust(width, ".")
        if flip_x:
            padded = padded[::-1]
        py = oy + r_idx * px_scale
        for c_idx, ch in enumerate(padded):
            if ch == "#":
                color = ink
            elif ch == "0":
                color = bg
            else:
                continue
            px = ox + c_idx * px_scale
            if px_scale == 1:
                draw.point((px, py), fill=color)
            else:
                draw.rectangle((px, py, px + px_scale - 1, py + px_scale - 1), fill=color)


# ---------------------------------------------------------------------------
# Animated extra sprites (hand-tuned 1-bit pixel art for 128x64 SSD1306)
# ---------------------------------------------------------------------------

_HAND_FRAMES = (
    # Frame 0: Tilted slightly left
    (
        "..##.##.#.......",
        "..##.##.##.#....",
        "..##.##.##.##...",
        ".###.##.##.##...",
        "..##.##.##.##...",
        "..###########...",
        "..############..",
        ".##.##########..",
        ".#############..",
        "..###########...",
        "...##########...",
        "....########....",
        ".....######.....",
        ".....######.....",
        "................",
        "................",
    ),
    # Frame 1: Upright friendly open palm
    (
        "......##.##.....",
        "...##.##.##.....",
        "...##.##.##.##..",
        "...##.##.##.##..",
        "...##.##.##.##..",
        "...###########..",
        "...###########..",
        "#..###########..",
        "##.###########..",
        "##############..",
        ".############...",
        "..###########...",
        "...#########....",
        "....#######.....",
        "....#######.....",
        "................",
    ),
    # Frame 2: Tilted slightly right
    (
        ".......#.##.##..",
        "....#.##.##.##..",
        "...##.##.##.##..",
        "...##.##.##.###.",
        "...##.##.##.##..",
        "...###########..",
        "..############..",
        "..##########.##.",
        "..#############.",
        "...###########..",
        "...##########...",
        "....########....",
        ".....######.....",
        ".....######.....",
        "................",
        "................",
    ),
)

_HEART_FRAMES = (
    # Small (rest, centered)
    (
        "...............",
        "...............",
        "...###...###...",
        "..##0#####.##..",
        "..#0#########..",
        "..###########..",
        "...#########...",
        "....#######....",
        ".....#####.....",
        "......###......",
        ".......#.......",
        "...............",
        "...............",
        "...............",
    ),
    # Medium (centered)
    (
        "...............",
        "..####...####..",
        ".##0###.######.",
        ".#0###########.",
        ".#############.",
        ".#############.",
        "..###########..",
        "...#########...",
        "....#######....",
        ".....#####.....",
        "......###......",
        ".......#.......",
        "...............",
        "...............",
    ),
    # Big (peak beat)
    (
        "..####...####..",
        ".######.######.",
        "###0###########",
        "##0############",
        "###############",
        "###############",
        ".#############.",
        "..###########..",
        "...#########...",
        "....#######....",
        ".....#####.....",
        "......###......",
        ".......#.......",
        "...............",
    ),
)

_NOTE_FRAMES = (
    # Flag curled down
    (
        "......##....",
        "......###...",
        "......####..",
        "......##.##.",
        "......##..##",
        "......##..#.",
        "......##....",
        "......##....",
        "......##....",
        "..######....",
        ".######.....",
        ".##0###.....",
        ".#####......",
        "..###.......",
    ),
    # Flag lifted slightly
    (
        "......###...",
        "......####..",
        "......##.##.",
        "......##..##",
        "......##..##",
        "......##....",
        "......##....",
        "......##....",
        "......##....",
        "..######....",
        ".######.....",
        ".##0###.....",
        ".#####......",
        "..###.......",
    ),
)

_SWEAT_FRAMES = (
    # Small forming drop
    (
        "....#....",
        "...###...",
        "...#0#...",
        "..#####..",
        "...###...",
        ".........",
    ),
    # Classic plump teardrop
    (
        "....#....",
        "...###...",
        "...###...",
        "..##0##..",
        ".##0####.",
        ".#######.",
        ".#######.",
        "..#####..",
        "...###...",
    ),
    # Falling slightly elongated drop
    (
        "....#....",
        "....#....",
        "...###...",
        "..##0##..",
        ".##0####.",
        ".#######.",
        "..#####..",
        "...###...",
    ),
)

_Z_SMALL = (
    "###",
    "..#",
    ".#.",
    "#..",
    "###",
)

_Z_MED = (
    "####",
    "..#.",
    ".#..",
    "####",
)

_Z_LARGE = (
    "#####",
    "...#.",
    "..#..",
    ".#...",
    "#####",
)

_CUP_STEAM_FRAMES = (
    (
        "....#....#..",
        "...#....#...",
        "....#....#..",
        ".....#....#.",
        "............",
    ),
    (
        "...#....#...",
        "....#....#..",
        ".....#....#.",
        "....#....#..",
        "............",
    ),
    (
        ".....#....#.",
        "....#....#..",
        "...#....#...",
        "....#....#..",
        "............",
    ),
    (
        "....#....#..",
        ".....#....#.",
        "....#....#..",
        "...#....#...",
        "............",
    ),
)

_CUP_BODY = (
    "..##########....",
    "..#00000000###..",
    "..##########..#.",
    "..##0#######..#.",
    "..##0#######..#.",
    "..##0#########..",
    "..##########....",
    "...########.....",
    ".############...",
    "..##########....",
)

_STAR_LARGE = (
    "....#....",
    "....#....",
    "...###...",
    "..#####..",
    "#########",
    "..#####..",
    "...###...",
    "....#....",
    "....#....",
)

_STAR_MED = (
    "...#...",
    "...#...",
    "..###..",
    "#######",
    "..###..",
    "...#...",
    "...#...",
)

_STAR_SMALL = (
    "..#..",
    ".###.",
    "#####",
    ".###.",
    "..#..",
)

_STAR_TINY = (
    ".#.",
    "###",
    ".#.",
)

_MARK_QUESTION = (
    "..######..",
    ".########.",
    "###....###",
    "##......##",
    ".......###",
    "......###.",
    "....####..",
    "....###...",
    "....###...",
    "..........",
    "....###...",
    "....###...",
    "....###...",
)

_MARK_BANG = (
    "...####...",
    "...####...",
    "...####...",
    "...####...",
    "...####...",
    "....##....",
    "....##....",
    "....##....",
    "..........",
    "....##....",
    "...####...",
    "...####...",
    "....##....",
)

_CROWN_BODY = (
    ".#......#......#.",
    "###....###....###",
    ".#......#......#.",
    ".##....###....##.",
    ".###..#####..###.",
    ".###############.",
    ".###0#######0###.",
    ".######0#0######.",
    ".###0#######0###.",
    ".###############.",
    ".###############.",
)

_HOURGLASS_FRAMES = (
    # Frame 0: Top full, bottom empty
    (
        ".###########.",
        ".###########.",
        "..#0000000#..",
        "..#0#####0#..",
        "...#0###0#...",
        "....#0#0#....",
        ".....#0#.....",
        "......#......",
        ".....#0#.....",
        "....#000#....",
        "...#00000#...",
        "..#0000000#..",
        "..#0000000#..",
        ".###########.",
        ".###########.",
    ),
    # Frame 1: 3/4 top, tiny pile bottom
    (
        ".###########.",
        ".###########.",
        "..#0000000#..",
        "..#0000000#..",
        "...#0###0#...",
        "....#0#0#....",
        ".....#0#.....",
        "......#......",
        ".....#0#.....",
        "....#000#....",
        "...#00000#...",
        "..#00###00#..",
        "..#0#####0#..",
        ".###########.",
        ".###########.",
    ),
    # Frame 2: Half top, half bottom with falling grain
    (
        ".###########.",
        ".###########.",
        "..#0000000#..",
        "..#0000000#..",
        "...#00000#...",
        "....#0#0#....",
        ".....#0#.....",
        "......#......",
        ".....#.#.....",
        "....#0#0#....",
        "...#0###0#...",
        "..#0#####0#..",
        "..#0#####0#..",
        ".###########.",
        ".###########.",
    ),
    # Frame 3: Little left top, bottom nearly full
    (
        ".###########.",
        ".###########.",
        "..#0000000#..",
        "..#0000000#..",
        "...#00000#...",
        "....#000#....",
        ".....#0#.....",
        "......#......",
        ".....#0#.....",
        "....#0#0#....",
        "...#0###0#...",
        "..#0#####0#..",
        "..#########..",
        ".###########.",
        ".###########.",
    ),
    # Frame 4: Top empty, bottom full
    (
        ".###########.",
        ".###########.",
        "..#0000000#..",
        "..#0000000#..",
        "...#00000#...",
        "....#000#....",
        ".....#0#.....",
        "......#......",
        ".....###.....",
        "....#####....",
        "...#######...",
        "..#########..",
        "..#########..",
        ".###########.",
        ".###########.",
    ),
)


def draw_hand(draw, x: int, y: int, t: float, scale: int = 1) -> None:
    """Friendly waving palm (16x16 base box)."""
    origin = _safe_xy(x, y)
    px_scale = _safe_scale(scale)
    if origin is None or px_scale <= 0:
        return
    tt = _safe_time(t)
    # 4-step pendulum: left -> upright -> right -> upright
    phase = int(math.floor(tt * 4.0)) % 4
    frame_idx = (0, 1, 2, 1)[phase]
    blit_sprite(draw, origin[0], origin[1], _HAND_FRAMES[frame_idx], fill=1, scale=px_scale)


def draw_heart(draw, x: int, y: int, t: float, scale: int = 1) -> None:
    """Pulsing heart with lub-dub rhythm (15x14 base box)."""
    origin = _safe_xy(x, y)
    px_scale = _safe_scale(scale)
    if origin is None or px_scale <= 0:
        return
    tt = _safe_time(t)
    # Lub-dub heartbeat cycle ~1.25s
    phase = (tt * 0.8) % 1.0
    if phase < 0.14:
        frame = _HEART_FRAMES[2]
    elif phase < 0.28:
        frame = _HEART_FRAMES[1]
    elif phase < 0.42:
        frame = _HEART_FRAMES[2]
    elif phase < 0.58:
        frame = _HEART_FRAMES[1]
    else:
        frame = _HEART_FRAMES[0]
    blit_sprite(draw, origin[0], origin[1], frame, fill=1, scale=px_scale)


def draw_note(draw, x: int, y: int, t: float, scale: int = 1) -> None:
    """Bobbing eighth note with fluttering flag (12x17 base box)."""
    origin = _safe_xy(x, y)
    px_scale = _safe_scale(scale)
    if origin is None or px_scale <= 0:
        return
    tt = _safe_time(t)
    bob = round(1.5 * (1.0 - math.cos(tt * 2.0 * math.pi * 1.5)))
    flag_idx = int(math.floor(tt * 3.0)) % len(_NOTE_FRAMES)
    blit_sprite(draw, origin[0], origin[1] + bob * px_scale, _NOTE_FRAMES[flag_idx], fill=1, scale=px_scale)


def draw_sweat(draw, x: int, y: int, t: float, scale: int = 1) -> None:
    """Falling sweat drop (9x16 base box)."""
    origin = _safe_xy(x, y)
    px_scale = _safe_scale(scale)
    if origin is None or px_scale <= 0:
        return
    tt = _safe_time(t)
    phase = (tt * 1.1) % 1.0
    dy = round(phase * 7.0)
    if phase < 0.2:
        frame = _SWEAT_FRAMES[0]
    elif phase < 0.72:
        frame = _SWEAT_FRAMES[1]
    else:
        frame = _SWEAT_FRAMES[2]
    blit_sprite(draw, origin[0], origin[1] + dy * px_scale, frame, fill=1, scale=px_scale)


def draw_zzz(draw, x: int, y: int, t: float, scale: int = 1) -> None:
    """Floating staggered Zzz drifting upward diagonally with clear separation (18x18 base box)."""
    origin = _safe_xy(x, y)
    px_scale = _safe_scale(scale)
    if origin is None or px_scale <= 0:
        return
    tt = _safe_time(t)
    ox, oy = origin
    # Three clearly separated ascending slots: bottom-left (small), mid (med), top-right (large)
    base_slots = (
        (0, 12, _Z_SMALL),
        (5, 7, _Z_MED),
        (11, 1, _Z_LARGE),
    )
    phase = int(math.floor(tt * 3.0)) % 4
    # Cycle which Z's are shown (always keep at least 2 clearly separated Z's lit)
    visible = ((0, 1), (0, 1, 2), (1, 2), (0, 2))[phase]
    drift = round(math.sin(tt * 2.0 * math.pi * 0.75))
    for idx in visible:
        sx, sy, glyph = base_slots[idx]
        dy = -drift if idx == 1 else drift
        blit_sprite(
            draw,
            ox + sx * px_scale,
            oy + max(0, sy + dy) * px_scale,
            glyph,
            fill=1,
            scale=px_scale,
        )


def draw_cup(draw, x: int, y: int, t: float, scale: int = 1) -> None:
    """Steaming water/coffee cup (16x15 base box)."""
    origin = _safe_xy(x, y)
    px_scale = _safe_scale(scale)
    if origin is None or px_scale <= 0:
        return
    tt = _safe_time(t)
    ox, oy = origin
    steam_idx = int(math.floor(tt * 3.0)) % len(_CUP_STEAM_FRAMES)
    blit_sprite(draw, ox, oy, _CUP_STEAM_FRAMES[steam_idx], fill=1, scale=px_scale)
    blit_sprite(draw, ox, oy + 5 * px_scale, _CUP_BODY, fill=1, scale=px_scale)


def draw_sparkle(draw, x: int, y: int, t: float, scale: int = 1) -> None:
    """Twinkling four-point stars (16x16 base box)."""
    origin = _safe_xy(x, y)
    px_scale = _safe_scale(scale)
    if origin is None or px_scale <= 0:
        return
    tt = _safe_time(t)
    ox, oy = origin
    phase = int(math.floor(tt * 4.0)) % 4

    # Main star in center-left
    main_seq = (_STAR_LARGE, _STAR_MED, _STAR_SMALL, _STAR_MED)
    main = main_seq[phase]
    m_off = (9 - len(main)) // 2
    blit_sprite(draw, ox + m_off * px_scale, oy + (3 + m_off) * px_scale, main, fill=1, scale=px_scale)

    # Upper-right staggered mini twinkle
    if phase in (1, 2):
        s_pat = _STAR_SMALL if phase == 2 else _STAR_TINY
        s_off = (5 - len(s_pat)) // 2
        blit_sprite(draw, ox + (10 + s_off) * px_scale, oy + s_off * px_scale, s_pat, fill=1, scale=px_scale)

    # Lower-right staggered tiny glint
    if phase in (0, 3):
        blit_sprite(draw, ox + 11 * px_scale, oy + 11 * px_scale, _STAR_TINY, fill=1, scale=px_scale)


def draw_mark(draw, x: int, y: int, t: float, kind: str = "?", scale: int = 1) -> None:
    """Crisp bobbing '?' or '!' alert mark (10x16 base box)."""
    origin = _safe_xy(x, y)
    px_scale = _safe_scale(scale)
    if origin is None or px_scale <= 0:
        return
    key = kind.strip().lower() if isinstance(kind, str) else ""
    if key in ("?", "question"):
        pattern = _MARK_QUESTION
    elif key in ("!", "bang"):
        pattern = _MARK_BANG
    else:
        return
    tt = _safe_time(t)
    bob = round(1.5 * (1.0 - math.cos(tt * 2.0 * math.pi * 1.5)))
    blit_sprite(draw, origin[0], origin[1] + bob * px_scale, pattern, fill=1, scale=px_scale)


def draw_crown(draw, x: int, y: int, t: float, scale: int = 1) -> None:
    """Victory crown with hopping peak sparkle (17x13 base box)."""
    origin = _safe_xy(x, y)
    px_scale = _safe_scale(scale)
    if origin is None or px_scale <= 0:
        return
    tt = _safe_time(t)
    ox, oy = origin
    bob = round(0.8 * (1.0 - math.cos(tt * 2.0 * math.pi * 1.2)))
    blit_sprite(draw, ox, oy + (2 + bob) * px_scale, _CROWN_BODY, fill=1, scale=px_scale)
    # Little twinkling spark above one of the 3 crown tips
    spark_idx = int(math.floor(tt * 3.0)) % 3
    sx = (0, 7, 14)[spark_idx]
    blit_sprite(draw, ox + sx * px_scale, oy + bob * px_scale, _STAR_TINY, fill=1, scale=px_scale)


def draw_hourglass(draw, x: int, y: int, t: float, scale: int = 1) -> None:
    """Animated focus timer hourglass (13x15 base box)."""
    origin = _safe_xy(x, y)
    px_scale = _safe_scale(scale)
    if origin is None or px_scale <= 0:
        return
    tt = _safe_time(t)
    idx = int(math.floor(tt * 2.0)) % len(_HOURGLASS_FRAMES)
    blit_sprite(draw, origin[0], origin[1], _HOURGLASS_FRAMES[idx], fill=1, scale=px_scale)


# ---------------------------------------------------------------------------
# RPS gesture sprites ("rock", "paper", "scissors")
# ---------------------------------------------------------------------------

_RPS_18 = {
    "rock": (
        "..................",
        "..................",
        "...###.##.##.##...",
        "..####0##0##0###..",
        "..####0##0##0###..",
        "..####0##0##0###..",
        "..####0##0##0###..",
        "..###00000000###..",
        ".###000#######0#..",
        ".#####0#########..",
        ".#####0#########..",
        ".####00#########..",
        "..##0000########..",
        "..##############..",
        "...############...",
        "....##########....",
        "..................",
        "..................",
    ),
    "paper": (
        "......##.##.......",
        "......##.##.##....",
        "...##.##.##.##....",
        "...##.##.##.##....",
        "...##.##.##.##.##.",
        "...##.##.##.##.##.",
        "...##0##0##0##0##.",
        "...##0##0##0##0##.",
        ".#.##0##0##0##0##.",
        ".####0###########.",
        ".################.",
        "..###############.",
        "..##############..",
        "...#############..",
        "...############...",
        "....##########....",
        ".....########.....",
        "..................",
    ),
    "scissors": (
        "..##........##....",
        "..###......###....",
        "...###....###.....",
        "...###....###.....",
        "....###..###......",
        "....###..###......",
        ".....###.##..##...",
        ".....######0###...",
        "...###0####0###...",
        "..####0###0####...",
        "..####0###0####...",
        "..###00########...",
        "...############...",
        "...############...",
        "....##########....",
        ".....########.....",
        "......######......",
        "..................",
    ),
}

_RPS_12 = {
    "rock": (
        "............",
        "..##.##.##..",
        ".###0##0###.",
        ".###0##0###.",
        ".##00000###.",
        ".###0######.",
        ".###0######.",
        "..#00######.",
        "..########..",
        "...######...",
        "............",
        "............",
    ),
    "paper": (
        "....#.#.#...",
        "..#.#.#.#...",
        "..#.#.#.#.#.",
        "..#0#0#0#0#.",
        ".##0#0#0#0#.",
        ".##########.",
        "..#########.",
        "..########..",
        "...#######..",
        "...######...",
        "....####....",
        "............",
    ),
    "scissors": (
        ".##....##...",
        "..##..##....",
        "..##..##....",
        "...###.#.##.",
        "..##0###0##.",
        "..##0##0###.",
        "..#00######.",
        "..#########.",
        "...#######..",
        "....#####...",
        "............",
        "............",
    ),
}


def draw_throw(draw, x: int, y: int, throw: str, size: int = 18, flip_x: bool = False) -> None:
    """Crisp RPS gesture sprite ('rock', 'paper', 'scissors') fit into a size x size box."""
    origin = _safe_xy(x, y)
    if origin is None or not isinstance(throw, str):
        return
    if isinstance(size, bool):
        return
    try:
        fsize = float(size)
    except (TypeError, ValueError, OverflowError):
        return
    if not math.isfinite(fsize) or fsize < 8.0:
        return
    box = int(fsize)
    key = throw.strip().lower()
    if key not in _RPS_18:
        return

    if box < 16:
        pattern = _RPS_12[key]
        base = 12
        px_scale = 1
    else:
        pattern = _RPS_18[key]
        base = 18
        px_scale = max(1, box // base)

    drawn_w = base * px_scale
    ox = origin[0] + max(0, (box - drawn_w) // 2)
    oy = origin[1] + max(0, (box - drawn_w) // 2)
    blit_sprite(draw, ox, oy, pattern, fill=1, scale=px_scale, flip_x=flip_x)


# ---------------------------------------------------------------------------
# Small crisp 7-9px UI icons
# ---------------------------------------------------------------------------

_ICONS = {
    "clock": (
        "..#####..",
        ".##000##.",
        "##00#00##",
        "#000#000#",
        "#000##00#",
        "#00000#0#",
        "##00000##",
        ".##000##.",
        "..#####..",
    ),
    "coffee": (
        "..#..#...",
        "...#..#..",
        ".........",
        ".######..",
        ".#0000###",
        ".######.#",
        ".######..",
        "..####...",
        ".######..",
    ),
    "posture": (
        "...###...",
        "...###...",
        "....#....",
        "..#####..",
        "..#.#.#..",
        "....#....",
        "...###...",
        "...#.#...",
        "..##.##..",
    ),
    "bolt": (
        "...####",
        "..####.",
        ".####..",
        "#######",
        "...###.",
        "..###..",
        ".##....",
        "##.....",
        "#......",
    ),
    "camera": (
        "..#####..",
        "..#####..",
        "#########",
        "###000###",
        "##0###0##",
        "##0#0#0##",
        "###000###",
        "#########",
    ),
    "check": (
        ".......##",
        "......###",
        ".....###.",
        "##..###..",
        "######...",
        ".####....",
        "..##.....",
    ),
    "warning": (
        "....#....",
        "...###...",
        "...#0#...",
        "..##0##..",
        "..##0##..",
        ".###0###.",
        ".####0##.",
        "####0####",
        "#########",
    ),
}


def draw_icon(draw, x: int, y: int, name: str, fill: int = 1) -> None:
    """Draw a crisp 7-9px UI icon at top-left ``(x, y)``.

    Supported names: ``clock``, ``coffee``, ``posture``, ``bolt``, ``camera``,
    ``check``, ``warning``.
    """
    origin = _safe_xy(x, y)
    if origin is None or not isinstance(name, str):
        return
    key = name.strip().lower()
    pattern = _ICONS.get(key)
    if pattern is None:
        return
    blit_sprite(draw, origin[0], origin[1], pattern, fill=fill, scale=1)


# ---------------------------------------------------------------------------
# Rounded progress bar
# ---------------------------------------------------------------------------


def draw_progress_bar(draw, x: int, y: int, w: int, h: int, fraction: float, fill: int = 1) -> None:
    """Draw a crisp 1-bit rounded progress bar with clamped fill fraction."""
    origin = _safe_xy(x, y)
    dims = _safe_xy(w, h)
    if origin is None or dims is None or draw is None:
        return
    ox, oy = origin
    bw, bh = dims
    if bw <= 0 or bh <= 0:
        return

    ink = 1 if fill else 0
    x1 = ox + bw - 1
    y1 = oy + bh - 1
    frac = _clamp_fraction(fraction)

    # Pixel-exact rounded outline (avoids PIL odd-radius jaggies on SSD1306)
    if bw >= 4 and bh >= 4:
        draw.line((ox + 1, oy, x1 - 1, oy), fill=ink)
        draw.line((ox + 1, y1, x1 - 1, y1), fill=ink)
        draw.line((ox, oy + 1, ox, y1 - 1), fill=ink)
        draw.line((x1, oy + 1, x1, y1 - 1), fill=ink)
    elif bw == 1 or bh == 1:
        draw.rectangle((ox, oy, x1, y1), fill=ink)
        return
    else:
        draw.rectangle((ox, oy, x1, y1), outline=ink)

    if frac <= 0.0:
        return

    # Inner track with crisp 1px gap when height & width allow
    if bh >= 5 and bw >= 6:
        ix0, iy0 = ox + 2, oy + 2
        ix1, iy1 = x1 - 2, y1 - 2
    elif bh >= 3 and bw >= 4:
        ix0, iy0 = ox + 1, oy + 1
        ix1, iy1 = x1 - 1, y1 - 1
    else:
        ix0, iy0, ix1, iy1 = ox, oy, x1, y1

    max_w = ix1 - ix0 + 1
    if max_w <= 0 or iy1 < iy0:
        return

    fill_w = max(1, min(max_w, round(max_w * frac)))
    fx1 = ix0 + fill_w - 1
    draw.rectangle((ix0, iy0, fx1, iy1), fill=ink)
