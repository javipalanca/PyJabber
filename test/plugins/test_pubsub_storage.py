"""PubSub (XEP-0060) against a real in-memory database.

Memory is the source of truth while the server runs and the database must stay in sync
with it, so that a restart (``_update_memory_from_database``) recovers the same state.
"""

import xml.etree.ElementTree as ET
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select

from pyjabber import AppConfig
from pyjabber.db.database import DB
from pyjabber.db.model import Model
from pyjabber.network.ConnectionManager import Client, ConnectionManager
from pyjabber.plugins.xep_0060.xep_0060 import PubSub
from pyjabber.stream.JID import JID

NS = "http://jabber.org/protocol/pubsub"
OWNER_NS = "http://jabber.org/protocol/pubsub#owner"
OWNER = JID("owner@localhost/r1")
READER = JID("reader@localhost/r1")
OTHER = JID("other@localhost/r1")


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
        items={"pubsub.$": {"category": "pubsub", "var": NS}},
    )


@pytest.fixture
async def pubsub(monkeypatch):
    monkeypatch.setattr(AppConfig, "app_config", app_config())
    await DB.setup_database()
    # The service keeps its state in class attributes: isolate every test.
    monkeypatch.setattr(PubSub, "_nodes", [])
    monkeypatch.setattr(PubSub, "_subscribers", [])
    monkeypatch.setattr(PubSub, "_node_items", {})
    monkeypatch.setattr(PubSub, "_pubsub_metadata", {})
    monkeypatch.setattr(ConnectionManager, "_peerList", {})
    service = PubSub()
    await service.start()
    yield service
    await DB.close_engine_async()


def iq(xml, ns=NS):
    return ET.fromstring(
        f"<iq type='set' id='1' to='pubsub.localhost'><pubsub xmlns='{ns}'>{xml}"
        "</pubsub></iq>"
    )


def is_error(response, condition=None):
    root = ET.fromstring(response)
    if root.attrib.get("type") != "error":
        return False
    return condition is None or condition in response.decode()


async def rows(table):
    async with await DB.connection_async() as con:
        return [r._asdict() for r in (await con.execute(select(table))).all()]


async def create(pubsub, node="n", jid=OWNER):
    return await pubsub.feed(jid, iq(f"<create node='{node}'/>"))


async def publish(pubsub, item_id, payload="<entry xmlns='urn:t'>v</entry>", jid=OWNER):
    attrib = f" id='{item_id}'" if item_id else ""
    item = f"<item{attrib}>{payload}</item>"
    return await pubsub.feed(jid, iq(f"<publish node='n'>{item}</publish>"))


async def subscribe(pubsub, jid=READER):
    return await pubsub.feed(jid, iq(f"<subscribe node='n' jid='{jid.bare()}'/>"))


async def test_publish_on_a_new_node_inserts_and_update_replaces(pubsub):
    await create(pubsub)
    assert not is_error(await publish(pubsub, "i1", "<entry xmlns='urn:t'>one</entry>"))
    assert not is_error(await publish(pubsub, "i2"))
    assert not is_error(await publish(pubsub, "i1", "<entry xmlns='urn:t'>ONE</entry>"))

    memory = {i["item_id"]: i["payload"] for i in pubsub._node_items["n"]}
    stored = {r["item_id"]: r["payload"] for r in await rows(Model.PubsubItems)}
    assert memory == stored
    assert set(stored) == {"i1", "i2"} and ">ONE<" in stored["i1"]


async def test_publish_without_id_generates_one(pubsub):
    await create(pubsub)
    response = ET.fromstring(await publish(pubsub, None))
    item = response.find(f".//{{{NS}}}item")
    assert item.attrib["id"] == pubsub._node_items["n"][0]["item_id"]


async def test_payload_without_children_is_accepted(pubsub):
    # An Element without children is falsy: the payload must not be dropped for that.
    await create(pubsub)
    assert not is_error(await publish(pubsub, "i1", "<empty xmlns='urn:t'/>"))
    assert pubsub._node_items["n"][0]["payload"].startswith("<")


async def test_publish_errors(pubsub):
    assert is_error(await publish(pubsub, "i1"), "item-not-found")  # no such node
    await create(pubsub)
    empty_item = await pubsub.feed(
        OWNER, iq("<publish node='n'><item id='x'/></publish>")
    )
    assert is_error(empty_item, "payload-required")
    assert is_error(await publish(pubsub, "i1", jid=OTHER), "forbidden")


async def test_retrieve_items_rules(pubsub):
    await create(pubsub)
    await publish(pubsub, "i1")
    get = iq("<items node='n'/>")
    assert not is_error(await pubsub.feed(OWNER, get))
    assert is_error(await pubsub.feed(READER, get), "forbidden")
    await subscribe(pubsub)
    response = await pubsub.feed(READER, get)
    ids = [i.attrib["id"] for i in ET.fromstring(response).iter(f"{{{NS}}}item")]
    assert ids == ["i1"]


