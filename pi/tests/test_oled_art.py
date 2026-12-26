"""Tests for pi/desk_presence/oled_art.py (pure 1-bit OLED sprites & primitives)."""

from __future__ import annotations

import ast
import math
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from desk_presence import oled_art

OLED_ART_PATH = Path(__file__).resolve().parents[1] / "desk_presence" / "oled_art.py"
FORBIDDEN_NETWORK = {"socket", "ssl", "http", "urllib", "requests", "ftplib", "smtplib"}
EXTRAS = (
    ("hand", oled_art.draw_hand),
    ("heart", oled_art.draw_heart),
    ("note", oled_art.draw_note),
    ("sweat", oled_art.draw_sweat),
    ("zzz", oled_art.draw_zzz),
    ("cup", oled_art.draw_cup),
    ("sparkle", oled_art.draw_sparkle),
    ("crown", oled_art.draw_crown),
    ("hourglass", oled_art.draw_hourglass),
)
ICONS = ("clock", "coffee", "posture", "bolt", "camera", "check", "warning")
THROWS = ("rock", "paper", "scissors")


def _new_canvas() -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("1", (128, 64), 0)
    return img, ImageDraw.Draw(img)


def _lit_pixels(img: Image.Image) -> list[tuple[int, int]]:
    px = img.load()
    return [(x, y) for y in range(img.height) for x in range(img.width) if px[x, y]]


def test_pure_stdlib_import_no_pil_or_luma():
    pi_dir = str(Path(__file__).resolve().parents[1])
    code = (
        "import sys; "
        f"sys.path.insert(0, {pi_dir!r}); "
        "import desk_presence.oled_art; "
        "bad = [m for m in sys.modules if m == 'PIL' or m.startswith('PIL.') "
        "or m == 'luma' or m.startswith('luma.') or m == 'cv2' or m == 'numpy']; "
        "assert not bad, f'unexpected third-party imports: {bad}'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_python311_ast_and_zero_network_imports():
    src = OLED_ART_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src, filename="oled_art.py", feature_version=(3, 11))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                assert root not in FORBIDDEN_NETWORK, f"forbidden import: {alias.name}"
                assert root not in {"PIL", "luma", "cv2", "numpy", "picamera2"}
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            assert root not in FORBIDDEN_NETWORK, f"forbidden import: {node.module}"
            assert root not in {"PIL", "luma", "cv2", "numpy", "picamera2"}


def test_blit_sprite_modes_scale_flip_and_holes():
    img, draw = _new_canvas()
    # Pre-fill region with lit pixels to verify '0' clears and '.' is transparent
    draw.rectangle((10, 10, 20, 20), fill=1)
    oled_art.blit_sprite(draw, 10, 10, ["#0."], fill=1, scale=2, flip_x=False, clear_bg=False)
    px = img.load()
    # '#' -> lit at (10..11, 10..11)
    assert all(px[x, y] for x in (10, 11) for y in (10, 11))
    # '0' -> cleared hole at (12..13, 10..11)
    assert all(px[x, y] == 0 for x in (12, 13) for y in (10, 11))
    # '.' -> transparent, pre-filled lit pixel stays lit at (14..15, 10..11)
    assert all(px[x, y] for x in (14, 15) for y in (10, 11))

    # flip_x mirrors horizontally, clear_bg clears '.'
    img2, draw2 = _new_canvas()
    draw2.rectangle((0, 0, 10, 10), fill=1)
    oled_art.blit_sprite(draw2, 0, 0, "#..\n...", fill=1, scale=1, flip_x=True, clear_bg=True)
    px2 = img2.load()
    assert px2[2, 0] == 1
    assert px2[0, 0] == 0
    assert px2[1, 0] == 0
    assert px2[2, 1] == 0

    # Multiline string pattern works cleanly
    img3, draw3 = _new_canvas()
    oled_art.blit_sprite(draw3, 4, 4, "\n#.\n.#\n", fill=1, scale=1)
    assert set(_lit_pixels(img3)) == {(4, 4), (5, 5)}

    # Invalid scale/coords are safe no-ops
    img4, draw4 = _new_canvas()
    oled_art.blit_sprite(draw4, float("nan"), 0, "#")
    oled_art.blit_sprite(draw4, 0, 0, "#", scale=0)
    oled_art.blit_sprite(draw4, 0, 0, "#", scale=-2)
    assert _lit_pixels(img4) == []


@pytest.mark.parametrize("name,fn", EXTRAS)
def test_animated_extras_render_and_vary_over_time(name, fn):
    frames = []
    for t in (0.0, 0.18, 0.36, 0.62, 0.95):
        img, draw = _new_canvas()
        fn(draw, 20, 12, t, scale=1)
        pts = _lit_pixels(img)
        assert len(pts) > 5, f"{name} produced too few pixels at t={t}"
        assert all(20 <= x < 128 and 12 <= y < 64 for x, y in pts), f"{name} drew out of expected area"
        frames.append(img.tobytes())
    assert len(set(frames)) >= 2, f"{name} did not animate across t values"

    # Scale=2 renders cleanly and larger
    img1, d1 = _new_canvas()
    img2, d2 = _new_canvas()
    fn(d1, 4, 4, 0.25, scale=1)
    fn(d2, 4, 4, 0.25, scale=2)
    assert len(_lit_pixels(img2)) > len(_lit_pixels(img1))

    # Negative and non-finite t values never crash
    for bad_t in (-5.2, -0.01, float("nan"), float("inf"), float("-inf")):
        img_b, d_b = _new_canvas()
        fn(d_b, 10, 10, bad_t)
        assert len(_lit_pixels(img_b)) > 0


