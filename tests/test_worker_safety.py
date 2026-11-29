"""Use real threads, but no Windows input: cancellation must never let abandoned work race a new call."""

import asyncio
import threading

import pytest

from winsight import execution, server
from winsight.engine import WinsightError


async def until(predicate):
    for _ in range(2000):
        if predicate():
            return
        await asyncio.sleep(0.001)
    raise AssertionError("worker did not reach the expected state")


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setattr(server, "_init_thread", lambda: None)
    instance = server._Worker()
    yield instance
    instance.pool.shutdown(wait=True)


def test_timeout_quarantines_old_work_and_prevents_late_input(worker):
    release, started = threading.Event(), threading.Event()
    effects = []

    def blocked():
        started.set()
        release.wait(2)
        execution.check()
        effects.append("late send")

    async def scenario():
        try:
            with pytest.raises(WinsightError, match="Input may already have been sent"):
                await worker.run(blocked, timeout=0.03)
            assert started.is_set()
            with pytest.raises(WinsightError, match="Previous automation is still running"):
                await worker.run(lambda: effects.append("racing send"))
        finally:
            release.set()
        await until(worker._inflight.done)
        assert effects == []
        assert await worker.run(lambda: "responsive again") == "responsive again"

    asyncio.run(scenario())


def test_timeout_does_not_replay_an_effect_already_sent(worker):
    release = threading.Event()
    effects = []

    def dispatched():
        effects.append("sent once")
        release.wait(2)
        execution.check()
        effects.append("must not send next step")

    async def scenario():
        try:
            with pytest.raises(WinsightError, match="check its effect before resending"):
                await worker.run(dispatched, timeout=0.03)
        finally:
            release.set()
        await until(worker._inflight.done)
        assert effects == ["sent once"]

    asyncio.run(scenario())


def test_client_cancellation_is_request_local_and_blocks_late_effects(worker):
    release, started = threading.Event(), threading.Event()
    effects = []

    def blocked():
        started.set()
        release.wait(2)
        execution.check()
        effects.append("cancelled send")

    async def scenario():
        task = asyncio.create_task(worker.run(blocked))
        try:
            await until(started.is_set)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            with pytest.raises(WinsightError, match="No new call was started"):
                await worker.run(lambda: effects.append("concurrent send"))
        finally:
            release.set()
        await until(worker._inflight.done)
        assert await worker.run(lambda: "new request") == "new request"
        assert effects == []

    asyncio.run(scenario())


def test_queue_timeout_never_starts_the_queued_call(worker):
    release, started = threading.Event(), threading.Event()
    effects = []

    def first():
        started.set()
        release.wait(2)
        return "first completed"

    async def scenario():
        task = asyncio.create_task(worker.run(first, timeout=1))
        try:
            await until(started.is_set)
            with pytest.raises(WinsightError, match="this call was not started"):
                await worker.run(lambda: effects.append("queued send"), timeout=0.02)
        finally:
            release.set()
        assert await task == "first completed"
        assert effects == []

    asyncio.run(scenario())
