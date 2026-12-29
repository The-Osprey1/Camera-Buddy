"""A read-only, optional SSD1306 status screen. Hardware runs only in its worker.

Snapshots contain numbers and short status strings, never pictures, faceprints or
credentials. Importing this module does not import Pillow or any Pi libraries.
"""

from __future__ import annotations

import logging
import math
import re
import threading
import time
from dataclasses import dataclass, replace

from .config import DisplaySettings
from .presence import State

log = logging.getLogger(__name__)
REFRESH_SECONDS = 0.25
# The eyes redraw faster, so blinks and turns look smooth.
RETRY_SECONDS = 30.0
STALE_SECONDS = 15.0
RESULT_SECONDS = 3.0


@dataclass(frozen=True)
class Snapshot:
    practice: bool = True
    phase: str = "starting"
    frame_time: float | None = None
    state: State | None = None
    pc_status: str | None = None
    people: int | None = None
    upper_points: int | None = None
    lux: float | None = None
    second_person: bool = False
    pause_until: float | None = None
    lock_seconds: float | None = None
    action: str = ""
    action_until: float = 0.0
    face: str = "FACE UNAVAILABLE"
    face_result: str = ""
    face_until: float = 0.0
    instruction: str = ""
    step_seconds: float | None = None
    # Where your head is in the picture (0 to 1), for the eyes to look at.
    look_x: float | None = None
    look_y: float | None = None
    # Primary person's bounding-box area, and second person's horizontal center (0 to 1).
    person_area: float | None = None
    second_person_x: float | None = None
    # User head gaze offset (turn_offset, nod_offset) from face expressions.
    user_gaze: tuple[float, float] | None = None
    # Monotonic time when the user corrected posture after a nudge.
    posture_fixed_at: float = 0.0
    # Active air-macro hold caption and normalized progress (0 to 1).
    macro_holding: str = ""
    macro_progress: float = 0.0
    # Highest raised hand position (0 to 1) for immediate early eye tracking.
    hand_x: float | None = None
    hand_y: float | None = None
    # A gesture pose being held ("hands_up", "phone", "lock"), and how far along (0 to 1).
    holding: str = ""
    hold: float = 0.0
    # True once the first swing of a wave is seen, for early eye feedback.
    wave_hint: bool = False
    # True whenever opt-in USB webcam mode is actively transmitting live video.
    webcam_live: bool = False
    # Meeting guard and Pomodoro focus status (numbers and short labels only).
    on_call: bool = False
    focus_label: str = ""
    focus_progress: float | None = None
    # You're sitting and looking straight at Buddy (from expressions.py).
    looking: bool = False
    # Rock, paper, scissors in progress (games.GameView: labels and numbers only).
    game: object = None
    # A daily summary (habits.Card: numbers only) to show until card_until.
    card: object = None
    card_until: float = 0.0
    # For Buddy's mind (mind.py), numbers and short labels only.
    things: tuple = ()
    usual_arrival: float | None = None
    today_minutes: float | None = None
    # Quiet-hours and early quiet posture warning flags (display-safe booleans only).
    quiet_hours: bool = False
    posture_warning: bool = False


