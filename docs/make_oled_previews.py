"""Offline OLED documentation preview generator for Camera Buddy.

Generates crisp 3x-upscaled PNG contact sheets from the real 128x64 monochrome
renderers in ``desk_presence.eyes`` and ``desk_presence.display``:
- ``docs/oled-eyes.png``   — 6 core animated eye states (3x2 grid)
- ``docs/oled-layout.png`` — 9 status, recovery, and habit card screens (3x3 grid)

Uses Pillow only — zero network calls, zero hardware libraries required.

Usage:
    python docs/make_oled_previews.py
    python docs/make_oled_previews.py --out ./tmp-previews
"""

from __future__ import annotations

import argparse
from dataclasses import replace
import sys
from pathlib import Path
from typing import Sequence

from PIL import Image, ImageDraw, ImageFont

# Allow running directly as `python docs/make_oled_previews.py` from repo root.
_PI_DIR = Path(__file__).resolve().parents[1] / "pi"
if str(_PI_DIR) not in sys.path:
    sys.path.insert(0, str(_PI_DIR))

from desk_presence import display, eyes, protocol  # noqa: E402
from desk_presence.display import Snapshot  # noqa: E402
from desk_presence.habits import Card  # noqa: E402
from desk_presence.presence import State  # noqa: E402

SCREEN_W = 128
SCREEN_H = 64
SCALE = 3

# Clean dark-OLED framing palette
BG_COLOR = (13, 17, 23)
BORDER_COLOR = (48, 54, 61)
TITLE_COLOR = (240, 246, 252)
SUBTITLE_COLOR = (139, 148, 158)
LABEL_COLOR = (182, 190, 200)
OLED_ON = (245, 249, 255)
OLED_OFF = (4, 6, 9)

_FONT_CANDIDATES_BOLD = (
    "DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "arialbd.ttf",
    "Arial Bold.ttf",
)
_FONT_CANDIDATES_REGULAR = (
    "DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "arial.ttf",
    "Arial.ttf",
)


