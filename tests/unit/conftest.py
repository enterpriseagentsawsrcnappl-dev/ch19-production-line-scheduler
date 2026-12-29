import pytest

from app.agent import LineScheduler
from app.config import Settings
from app.llm import OfflineModel
from app.seed import seed
from app.store import MemoryStore


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def store():
    s = MemoryStore()
    seed(s)
    return s


@pytest.fixture
def settings():
    return Settings(horizon_slots=48, max_attempts=5, lease_seconds=60)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def scheduler(store, settings, clock):
    return LineScheduler(store, OfflineModel(), settings, clock=clock)
