import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from screenlink.config import Config


class FakeClock:
    def __init__(self, t: float = 100.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def cfg(tmp_path):
    c = Config()
    c.data.dir = str(tmp_path / "data")
    c.files.root = str(tmp_path / "files")
    c.stream.capture_backend = "synthetic"
    c.control.panic_hotkey = ""
    return c
