from email.message import Message
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import pytest

from codepilot.resilience import bounded_call
from execution_budget import ExecutionBudget
from run_control import RunCancelled, RunManager


def error(code, delay=None, forbid=False):
    headers = Message()
    if delay is not None:
        headers["Retry-After"] = str(delay)
    if forbid:
        headers["x-should-retry"] = "false"
    return HTTPError("https://example.invalid", code, "test", headers, None)


@pytest.mark.parametrize(
    "exc",
    [
        error(401),
        error(403),
        error(429),
        error(400),
        error(502, 12),
        error(503, "not-a-date"),
        error(504, 0, True),
    ],
)
def test_do_not_retry(exc):
    fn = Mock(side_effect=exc)
    with pytest.raises(HTTPError):
        bounded_call(fn, ExecutionBudget())
    fn.assert_called_once()


def test_one_budget_across_model_turns():
    now = 0
    budget = ExecutionBudget(clock=lambda: now)

    def request():
        nonlocal now
        if now == 0:
            now = 12
            raise error(429, 0)
        return budget.timeout()

    assert bounded_call(request, budget) == 18
    assert budget.request_seconds == 30
    fn = Mock(side_effect=error(503, 0))
    with pytest.raises(HTTPError):
        bounded_call(fn, budget)
    fn.assert_called_once()


def test_user_stop_during_backoff(tmp_path):
    manager = RunManager(tmp_path)
    handle = manager.register("local", "chat")
    fn = Mock(side_effect=error(503, 0.1))
    with (
        patch(
            "codepilot.resilience.time.sleep",
            side_effect=lambda _: manager.cancel("local", handle.context.run_id),
        ),
        pytest.raises(RunCancelled),
        manager.execute(handle),
    ):
        bounded_call(fn, ExecutionBudget())
    fn.assert_called_once()
    assert handle.state == "CANCELLED"
