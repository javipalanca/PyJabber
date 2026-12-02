"""Queue workers: messages kept for offline users and S2S connections."""

import asyncio
import socket
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pyjabber.network.ConnectionManager import Client
from pyjabber.queues.FailedRemoteConnection import FailedRemoteConnectionWrapper
from pyjabber.queues.NewConnection import NewConnectionWrapper
from pyjabber.queues.PendingMessage import PendingMessageWrapper
from pyjabber.queues.workers import MessageQueueWorker, ServerConnectionWorker
from pyjabber.stream.JID import JID

USER = JID("user@localhost/r1")
STANZAS = "urn:ietf:params:xml:ns:xmpp-stanzas"


class FakeConnections:
    def __init__(self):
        self.clients = []
        self.servers = {}

    async def get_transport_online(self, jid):
        return [
            c
            for c in self.clients
            if c.online
            and c.jid.bare() == jid.bare()
            and (not jid.resource or c.jid == jid)
        ]

    async def get_transport(self, jid):
        return [c for c in self.clients if c.jid.bare() == jid.bare()]

    async def get_server_transport_host(self, host):
        return self.servers.get(host)


@pytest.fixture
async def worker(monkeypatch):
    queues = {name: asyncio.Queue() for name in ("con", "msg", "s2s")}
    names = dict(
        zip(
            (
                MessageQueueWorker.QueueName.CONNECTIONS,
                MessageQueueWorker.QueueName.MESSAGES,
                MessageQueueWorker.QueueName.SERVERS,
            ),
            queues.values(),
        )
    )
    connections = FakeConnections()
    monkeypatch.setattr(MessageQueueWorker, "get_queue", names.get)
    monkeypatch.setattr(MessageQueueWorker, "ConnectionManager", lambda: connections)
    task = asyncio.create_task(MessageQueueWorker.queue_worker())

    async def put(queue, item):
        await queues[queue].put(item)
        for _ in range(5):  # let the worker process it
            await asyncio.sleep(0)

    yield put, connections, queues
    task.cancel()
    await task


def writes(client):
    return [call.args[0] for call in client.transport.write.call_args_list]


async def test_messages_kept_for_an_offline_user_are_delivered_in_order(worker):
    put, connections, _ = worker
    for i in range(3):
        await put("msg", PendingMessageWrapper(JID("user@localhost"), b"m%d" % i))
    await put("msg", PendingMessageWrapper(USER, b"to-r1"))

    client = Client(USER, MagicMock(), True)
    connections.clients.append(client)
    await put("con", NewConnectionWrapper(USER))
    assert writes(client) == [b"to-r1", b"m0", b"m1", b"m2"]

    # delivered once
    await put("con", NewConnectionWrapper(USER))
    assert len(writes(client)) == 4


async def test_messages_are_kept_until_the_resource_is_online(worker):
    put, connections, _ = worker
    await put("msg", PendingMessageWrapper(JID("user@localhost"), b"m0"))

    # bound but no initial presence yet: they used to be dropped here
    client = Client(USER, MagicMock(), False)
    connections.clients.append(client)
    await put("con", NewConnectionWrapper(USER))
    assert writes(client) == []

    connections.clients[0] = client = client._replace(online=True)
    await put("con", NewConnectionWrapper(USER))
    assert writes(client) == [b"m0"]


async def test_messages_for_a_remote_server_wait_for_the_connection(worker):
    put, connections, queues = worker
    remote = JID("friend@remote.org")
    await put("msg", PendingMessageWrapper(remote, b"m0", external_host="remote.org"))
    await put("msg", PendingMessageWrapper(remote, b"m1", external_host="remote.org"))
    assert queues["s2s"].get_nowait() == "remote.org"  # one connection request
    assert queues["s2s"].empty()

    transport = MagicMock()
    connections.servers["remote.org"] = transport
    await put("con", NewConnectionWrapper("remote.org", client=False))
    assert [c.args[0] for c in transport.write.call_args_list] == [b"m0", b"m1"]