@pytest.mark.parametrize("kind", ("?", "!", "question", "bang"))
def test_draw_mark_renders_and_bobs(kind):
    frames = []
    for t in (0.0, 0.33, 0.66):
        img, draw = _new_canvas()
        oled_art.draw_mark(draw, 20, 10, t, kind=kind, scale=1)
        pts = _lit_pixels(img)
        assert len(pts) > 10
        assert all(20 <= x < 40 and 10 <= y < 40 for x, y in pts)
        frames.append(img.tobytes())
    assert len(set(frames)) >= 2


def test_draw_mark_unknown_kind_safe_noop():
    img, draw = _new_canvas()
    oled_art.draw_mark(draw, 20, 10, 0.0, kind="unknown")
    oled_art.draw_mark(draw, 20, 10, 0.0, kind=None)  # type: ignore[arg-type]
    assert _lit_pixels(img) == []


@pytest.mark.parametrize("throw", THROWS)
@pytest.mark.parametrize("flip_x", (False, True))
def test_rps_throws_render_in_bounds(throw, flip_x):
    for size in (12, 18, 24, 36):
        img, draw = _new_canvas()
        oled_art.draw_throw(draw, 10, 10, throw, size=size, flip_x=flip_x)
        pts = _lit_pixels(img)
        assert len(pts) > 15, f"{throw} size={size} flip={flip_x} too sparse"
        assert all(10 <= x < 10 + size and 10 <= y < 10 + size for x, y in pts)


def test_rps_flip_and_unknown_throw():
    img_a, da = _new_canvas()
    img_b, db = _new_canvas()
    oled_art.draw_throw(da, 10, 10, "paper", size=18, flip_x=False)
    oled_art.draw_throw(db, 10, 10, "paper", size=18, flip_x=True)
    assert img_a.tobytes() != img_b.tobytes()

    img_u, du = _new_canvas()
    oled_art.draw_throw(du, 10, 10, "lizard", size=18)
    oled_art.draw_throw(du, 10, 10, "rock", size=float("nan"))  # type: ignore[arg-type]
    oled_art.draw_throw(du, 10, 10, "rock", size=-5)
    assert _lit_pixels(img_u) == []


@pytest.mark.parametrize("icon", ICONS)
def test_icons_render_crisp_in_9x9_box(icon):
    img, draw = _new_canvas()
    oled_art.draw_icon(draw, 30, 20, icon, fill=1)
    pts = _lit_pixels(img)
    assert len(pts) >= 10, f"icon {icon} too sparse"
    assert all(30 <= x < 39 and 20 <= y < 29 for x, y in pts), f"icon {icon} exceeded 9x9 box"


def test_icon_unknown_and_inverted_fill():
    img, draw = _new_canvas()
    oled_art.draw_icon(draw, 10, 10, "nonexistent")
    oled_art.draw_icon(draw, 10, 10, 123)  # type: ignore[arg-type]
    assert _lit_pixels(img) == []

    # Inverted fill=0 carves cleanly out of a lit patch
    img2, d2 = _new_canvas()
    d2.rectangle((8, 8, 22, 22), fill=1)
    before = len(_lit_pixels(img2))
    oled_art.draw_icon(d2, 10, 10, "check", fill=0)
    assert len(_lit_pixels(img2)) < before


def test_progress_bar_clamping_and_edge_cases():
    counts = {}
    for label, frac in (
        ("neg", -2.0),
        ("ninf", float("-inf")),
        ("nan", float("nan")),
        ("zero", 0.0),
        ("mid", 0.5),
        ("full", 1.0),
        ("over", 3.5),
        ("pinf", float("inf")),
    ):
        img, draw = _new_canvas()
        oled_art.draw_progress_bar(draw, 10, 20, 40, 8, frac, fill=1)
        pts = _lit_pixels(img)
        assert all(10 <= x < 50 and 20 <= y < 28 for x, y in pts)
        counts[label] = len(pts)

    assert counts["neg"] == counts["zero"]
    assert counts["ninf"] == counts["zero"]
    assert counts["nan"] == counts["zero"]
    assert counts["over"] == counts["full"]
    assert counts["pinf"] == counts["full"]
    assert counts["zero"] < counts["mid"] < counts["full"]

    # Corner pixels are notched for rounded look on 40x8
    img_r, dr = _new_canvas()
    oled_art.draw_progress_bar(dr, 10, 20, 40, 8, 0.5)
    px = img_r.load()
    assert px[10, 20] == 0
    assert px[49, 20] == 0
    assert px[10, 27] == 0
    assert px[49, 27] == 0

    # Zero/negative dimensions and NaN coords are safe no-ops
    img_bad, dbad = _new_canvas()
    oled_art.draw_progress_bar(dbad, 10, 10, 0, 8, 0.5)
    oled_art.draw_progress_bar(dbad, 10, 10, 20, -4, 0.5)
    oled_art.draw_progress_bar(dbad, float("nan"), 10, 20, 8, 0.5)
    assert _lit_pixels(img_bad) == []


def test_math_finite_check_for_nan_dims():
    img, draw = _new_canvas()
    oled_art.draw_progress_bar(draw, 10, 10, math.inf, 8, 0.5)  # type: ignore[arg-type]
    assert _lit_pixels(img) == []
