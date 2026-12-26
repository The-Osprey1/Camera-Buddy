"""Thread-safe holder for ephemeral OLED banners, face hints, and summary cards.

Centralizes all temporary display labels in a single lock so frame processing,
PC helper callbacks, touch-pad events, and unlock updates never race on bare
tuples. Pure standard library only; holds only short text labels and numbers.
"""

from __future__ import annotations

import threading


class UiState:
    """Atomic state container for transient OLED banners and hints."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._action: tuple[str, float] = ("", 0.0)
        self._face_result: tuple[str, float] = ("", 0.0)
        self._face_hint: tuple[str, float] = ("", 0.0)
        self._card: tuple[object | None, float, float] = (None, 0.0, 0.0)

    def get_action(self) -> tuple[str, float]:
        with self._lock:
            return self._action

    def set_action(self, text: str, until: float) -> None:
        with self._lock:
            self._action = (text, float(until))

    def get_face_result(self) -> tuple[str, float]:
        with self._lock:
            return self._face_result

    def set_face_result(self, text: str, until: float) -> None:
        with self._lock:
            self._face_result = (text, float(until))

    def get_face_hint(self) -> tuple[str, float]:
        with self._lock:
            return self._face_hint

    def set_face_hint(self, text: str, until: float) -> None:
        with self._lock:
            self._face_hint = (text, float(until))

    def clear_face_hint_if(self, text: str) -> None:
        with self._lock:
            if self._face_hint[0] == text:
                self._face_hint = ("", 0.0)

    def get_card(self) -> tuple[object | None, float, float]:
        with self._lock:
            return self._card

    def set_card(self, card: object | None, start: float, until: float) -> None:
        with self._lock:
            self._card = (card, float(start), float(until))

    def set_action_and_card(
        self,
        action_text: str,
        action_until: float,
        card: object | None,
        card_start: float,
        card_until: float,
    ) -> None:
        """Atomically update both banner action and summary card (e.g. thumbs up or tap)."""
        with self._lock:
            self._action = (action_text, float(action_until))
            if card is not None:
                self._card = (card, float(card_start), float(card_until))

    def snapshot_fields(self, now: float) -> dict[str, object]:
        """Read all transient display fields atomically for a Snapshot."""
        with self._lock:
            action, action_until = self._action
            face_result, face_until = self._face_result
            card, card_from, card_until = self._card
        if card is not None and now < card_from:
            card = None
        return {
            "action": action,
            "action_until": action_until,
            "face_result": face_result,
            "face_until": face_until,
            "card": card,
            "card_until": card_until,
        }
