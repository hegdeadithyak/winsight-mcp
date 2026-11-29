"""Request-local cancellation. Already dispatched Windows input cannot be recalled."""

from __future__ import annotations

import contextvars
import threading
import time
from dataclasses import dataclass, field


@dataclass
class Operation:
    deadline: float
    cancelled: threading.Event = field(default_factory=threading.Event)


current: contextvars.ContextVar[Operation | None] = contextvars.ContextVar("winsight_operation", default=None)


def check() -> None:
    """Refuse new work after this request was cancelled or exhausted its budget."""
    operation = current.get()
    if operation is not None and (operation.cancelled.is_set() or time.monotonic() >= operation.deadline):
        from .engine import WinsightError

        raise WinsightError(
            "operation cancelled or timed out; no further input dispatched. "
            "Earlier input may already have been sent; check before resending."
        )


def dispatch(fn, *args, **kwargs):
    """Check after fetching a UIA pattern/property, immediately before issuing its action."""
    check()
    return fn(*args, **kwargs)
