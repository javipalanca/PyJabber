"""Presence broadcast between local contacts (RFC 6121 §4).

The roster and the connections are faked; the pending presences go to a real
in-memory database.
"""

import xml.etree.ElementTree as ET
from unittest.mock import MagicMock

import pytest

from pyjabber import AppConfig
from pyjabber.db.database import DB
from pyjabber.features.presence.Enums import PresenceType
from pyjabber.features.presence.PresenceFeature import Presence
from pyjabber.network.ConnectionManager import Client, ConnectionManager
from pyjabber.stream.JID import JID

A1 = JID("a@localhost/r1")
B1 = JID("b@localhost/r1")
B2 = JID("b@localhost/r2")
C1 = JID("c@localhost/r1")


def app_config():
    return AppConfig.AppConfig(
        host="localhost",
        domains=["localhost"],
        ssl_context=MagicMock(),
        ssl_context_s2s=MagicMock(),
        connection_timeout=60,
        server_port=5269,
        family=MagicMock(),
        config_path="",
        cert_path="",
        root_path="",
        database_path="",
        database_in_memory=True,
        database_purge=False,
        database_debug=False,
        message_persistence=False,
        semaphore=MagicMock(),
        process_pool_exe=MagicMock(),
        verbose=False,
        plugins=[],
        items={},
    )


class FakeRoster:
    def __init__(self, rosters):
        self.rosters = rosters  # bare jid -> {contact bare jid: subscription}

    async def roster_by_jid(self, jid):
        return [
            f"<item xmlns='jabber:iq:roster' jid='{contact}' subscription='{sub}'/>"
            for contact, sub in self.rosters.get(jid.bare(), {}).items()
        ]


class FakeConnections:
    def __init__(self, clients):
        self.clients = clients

    async def get_transport(self, jid):
        if jid.resource:
            return next((c for c in self.clients if c.jid == jid), None)
        return [c for c in self.clients if c.jid.bare() == jid.bare()]

    async def get_transport_online(self, jid):
        return [
            c
            for c in await self.get_transport(JID(jid.bare()))
            if c.online and (not jid.resource or c.jid == jid)
        ]

    async def online(self, jid):
        pass

    async def offline(self, jid):
        pass


def client(jid, online=True):
    return Client(jid, MagicMock(), online)


def sent(c):
    """The <presence/> stanzas written to a client, as (from, type) pairs."""
    stanzas = [ET.fromstring(call.args[0]) for call in c.transport.write.call_args_list]
    return [
        (p.attrib["from"], p.attrib.get("type", "available"))
        for p in stanzas
        if p.tag == "presence"
    ]


def presence(xml=""):
    return ET.fromstring(f"<presence xmlns='jabber:client'>{xml}</presence>")


@pytest.fixture
async def setup(monkeypatch):
    monkeypatch.setattr(AppConfig, "app_config", app_config())
    await DB.setup_database()
    service = Presence()
    cls = type(service)
    monkeypatch.setattr(cls, "_online_status", {})
    monkeypatch.setattr(cls, "_pending", {})

    def build(rosters, clients):
        monkeypatch.setattr(service, "_roster", FakeRoster(rosters))
        monkeypatch.setattr(service, "_connections", FakeConnections(clients))
        return service

    yield build
    await DB.close_engine_async()


async def test_available_presence_goes_to_subscribed_contacts_only(setup):
    a, b1, b2, c = client(A1), client(B1), client(B2), client(C1)
    service = setup(
        # b is subscribed to a ("from" in a's roster), c is not ("to")
        {"a@localhost": {"b@localhost": "from", "c@localhost": "to"}},
        [a, b1, b2, c],
    )
    await service.feed(A1, presence("<show>chat</show><priority>1</priority>"))
    assert sent(b1) == sent(b2) == [(str(A1), "available")]
    assert sent(c) == []
    stanza = ET.fromstring(b1.transport.write.call_args.args[0])
    assert stanza.findtext("show") == "chat" and stanza.findtext("priority") == "1"


async def test_initial_presence_receives_the_available_contacts(setup):
    a, b1 = client(A1), client(B1)
    service = setup(
        {
            "a@localhost": {"b@localhost": "both", "c@localhost": "to"},
            "b@localhost": {"a@localhost": "both"},
        },
        [a, b1],
    )
    await service.feed(B1, presence())
    a.transport.write.reset_mock()

    await service.feed(A1, presence())
    # c is offline: only b's presence is sent to the new resource
    assert sent(a) == [(str(B1), "available")]

    # a later change of a's presence is not an initial presence
    a.transport.write.reset_mock()
    await service.feed(A1, presence("<show>away</show>"))
    assert sent(a) == []


async def test_unavailable_presence_is_broadcast(setup):
    a, b1 = client(A1), client(B1)
    service = setup({"a@localhost": {"b@localhost": "both"}}, [a, b1])
    await service.feed(A1, presence())
    await service.feed(
        A1, ET.fromstring("<presence xmlns='jabber:client' type='unavailable'/>")
    )
    assert sent(b1) == [(str(A1), "available"), (str(A1), "unavailable")]
    assert (await service._get_present_online(A1))[
        "presence_type"
    ] == PresenceType.UNAVAILABLE


