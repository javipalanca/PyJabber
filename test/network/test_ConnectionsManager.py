"""Registry of client and server connections."""

from unittest.mock import MagicMock

import pytest

from pyjabber.network.ConnectionManager import Client, ConnectionManager, Server
from pyjabber.stream.JID import JID

PEER = ("127.0.0.1", 12345)
PEER2 = ("127.0.0.1", 12346)
PEER3 = ("127.0.0.1", 12347)


@pytest.fixture
def cm(monkeypatch):
    # class-level state: isolate every test
    for name in (
        "_peerList",
        "_remoteList",
        "_remoteIncomingList",
        "_orphan_jids",
        "_orphan_hosts",
    ):
        monkeypatch.setattr(ConnectionManager, name, {})
    return ConnectionManager()


async def test_connection_and_close(cm):
    transport = MagicMock()
    await cm.connection(PEER, transport)
    assert cm._peerList[PEER] == Client(None, transport, False)
    await cm.connection(PEER, MagicMock())  # already registered: kept
    assert cm._peerList[PEER].transport is transport

    await cm.close(PEER)
    assert PEER not in cm._peerList
    transport.write.assert_called_once_with(b"</stream:stream>")
    transport.close.assert_called_once()

    await cm.close(PEER)  # unknown peer: only logged


async def test_jid_lifecycle(cm):
    jid = JID("demo@localhost/res")
    await cm.connection(PEER, MagicMock())
    await cm.set_jid(PEER, jid)
    assert await cm.get_jid(PEER) == jid

    new_transport = MagicMock()
    await cm.update_transport_peer(new_transport, PEER)
    assert cm._peerList[PEER].transport is new_transport
    await cm.update_resource(PEER, "other")
    assert str(await cm.get_jid(PEER)) == "demo@localhost/other"

    with pytest.raises(KeyError):
        await cm.set_jid(PEER2, jid)
    with pytest.raises(KeyError):
        await cm.update_transport_peer(new_transport, PEER2)


async def test_online_and_offline(cm):
    r1, r2 = JID("demo@localhost/r1"), JID("demo@localhost/r2")
    cm._peerList.update(
        {PEER: Client(r1, MagicMock(), False), PEER2: Client(r2, MagicMock(), False)}
    )
    await cm.online(r1)
    assert [c.jid for c in await cm.get_transport_online(JID("demo@localhost"))] == [r1]
    await cm.online(r2)
    await cm.offline(r1)
    assert [c.jid for c in await cm.get_transport_online(JID("demo@localhost"))] == [r2]
    assert await cm.get_transport_online(r1) == []

    with pytest.raises(ValueError):
        await cm.online(JID("demo@localhost"))
    with pytest.raises(ValueError):
        await cm.offline(JID("demo@localhost"))


async def test_get_transport(cm):
    r1, r2 = JID("demo@localhost/r1"), JID("demo@localhost/r2")
    c1, c2 = Client(r1, MagicMock(), True), Client(r2, MagicMock(), False)
    cm._peerList.update({PEER: c1, PEER2: c2, PEER3: Client(None, MagicMock(), False)})

    assert await cm.get_transport(r2) == c2  # full JID: that client
    assert await cm.get_transport(JID("demo@localhost/r9")) is None
    assert await cm.get_transport(JID("demo@localhost")) == [c1, c2]  # bare: all


async def test_update_transport_jid(cm):
    jid = JID("demo@localhost/r1")
    cm._peerList[PEER] = Client(jid, MagicMock(), True)
    new_transport = MagicMock()
    await cm.update_transport_jid(new_transport, jid)
    assert cm._peerList[PEER].transport is new_transport

    with pytest.raises(ValueError):
        await cm.update_transport_jid(new_transport, JID("demo@localhost"))
    with pytest.raises(KeyError):
        await cm.update_transport_jid(new_transport, JID("other@localhost/r1"))


async def test_jid_of_a_closed_connection_is_known_once(cm):
    jid = JID("demo@localhost/r1")
    await cm.connection(PEER, MagicMock())
    await cm.set_jid(PEER, jid)
    await cm.close(PEER)
    assert await cm.get_jid(PEER) == jid
    assert await cm.get_jid(PEER) is None


