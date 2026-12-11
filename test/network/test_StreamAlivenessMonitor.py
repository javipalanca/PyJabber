import asyncio
import gc
import sys
from unittest.mock import Mock

import pytest

from pyjabber.network.StreamAlivenessMonitor import StreamAlivenessMonitor


class MonitorContext:
    def __init__(self, mon, callback):
        self.mon = mon
        self.callback = callback

    async def __aenter__(self):
        return self.mon, self.callback

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        self.mon.cancel()


@pytest.fixture
async def monitor():
    # created inside the running loop, as in XMLProtocol.connection_made
    callback = Mock()
    mon = StreamAlivenessMonitor(timeout=0.1, callback=callback)
    return MonitorContext(mon, callback)


async def test_initialization(monitor):
    async with monitor as (mon, _):
        assert mon._timeout == 0.1
        assert mon._timer is None


async def test_reset(monitor):
    async with monitor as (mon, _):
        mon.reset()
        assert mon._timer is not None
        await asyncio.sleep(0.05)
        assert not mon._timer.cancelled()


async def test_callback_not_called_before_timeout(monitor):
    async with monitor as (mon, callback):
        mon.reset()
        await asyncio.sleep(0.05)
        callback.assert_not_called()


async def test_callback_called_after_timeout(monitor):
    async with monitor as (mon, callback):
        mon.reset()
        await asyncio.sleep(0.15)
        callback.assert_called_once()
        assert mon._timer is None


async def test_reset_prevents_callback(monitor):
    async with monitor as (mon, callback):
        mon.reset()
        await asyncio.sleep(0.05)
        mon.reset()
        await asyncio.sleep(0.07)
        callback.assert_not_called()


async def test_cancel_prevents_callback(monitor):
    async with monitor as (mon, callback):
        mon.reset()
        mon.cancel()
        mon.cancel()  # idempotent
        await asyncio.sleep(0.15)
        callback.assert_not_called()


async def test_reset_creates_no_task(monitor):
    async with monitor as (mon, _):
        before = len(asyncio.all_tasks())
        for _ in range(10):
            mon.reset()
        assert len(asyncio.all_tasks()) == before


def _loops():
    loops = [asyncio.new_event_loop]
    try:
        import uvloop  # the loop SPADE uses on Linux and macOS
    except ImportError:
        pass
    else:
        loops.append(uvloop.new_event_loop)
    return loops


@pytest.mark.parametrize("new_loop", _loops(), ids=lambda f: f.__module__.split(".")[0])
def test_cancel_and_del_after_loop_closed(new_loop):
    """A connection still open when the program ends: its monitor is collected after
    the loop was closed. It used to print `RuntimeError: Event loop is closed` and
    `Task was destroyed but it is pending!`."""
    unraisable = []
    old_hook = sys.unraisablehook
    sys.unraisablehook = unraisable.append
    try:
        loop = new_loop()

        async def start():
            mon = StreamAlivenessMonitor(timeout=60, callback=Mock())
            mon.reset()
            return mon

        # explicit cancel after the loop is closed
        mon = loop.run_until_complete(start())
        loop.close()
        mon.cancel()

        # garbage collected after the loop is closed (__del__)
        loop = new_loop()
        mon = loop.run_until_complete(start())
        loop.close()
        del mon
        gc.collect()
    finally:
        sys.unraisablehook = old_hook
    assert unraisable == []