def _load_font(size: int, *, bold: bool = False) -> ImageFont.ImageFont:
    candidates = _FONT_CANDIDATES_BOLD if bold else _FONT_CANDIDATES_REGULAR
    for name in candidates:
        try:
            return ImageFont.truetype(name, size=size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _upscale_oled(mono: Image.Image, scale: int = SCALE) -> Image.Image:
    """Convert a 128x64 mode '1' image into a crisp nearest-neighbor dark-OLED RGB tile."""
    binary = mono.convert("1")
    rgb = Image.new("RGB", binary.size, OLED_OFF)
    fg = Image.new("RGB", binary.size, OLED_ON)
    rgb.paste(fg, (0, 0), binary.convert("L"))
    return rgb.resize((SCREEN_W * scale, SCREEN_H * scale), Image.NEAREST)


def _compose_sheet(
    title: str,
    subtitle: str,
    tiles: Sequence[tuple[str, Image.Image]],
    *,
    columns: int = 3,
    scale: int = SCALE,
) -> Image.Image:
    tile_w = SCREEN_W * scale
    tile_h = SCREEN_H * scale
    margin_x = 24
    margin_top = 20
    margin_bottom = 24
    header_h = 62
    gap_x = 18
    gap_y = 22
    label_h = 20

    rows = (len(tiles) + columns - 1) // columns
    sheet_w = margin_x * 2 + columns * tile_w + (columns - 1) * gap_x
    sheet_h = margin_top + header_h + rows * (label_h + tile_h) + (rows - 1) * gap_y + margin_bottom

    sheet = Image.new("RGB", (sheet_w, sheet_h), BG_COLOR)
    draw = ImageDraw.Draw(sheet)

    title_font = _load_font(22, bold=True)
    sub_font = _load_font(13, bold=False)
    label_font = _load_font(13, bold=False)

    draw.text((margin_x, margin_top), title, font=title_font, fill=TITLE_COLOR)
    draw.text((margin_x, margin_top + 29), subtitle, font=sub_font, fill=SUBTITLE_COLOR)

    grid_top = margin_top + header_h
    for idx, (label, mono_img) in enumerate(tiles):
        r, c = divmod(idx, columns)
        x = margin_x + c * (tile_w + gap_x)
        y = grid_top + r * (label_h + tile_h + gap_y)
        draw.text((x, y), label, font=label_font, fill=LABEL_COLOR)
        sy = y + label_h
        draw.rectangle((x - 1, sy - 1, x + tile_w, sy + tile_h), outline=BORDER_COLOR)
        sheet.paste(_upscale_oled(mono_img, scale=scale), (x, sy))

    return sheet


def _watching(**changes) -> Snapshot:
    return replace(
        Snapshot(
            phase="watching",
            frame_time=10.0,
            state=State.SEATED,
            pc_status=protocol.UNLOCKED,
            people=1,
            upper_points=7,
            lux=100.0,
        ),
        **changes,
    )


def _render_eye_sample(snapshot: Snapshot, now: float, *, extra_time: float = 0.25) -> Image.Image:
    """Render a settled eye pose straight from ``eyes.choose`` and ``eyes.draw_shape``."""
    look = eyes.choose(snapshot, now)
    shape = eyes.SHAPES[look.mood]
    return eyes.draw_shape(look, shape, look.x, look.y, openness=1.0, now=extra_time, mouth=True)


def build_eyes_sheet(scale: int = SCALE) -> Image.Image:
    """3x2 showcase matching docs/software-guide.md 'The eyes' caption."""
    tiles = [
        (
            "Seated / looking at you",
            _render_eye_sample(_watching(look_x=0.5), 10.0),
        ),
        (
            "Lock countdown / worried",
            _render_eye_sample(
                _watching(state=State.AWAY, people=0, upper_points=0, lock_seconds=1.2),
                10.0,
                extra_time=0.45,
            ),
        ),
        (
            "Typing / lock held",
            _render_eye_sample(
                _watching(state=State.AWAY, people=0, upper_points=0, action="HELD: TYPING", action_until=15.0),
                10.0,
                extra_time=0.1,
            ),
        ),
        (
            "PC locked / asleep",
            _render_eye_sample(
                _watching(state=State.AWAY, people=0, upper_points=0, pc_status=protocol.LOCK_SCREEN),
                10.0,
                extra_time=0.4,
            ),
        ),
        (
            "Face recognized / happy",
            _render_eye_sample(
                _watching(face_result="WOULD UNLOCK", face_until=15.0, face="FACE PRACTICE READY"),
                10.0,
                extra_time=0.15,
            ),
        ),
        (
            "Second person / surprised",
            _render_eye_sample(
                _watching(second_person=True, people=2),
                10.0,
                extra_time=0.15,
            ),
        ),
    ]
    return _compose_sheet(
        "Camera-Buddy | OLED eyes",
        f"Actual 128 x 64 renderer output, enlarged {scale}x.",
        tiles,
        columns=3,
        scale=scale,
    )


def build_layout_sheet(scale: int = SCALE) -> Image.Image:
    """3x3 showcase of status screens, recovery states, and daily habit card."""
    card = Card(
        title="TODAY",
        desk_minutes=192,
        breaks=4,
        longest_minutes=52,
        upright=82,
        hours=(0, 0, 0, 0, 14, 48, 60, 42, 18, 56, 60, 32, 46, 58, 24, 8, 0, 0, 0, 0, 0, 0, 0, 0),
    )
    tiles = [
        (
            "Seated / face practice",
            display.render(_watching(face="TEST MATCH 3/5"), 10.0),
        ),
        (
            "Away / lock countdown",
            display.render(
                _watching(
                    practice=False,
                    state=State.AWAY,
                    people=0,
                    upper_points=0,
                    lock_seconds=4.2,
                    face="FACE READY",
                ),
                10.0,
            ),
        ),
        (
            "Too dark",
            display.render(_watching(state=State.TOO_DARK, lux=1.0), 10.0),
        ),
        (
            "Paused",
            display.render(_watching(pause_until=3610.0), 10.0),
        ),
        (
            "Second person",
            display.render(_watching(second_person=True, people=2), 10.0),
        ),
        (
            "Manual unlock required",
            display.render(
                _watching(practice=False, pc_status=protocol.LOCK_SCREEN, face="MANUAL UNLOCK NEEDED"),
                10.0,
            ),
        ),
        (
            "Starting",
            display.render(Snapshot(phase="starting"), 10.0),
        ),
        (
            "Camera error",
            display.render(Snapshot(phase="camera_error"), 10.0),
        ),
        (
            "Daily habit card",
            display.render_card(card, 10.0),
        ),
    ]
    return _compose_sheet(
        "Camera-Buddy | OLED interface",
        f"Actual 128 x 64 renderer output, enlarged {scale}x.",
        tiles,
        columns=3,
        scale=scale,
    )


def build_screens_sheet(scale: int = SCALE) -> Image.Image:
    """4x3 showcase of all 11 modular OLED HUD screens plus RecentCard."""
    from desk_presence import oled_screens

    labels = {
        "clock": "Big clock + stretch bar",
        "pomodoro": "Pomodoro focus timer",
        "week": "Weekly 7-day habits",
        "posture": "Posture bubble level",
        "breathe": "Breathing / 20-20-20",
        "environment": "Desk light & eye care",
        "hud": "Live gesture & Pi HUD",
        "on_call": "On-Call doorway placard",
        "pc_vitals": "PC vitals + now playing",
        "pet": "Habit-powered pet stats",
        "screensaver": "Burn-in-safe screensaver",
    }
    tiles = [
        (labels[kind], oled_screens.render_screen(kind, oled_screens.sample_data(kind), now=2.0))
        for kind in oled_screens.ALL_SCREENS
    ]
    recent = display.RecentCard(
        title="RECENT",
        items=(
            ("23:28", "WAVE"),
            ("23:19", "SIT UP"),
            ("23:02", "BREAK DUE"),
            ("22:45", "WOULD LOCK"),
        ),
    )
    tiles.append(("Recent events card", display.render_recent_card(recent, 2.0)))
    return _compose_sheet(
        "Camera-Buddy | Modular OLED Screens (Test Pack)",
        f"All 12 actual 128 x 64 renderer outputs, enlarged {scale}x. Hold thumbs-down to cycle live.",
        tiles,
        columns=3,
        scale=scale,
    )


def generate_previews(output_dir: str | Path, *, scale: int = SCALE) -> list[Path]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    eyes_path = out / "oled-eyes.png"
    layout_path = out / "oled-layout.png"
    screens_path = out / "oled-screens-showcase.png"
    build_eyes_sheet(scale=scale).save(eyes_path, format="PNG")
    build_layout_sheet(scale=scale).save(layout_path, format="PNG")
    build_screens_sheet(scale=scale).save(screens_path, format="PNG")
    return [eyes_path, layout_path, screens_path]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate reproducible OLED preview PNGs for docs.")
    parser.add_argument(
        "--out",
        default=str(Path(__file__).resolve().parent),
        help="output folder for oled-eyes.png and oled-layout.png (default: docs/)",
    )
    parser.add_argument("--scale", type=int, default=SCALE, help="integer nearest-neighbor scale (default: 3)")
    args = parser.parse_args(argv)
    if args.scale < 1 or args.scale > 8:
        parser.error("--scale must be between 1 and 8")
    written = generate_previews(args.out, scale=args.scale)
    for path in written:
        print(f"Wrote {path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