async def test_several_subscribers_and_unsubscribe(pubsub):
    await create(pubsub)
    await subscribe(pubsub, READER)
    await subscribe(pubsub, OTHER)  # a second subscriber used to be rejected
    assert sorted(s["jid"] for s in pubsub._subscribers) == [
        "other@localhost",
        "reader@localhost",
    ]
    # the first subscriber (index 0) can unsubscribe too
    response = await pubsub.feed(
        READER, iq("<unsubscribe node='n' jid='reader@localhost'/>")
    )
    assert not is_error(response)
    assert [s["jid"] for s in pubsub._subscribers] == ["other@localhost"]
    stored = [r["jid"] for r in await rows(Model.PubsubSubscribers)]
    assert stored == ["other@localhost"]


async def test_subscriptions_queries(pubsub):
    await create(pubsub)
    await subscribe(pubsub)
    own = ET.fromstring(await pubsub.feed(READER, iq("<subscriptions/>")))
    assert [s.attrib["node"] for s in own.iter(f"{{{NS}}}subscription")] == ["n"]

    owner_query = iq("<subscriptions node='n'/>", OWNER_NS)
    listed = ET.fromstring(await pubsub.feed(OWNER, owner_query))
    jids = [s.attrib["jid"] for s in listed.iter(f"{{{OWNER_NS}}}subscription")]
    assert jids == ["reader@localhost"]
    assert is_error(await pubsub.feed(READER, owner_query), "forbidden")


async def test_notifications_reach_online_subscribers(pubsub, monkeypatch):
    await create(pubsub)
    await subscribe(pubsub)
    transport = MagicMock()
    monkeypatch.setattr(
        ConnectionManager, "_peerList", {("p", 1): Client(READER, transport, True)}
    )
    await publish(pubsub, "i1")
    await pubsub.feed(OWNER, iq("<retract node='n'><item id='i1'/></retract>"))
    sent = [ET.fromstring(call.args[0]) for call in transport.write.call_args_list]
    kinds = [
        child.tag
        for msg in sent
        for child in msg.iter()
        if child.tag.endswith("}item") or child.tag.endswith("}retract")
    ]
    assert kinds == [
        "{http://jabber.org/protocol/pubsub#event}item",
        "{http://jabber.org/protocol/pubsub#event}retract",
    ]
    assert all(m.attrib["to"] == str(READER) for m in sent)


async def test_retract_purge_and_delete_keep_memory_and_database_in_sync(pubsub):
    await create(pubsub, "n")
    await create(pubsub, "keep")
    await publish(pubsub, "i1")
    await publish(pubsub, "i2")
    await subscribe(pubsub)

    retract = iq("<retract node='n'><item id='i1'/></retract>")
    assert not is_error(await pubsub.feed(OWNER, retract))
    assert [r["item_id"] for r in await rows(Model.PubsubItems)] == ["i2"]
    assert is_error(await pubsub.feed(OWNER, retract), "item-not-found")

    assert is_error(await pubsub.feed(READER, iq("<purge node='n'/>", OWNER_NS)))
    assert not is_error(await pubsub.feed(OWNER, iq("<purge node='n'/>", OWNER_NS)))
    assert pubsub._node_items["n"] == [] and await rows(Model.PubsubItems) == []

    assert not is_error(await pubsub.feed(OWNER, iq("<delete node='n'/>", OWNER_NS)))
    assert [n["node"] for n in pubsub._nodes] == ["keep"]
    assert [r["node"] for r in await rows(Model.Pubsub)] == ["keep"]
    assert pubsub._subscribers == [] and await rows(Model.PubsubSubscribers) == []


async def test_updates_only_touch_their_own_row(pubsub):
    await create(pubsub, "a")
    await create(pubsub, "b")
    node = dict(pubsub._nodes[0], name="renamed")
    await pubsub._update_pubsub_node_database(node)
    names = {r["node"]: r["name"] for r in await rows(Model.Pubsub)}
    assert names == {"a": "renamed", "b": None}  # the UPDATE had no WHERE


async def test_restart_recovers_nodes_subscriptions_and_items(pubsub):
    await create(pubsub)
    await publish(pubsub, "i1")
    await subscribe(pubsub)
    before = (list(pubsub._nodes), list(pubsub._subscribers), dict(pubsub._node_items))

    pubsub._nodes.clear()
    pubsub._subscribers.clear()
    pubsub._node_items.clear()
    await pubsub._update_memory_from_database()

    assert (pubsub._nodes, pubsub._subscribers, pubsub._node_items) == before


