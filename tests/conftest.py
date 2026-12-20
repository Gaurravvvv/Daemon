import sys
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
ORCH_DIR = ROOT_DIR / "orchestrator"
if str(ORCH_DIR) not in sys.path:
    sys.path.insert(0, str(ORCH_DIR))

from services.redis_client import redis_manager  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_rate_limit_counters():
    """Keep fixed-window rate-limit state isolated across tests."""
    redis_manager.reset_rate_limits()
    yield
    redis_manager.reset_rate_limits()
