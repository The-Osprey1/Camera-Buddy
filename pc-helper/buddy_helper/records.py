"""Camera timeline log, atomic habit history storage, and scorecard grading."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from collections import Counter, deque
from datetime import date, timedelta
from itertools import islice
from pathlib import Path

log = logging.getLogger("desk_helper")

CAMERA_QUIET = 90.0
SUMMARY_SHOWN_KEY = "_summary_shown"
MISSED_NOBODY = 30.0
READY_LOCKS = 20
GOAL = 0.05


def span(seconds: float) -> str:
    """Human-readable duration: '8 s', '5 min', '2 h 5 min'."""
    if seconds < 120:
        return f"{seconds:.0f} s"
    minutes = round(seconds / 60)
    if minutes < 120:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60} min"


def last_used(idle: float | None) -> str:
    return "" if idle is None else f"keyboard and mouse last used {span(idle)} ago"


def aside(*notes: str) -> str:
    kept = [n for n in notes if n]
    return f" ({'; '.join(kept)})" if kept else ""


class CameraLog:
    """What the Pi's camera saw, second by second, for summing up in the log."""

    KEEP = 6 * 3600

    def __init__(self):
        self.seeing: str | None = None
        self.heard_at: float | None = None
        self.changes = 0
        self.second: int | None = None
        self.seconds: deque[tuple[str | None, int]] = deque(maxlen=self.KEEP)

    def reporting(self, now: float) -> bool:
        return self.heard_at is not None and now - self.heard_at <= CAMERA_QUIET

    def tick(self, now: float) -> None:
        second = int(now)
        if self.second is None or second < self.second:
            self.second = second
            return
        seeing = self.seeing if self.reporting(now) else None
        for _ in range(min(second - self.second, self.KEEP)):
            self.seconds.append((seeing, self.changes))
            self.changes = 0
        self.second = second

    def heard(self, seeing: str, now: float) -> None:
        self.tick(now)
        if self.seeing is not None and seeing != self.seeing:
            self.changes += 1
        self.seeing, self.heard_at = seeing, now

    def seconds_of(self, seeing: str, since: float, now: float) -> int:
        self.tick(now)
        recent = islice(reversed(self.seconds), max(0, int(now) - int(since)))
        return sum(1 for s, _ in recent if s == seeing)

    def summary(self, since: float, now: float) -> str:
        if self.heard_at is None:
            return ""
        self.tick(now)
        recent = list(islice(reversed(self.seconds), max(0, int(now) - int(since))))
        if not recent:
            return ""
        parts = []
        for seeing, n in Counter(seeing for seeing, _ in recent).most_common():
            amount = f"{n} s" if len(recent) <= 120 else f"{round(100 * n / len(recent))}%"
            if amount != "0%":
                parts.append(f"{seeing or 'no report'} {amount}")
        changes = sum(c for _, c in recent)
        if changes:
            parts.append(f"{changes} change{'' if changes == 1 else 's'}")
        return ", ".join(parts)


def _is_finite_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def read_history(path: Path) -> list[dict]:
    entries = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(entry, dict) and _is_finite_number(entry.get("at")):
                    entries.append(entry)
    except OSError:
        pass
    return entries


