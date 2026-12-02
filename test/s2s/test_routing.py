"""Routing of stanzas to remote servers."""

import asyncio
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, MagicMock

import pytest

from pyjabber.stream.JID import domain_of
from pyjabber.stream.server import routing
from test.s2s.conftest import HOST, REMOTE, open_transport


@pytest.mark.parametrize(
    "address, domain",
    [
        ("user@b.test/res", "b.test"),
        ("user@b.test", "b.test"),
        ("b.test/res", "b.test"),
        ("b.test", "b.test"),
        ("user@b.test/with@and/slash", "b.test"),
    ],
)
def test_domain_of(address, domain):
    assert domain_of(address) == domain


@pytest.mark.parametrize(
    "address, local",
    [
        (f"user@{HOST}/r", True),
        (HOST, True),
        ("127.0.0.1", True),
        (f"pubsub.{HOST}", True),  # local service
        (f"user@{REMOTE}", False),
        (f"pubsub.{REMOTE}", False),
    ],
)
def test_is_local(config, address, local):
    assert routing.is_local(address) is local


@pytest.fixture
def remote(monkeypatch):
    connections = MagicMock()
    connections.get_server_transport_host = AsyncMock(return_value=None)
    queue = asyncio.Queue()
    monkeypatch.setattr(routing, "ConnectionManager", lambda: connections)
    monkeypatch.setattr(routing, "get_queue", lambda _: queue)
    return connections, queue


async def test_stanza_goes_through_the_negotiated_stream(remote):
    connections, queue = remote
    transport = open_transport()
    connections.get_server_transport_host.return_value = transport

    await routing.route_remote(
        ET.fromstring(
            f"<message xmlns='jabber:client' to='bob@{REMOTE}/r' from='a@{HOST}/r'>"
            "<body>hi</body><x xmlns='jabber:x:data'/></message>"
        )
    )

    connections.get_server_transport_host.assert_awaited_once_with(REMOTE)
    sent = ET.fromstring(transport.write.call_args.args[0])
    assert [e.tag for e in sent.iter()] == [
        "{jabber:server}message",
        "{jabber:server}body",
        "{jabber:x:data}x",
    ]
    assert queue.empty()


async def test_stanza_waits_for_the_connection(remote):
    _, queue = remote
    await routing.route_remote(f"<presence to='{REMOTE}' type='probe'/>".encode())

    pending = queue.get_nowait()
    assert pending.external_host == REMOTE
    assert pending.jid is None
    assert ET.fromstring(pending.payload).tag == "{jabber:server}presence"