def _unit_float(value) -> float | None:
    """Return a finite number clamped to [0.0, 1.0], or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return max(0.0, min(1.0, float(value)))


def observed(frame, obs, tracker, *, practice=True, **status) -> Snapshot:
    """Copy only display-safe measurements from an already interpreted frame."""
    bodies = tracker.bodies(frame)
    score = tracker.p.min_keypoint_score
    points = bodies[0].upper_body_points(score) if bodies else 0
    look_x = None
    look_y = None
    person_area = None
    second_person_x = None
    if bodies:
        you = bodies[0]
        if you.visible(0, score):  # the nose
            look_x = you.keypoints[0][0]
            look_y = _unit_float(you.keypoints[0][1])
        elif (middle := you.middle(score)) is not None:
            look_x = middle[0]
            look_y = _unit_float(middle[1])
        raw_area = you.area(score)
        if (not isinstance(raw_area, bool) and isinstance(raw_area, (int, float))
                and math.isfinite(raw_area) and raw_area >= 0.0):
            person_area = float(raw_area)
    if len(bodies) >= 2:
        other = bodies[1]
        if other.visible(0, score):
            second_person_x = _unit_float(other.keypoints[0][0])
        elif (other_middle := other.middle(score)) is not None:
            second_person_x = _unit_float(other_middle[0])
    return Snapshot(
        practice=practice, phase="watching", frame_time=frame.time, state=obs.state,
        people=len(bodies), upper_points=points, lux=frame.lux,
        second_person=obs.second_person, look_x=look_x, look_y=look_y,
        person_area=person_area, second_person_x=second_person_x, **status,
    )


def lines(snapshot: Snapshot, now: float) -> tuple[str, ...]:
    """Full text status, before compact labels and visual grouping are applied."""
    s = snapshot
    pc = {"UNLOCKED": "OPEN", "LOCKED": "LOCKED", "LOCK_SCREEN": "LOCKED"}.get(s.pc_status, "?")
    header = f"{'ON AIR' if s.webcam_live else ('PRACTICE' if s.practice else 'LIVE')} PC:{pc}"
    if s.phase == "camera_error":
        return header, "CAM ERROR", "CAMERA FAILED", "CHECK LOG AND CABLE", "", ""
    if s.phase == "starting":
        return header, "STARTING", "LOADING CAMERA", "FIRST BOOT MAY TAKE", "UP TO 150 SECONDS", ""
    if s.phase == "test":
        return "OLED TEST 128X64", "SSD1306", "BORDER ON ALL SIDES", "0123456789 0X3C/0X3D", "TEXT SHOULD BE CLEAR", "180 DEG VIA CONFIG"
    if s.frame_time is None or now - s.frame_time >= STALE_SECONDS:
        return header, "CAMERA WAIT", "NO RECENT RESULTS", "CHECK CAMERA AND LOG", "", ""

    title = {
        State.SEATED: "SEATED", State.STOOD_UP: "STANDING",
        State.AWAY: "NO PERSON", State.TOO_DARK: "TOO DARK",
    }.get(s.state, "CAMERA WAIT")
    lux = "?" if s.lux is None or not math.isfinite(s.lux) else str(min(99999, max(0, round(s.lux))))
    people = "?" if s.people is None else str(min(s.people, 99))
    detail = f"PEOPLE:{people} LUX:{lux}"
    points = f"HEAD/SHOULDERS:{s.upper_points if s.upper_points is not None else '?'}/7"
    paused = s.pause_until is not None and now < s.pause_until
    if paused:
        action = f"PAUSED {math.ceil((s.pause_until - now) / 60)} MIN"
    elif s.state is State.TOO_DARK:
        action = "LOW LIGHT: NO ACTION"
    elif s.second_person:
        action = "SECOND PERSON IN VIEW"
    elif s.instruction:
        action = s.instruction
    elif s.action and now < s.action_until:
        action = s.action
    elif s.lock_seconds is not None:
        action = f"{'WOULD LOCK' if s.practice else 'LOCK'} IN {max(0, s.lock_seconds):.1f}S"
    elif s.on_call and s.focus_label:
        action = f"ON CALL / {s.focus_label}"
    elif s.on_call:
        action = "ON CALL"
    elif s.focus_label:
        action = s.focus_label
    else:
        action = "WATCHING"
    if s.instruction:
        face = "" if s.step_seconds is None else f"STEP LEFT: {math.ceil(max(0, s.step_seconds))}S"
    elif paused:
        face = "FACE PAUSED"
    elif s.state is State.TOO_DARK:
        face = "FACE WAIT FOR LIGHT"
    elif s.second_person:
        face = "FACE WAIT ONE PERSON"
    else:
        face = s.face_result if s.face_result and now < s.face_until else s.face
    return header, title, detail, points, action, face


# A fixed 5x7 uppercase bitmap font keeps the same legible pixel layout on
# Bookworm, Trixie and desktop previews, without depending on installed fonts.
_FONT = {
    char: bytes.fromhex(bits)
    for char, bits in {
        "A": "0E11111F111111", "B": "1E11111E11111E", "C": "0E11101010110E",
        "D": "1E11111111111E", "E": "1F10101E10101F", "F": "1F10101E101010",
        "G": "0E11101711110F", "H": "1111111F111111", "I": "0E04040404040E",
        "J": "0702020212120C", "K": "11121418141211", "L": "1010101010101F",
        "M": "111B1515111111", "N": "11191513111111", "O": "0E11111111110E",
        "P": "1E11111E101010", "Q": "0E11111115120D", "R": "1E11111E141211",
        "S": "0F10100E01011E", "T": "1F040404040404", "U": "1111111111110E",
        "V": "11111111110A04", "W": "11111115151B11", "X": "11110A040A1111",
        "Y": "11110A04040404", "Z": "1F01020408101F",
        "0": "0E11131519110E", "1": "040C040404040E", "2": "0E11010204081F",
        "3": "1E01010601011E", "4": "02060A121F0202", "5": "1F10101E01011E",
        "6": "0E10101E11110E", "7": "1F010204080808", "8": "0E11110E11110E",
        "9": "0E11110F01010E", " ": "00000000000000", ":": "00040400040400",
        "/": "01010204081010", ".": "00000000000C0C", "?": "0E110102040004", "!": "04040404040004",
        "-": "0000001F000000", "+": "0004041F040400", "%": "18190204081303",
        "'": "04040800000000", ",": "00000000040408",
        "(": "02040808080402", ")": "08040202020408",
        "*": "0004150E150400", "_": "0000000000001F",
        "=": "00001F001F0000",
    }.items()
}


@dataclass(frozen=True)
class Layout:
    """Five visual bands with a stable reading order and a 4-pixel side inset."""
    mode: str
    pc: str
    title: str
    message: str
    footer: str
    metrics: tuple[str, str, str] | None = None
    detail: str = ""
    emphasis: bool = False
    progress: tuple[int, int] | None = None
    on_air: bool = False


_FACE_LABELS = {
    "FACE UNAVAILABLE": "FACE NOT READY",
    "FACE PRACTICE READY": "FACE: PRACTICE",
    "FACE READY": "FACE: READY",
    "FACE OFF": "FACE: OFF",
    "FACE NEED PC HELPER": "START PC HELPER",
    "FACE NEED PIN": "PIN NEEDED ON PC",
    "FACE NEED OFFLINE": "TURN OFF PI WI-FI",
    "MANUAL UNLOCK NEEDED": "UNLOCK PC MANUALLY",
    "FACE TRY NEXT RETURN": "TRY ON NEXT RETURN",
    "FACE NO MATCH": "FACE: NO MATCH",
    "FACE TOO DARK": "FACE: TOO DARK",
    "FACE OFF BODY": "ALIGN FACE WITH BODY",
    "FACE NOT FOUND": "LOOK AT CAMERA",
    "FACE PAUSED": "FACE CHECKS PAUSED",
    "FACE WAIT FOR LIGHT": "CHECKS NEED LIGHT",
    "FACE WAIT ONE PERSON": "UNLOCK BLOCKED",
    "TEST CHECKING": "TEST: CHECKING FACE",
    "FACE CHECKING": "CHECKING FACE",
    "WOULD UNLOCK": "TEST: WOULD UNLOCK",
    "UNLOCKING": "UNLOCKING PC",
    "UNLOCKED": "PC UNLOCKED",
}


def layout(snapshot: Snapshot, now: float) -> Layout:
    """Pure display view: shorten labels without losing their diagnostic meaning."""
    s = snapshot
    _, title, _, _, action, face = lines(s, now)
    mode = "ON AIR" if s.webcam_live else ("PRACTICE" if s.practice else "LIVE")
    pc = {"UNLOCKED": "PC:OPEN", "LOCKED": "PC:LOCKED", "LOCK_SCREEN": "PC:LOCKED"}.get(s.pc_status, "PC:?")
    if s.phase == "test":
        return Layout("ON AIR" if s.webcam_live else "OLED TEST", "128X64", "SSD1306", "DISPLAY CHECK",
                      "CHECK ALL FOUR EDGES", detail="0123456789 0X3C/0X3D", on_air=s.webcam_live)
    if s.phase == "starting":
        return Layout(mode, pc, title, "LOADING CAMERA", "ALLOW UP TO 150S", on_air=s.webcam_live)
    if s.phase == "camera_error":
        return Layout(mode, "PC:?", title, "CHECK CAMERA CABLE", "SEE SERVICE LOG",
                      emphasis=True, on_air=s.webcam_live)
    if s.frame_time is None or now - s.frame_time >= STALE_SECONDS:
        return Layout(mode, "PC:?", title, "NO RECENT RESULTS", "CHECK CAMERA AND LOG",
                      emphasis=True, on_air=s.webcam_live)

    if action == "WATCHING":
        action = {
            State.SEATED: "MONITORING", State.STOOD_UP: "PRESENCE IN VIEW",
            State.AWAY: "NO LOCK PENDING",
        }.get(s.state, action)
    elif action == "LOW LIGHT: NO ACTION":
        action = "ADD LIGHT TO RESUME"
    elif action == "SECOND PERSON IN VIEW":
        action = "SECOND PERSON"
    elif action.startswith("WOULD LOCK IN "):
        action = action.replace("WOULD LOCK IN ", "TEST LOCK IN ")

    # An alert strip must name the problem, rather than highlighting a routine
    # monitoring label while the useful recovery instruction sits elsewhere.
    paused = s.pause_until is not None and now < s.pause_until
    if not paused and s.state is not State.TOO_DARK and not s.second_person and not s.instruction:
        if face == "MANUAL UNLOCK NEEDED":
            action = "AUTO UNLOCK PAUSED"
        elif face == "FACE REFUSED":
            action = "FACE REFUSED"
        elif face == "UNLOCK FAILED":
            action = "UNLOCK FAILED"

    # Keep each measurement in its own stable column as the digits change.
    people = "?" if s.people is None else str(max(0, min(s.people, 99)))
    lux = "?" if s.lux is None or not math.isfinite(s.lux) else str(min(99999, max(0, round(s.lux))))
    points = "?" if s.upper_points is None else str(max(0, min(s.upper_points, 7)))
    metrics = (f"P{people}", f"L{lux}", f"KP{points}/7")
    footer = _FACE_LABELS.get(face, face)
    if face in ("FACE REFUSED", "UNLOCK FAILED") and not s.instruction:
        footer = "UNLOCK PC MANUALLY" if s.face == "MANUAL UNLOCK NEEDED" or face == "UNLOCK FAILED" else "TRY ON NEXT RETURN"
    progress = None
    match = re.fullmatch(r"(TEST|FACE) MATCH (\d+)/(\d+)", face)
    if match:
        count, target = int(match[2]), int(match[3])
        if 0 < target <= 99 and 0 <= count <= 99:
            count = min(count, target)
            footer = f"{'TEST FACE' if match[1] == 'TEST' else 'FACE'} {count}/{target}"
            if text_width(footer) > 88:
                footer = f"{match[1]} {count}/{target}"
            progress = count, target
    emphasis = (paused or s.state is State.TOO_DARK or s.second_person
                or action == "LOCK FAILED" or face in ("FACE REFUSED", "UNLOCK FAILED", "MANUAL UNLOCK NEEDED"))
    return Layout(mode, pc, title, action, footer, metrics=metrics,
                  emphasis=emphasis, progress=progress, on_air=s.webcam_live)


@dataclass(frozen=True)
class RecentCard:
    """Compact timeline of recent user-facing moments ('HH:MM' and short uppercase label)."""

    title: str
    items: tuple[tuple[str, str], ...] = ()


def card_showing(s: Snapshot, now: float) -> bool:
    """A daily summary or recent-events card is up, and nothing more urgent needs the screen."""
    return (s.card is not None and now < s.card_until and s.phase == "watching"
            and s.lock_seconds is None and not s.second_person and not s.instruction)


def render_recent_card(card: RecentCard, now: float = 0.0):
    """Decluttered recent-event card: one bold latest moment + one quiet previous line."""
    from PIL import Image, ImageDraw

    image = Image.new("1", (128, 64))
    draw = ImageDraw.Draw(image)

    title_text = str(card.title).upper()
    max_title_w = 72
    title_w = min(max_title_w, text_width(title_text))
    pill_x0, pill_y0 = 6, 2
    pill_x1, pill_y1 = min(121, pill_x0 + title_w + 5), 11
    draw.rectangle((pill_x0, pill_y0, pill_x1, pill_y1), fill=1)
    for corner in ((pill_x0, pill_y0), (pill_x1, pill_y0), (pill_x0, pill_y1), (pill_x1, pill_y1)):
        draw.point(corner, fill=0)
    _text(draw, title_text, pill_x0 + 3, 3, fill=0, width=max_title_w)

    rows = tuple(card.items)[:2]
    if not rows:
        empty = "NO EVENTS"
        _text(draw, empty, max(4, (128 - text_width(empty, scale=2)) // 2), 28, scale=2, width=120)
        return image

    latest_stamp, latest_label = str(rows[0][0])[:5], str(rows[0][1]).upper()
    _text(draw, latest_stamp, 122 - text_width(latest_stamp), 3, width=32)

    scale = 2 if len(latest_label) <= 10 else 1
    hero_w = text_width(latest_label, scale=scale)
    _text(draw, latest_label, max(4, (128 - hero_w) // 2), 24 if scale == 2 else 28, scale=scale, width=120)

    if len(rows) >= 2:
        prev_stamp, prev_label = str(rows[1][0])[:5], str(rows[1][1]).upper()
        prev_txt = f"PREV {prev_stamp} {prev_label}"
        _text(draw, prev_txt, 6, 51, width=116)
    return image


def render_card(card, now: float = 0.0):
    """A daily summary, recent-events timeline, or modular HUD screen on the 128x64 screen."""
    if isinstance(card, RecentCard):
        return render_recent_card(card, now)
    from . import oled_screens

    if isinstance(card, oled_screens.ScreenCard):
        return oled_screens.render_screen(card.kind, card.data, now)
    from PIL import Image, ImageDraw

    from . import oled_art
    from .habits import minutes_text

    image = Image.new("1", (128, 64))
    draw = ImageDraw.Draw(image)

    # Top row: inverted rounded title pill on the left, clean "AT DESK" label on the right.
    title_text = str(card.title).upper()
    max_title_w = 64
    title_w = min(max_title_w, text_width(title_text))
    pill_x0, pill_y0 = 4, 1
    pill_x1, pill_y1 = min(123, pill_x0 + title_w + 5), 9
    draw.rectangle((pill_x0, pill_y0, pill_x1, pill_y1), fill=1)
    for corner in ((pill_x0, pill_y0), (pill_x1, pill_y0), (pill_x0, pill_y1), (pill_x1, pill_y1)):
        draw.point(corner, fill=0)
    _text(draw, title_text, pill_x0 + 3, 2, fill=0, width=max_title_w)
    label = "AT DESK"
    if pill_x1 + 6 + text_width(label) <= 123:
        _text(draw, label, 124 - text_width(label), 2)
    draw.line((4, 11, 123, 11), fill=1)

    # Hero desk-time readout on the left, coffee icon + breaks on the right.
    hero = minutes_text(card.desk_minutes)
    hero_w = min(80, text_width(hero, scale=2))
    _text(draw, hero, 4, 14, scale=2, width=80)
    hero_end = 4 + hero_w
    breaks_full = f"{card.breaks} BREAK{'' if card.breaks == 1 else 'S'}"
    breaks_short = f"{card.breaks} BRK"
    if hero_end + 18 + text_width(breaks_full) <= 124:
        bx = 124 - text_width(breaks_full)
        oled_art.draw_icon(draw, bx - 12, 15, "coffee")
        _text(draw, breaks_full, bx, 17)
    elif hero_end + 18 + text_width(breaks_short) <= 124:
        bx = 124 - text_width(breaks_short)
        oled_art.draw_icon(draw, bx - 12, 15, "coffee")
        _text(draw, breaks_short, bx, 17)
    else:
        avail = max(0, 124 - hero_end - 4)
        _text(draw, breaks_short, max(hero_end + 4, 124 - text_width(breaks_short)), 17, width=avail)

    # Longest continuous stretch row with clock icon.
    oled_art.draw_icon(draw, 4, 30, "clock")
    _text(draw, "LONGEST", 16, 31)
    longest = minutes_text(card.longest_minutes)
    _text(draw, longest, 124 - text_width(longest), 31)

    # Posture row with posture icon and rounded progress gauge.
    oled_art.draw_icon(draw, 4, 40, "posture")
    if card.upright is None:
        _text(draw, "UPRIGHT -", 16, 41)
    else:
        pct = max(0, min(100, round(card.upright)))
        posture = f"UPRIGHT {pct}%"
        _text(draw, posture, 16, 41)
        bar_x0 = 20 + text_width(posture)
        bar_w = 124 - bar_x0
        if bar_w >= 8:
            oled_art.draw_progress_bar(draw, bar_x0, 41, bar_w, 7, pct / 100.0)

    # Hour-by-hour activity histogram: 24 bars (4px wide, 5px stride), row 63 kept clear.
    base = 62
    draw.line((4, base, 122, base), fill=1)
    max_bar_h = 11
    for i, raw_minutes in enumerate(card.hours[:24]):
        try:
            minutes = float(raw_minutes)
        except (TypeError, ValueError, OverflowError):
            minutes = 0.0
        if not math.isfinite(minutes) or minutes <= 0.0:
            h = 0
        else:
            h = max(1, round(max_bar_h * min(60.0, minutes) / 60.0))
        x = 4 + i * 5
        if h:
            draw.rectangle((x, base - h, x + 3, base - 1), fill=1)
        elif i % 6 == 0:
            draw.point((x + 1, base - 1), fill=1)  # subtle 6-hour tick
    return image


def text_width(text: str, scale: int = 1) -> int:
    return max(0, len(text) * (5 * scale + 1) - 1)


def _text(draw, text, x, y, *, scale=1, fill=1, width=120):
    """Pixel-aligned bitmap type. Long configured values end with an ellipsis."""
    advance = 5 * scale + 1
    capacity = (width + 1) // advance
    text = text.upper()
    if len(text) > capacity:
        text = text[:max(0, capacity - 3)] + "." * min(3, capacity)
    for col, char in enumerate(text):
        bitmap = _FONT.get(char, _FONT["?"])
        for row, bits in enumerate(bitmap):
            for column in range(5):
                if bits & (1 << (4 - column)):
                    px, py = x + col * advance + column * scale, y + row * scale
                    draw.rectangle((px, py, px + scale - 1, py + scale - 1), fill=fill)


def draw_on_air_badge(draw, x: int = 2, y: int = 0) -> None:
    """High-contrast inverted ON AIR pill with recording dot for live webcam privacy."""
    draw.rectangle((x, y, x + 47, y + 10), fill=1)
    draw.ellipse((x + 3, y + 3, x + 6, y + 6), fill=0)
    _text(draw, "ON AIR", x + 10, y + 2, fill=0, width=36)


def render(snapshot: Snapshot, now: float):
    """Return a new monochrome 128x64 Pillow image; no hardware side effects."""
    from PIL import Image, ImageDraw

    image = Image.new("1", (128, 64))
    draw = ImageDraw.Draw(image)
    view = layout(snapshot, now)
    if view.on_air:
        draw_on_air_badge(draw, 2, 0)
    else:
        _text(draw, view.mode, 4, 2)
    _text(draw, view.pc, 124 - text_width(view.pc), 2)
    draw.line((4, 12, 123, 12), fill=1)
    _text(draw, view.title, 4, 18, scale=2)
    if view.emphasis:
        draw.rectangle((2, 34, 125, 43), fill=1)
    _text(draw, view.message, 4, 35, fill=0 if view.emphasis else 1)
    if view.metrics is not None:
        for x, value, width in zip((4, 32, 84), view.metrics, (20, 44, 40)):
            _text(draw, value, x, 46, width=width)
        draw.line((25, 46, 25, 52), fill=1)
        draw.line((77, 46, 77, 52), fill=1)
    elif view.detail:
        _text(draw, view.detail, 4, 46)
    elif snapshot.phase == "starting":
        from . import oled_art

        oled_art.draw_icon(draw, 4, 45, "camera")
        for dot in range(3):
            dx = 18 + dot * 6
            draw.rectangle((dx, 48, dx + 1, 49), fill=1)
    elif snapshot.phase == "camera_error":
        from . import oled_art

        oled_art.draw_icon(draw, 4, 45, "warning")
        oled_art.draw_icon(draw, 17, 45, "camera")
    _text(draw, view.footer, 4, 56, width=88 if view.progress else 120)
    if view.progress:
        count, target = view.progress
        for segment in range(5):
            x = 95 + segment * 6
            draw.rectangle((x, 57, x + 4, 61), outline=1,
                           fill=1 if (segment + 1) * target <= count * 5 else 0)
    if snapshot.phase == "test":
        draw.rectangle((0, 0, 127, 63), outline=1)
    return image


class SSD1306Backend:
    def __init__(self, settings: DisplaySettings):
        from luma.core.interface.serial import i2c
        from luma.oled.device import ssd1306

        serial = i2c(port=settings.i2c_bus, address=settings.address)
        try:
            self.device = ssd1306(serial, width=128, height=64, rotate=settings.rotate // 90)
        except Exception:
            serial.cleanup()
            raise
        # We own cleanup in the worker; luma's later atexit hook should only
        # release resources, never write to a closed bus from the main thread.
        self.device.persist = True

    def show(self, image) -> None:
        self.device.display(image)

    def set_contrast(self, level: int) -> bool:
        if isinstance(level, bool):
            return False
        try:
            clamped = max(0, min(255, int(level)))
        except (TypeError, ValueError, OverflowError):
            return False
        device = getattr(self, "device", None)
        contrast = getattr(device, "contrast", None)
        if not callable(contrast):
            return False
        try:
            contrast(clamped)
            return True
        except Exception as e:
            log.debug("OLED contrast update failed (%s)", e)
            return False

    def close(self, clear=True) -> None:
        # Clear explicitly on normal shutdown. Leave camera errors visible until
        # restart, while still releasing the I2C file handle.
        try:
            if clear:
                self.device.clear()
                self.device.hide()
        finally:
            self.device.cleanup()


class Display:
    """One latest-value mailbox; publish never performs rendering or I2C work."""

    def __init__(self, settings: DisplaySettings, practice=True, *, clock=time.monotonic,
                 backend=SSD1306Backend, mind=None):
        self.settings = settings
        self.mind = mind
        self.clock = clock
        self.backend_factory = backend
        self._latest = Snapshot(practice=practice)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._device = None
        self._next_tick = float("-inf")
        self._retry_at = float("-inf")
        self._warning_logged = False
        self._last_pixels = None
        self._contrast: int | None = None
        self._last_contrast: int | None = None
        self._clear = True
        self._eyes = None
        self.refresh = 1.0 / settings.fps if settings.style == "eyes" else REFRESH_SECONDS

    def configure_mind(self, mind) -> None:
        """Attach or update MindSettings safely (keeps Display(settings, practice) 2-arg call compatible)."""
        with self._lock:
            self.mind = mind
            self._eyes = None

    def publish(self, snapshot: Snapshot) -> None:
        with self._lock:
            self._latest = snapshot

    def set_contrast(self, level: int) -> None:
        """Queue an SSD1306 contrast change (0..255); applied safely on the display worker."""
        if isinstance(level, bool):
            return
        try:
            clamped = max(0, min(255, int(level)))
        except (TypeError, ValueError, OverflowError):
            return
        with self._lock:
            self._contrast = clamped

    def camera_error(self) -> None:
        with self._lock:
            self._latest = replace(self._latest, phase="camera_error")

    def start(self):
        if self.settings.enabled and self._thread is None:
            self._thread = threading.Thread(target=self._run, name="oled-display", daemon=True)
            self._thread.start()
        return self

    def _tick(self, now: float) -> None:
        if not self.settings.enabled or now < self._next_tick:
            return
        # Keep a steady beat; after a hiccup, start again from now rather than rushing.
        self._next_tick = max(self._next_tick + self.refresh, now + self.refresh * 0.5)
        if now < self._retry_at:
            return
        try:
            if self._device is None:
                self._device = self.backend_factory(self.settings)
                self._last_pixels = None
                self._last_contrast = None
            with self._lock:
                snapshot = self._latest
                contrast = self._contrast
            if contrast is not None and contrast != self._last_contrast:
                setter = getattr(self._device, "set_contrast", None)
                if callable(setter):
                    try:
                        setter(contrast)
                    except Exception as e:
                        log.debug("OLED contrast update ignored (%s)", e)
                self._last_contrast = contrast
            image = self.picture(snapshot, now)
            pixels = image.tobytes()
            if pixels != self._last_pixels:
                self._device.show(image)
                self._last_pixels = pixels
            if self._warning_logged:
                log.info("OLED display connected again")
                self._warning_logged = False
        except Exception as e:
            if not self._warning_logged:
                log.warning("OLED unavailable (%s); camera continues; retrying every 30 seconds", e)
                self._warning_logged = True
            self._dispose(clear=False)
            self._retry_at = now + RETRY_SECONDS

    def picture(self, snapshot: Snapshot, now: float):
        """The eyes while watching, if chosen; the status screen otherwise and for problems."""
        if card_showing(snapshot, now):
            return render_card(snapshot.card, now)
        if (self.settings.style == "eyes" and snapshot.phase == "watching" and not snapshot.instruction
                and snapshot.frame_time is not None and now - snapshot.frame_time < STALE_SECONDS):
            if self._eyes is None:
                from .eyes import EyeAnimator

                with self._lock:
                    mind = self.mind
                self._eyes = EyeAnimator(mirror=self.settings.eyes_mirror, mouth=self.settings.mouth,
                                         mind=mind)
            return self._eyes.render(snapshot, now)
        return render(snapshot, now)

    def _dispose(self, clear=True) -> None:
        device, self._device = self._device, None
        if device is not None:
            try:
                device.close(clear=clear)
            except Exception:
                pass  # unplugged displays must never break shutdown/retry

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                self._tick(self.clock())
                # Wait only until the next picture is due, so drawing and sending time
                # doesn't slow the frame rate.
                self._stop.wait(max(0.002, self._next_tick - self.clock()))
        finally:
            if not self._clear and self._device is not None:
                try:
                    with self._lock:
                        snapshot = self._latest
                    self._device.show(render(snapshot, self.clock()))
                except Exception:
                    pass
            self._dispose(clear=self._clear)

    def close(self, clear=True) -> None:
        self._clear = clear
        self._stop.set()
        if self._thread is not None:
            # A wedged I2C driver cannot hold up the main process on shutdown.
            self._thread.join(timeout=1.0)


def oled_test(settings: DisplaySettings, *, sleep=time.sleep) -> int:
    """Explicit foreground test: failure is reported, without touching the camera."""
    device = None
    try:
        device = SSD1306Backend(settings)
        device.show(render(Snapshot(phase="test"), 0))
        print(f"OLED test on I2C {settings.i2c_bus}, address {settings.address:#04x}, rotation {settings.rotate}.")
        print("Check the border and text. Clearing in 10 seconds; Ctrl+C stops early.")
        sleep(10)
        return 0
    except Exception as e:
        print(f"OLED test failed: {e}. Check installation, I2C permissions, wiring and address.")
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        if device is not None:
            try:
                device.close()
            except Exception:
                pass


def oled_showcase(
    settings: DisplaySettings,
    *,
    screens=None,
    seconds_per_screen: float = 3.5,
    loops: int = 1,
    fps: int = 10,
    backend=SSD1306Backend,
    sleep=time.sleep,
    clock=time.monotonic,
) -> int:
    """Cycle through all modular OLED screens (plus RecentCard) with live animation."""
    from . import oled_screens

    if screens:
        order = [s.strip().lower() for s in screens if s.strip()]
    else:
        order = list(oled_screens.ALL_SCREENS) + ["recent"]
    recent_sample = RecentCard(
        title="RECENT",
        items=(
            ("23:28", "WAVE"),
            ("23:19", "SIT UP"),
            ("23:02", "BREAK DUE"),
            ("22:45", "WOULD LOCK"),
        ),
    )
    frame_dt = 1.0 / max(1, int(fps))
    hold = max(0.2, float(seconds_per_screen))
    total_loops = max(1, int(loops))
    device = None
    try:
        device = backend(settings)
        for loop_idx in range(total_loops):
            for idx, kind in enumerate(order, 1):
                print(f"[{loop_idx + 1}/{total_loops}] {idx}/{len(order)} screen: {kind}", flush=True)
                start = clock()
                data = oled_screens.sample_data(kind)
                while True:
                    elapsed = max(0.0, clock() - start)
                    if kind == "recent":
                        img = render_recent_card(recent_sample, elapsed)
                    else:
                        img = oled_screens.render_screen(kind, data, elapsed)
                    device.show(img)
                    if elapsed >= hold:
                        break
                    sleep(min(frame_dt, max(0.01, hold - elapsed)))
        return 0
    except Exception as e:
        print(f"OLED showcase failed: {e}")
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        if device is not None:
            try:
                device.close()
            except Exception:
                pass