async def test_failed_remote_connection_bounces_the_messages(worker):
    put, connections, _ = worker
    sender = Client(USER, MagicMock(), True)
    connections.clients.append(sender)
    remote = JID("friend@remote.org")
    # as queued by StanzaHandler: already in the jabber:server namespace
    stanza = (
        b"<message xmlns='jabber:server' id='m1' from='user@localhost/r1' "
        b"to='friend@remote.org'><body>hi</body>"
        b"<x xmlns='jabber:x:data'/></message>"
    )
    await put("msg", PendingMessageWrapper(remote, stanza, external_host="remote.org"))
    await put(
        "con", FailedRemoteConnectionWrapper("remote.org", "remote-server-not-found")
    )
    await put(
        "con", FailedRemoteConnectionWrapper("unknown.org", "service-unavailable")
    )

    (bounce,) = [ET.fromstring(w) for w in writes(sender)]
    assert bounce.tag == "{jabber:client}message"
    assert bounce.attrib == {
        "id": "m1",
        "from": "friend@remote.org",
        "to": "user@localhost/r1",
        "type": "error",
    }
    assert bounce.find("{jabber:x:data}x") is not None
    error = bounce.find("{jabber:client}error")
    assert error.attrib["type"] == "cancel"
    assert error.find(f"{{{STANZAS}}}remote-server-not-found") is not None


async def test_server_connection_worker_survives_a_failed_connection(monkeypatch):
    servers, connections = asyncio.Queue(), asyncio.Queue()
    monkeypatch.setattr(
        ServerConnectionWorker,
        "get_queue",
        {
            ServerConnectionWorker.QueueName.SERVERS: servers,
            ServerConnectionWorker.QueueName.CONNECTIONS: connections,
        }.get,
    )
    manager = MagicMock()
    manager.has_server_connection = AsyncMock(return_value=False)
    monkeypatch.setattr(ServerConnectionWorker, "ConnectionManager", lambda: manager)
    config = MagicMock()
    config.s2s_routes = {"c.org": ("10.0.0.3", 5270)}
    monkeypatch.setattr(ServerConnectionWorker.AppConfig, "app_config", config)
    loop = asyncio.get_running_loop()
    create = AsyncMock(side_effect=[socket.gaierror(), ConnectionRefusedError(), None])

    with patch.object(loop, "create_connection", create):
        task = asyncio.create_task(ServerConnectionWorker.server_connection_worker())
        for host in ("a.org", "b.org", "c.org"):
            await servers.put(host)
        for _ in range(10):
            await asyncio.sleep(0)
        task.cancel()
        await task

    assert create.await_count == 3
    # remote servers on their own name, at the standard port, unless routed
    targets = [(c.kwargs["host"], c.kwargs["port"]) for c in create.await_args_list]
    assert targets == [("a.org", 5269), ("b.org", 5269), ("10.0.0.3", 5270)]
    failures = [connections.get_nowait() for _ in range(connections.qsize())]
    assert [(f.value, f.reason) for f in failures] == [
        ("a.org", "remote-server-not-found"),
        ("b.org", "service-unavailable"),
    ]


async def test_stanza_for_a_server_negotiated_meanwhile_is_sent(worker):
    put, connections, queues = worker
    transport = MagicMock()
    connections.servers["remote.org"] = transport
    await put("msg", PendingMessageWrapper(None, b"m0", external_host="remote.org"))
    transport.write.assert_called_once_with(b"m0")
    assert queues["s2s"].empty()


async def test_only_messages_and_iq_requests_are_bounced(worker):
    put, connections, _ = worker
    sender = Client(USER, MagicMock(), True)
    connections.clients.append(sender)
    for stanza in (
        b"<iq xmlns='jabber:server' type='get' id='i1' from='user@localhost/r1' "
        b"to='remote.org'><ping xmlns='urn:xmpp:ping'/></iq>",
        b"<iq xmlns='jabber:server' type='result' id='i2' from='user@localhost/r1' "
        b"to='friend@remote.org/r'/>",
        b"<presence xmlns='jabber:server' from='user@localhost/r1' "
        b"to='friend@remote.org'/>",
        b"<message xmlns='jabber:server' type='error' from='user@localhost/r1' "
        b"to='friend@remote.org'/>",
        b"<message xmlns='jabber:server' from='localhost' to='friend@remote.org'/>",
    ):
        await put(
            "msg", PendingMessageWrapper(None, stanza, external_host="remote.org")
        )
    await put("con", FailedRemoteConnectionWrapper("remote.org", "service-unavailable"))

    (bounce,) = [ET.fromstring(w) for w in writes(sender)]
    assert bounce.tag == "{jabber:client}iq"
    assert bounce.attrib == {
        "type": "error",
        "id": "i1",
        "from": "remote.org",
        "to": "user@localhost/r1",
    }
    error = bounce.find("{jabber:client}error")
    assert error.attrib["type"] == "wait"
    assert error.find(f"{{{STANZAS}}}service-unavailable") is not None
