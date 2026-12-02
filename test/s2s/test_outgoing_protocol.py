"""Connections opened to remote servers."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pyjabber.network.ConnectionManager import Server
from pyjabber.network.protocols.XMLProtocolServerOutgoing import (
    XMLProtocolServerOutgoing,
)
from pyjabber.queues.FailedRemoteConnection import FailedRemoteConnectionWrapper
from test.s2s.conftest import HOST, REMOTE, open_transport, written

MODULE = "pyjabber.network.protocols.XMLProtocolServerOutgoing"
PEER = ("127.0.0.1", 5269)


@pytest.fixture
def protocol(config, monkeypatch):
    queue = asyncio.Queue()
    monkeypatch.setattr(f"{MODULE}.get_queue", lambda _: queue)
    with (
        patch("pyjabber.network.protocols.XMLProtocol.ConnectionManager"),
        patch("pyjabber.network.protocols.XMLProtocol.Presence"),
    ):
        protocol = XMLProtocolServerOutgoing("jabber:server", 60, REMOTE)
    protocol._connection_manager = AsyncMock()
    protocol.queue = queue
    return protocol


async def test_connection_sends_the_stream_header(protocol):
    transport = open_transport(PEER)
    with patch("pyjabber.network.parsers.XMLParser.ConnectionManager"):
        protocol.connection_made(transport)
    await asyncio.sleep(0)

    protocol._connection_manager.connection_server.assert_awaited_once_with(
        PEER, transport, REMOTE
    )
    header = written(transport)[0]
    assert f"from='{HOST}'".encode() in header
    assert f"to='{REMOTE}'".encode() in header
    assert b"xmlns='jabber:server'" in header

    protocol.close_stream()
    assert written(transport)[-1] == b"</stream:stream>"
    transport.close.assert_called_once()
    protocol.connection_lost(None)


@pytest.mark.parametrize("ready", [False, True])
async def test_connection_lost(protocol, ready):
    protocol._peer = PEER
    protocol._xml_parser = MagicMock()
    protocol._connection_manager.close_server.return_value = Server(
        REMOTE, MagicMock(), ready
    )

    protocol.connection_lost(None)
    await asyncio.gather(*protocol._task_set)

    protocol._connection_manager.close_server.assert_awaited_once_with(PEER)
    if ready:
        assert protocol.queue.empty()
    else:
        # never negotiated: the stanzas waiting for it are returned
        assert protocol.queue.get_nowait() == FailedRemoteConnectionWrapper(
            REMOTE, "service-unavailable"
        )


async def test_tls_failure_cleans_up_once(protocol):
    # Python < 3.11 never calls connection_lost when the TLS handshake fails;
    # newer versions call it too: the clean-up must happen exactly once.
    protocol._peer = PEER
    protocol._xml_parser = MagicMock()
    protocol._transport = transport = open_transport(PEER)
    protocol._connection_manager.close_server.return_value = Server(
        REMOTE, MagicMock(), False
    )

    protocol.tls_failed(OSError("certificate verify failed"))
    protocol.connection_lost(None)
    await asyncio.gather(*protocol._task_set)

    transport.close.assert_called_once()
    protocol._connection_manager.close_server.assert_awaited_once_with(PEER)
    assert protocol.queue.get_nowait() == FailedRemoteConnectionWrapper(
        REMOTE, "service-unavailable"
    )
    assert protocol.queue.empty()
