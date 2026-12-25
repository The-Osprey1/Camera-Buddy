"""Runtime hook resolver keeping `desk_helper` monkeypatches seamless."""

from __future__ import annotations

import sys

_MISSING = object()


def get_hook(name: str, default):
    """Return `desk_helper.<name>` if overridden (e.g. by tests), else `default`."""
    facade = sys.modules.get("desk_helper")
    if facade is not None:
        val = getattr(facade, name, _MISSING)
        if val is not _MISSING:
            return val
    return default


def set_facade_attr(name: str, value) -> None:
    """Keep mutable state mirrored on `desk_helper` when imported via the facade."""
    facade = sys.modules.get("desk_helper")
    if facade is not None and hasattr(facade, name):
        setattr(facade, name, value)
