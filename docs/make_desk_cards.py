"""Offline printable desk action card generator for Camera Buddy.

Generates clean, high-contrast printable PNG coasters/cards and a single printable
sheet (4x2 layout, 300 DPI) using Pillow only — zero network calls, zero extra pip
packages required. Each card embeds the exact OpenCV ``DICT_4X4_50`` fiducial marker
for its allowlisted ``BUDDY:<ACTION>`` token so it decodes reliably with both OpenCV
``cv2.aruco`` on the Raspberry Pi and the built-in pure-NumPy decoder in ``cards.py``.

Usage:
    python docs/make_desk_cards.py
    python docs/make_desk_cards.py --out ./printable-cards
    python docs/make_desk_cards.py --out ./printable-cards --sheet-only
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from PIL import Image, ImageDraw, ImageFont

# Allow running directly as `python docs/make_desk_cards.py` from repo root.
_PI_DIR = Path(__file__).resolve().parents[1] / "pi"
if str(_PI_DIR) not in sys.path:
    sys.path.insert(0, str(_PI_DIR))

from desk_presence.cards import CARDS, CardSpec, marker_grid  # noqa: E402

CARD_WIDTH = 600
CARD_HEIGHT = 760
SHEET_DPI = (300, 300)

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
    """Load a clean sans-serif font offline, falling back to Pillow's built-in font."""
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


def _centered_text(draw: ImageDraw.ImageDraw, cx: float, y: float, text: str, font, fill) -> None:
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    draw.text((cx - tw / 2.0, y), text, font=font, fill=fill)


def _draw_dashed_border(draw: ImageDraw.ImageDraw, width: int, height: int, inset: int = 12) -> None:
    """Subtle light-gray cut line kept far outside the marker's white quiet zone."""
    color = (180, 180, 180)
    dash = 14
    gap = 10
    x0, y0, x1, y1 = inset, inset, width - 1 - inset, height - 1 - inset
    x = x0
    while x < x1:
        xe = min(x + dash, x1)
        draw.line([(x, y0), (xe, y0)], fill=color, width=2)
        draw.line([(x, y1), (xe, y1)], fill=color, width=2)
        x += dash + gap
    y = y0
    while y < y1:
        ye = min(y + dash, y1)
        draw.line([(x0, y), (x0, ye)], fill=color, width=2)
        draw.line([(x1, y), (x1, ye)], fill=color, width=2)
        y += dash + gap


