import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from desk_presence import linux_runtime  # noqa: E402


@pytest.fixture(autouse=True)
def pi_is_offline(monkeypatch):
    """The computer running the tests is on a network; the pretend Pi isn't."""
    real = linux_runtime.networks_up
    monkeypatch.setattr(linux_runtime, "networks_up", lambda *root: real(*root) if root else [])
