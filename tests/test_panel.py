import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from wisdom.config import Config, Limits
from wisdom.engine import EngineOutcome
from wisdom.models import ReviewerState, Usage
from wisdom.panel import run_panel


@pytest.mark.parametrize("limit", [1, 2])
def test_reviewers_run_only_as_many_at_once_as_allowed(repo, pr, limit):
    config = Config(limits=Limits(parallel_reviewers=limit))
    lock, running, most = threading.Lock(), 0, 0

    class Engine:
        def review(self, *_):
            nonlocal running, most
            with lock:
                running += 1
                most = max(most, running)
            time.sleep(0.1)
            with lock:
                running -= 1
            return EngineOutcome(ReviewerState.complete)

    lane = SimpleNamespace(over_budget=False, cut_short=False, close=lambda: None, recorded=Usage)
    gateway: Any = SimpleNamespace(unavailable={}, reviewers={r.name: lane for r in config.panel})
    engine: Any = Engine()
    assert len(run_panel(repo, config, engine, gateway, pr)) == 3
    assert most == limit
