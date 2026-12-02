"""Presence between local users and contacts of remote servers (RFC 6121, S2S)."""

import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, MagicMock

import pytest

from pyjabber.features.presence.Enums import PresenceType
from pyjabber.features.presence.PresenceFeature import Presence
from pyjabber.network.ConnectionManager import Client
from pyjabber.stream.JID import JID
from test.s2s.conftest import HOST, REMOTE

ALICE = JID(f"alice@{HOST}/r1")
BOB = f"bob@{REMOTE}"
BOB1 = f"bob@{REMOTE}/r1"
ROUTING_MODULES = (
    "pyjabber.features.presence.PresenceFeature",
    "pyjabber.features.presence.PresenceMixin",
    "pyjabber.features.presence.PresenceRemoteMixin",
)


class FakeRoster:
    """Rosters as {owner bare jid: {contact: {attribute: value}}}."""

    def __init__(self, rosters):
        self.rosters = rosters
        self.pushes = []

    def _item(self, contact, attrib):
        return ET.Element("{jabber:iq:roster}item", attrib={"jid": contact, **attrib})

    async def roster_by_jid(self, jid):
        return [
            ET.tostring(self._item(contact, attrib))
            for contact, attrib in self.rosters.get(jid.bare(), {}).items()
        ]

    async def search_contact(self, jid, to):
        attrib = self.rosters.get(jid.bare(), {}).get(to)
        return None if attrib is None else (to, self._item(to, attrib))

    async def search_and_create_contact(self, jid, to):
        found = await self.search_contact(jid, to)
        if found is None:
            self.rosters.setdefault(jid.bare(), {})[to] = {"subscription": "none"}
            found = await self.search_contact(jid, to)
        return found

    async def update_contact(self, jid, contact_id, item):
        attrib = dict(item.attrib)
        attrib.pop("jid")
        self.rosters[jid.bare()][contact_id] = attrib

    async def _roster_push(self, jid, item):
        self.pushes.append((jid.bare(), dict(item.attrib)))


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
            for c in self.clients
            if c.online
            and c.jid.bare() == jid.bare()
            and (not jid.resource or c.jid == jid)
        ]

    async def online(self, jid):
        pass

    async def offline(self, jid):
        pass


def received(client):
    return [ET.fromstring(c.args[0]) for c in client.transport.write.call_args_list]


@pytest.fixture
def setup(config, monkeypatch):
    service = Presence()
    cls = type(service)
    monkeypatch.setattr(cls, "_online_status", {})
    monkeypatch.setattr(cls, "_pending", {})
    routed = []

    async def route_remote(element):
        if isinstance(element, bytes):
            element = ET.fromstring(element)
        routed.append(element)

    for module in ROUTING_MODULES:
        monkeypatch.setattr(f"{module}.route_remote", route_remote)
    monkeypatch.setattr(service, "_store_pending_presence", AsyncMock())
    monkeypatch.setattr(service, "_connection_queue", MagicMock(put=AsyncMock()))

    def build(rosters, online=True):
        alice = Client(ALICE, MagicMock(), online)
        monkeypatch.setattr(service, "_roster", FakeRoster(rosters))
        monkeypatch.setattr(service, "_connections", FakeConnections([alice]))
        return service, alice, routed

    return build


def remote(xml):
    return ET.fromstring(f"<presence xmlns='jabber:server' {xml}/>")


def summary(element):
    return (
        element.attrib.get("from"),
        element.attrib.get("to"),
        element.attrib.get("type", "available"),
    )


async def available(service, jid=ALICE):
    await service._update_present_online(
        jid, {"presence_type": PresenceType.AVAILABLE, "priority": 0}
    )


# ----------------------------------------------------------- from remote servers


async def test_available_presence_is_delivered(setup):
    service, alice, _ = setup({})
    await service.feed_remote(remote(f"from='{BOB1}' to='alice@{HOST}'"))
    (presence,) = received(alice)
    assert presence.tag == "{jabber:client}presence"
    assert summary(presence) == (BOB1, f"alice@{HOST}", "available")


async def test_probe_from_a_subscribed_contact(setup):
    service, _, routed = setup({f"alice@{HOST}": {BOB: {"subscription": "from"}}})
    await service.feed_remote(remote(f"from='{BOB}' to='alice@{HOST}' type='probe'"))
    assert [summary(p) for p in routed] == [(f"alice@{HOST}", BOB, "unavailable")]

    routed.clear()
    await available(service)
    await service.feed_remote(remote(f"from='{BOB}' to='alice@{HOST}' type='probe'"))
    assert [summary(p) for p in routed] == [(str(ALICE), BOB, "available")]


async def test_probe_from_a_contact_not_subscribed(setup):
    service, _, routed = setup({f"alice@{HOST}": {BOB: {"subscription": "to"}}})
    await available(service)
    await service.feed_remote(remote(f"from='{BOB}' to='alice@{HOST}' type='probe'"))
    assert [summary(p) for p in routed] == [(f"alice@{HOST}", BOB, "unsubscribed")]


async def test_subscription_request_is_delivered(setup):
    service, alice, routed = setup({})
    await service.feed_remote(
        remote(f"from='{BOB1}' to='alice@{HOST}/r1' type='subscribe' id='s1'")
    )
    (request,) = received(alice)
    assert summary(request) == (BOB, f"alice@{HOST}", "subscribe")
    assert request.attrib["id"] == "s1"
    assert routed == []


