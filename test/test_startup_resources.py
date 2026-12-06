import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from pyjabber.network.ConnectionManager import ConnectionManager
from pyjabber.network.NegotiationGate import NegotiationCapacityError, NegotiationGate
from pyjabber.stream.JID import JID
from pyjabber.utils.resources import ensure_file_descriptor_limit


@pytest.mark.parametrize(
    "soft, hard, expected",
    [
        (256, 16384, 16384),
        (256, -1, 16384),
        (256, 1024, 1024),
        (32768, 32768, 32768),
        (-1, -1, -1),
    ],
)
def test_descriptor_limits(monkeypatch, soft, hard, expected):
    """Raise the soft limit without lowering it or changing the hard limit."""
    limits = [soft, hard]

    def setrlimit(kind, pair):
        """Record the requested limits and enforce an unchanged hard limit."""
        assert pair[1] == hard
        limits[:] = pair

    monkeypatch.setitem(
        sys.modules,
        "resource",
        SimpleNamespace(
            RLIMIT_NOFILE=1,
            RLIM_INFINITY=-1,
            getrlimit=lambda kind: tuple(limits),
            setrlimit=setrlimit,
        ),
    )
    assert ensure_file_descriptor_limit(16384) == expected


def test_descriptor_refusal(monkeypatch):
    """An OS refusal leaves the effective limit available to the caller."""

    def refused(*args):
        """Simulate a system refusing to raise the soft limit."""
        raise OSError("denied")

    monkeypatch.setitem(
        sys.modules,
        "resource",
        SimpleNamespace(
            RLIMIT_NOFILE=1,
            RLIM_INFINITY=-1,
            getrlimit=lambda kind: (256, 16384),
            setrlimit=refused,
        ),
    )
    assert ensure_file_descriptor_limit(16384) == 256


def test_without_resource_module(monkeypatch):
    """Unsupported platforms skip Unix resource adjustment."""
    monkeypatch.setitem(sys.modules, "resource", None)
    assert ensure_file_descriptor_limit(16384) is None


@pytest.mark.asyncio
async def test_server_gate_cancellation_and_capacity():
    """Server gate cancellation and capacity."""
    gate = NegotiationGate(concurrent=1, pending=2, timeout=1)
    entered = asyncio.Event()
    blocked = asyncio.Event()

    async def hold():
        """Hold."""
        entered.set()
        await blocked.wait()

    first = asyncio.create_task(gate.run(hold))
    await entered.wait()
    queued = asyncio.create_task(gate.run(hold))
    await asyncio.sleep(0)
    with pytest.raises(NegotiationCapacityError):
        await gate.run(hold)
    queued.cancel()
    first.cancel()
    await asyncio.gather(first, queued, return_exceptions=True)
    assert gate._pending == 0
    await gate.run(lambda: asyncio.sleep(0))


@pytest.mark.asyncio
async def test_server_gate_timeout_releases_capacity():
    """Server gate timeout releases capacity."""
    gate = NegotiationGate(concurrent=1, pending=1, timeout=0.01)
    with pytest.raises(asyncio.TimeoutError):
        await gate.run(lambda: asyncio.sleep(10))
    assert gate._pending == 0
    await gate.run(lambda: asyncio.sleep(0))


@pytest.mark.asyncio
@pytest.mark.parametrize("graceful", [False, True])
async def test_disconnect_removes_client_once(monkeypatch, graceful):
    """Disconnect removes client once."""
    monkeypatch.setattr(ConnectionManager, "_peerList", {})
    monkeypatch.setattr(ConnectionManager, "_orphan_jids", {})
    cm = ConnectionManager()
    peer = ("127.0.0.1", 1234)
    jid = JID("a@localhost/resource")
    await cm.connection(peer, MagicMock())
    await cm.set_jid(peer, jid)
    if graceful:
        await cm.close(peer)
    assert await cm.remove_connection(peer) == jid
    assert await cm.remove_connection(peer) is None
    assert not cm._peerList and not cm._orphan_jids


def test_settings_precedence_and_snapshot(monkeypatch):
    """Parameters read omitted settings once and preserve explicit overrides."""
    from pyjabber.server_parameters import Parameters

    monkeypatch.setenv("PYJABBER_NEGOTIATION_CONCURRENCY", "7")
    monkeypatch.setenv("PYJABBER_NEGOTIATION_CAPACITY", "20")
    monkeypatch.setenv("PYJABBER_NEGOTIATION_TIMEOUT", "12.5")
    monkeypatch.setenv("PYJABBER_FD_LIMIT_TARGET", "32768")
    settings = Parameters()
    assert settings.max_concurrent_negotiations == 7
    assert settings.max_pending_negotiations == 20
    assert settings.negotiation_timeout == 12.5
    assert settings.fd_limit_target == 32768
    monkeypatch.setenv("PYJABBER_NEGOTIATION_CONCURRENCY", "invalid")
    assert Parameters(max_concurrent_negotiations=2).max_concurrent_negotiations == 2
    assert settings.max_concurrent_negotiations == 7
    with pytest.raises(ValueError):
        Parameters()


@pytest.mark.parametrize(
    "options",
    [
        {"max_concurrent_negotiations": 0},
        {"max_concurrent_negotiations": True},
        {"max_pending_negotiations": 1},
        {"max_pending_negotiations": 1.5},
        {"negotiation_timeout": 0},
        {"negotiation_timeout": float("inf")},
        {"negotiation_timeout": float("nan")},
        {"fd_limit_target": -1},
    ],
)
def test_invalid_settings(options):
    """Invalid settings fail before any listeners or worker processes are created."""
    from pyjabber.server_parameters import Parameters

    with pytest.raises(ValueError):
        Parameters(**options)


@pytest.mark.parametrize("target", [None, 0])
def test_descriptor_adjustment_disabled(monkeypatch, target):
    """Opting out does not even query the OS resource limits."""
    fake = MagicMock()
    monkeypatch.setitem(sys.modules, "resource", fake)
    assert ensure_file_descriptor_limit(target) is None
    fake.getrlimit.assert_not_called()


@pytest.mark.asyncio
async def test_gate_timeout_includes_queueing():
    """A queued negotiation expires without invoking its handshake factory."""
    gate = NegotiationGate(concurrent=1, pending=2, timeout=0.01)
    negotiate = AsyncMock()
    async with gate._slots:
        with pytest.raises(asyncio.TimeoutError):
            await gate.run(negotiate)
    negotiate.assert_not_awaited()
    assert gate._pending == 0
    await gate.run(negotiate)
    negotiate.assert_awaited_once()
