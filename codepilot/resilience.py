"""限定 OpenAI 评审入口的瞬时故障重试。同一诊断最多补发一次模型请求。"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from math import isfinite
from urllib.error import HTTPError

from execution_budget import ExecutionBudget
from observability import event
from run_control import checkpoint


def retry_delay(exc: HTTPError) -> float | None:
    headers = exc.headers
    if headers and headers.get("x-should-retry", "").lower() == "false":
        return None
    if exc.code not in (429, 502, 503, 504):
        return None
    # 缺少明确的限流重试时间时，429 也可能代表余额不足。不要盲目重发。
    value = headers.get("Retry-After") if headers else None
    if not value:
        return None if exc.code == 429 else 0.5
    try:
        delay = float(value)
    except ValueError:
        try:
            at = parsedate_to_datetime(value)
            delay = max(0, (at - datetime.now(UTC)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return None
    return delay if isfinite(delay) and 0 <= delay <= 3 else None


def bounded_call[T](operation: Callable[[], T], budget: ExecutionBudget) -> T:
    start = budget.clock()
    checkpoint()
    try:
        return operation()
    except HTTPError as exc:
        checkpoint()
        delay = retry_delay(exc)
        event("http.failure", http_status=exc.code)
        available = min(budget.remaining(), budget.request_seconds - (budget.clock() - start))
        if delay is None or budget.retries or available <= delay + 0.25:
            raise
        budget.retries += 1
        event("model.retry", http_status=exc.code)
        exc.close()
    # 等待可取消，复用最初的模型时限。不会重新执行工具和已批准的补丁。
    while delay > 0:
        checkpoint()
        chunk = min(0.1, delay)
        time.sleep(chunk)
        delay -= chunk
    checkpoint()
    original = budget.request_seconds
    try:
        budget.request_seconds = min(budget.remaining(), original - (budget.clock() - start))
        if budget.request_seconds <= 0:
            budget.stop("REQUEST_TIMEOUT")
        return operation()
    finally:
        budget.request_seconds = original