async def test_subscription_request_for_an_offline_user_is_kept(setup):
    service, _, _ = setup({}, online=False)
    await service.feed_remote(
        remote(f"from='{BOB}' to='alice@{HOST}' type='subscribe'")
    )
    service._store_pending_presence.assert_awaited_once()


async def test_subscription_request_already_approved(setup):
    service, alice, routed = setup({f"alice@{HOST}": {BOB: {"subscription": "from"}}})
    await service.feed_remote(
        remote(f"from='{BOB}' to='alice@{HOST}' type='subscribe'")
    )
    assert [summary(p) for p in routed] == [(f"alice@{HOST}", BOB, "subscribed")]
    assert received(alice) == []


async def test_approval_of_a_pending_request(setup):
    rosters = {f"alice@{HOST}": {BOB: {"subscription": "none", "ask": "subscribe"}}}
    service, alice, _ = setup(rosters)
    await service.feed_remote(
        remote(f"from='{BOB}' to='alice@{HOST}' type='subscribed'")
    )

    assert rosters[f"alice@{HOST}"][BOB] == {"subscription": "to"}
    assert service._roster.pushes == [
        (f"alice@{HOST}", {"jid": BOB, "subscription": "to"})
    ]
    (approval,) = received(alice)
    assert summary(approval) == (BOB, f"alice@{HOST}", "subscribed")


async def test_approval_without_a_request_is_ignored(setup):
    rosters = {f"alice@{HOST}": {BOB: {"subscription": "none"}}}
    service, alice, _ = setup(rosters)
    await service.feed_remote(
        remote(f"from='{BOB}' to='alice@{HOST}' type='subscribed'")
    )
    assert rosters[f"alice@{HOST}"][BOB] == {"subscription": "none"}
    assert received(alice) == []


async def test_subscription_cancelled_by_the_contact(setup):
    rosters = {f"alice@{HOST}": {BOB: {"subscription": "both"}}}
    service, alice, _ = setup(rosters)
    await service.feed_remote(
        remote(f"from='{BOB}' to='alice@{HOST}' type='unsubscribed'")
    )
    assert rosters[f"alice@{HOST}"][BOB] == {"subscription": "from"}
    assert summary(received(alice)[0])[2] == "unsubscribed"


async def test_contact_unsubscribes_from_the_user(setup):
    rosters = {f"alice@{HOST}": {BOB: {"subscription": "both"}}}
    service, alice, routed = setup(rosters)
    await available(service)
    await service.feed_remote(
        remote(f"from='{BOB}' to='alice@{HOST}' type='unsubscribe'")
    )
    assert rosters[f"alice@{HOST}"][BOB] == {"subscription": "to"}
    assert summary(received(alice)[0])[2] == "unsubscribe"
    # the contact no longer receives alice's presence
    assert [summary(p) for p in routed] == [(str(ALICE), BOB, "unavailable")]


# ------------------------------------------------------------- to remote servers


async def test_subscription_request_to_a_remote_contact(setup):
    rosters = {}
    service, _, routed = setup(rosters)
    await service.feed(
        ALICE, ET.fromstring(f"<presence to='{BOB}' type='subscribe' id='s1'/>")
    )
    assert [summary(p) for p in routed] == [(f"alice@{HOST}", BOB, "subscribe")]
    assert rosters[f"alice@{HOST}"][BOB] == {"subscription": "none", "ask": "subscribe"}
    service._store_pending_presence.assert_not_awaited()


async def test_approval_of_a_remote_request(setup):
    rosters = {}
    service, _, routed = setup(rosters)
    await available(service)
    await service.feed(
        ALICE, ET.fromstring(f"<presence to='{BOB}' type='subscribed'/>")
    )

    assert rosters[f"alice@{HOST}"][BOB] == {"subscription": "from"}
    # RFC 6121 §3.1.5: the approval, then the presence of the available resources
    assert [summary(p) for p in routed] == [
        (f"alice@{HOST}", BOB, "subscribed"),
        (str(ALICE), BOB, "available"),
    ]


async def test_unsubscribe_from_a_remote_contact(setup):
    rosters = {f"alice@{HOST}": {BOB: {"subscription": "both"}}}
    service, _, routed = setup(rosters)
    await service.feed(
        ALICE, ET.fromstring(f"<presence to='{BOB}' type='unsubscribe'/>")
    )
    assert rosters[f"alice@{HOST}"][BOB] == {"subscription": "from"}
    assert [summary(p) for p in routed] == [(f"alice@{HOST}", BOB, "unsubscribe")]


async def test_broadcast_and_probes_include_remote_contacts(setup):
    rosters = {
        f"alice@{HOST}": {
            BOB: {"subscription": "both"},
            f"carol@{REMOTE}": {"subscription": "to"},
        }
    }
    service, _, routed = setup(rosters)
    await service.feed(ALICE, ET.fromstring("<presence><status>hi</status></presence>"))

    assert sorted(summary(p) for p in routed) == sorted(
        [
            (str(ALICE), BOB, "available"),  # broadcast: subscription from/both
            (f"alice@{HOST}", BOB, "probe"),  # probes: subscription to/both
            (f"alice@{HOST}", f"carol@{REMOTE}", "probe"),
        ]
    )


async def test_directed_presence_to_a_remote_entity(setup):
    service, _, routed = setup({})
    await service.feed(ALICE, ET.fromstring(f"<presence to='{BOB1}'/>"))
    assert [summary(p) for p in routed] == [(str(ALICE), BOB1, "available")]