def render_marker_image(marker_id: int, size_px: int = 360) -> Image.Image:
    """Render the crisp 6x6 DICT_4X4_50 binary marker with exact pixel boundaries."""
    grid = marker_grid(marker_id)  # 6x6 uint8 (0=black, 1=white)
    cell = max(6, size_px // 6)
    actual = cell * 6
    img = Image.new("RGB", (actual, actual), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    for r in range(6):
        for c in range(6):
            fill = (255, 255, 255) if grid[r, c] else (0, 0, 0)
            draw.rectangle(
                [c * cell, r * cell, (c + 1) * cell - 1, (r + 1) * cell - 1],
                fill=fill,
            )
    return img


def render_card(spec: CardSpec, *, width: int = CARD_WIDTH, height: int = CARD_HEIGHT) -> Image.Image:
    """Render one printable desk action coaster/card with generous white quiet zone."""
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    _draw_dashed_border(draw, width, height, inset=12)

    cx = width / 2.0
    scale = min(width / CARD_WIDTH, height / CARD_HEIGHT)

    # Top label: Camera Buddy header (kept well above the marker quiet zone).
    header_font = _load_font(max(14, int(22 * scale)), bold=True)
    _centered_text(draw, cx, int(34 * scale), "CAMERA BUDDY", header_font, (110, 110, 110))

    # Crisp 6x6 fiducial marker centered with >= 1.5 module pure-white quiet zone on all sides.
    marker_size = max(72, (int(336 * scale) // 6) * 6)
    marker_img = render_marker_image(spec.marker_id, size_px=marker_size)
    mx = (width - marker_img.width) // 2
    my = int(118 * scale)
    img.paste(marker_img, (mx, my))

    # Plain-English bold title + subtitle below the marker quiet zone.
    title_font = _load_font(max(18, int(42 * scale)), bold=True)
    sub_font = _load_font(max(13, int(23 * scale)), bold=False)
    meta_font = _load_font(max(11, int(18 * scale)), bold=False)

    text_top = my + marker_img.height + int(76 * scale)
    _centered_text(draw, cx, text_top, spec.title, title_font, (20, 20, 20))
    _centered_text(draw, cx, text_top + int(58 * scale), spec.subtitle, sub_font, (75, 75, 75))
    _centered_text(
        draw,
        cx,
        height - int(58 * scale),
        f"{spec.token}  |  ID {spec.marker_id}  |  Hold 2s in view",
        meta_font,
        (120, 120, 120),
    )
    return img


def render_sheet(
    specs: Sequence[CardSpec] = CARDS,
    *,
    columns: int = 4,
    card_width: int = CARD_WIDTH,
    card_height: int = CARD_HEIGHT,
    margin: int = 80,
    gap: int = 36,
) -> Image.Image:
    """Render all cards onto one clean printable landscape PNG sheet (US Letter / A4 @ 300 DPI)."""
    if not specs:
        raise ValueError("specs must not be empty")
    cols = max(1, min(columns, len(specs)))
    rows = (len(specs) + cols - 1) // cols
    header_h = 110
    sheet_w = margin * 2 + cols * card_width + (cols - 1) * gap
    sheet_h = margin * 2 + header_h + rows * card_height + (rows - 1) * gap

    sheet = Image.new("RGB", (sheet_w, sheet_h), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)

    title_font = _load_font(40, bold=True)
    note_font = _load_font(22, bold=False)
    _centered_text(draw, sheet_w / 2.0, margin, "Camera Buddy - Printable Desk Action Cards", title_font, (25, 25, 25))
    _centered_text(
        draw,
        sheet_w / 2.0,
        margin + 52,
        "Print at 100% scale, cut along the dashed lines, and hold one card steadily in front of the camera for 2 seconds.",
        note_font,
        (90, 90, 90),
    )

    for idx, spec in enumerate(specs):
        r, c = divmod(idx, cols)
        card = render_card(spec, width=card_width, height=card_height)
        x = margin + c * (card_width + gap)
        y = margin + header_h + r * (card_height + gap)
        sheet.paste(card, (x, y))

    return sheet


def generate_cards(
    output_dir: str | Path,
    *,
    specs: Sequence[CardSpec] = CARDS,
    individual: bool = True,
    sheet: bool = True,
) -> list[Path]:
    """Generate printable PNG card files into ``output_dir`` and return written paths."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    if sheet:
        sheet_path = out / "desk-cards-sheet.png"
        render_sheet(specs).save(sheet_path, format="PNG", dpi=SHEET_DPI)
        written.append(sheet_path)
    if individual:
        for spec in specs:
            card_path = out / f"card-{spec.action}.png"
            render_card(spec).save(card_path, format="PNG", dpi=SHEET_DPI)
            written.append(card_path)
    return written


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate offline printable Camera Buddy desk action cards (PNG)."
    )
    parser.add_argument(
        "--out",
        default=str(Path(__file__).resolve().parent / "desk-cards"),
        help="output folder for PNG cards and sheet (default: docs/desk-cards)",
    )
    parser.add_argument("--sheet-only", action="store_true", help="only write the combined printable sheet")
    parser.add_argument("--cards-only", action="store_true", help="only write individual card PNGs")
    args = parser.parse_args(argv)
    if args.sheet_only and args.cards_only:
        parser.error("Choose at most one of --sheet-only or --cards-only")

    written = generate_cards(
        args.out,
        individual=not args.sheet_only,
        sheet=not args.cards_only,
    )
    print(f"Wrote {len(written)} printable PNG file(s) to {Path(args.out).resolve()}:")
    for path in written:
        print(f"  {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
