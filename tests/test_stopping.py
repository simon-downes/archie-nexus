"""Tests for archie_orchestrator.stopping, the shutdown notice for streams (plan 115)."""

import asyncio

import pytest
from archie_orchestrator import stopping
from starlette.applications import Starlette


async def test_returns_the_result_when_it_comes_first():
    stop = asyncio.Event()
    assert await stopping.wait_unless_stopping(asyncio.sleep(0, "value"), stop, 1.0) == "value"


async def test_returns_stopped_when_shutdown_starts_while_waiting():
    stop = asyncio.Event()
    never = asyncio.Event()
    asyncio.get_running_loop().call_soon(stop.set)
    result = await stopping.wait_unless_stopping(never.wait(), stop, 5.0)
    assert result is stopping.STOPPED


async def test_returns_stopped_at_once_when_shutdown_has_started():
    stop = asyncio.Event()
    stop.set()
    queue: asyncio.Queue[str] = asyncio.Queue()
    queue.put_nowait("item")
    assert await stopping.wait_unless_stopping(queue.get(), stop, 5.0) is stopping.STOPPED
    await asyncio.sleep(0)  # the cancelled get runs to its end
    assert queue.qsize() == 1


async def test_times_out_and_cancels_the_wait():
    stop = asyncio.Event()
    queue: asyncio.Queue[str] = asyncio.Queue()
    with pytest.raises(TimeoutError):
        await stopping.wait_unless_stopping(queue.get(), stop, 0.01)
    # The cancelled get no longer waits: a new item stays in the queue.
    await asyncio.sleep(0)
    queue.put_nowait("item")
    await asyncio.sleep(0)
    assert queue.qsize() == 1


async def test_without_an_event_it_waits_as_wait_for_does():
    assert await stopping.wait_unless_stopping(asyncio.sleep(0, "value"), None, 1.0) == "value"
    with pytest.raises(TimeoutError):
        await stopping.wait_unless_stopping(asyncio.Event().wait(), None, 0.01)


async def test_cancelling_the_caller_cancels_the_wait():
    stop = asyncio.Event()
    queue: asyncio.Queue[str] = asyncio.Queue()
    waiter = asyncio.create_task(stopping.wait_unless_stopping(queue.get(), stop, 5.0))
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    await asyncio.sleep(0)
    queue.put_nowait("item")
    await asyncio.sleep(0)
    assert queue.qsize() == 1


def test_install_begin_and_uninstall():
    app = Starlette()
    assert stopping.event(app) is None
    stopping.begin(app)  # no event: nothing to do

    stopping.install(app)
    stop = stopping.event(app)
    assert stop is not None and not stop.is_set()
    stopping.begin(app)
    assert stop.is_set()

    stopping.uninstall(app)
    assert stopping.event(app) is None
    stopping.uninstall(app)  # already gone: nothing to do
