"""The event log: one line of JSON per event, so you can read back what happened."""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)


# Keep the event log bounded so months of state changes never fill the SD card.
MAX_BYTES = 2_000_000
BACKUP_COUNT = 2


class EventLog:
    def __init__(self, path: str, max_bytes: int = MAX_BYTES, backup_count: int = BACKUP_COUNT):
        self.path = Path(path).expanduser()
        self.max_bytes = max_bytes
        self.backup_count = backup_count
        self._lock = threading.Lock()
        self._write_error_logged = False
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _rotate_if_needed(self) -> None:
        if self.max_bytes <= 0 or not self.path.exists():
            return
        try:
            if self.path.stat().st_size < self.max_bytes:
                return
        except OSError:
            return
        if self.backup_count <= 0:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass
            return
        for i in range(self.backup_count, 0, -1):
            src = self.path if i == 1 else self.path.with_name(f"{self.path.name}.{i - 1}")
            dst = self.path.with_name(f"{self.path.name}.{i}")
            if src.exists():
                try:
                    src.replace(dst)
                except OSError:
                    pass

    def write(self, event: str, **details) -> None:
        entry = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "event": event, **details}
        line = json.dumps(entry) + "\n"
        with self._lock:
            self._rotate_if_needed()
            try:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line)
                self._write_error_logged = False
            except OSError as e:
                if not self._write_error_logged:
                    log.warning("Could not write event log %s: %s", self.path, e)
                    self._write_error_logged = True


SHOWN = {
    "would_lock", "locked", "lock_failed", "lock_retry", "lock_unconfirmed", "second_person", "paused", "resumed", "started",
    "would_unlock", "unlocked", "unlock_failed", "unlock_skipped", "not_recognized",
    "fake_face", "unlock_waits", "pin_received", "face_unlock_off", "lock_held",
    "would_hold_lock_call", "lock_held_call", "focus_started", "focus_done",
    "would_card_action", "card_action",
    "would_block_unlock_phone", "unlock_blocked_phone",
    "ble_phone_near", "ble_phone_away", "would_block_unlock_no_phone", "unlock_blocked_no_phone",
    "drowsy_nudge", "eye_rest_due", "drink_reminder",
    "would_macro", "macro",
    "hand_tracking_off", "objects_off", "expressions_off", "body_part_off",
}


def _log_files(p: Path) -> list[Path]:
    backups = []
    i = 1
    while True:
        candidate = p.with_name(f"{p.name}.{i}")
        if not candidate.exists():
            break
        backups.append(candidate)
        i += 1
    return list(reversed(backups)) + ([p] if p.exists() else [])


def summarize(path: str) -> str:
    """A readable summary of the log, for checking practice mode before going live."""
    p = Path(path).expanduser()
    files = _log_files(p)
    if not files:
        return f"No log yet at {p}"
    lines = []
    counts: dict[str, int] = {}
    for file in files:
        with open(file, encoding="utf-8", errors="replace") as f:
            for raw in f:
                try:
                    e = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(e, dict):
                    continue
                event = e.get("event", "?")
                counts[event] = counts.get(event, 0) + 1
                if event in SHOWN:
                    extra = {k: v for k, v in e.items() if k not in ("at", "event")}
                    at = e.get("at", "?")
                    lines.append(f"{at}  {event:<14} {extra if extra else ''}".rstrip())
    total = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items()))
    return "\n".join(lines + ["", f"Totals: {total}"])
