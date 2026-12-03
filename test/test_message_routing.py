"""Routing of <message/> stanzas to local users (RFC 6121 §8.5)."""

import asyncio
import xml.etree.ElementTree as ET
from unittest.mock import MagicMock

import pytest

from pyjabber.features.presence.Enums import PresenceType
from pyjabber.features.presence.PresenceMixin import PresenceMixin
from pyjabber.network.ConnectionManager import Client, ConnectionManager
from pyjabber.stream.handlers.StanzaHandler import StanzaHandler
from pyjabber.stream.JID import JID
from pyjabber.stream.server.incoming.StanzaServerIncomingHandler import (
    StanzaServerIncomingHandler,
)


def presence(priority=0, show=None, available=True):
    return {
        "presence_type": PresenceType.AVAILABLE
        if available
        else PresenceType.UNAVAILABLE,
        "show": show,
        "status": None,
        "priority": priority,
    }


class FakePresence(PresenceMixin):
    def __init__(self, online):
        self._online_status = online


# --- which resources get a message sent to a bare JID ------------------------------------


def test_highest_priority_resource_gets_the_message():
    p = FakePresence({"a@localhost": {"r1": presence(1), "r2": presence(5)}})
    assert p._message_resources(JID("a@localhost")) == ["r2"]


def test_resources_sharing_the_highest_priority_all_get_it():
    p = FakePresence(
        {"a@localhost": {"r1": presence(3), "r2": presence(3), "r3": presence(1)}}
    )
    assert sorted(p._message_resources(JID("a@localhost"))) == ["r1", "r2"]


def test_negative_priority_and_unavailable_resources_are_skipped():
    p = FakePresence(
        {
            "a@localhost": {
                "neg": presence(-1),
                "off": presence(10, available=False),
                "ok": presence(0),
            }
        }
    )
    assert p._message_resources(JID("a@localhost")) == ["ok"]
    assert p._message_resources(JID("nobody@localhost")) == []


def test_missing_priority_counts_as_zero():
    p = FakePresence({"a@localhost": {"r1": presence(None), "r2": presence(-5)}})
    assert p._message_resources(JID("a@localhost")) == ["r1"]


def test_most_priority_accepts_show_text_and_missing_priority():
    # <show> is stored as its text ("chat", "away"...) and the priority may be None:
    # this used to raise KeyError / TypeError while routing messages.
    p = FakePresence(
        {
            "a@localhost": {
                "r1": presence(None, show="away"),
                "r2": presence(0, show="chat"),
                "r3": presence(0, show="bogus"),
            }
        }
    )
    resource, _ = p._most_priority(JID("a@localhost"))
    assert resource == "r2"
    assert FakePresence({"a@localhost": {}})._most_priority(JID("a@localhost")) is None


# --- delivery -------------------------------------------------------------------------


class FakeConnections:
    def __init__(self, clients):
        self._clients = clients

    async def get_transport_online(self, jid):
        return [
            c
            for c in self._clients
            if c.online
            and c.jid.bare() == jid.bare()
            and (not jid.resource or c.jid.resource == jid.resource)
        ]


def handler(clients, resources, persistence=True):
    h = StanzaHandler.__new__(StanzaHandler)
    h._connections = FakeConnections(clients)
    h._presenceManager = MagicMock()
    h._presenceManager._message_resources.return_value = resources
    h._message_persistence = persistence
    h._message_queue = asyncio.Queue()
    return h


def client(jid, online=True):
    return Client(JID(jid), MagicMock(), online)


def message(to):
    return ET.fromstring(f"<message to='{to}'><body>hi</body></message>")


async def test_bare_jid_message_goes_to_the_selected_resources():
    r1, r2, other = client("a@localhost/r1"), client("a@localhost/r2"), client(
        "a@localhost/r3"
    )
    h = handler([r1, r2, other], resources=["r1", "r2"])
    await h.deliver_local_message(JID("a@localhost"), message("a@localhost"))
    r1.transport.write.assert_called_once()
    r2.transport.write.assert_called_once()
    other.transport.write.assert_not_called()
    assert h._message_queue.empty()


async def test_full_jid_message_goes_to_that_resource_only():
    r1, r2 = client("a@localhost/r1"), client("a@localhost/r2")
    h = handler([r1, r2], resources=["r1", "r2"])
    await h.deliver_local_message(JID("a@localhost/r2"), message("a@localhost/r2"))
    r1.transport.write.assert_not_called()
    r2.transport.write.assert_called_once()


@pytest.mark.parametrize("to", ["a@localhost", "a@localhost/r9"])
async def test_message_is_kept_when_nobody_is_online(to):
    h = handler([client("a@localhost/r1", online=False)], resources=[])
    await h.deliver_local_message(JID(to), message(to))
    pending = h._message_queue.get_nowait()
    assert str(pending.jid) == to


async def test_message_is_dropped_without_persistence():
    h = handler([], resources=[], persistence=False)
    await h.deliver_local_message(JID("a@localhost"), message("a@localhost"))
    assert h._message_queue.empty()


async def test_message_from_a_remote_server_is_delivered_as_jabber_client():
    h = StanzaServerIncomingHandler.__new__(StanzaServerIncomingHandler)
    delivered = []

    async def deliver(jid, element):
        delivered.append((str(jid), element.tag, element[0].tag))

    h.deliver_local_message = deliver
    element = ET.fromstring(
        "<message xmlns='jabber:server' to='a@localhost'><body>hi</body></message>"
    )
    await h.handle_msg(element)
    assert delivered == [
        ("a@localhost", "{jabber:client}message", "{jabber:client}body")
    ]


# --- connection lookup by bare JID ------------------------------------------------------


async def test_bare_jid_lookup_does_not_match_other_users_with_the_same_prefix(
    monkeypatch,
):
    a = client("a@localhost/r1")
    a2 = client("a@localhost2/r1")  # used to match "a@localhost/*" as a prefix
    ab = client("ab@localhost/r1")
    dots = client("a@localhostXcom/r1")
    monkeypatch.setattr(
        ConnectionManager,
        "_peerList",
        {("p", 1): a, ("p", 2): a2, ("p", 3): ab, ("p", 4): dots},
    )
    cm = ConnectionManager()
    assert await cm.get_transport_online(JID("a@localhost")) == [a]
    assert await cm.get_transport(JID("a@localhost")) == [a]