async def test_unsupported_and_malformed_requests_get_an_answer(pubsub):
    configure = iq("<configure node='n'/>", OWNER_NS)
    assert is_error(await pubsub.feed(OWNER, configure), "feature-not-implemented")
    two_ops = iq("<create node='a'/><create node='b'/>")
    assert is_error(await pubsub.feed(OWNER, two_ops))
    # <configure/> only accompanies <create/>: with another operation it is one more
    publish_and_configure = iq("<publish node='n'><item/></publish><configure/>")
    assert is_error(await pubsub.feed(OWNER, publish_and_configure))
    no_pubsub = ET.fromstring("<iq type='get' id='1'><query xmlns='urn:x'/></iq>")
    assert is_error(await pubsub.feed(OWNER, no_pubsub), "bad-request")


async def test_create_and_configure_in_one_request(pubsub):
    """XEP-0060 8.1.3: <configure/> (with a data form) may accompany <create/>."""
    form = (
        "<x xmlns='jabber:x:data' type='submit'>"
        "<field var='FORM_TYPE' type='hidden'>"
        "<value>http://jabber.org/protocol/pubsub#node_config</value></field>"
        "<field var='pubsub#persist_items'><value>1</value></field></x>"
    )
    response = await pubsub.feed(
        OWNER, iq(f"<create node='configured'/><configure>{form}</configure>")
    )
    assert not is_error(response)
    assert ET.fromstring(response).find(f".//{{{NS}}}create").attrib["node"] == (
        "configured"
    )
    assert pubsub._node("configured")["owner"] == OWNER.bare()
    assert [r["node"] for r in await rows(Model.Pubsub)] == ["configured"]


async def test_unexpected_errors_are_answered_not_swallowed(pubsub, monkeypatch):
    async def boom(*args):
        raise RuntimeError("database down")

    monkeypatch.setattr(pubsub, "_insert_pubsub_node_database", boom)
    assert is_error(await create(pubsub), "internal-server-error")


async def test_discovery(pubsub):
    await create(pubsub)
    assert [n["node"] for n in await pubsub.discover_items()] == ["n"]
    assert (await pubsub.discover_info("n"))["type"] == "leaf"
    assert await pubsub.discover_info("missing") is None


# --- error cases (XEP-0060 §6-8) ---------------------------------------------------

ERROR_CASES = [
    # (who, namespace, request, expected condition)
    (OWNER, NS, "<create/>", "not-acceptable"),  # instant nodes not supported
    (OTHER, NS, "<create node='n'/>", "conflict"),  # the owner may re-create it
    (OWNER, OWNER_NS, "<delete/>", "bad-request"),
    (OWNER, OWNER_NS, "<delete node='missing'/>", "item-not-found"),
    (READER, OWNER_NS, "<delete node='n'/>", "forbidden"),
    (OWNER, NS, "<items/>", "bad-request"),
    (OWNER, NS, "<items node='missing'/>", "item-not-found"),
    (READER, NS, "<subscribe jid='reader@localhost'/>", "bad-request"),
    (READER, NS, "<subscribe node='n'/>", "bad-request"),
    (READER, NS, "<subscribe node='n' jid='other@localhost'/>", "invalid-jid"),
    (
        READER,
        NS,
        "<subscribe node='missing' jid='reader@localhost'/>",
        "item-not-found",
    ),
    (READER, NS, "<unsubscribe jid='reader@localhost'/>", "bad-request"),
    (READER, NS, "<unsubscribe node='n'/>", "bad-request"),
    (READER, NS, "<unsubscribe node='n' jid='other@localhost'/>", "bad-request"),
    (
        READER,
        NS,
        "<unsubscribe node='missing' jid='reader@localhost'/>",
        "item-not-found",
    ),
    (OTHER, NS, "<unsubscribe node='n' jid='other@localhost'/>", "unexpected-request"),
    (OWNER, OWNER_NS, "<purge node='missing'/>", "item-not-found"),
    (OWNER, NS, "<retract><item id='i1'/></retract>", "bad-request"),
    (OWNER, NS, "<retract node='n'/>", "bad-request"),
    (READER, NS, "<retract node='n'><item id='i1'/></retract>", "forbidden"),
]


@pytest.mark.parametrize("who,ns,request_xml,condition", ERROR_CASES)
async def test_error_cases(pubsub, who, ns, request_xml, condition):
    await create(pubsub)
    await publish(pubsub, "i1")
    await subscribe(pubsub)  # READER is subscribed, OTHER is not
    response = await pubsub.feed(who, iq(request_xml, ns))
    assert is_error(response, condition), response


async def test_subscribing_twice_keeps_one_subscription(pubsub):
    await create(pubsub)
    await subscribe(pubsub)
    response = await subscribe(pubsub)
    assert not is_error(response)
    assert [s["jid"] for s in pubsub._subscribers] == ["reader@localhost"]