def _read_habits_raw(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_habits(path: Path) -> dict:
    data = _read_habits_raw(path)
    return {
        k: v for k, v in data.items()
        if isinstance(k, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", k) and isinstance(v, dict)
    }


def read_summary_shown(path: Path) -> str:
    value = _read_habits_raw(path).get(SUMMARY_SHOWN_KEY, "")
    return value if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else ""


def _write_habits(path: Path, days: dict, summary_shown: str = "") -> bool:
    payload: dict = dict(sorted(days.items())[-400:])
    if summary_shown:
        payload[SUMMARY_SHOWN_KEY] = summary_shown
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=1)
        os.replace(tmp, path)
        return True
    except OSError as e:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        log.warning("Could not write the habit history: %s", e)
        return False


def hours_minutes(minutes: int) -> str:
    return f"{minutes // 60}h {minutes % 60:02d}m" if minutes >= 60 else f"{minutes}m"


def summary_note(entry: dict) -> tuple[str, str]:
    breaks = entry.get("breaks", 0)
    lines = [
        f"At your desk {hours_minutes(entry.get('desk_minutes', 0))}, "
        f"with {breaks} break{'' if breaks == 1 else 's'}.",
        f"Longest stretch without a break: {hours_minutes(entry.get('longest_minutes', 0))}.",
    ]
    upright = entry.get("upright")
    if isinstance(upright, int):
        lines.append(f"Sitting upright {upright}% of the time.")
    return "Your day at the desk", "\n".join(lines)


def habits_report(days_kept: dict, today: str, days: int = 7) -> str:
    out = [f"Desk habits, last {days} days (from Buddy on the Pi)", ""]
    end = date.fromisoformat(today)
    rows = []
    for back in range(days - 1, -1, -1):
        day = (end - timedelta(days=back)).isoformat()
        if day in days_kept:
            rows.append((day, days_kept[day]))
    if not rows:
        return "\n".join(out + ["Nothing yet: Buddy sends its totals every few minutes while you're at your desk."])

    def num(entry, key):
        value = entry.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0

    most = max(num(e, "desk_minutes") for _, e in rows) or 1
    out.append(f"{'':<12}{'at desk':>9}{'breaks':>8}{'longest':>9}{'upright':>9}")
    for day, e in rows:
        name = date.fromisoformat(day).strftime("%a %b %d")
        upright = e.get("upright")
        upright = f"{upright}%" if isinstance(upright, int) and not isinstance(upright, bool) else "-"
        desk = num(e, "desk_minutes")
        bar = "#" * round(20 * desk / most)
        out.append(
            f"{name:<12}{hours_minutes(desk):>9}{num(e, 'breaks'):>8}"
            f"{hours_minutes(num(e, 'longest_minutes')):>9}{upright:>9}  {bar}"
        )
    total = sum(num(e, "desk_minutes") for _, e in rows)
    breaks = sum(num(e, "breaks") for _, e in rows)
    out += [
        "",
        f"Average {hours_minutes(round(total / len(rows)))} at the desk a day, "
        f"with {breaks / len(rows):.1f} breaks.",
        "Longest: the longest time at the desk without a break of 3 minutes or more.",
        "Upright: the share of your sitting time with good posture, if the camera could judge it.",
        "More detail, hour by hour, on the Pi: python3 -m desk_presence habits",
    ]
    return "\n".join(out)


def percent(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole else "-"


def scorecard(entries: list[dict], now: float, days: int = 7) -> str:
    if days < 1:
        raise ValueError("days must be at least 1")
    since = now - days * 86400
    rows: dict[str, Counter] = {}
    to_lock: list[float] = []
    recent = sorted(
        (e for e in entries if _is_finite_number(e.get("at")) and e["at"] >= since),
        key=lambda e: e["at"],
    )
    for e in recent:
        day = time.strftime("%a %b %d", time.localtime(e["at"]))
        c = rows.setdefault(day, Counter())
        if e.get("kind") == "lock":
            c["locks"] += 1
            if e.get("wrong"):
                c["wrong"] += 1
                c["back"] += _is_finite_number(e.get("back_after"))
            elif _is_finite_number(e.get("input_age")) and e["input_age"] >= 0:
                to_lock.append(e["input_age"])
        elif e.get("kind") == "held":
            c["held"] += 1
        elif e.get("kind") == "spell" and not e.get("locked"):
            if _is_finite_number(e.get("nobody")) and e["nobody"] >= MISSED_NOBODY:
                c["missed"] += 1
    total = sum(rows.values(), Counter())
    out = [f"Desk presence scorecard, last {days} days", ""]
    if not rows:
        return "\n".join(out + ["Nothing yet: the history fills in as the Pi watches your desk."])
    out.append(f"{'':<12}{'locks':>7}{'wrong':>7}{'held':>7}{'missed':>8}")
    for day, c in list(rows.items()) + [("Total", total)]:
        out.append(f"{day:<12}{c['locks']:>7}{c['wrong']:>7}{c['held']:>7}{c['missed']:>8}")
    right = total["locks"] - total["wrong"]
    breaks = right + total["missed"]
    wrong_ok = total["locks"] > 0 and total["wrong"] / total["locks"] < GOAL
    missed_ok = breaks > 0 and total["missed"] / breaks < GOAL
    out += [
        "",
        f"Wrong locks    {total['wrong']} of {total['locks']} ({percent(total['wrong'], total['locks'])})"
        f"   goal under {GOAL:.0%}  {'OK' if wrong_ok else 'not yet'}",
        *([f"               {total['back']} of them: the camera saw you again within 15 s"] if total["back"] else []),
        f"Missed breaks  {total['missed']} of {breaks} ({percent(total['missed'], breaks)})"
        f"   goal under {GOAL:.0%}  {'OK' if missed_ok else 'not yet'}",
        f"Held locks     {total['held']} (the camera lost you while you were typing)",
    ]
    if to_lock:
        out.append(f"Time to lock   {sum(to_lock) / len(to_lock):.1f} s on average after your last key or mouse move")
    ready = wrong_ok and missed_ok and total["locks"] >= READY_LOCKS
    need = "" if total["locks"] >= READY_LOCKS else f" (needs at least {READY_LOCKS} locks to judge)"
    out.append(f"Ready for real locking: {'yes' if ready else 'not yet'}{need}")
    out += [
        "",
        "Wrong: you used the keyboard or mouse within 3 s before it or straight after it, or the",
        "camera saw you again within 15 s, so you most likely never left.",
        "Missed: a break of 2 min or more where the camera saw nobody for 30 s and nothing locked.",
    ]
    return "\n".join(out)