async def test_lost_connection_of_an_available_resource_is_broadcast(setup):
    a, b1 = client(A1), client(B1)
    service = setup({"a@localhost": {"b@localhost": "from"}}, [a, b1])
    await service.feed(A1, presence())
    await service._handle_lost_connection(A1, None)
    assert sent(b1) == [(str(A1), "available"), (str(A1), "unavailable")]
    assert await service._get_present_online(A1) is None

    # nothing more to say if the resource was gone or already unavailable
    await service._handle_lost_connection(A1, None)
    assert len(sent(b1)) == 2


async def test_lost_connection_before_binding_preserves_other_resources(setup):
    a, b1 = client(A1), client(B1)
    service = setup({"a@localhost": {"b@localhost": "from"}}, [a, b1])
    await service.feed(A1, presence())

    # A second connection authenticated as a, but disconnected before binding.
    await service._handle_lost_connection(JID(A1.bare()), None)

    assert (await service._get_present_online(A1))["presence_type"] == PresenceType.AVAILABLE
    assert sent(b1) == [(str(A1), "available")]


async def test_subscription_request_to_an_offline_user_is_delivered_later(setup):
    a, b1 = client(A1), client(B1, online=False)
    service = setup({}, [a, b1])
    request = b"<presence from='a@localhost' to='b@localhost' type='subscribe'/>"
    await service._store_pending_presence(JID("b@localhost"), request)

    # a restart reloads it from the database
    service._pending.clear()
    await service._load_pending_presence()
    assert await service._get_pending_list(B1) == [request.decode()]

    await service.feed(B1, presence())
    assert sent(b1) == [("a@localhost", "subscribe")]
    assert await service._get_pending_list(B1) == []
    service._pending.clear()
    await service._load_pending_presence()
    assert service._pending == {}


def test_presence_stanza_for_a_missing_presence_is_unavailable():
    stanza = ET.fromstring(Presence()._presence_stanza(A1, B1, None))
    assert stanza.attrib == {"from": str(A1), "to": str(B1), "type": "unavailable"}


async def test_jid_of_a_closed_connection_is_still_known_once(monkeypatch):
    monkeypatch.setattr(ConnectionManager, "_peerList", {})
    monkeypatch.setattr(ConnectionManager, "_orphan_jids", {})
    cm = ConnectionManager()
    peer = ("127.0.0.1", 1)
    await cm.connection(peer, MagicMock())
    await cm.set_jid(peer, A1)
    await cm.close(peer)
    assert await cm.get_jid(peer) == A1
    assert await cm.get_jid(peer) is None


# --- subscriptions (RFC 6121 §3), with the real roster ------------------------------


@pytest.fixture
async def subs(setup, monkeypatch):
    from pyjabber.plugins.roster.Roster import Roster

    monkeypatch.setattr(Roster, "_roster_in_memory", {})
    a, b = client(A1), client(B1)
    service = setup({}, [a, b])
    roster = Roster()
    await roster.start()
    monkeypatch.setattr(service, "_roster", roster)
    return service, roster, a, b


def sub(type_, to, id_="s1"):
    return ET.fromstring(
        f"<presence xmlns='jabber:client' type='{type_}' to='{to}' id='{id_}'/>"
    )


async def item(roster, owner, contact):
    found = await roster.search_contact(JID(owner), contact)
    return found and {k: v for k, v in found[1].attrib.items() if k != "jid"}


async def test_subscription_request_and_approval(subs):
    service, roster, a, b = subs
    await service.feed(B1, presence())

    await service.feed(A1, sub("subscribe", "b@localhost"))
    assert ("a@localhost", "subscribe") in sent(b)
    assert await item(roster, "a@localhost", "b@localhost") == {
        "subscription": "none",
        "ask": "subscribe",
    }

    a.transport.write.reset_mock()
    await service.feed(B1, sub("subscribed", "a@localhost"))
    assert await item(roster, "a@localhost", "b@localhost") == {"subscription": "to"}
    assert await item(roster, "b@localhost", "a@localhost") == {"subscription": "from"}
    # approval followed by the presence of b
    assert sent(a) == [("b@localhost", "subscribed"), (str(B1), "available")]

    # asking again once subscribed: answered directly
    response = await service.feed(A1, sub("subscribe", "b@localhost"))
    assert ET.fromstring(response).attrib["type"] == "subscribed"


async def test_denied_request_clears_the_pending_state(subs):
    service, roster, a, b = subs
    await service.feed(A1, sub("subscribe", "b@localhost"))
    await service.feed(B1, sub("unsubscribed", "a@localhost"))

    assert await item(roster, "a@localhost", "b@localhost") == {"subscription": "none"}
    assert ("b@localhost", "unsubscribed") in sent(a)


async def test_unsubscribe(subs):
    service, roster, a, b = subs
    await service.feed(A1, sub("subscribe", "b@localhost"))
    await service.feed(B1, sub("subscribed", "a@localhost"))
    b.transport.write.reset_mock()

    await service.feed(A1, sub("unsubscribe", "b@localhost"))

    assert await item(roster, "a@localhost", "b@localhost") == {"subscription": "none"}
    assert await item(roster, "b@localhost", "a@localhost") == {"subscription": "none"}
    assert sent(b) == [("a@localhost", "unsubscribe")]


async def test_subscription_request_to_an_offline_contact(subs):
    service, roster, a, b = subs
    service._connections.clients.remove(b)
    await service.feed(A1, sub("subscribe", "b@localhost"))
    assert await service._get_pending_list(B1) != []

    service._connections.clients.append(b)
    await service.feed(B1, presence())
    assert ("a@localhost", "subscribe") in sent(b)
    assert await service._get_pending_list(B1) == []