def open_transport():
    transport = MagicMock()
    transport.is_closing.return_value = False
    return transport


async def test_outgoing_server_connections(cm):
    transport = open_transport()
    await cm.connection_server(PEER, transport, "remote.org")
    assert cm._remoteList[PEER] == Server("remote.org", transport)
    # Stanzas only go through a negotiated stream
    assert await cm.has_server_connection("remote.org")
    assert await cm.get_server_transport_host("remote.org") is None
    await cm.set_server_ready(PEER)
    assert await cm.get_server_transport_host("remote.org") is transport
    assert await cm.get_server_transport_peer(PEER) is transport
    assert await cm.get_server_host(PEER) == "remote.org"
    assert await cm.get_server_transport_peer(PEER2) is None
    assert await cm.get_server_host(PEER2) is None

    await cm.update_host(PEER, "other.org")
    await cm.update_host(PEER2, "other.org")  # unknown peer: only logged
    assert await cm.get_host(PEER) == "other.org"

    new_transport = open_transport()
    await cm.update_transport_server(new_transport, PEER)
    assert cm._remoteList[PEER].transport is new_transport

    closed = await cm.close_server(PEER)
    assert closed.ready
    new_transport.write.assert_called_once_with(b"</stream:stream>")
    new_transport.close.assert_called_once()
    assert not await cm.has_server_connection("other.org")
    assert await cm.get_host(PEER) == "other.org"  # kept for the presence clean-up
    assert await cm.get_host(PEER) is None
    assert await cm.close_server(PEER) is None  # already closed: nothing to do


async def test_closing_an_already_closed_transport_writes_nothing(cm):
    transport = MagicMock()
    transport.is_closing.return_value = True
    await cm.connection_server(PEER, transport, "remote.org")
    assert not (await cm.close_server(PEER)).ready
    transport.write.assert_not_called()


async def test_incoming_server_connections(cm):
    transport = open_transport()
    transport.get_extra_info.return_value = "ssl-object"
    await cm.connection_server_incoming(PEER, transport, "remote.org")

    assert await cm.get_host(PEER) == "remote.org"
    assert await cm.get_connection_ssl_certificate(PEER) == "ssl-object"
    transport.get_extra_info.assert_called_with("ssl_object")
    assert await cm.get_connection_ssl_certificate(PEER2) is None

    await cm.close_server_incoming(PEER)
    transport.write.assert_called_once_with(b"</stream:stream>")
    transport.close.assert_called_once()
    assert await cm.get_host(PEER) == "remote.org"

    await cm.close_server_incoming(PEER)  # unknown peer: only logged


async def test_incoming_server_authentication(cm):
    plain, tls = open_transport(), open_transport()
    tls.get_extra_info.return_value = "ssl-object"
    await cm.connection_server_incoming(PEER, plain)
    assert await cm.get_server_incoming_host(PEER) is None

    # STARTTLS: SASL EXTERNAL reads the certificate from the new transport
    await cm.update_transport_server_incoming(tls, PEER)
    assert await cm.get_connection_ssl_certificate(PEER) == "ssl-object"

    await cm.set_host_server_incoming(PEER, "remote.org")
    assert await cm.get_server_incoming_host(PEER) == "remote.org"

    with pytest.raises(KeyError):
        await cm.set_host_server_incoming(PEER2, "remote.org")
    with pytest.raises(KeyError):
        await cm.set_server_ready(PEER2)


async def test_set_host(cm):
    await cm.connection_server(PEER)
    await cm.set_host(PEER, "remote.org")
    assert await cm.get_server_host(PEER) == "remote.org"
    await cm.set_host_server(PEER, "other.org")
    assert await cm.get_server_host(PEER) == "other.org"
    with pytest.raises(KeyError):
        await cm.set_host(PEER2, "remote.org")
    with pytest.raises(KeyError):
        await cm.set_host_server(PEER2, "remote.org")
