"""Roster management (RFC 6121 §2) against a real in-memory database."""

import xml.etree.ElementTree as ET
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select

from pyjabber import AppConfig
from pyjabber.db.database import DB
from pyjabber.db.model import Model
from pyjabber.network.ConnectionManager import Client, ConnectionManager
from pyjabber.plugins.roster.Roster import Roster
from pyjabber.stream.JID import JID

ROSTER = "{jabber:iq:roster}"
USER = JID("user@localhost/r1")
OTHER_RESOURCE = JID("user@localhost/r2")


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


@pytest.fixture
async def roster(monkeypatch):
    monkeypatch.setattr(AppConfig, "app_config", app_config())
    monkeypatch.setattr(Roster, "_roster_in_memory", {})
    monkeypatch.setattr(ConnectionManager, "_peerList", {})
    await DB.setup_database()
    service = Roster()
    await service.start()
    yield service
    await DB.close_engine_async()


def iq_set(item, id_="s1"):
    return ET.fromstring(
        f"<iq xmlns='jabber:client' type='set' id='{id_}'>"
        f"<query xmlns='jabber:iq:roster'>{item}</query></iq>"
    )


async def items(roster, jid=USER):
    response = ET.fromstring(
        await roster.feed(
            jid,
            ET.fromstring(
                "<iq xmlns='jabber:client' type='get' id='g'>"
                "<query xmlns='jabber:iq:roster'/></iq>"
            ),
        )
    )
    return {i.attrib["jid"]: dict(i.attrib) for i in response.iter(f"{ROSTER}item")}


async def stored():
    async with await DB.connection_async() as con:
        rows = (await con.execute(select(Model.Roster))).all()
    return {(r.jid, ET.fromstring(r.roster_item).attrib["jid"]) for r in rows}


async def test_add_update_and_remove_contacts(roster):
    for contact in ("a@localhost", "b@localhost"):  # the 2nd used to miss memory
        response = await roster.feed(USER, iq_set(f"<item jid='{contact}'/>"))
        assert ET.fromstring(response).attrib["type"] == "result"
    assert set(await items(roster)) == {"a@localhost", "b@localhost"}

    await roster.feed(USER, iq_set("<item jid='a@localhost' name='Alice'/>"))
    assert (await items(roster))["a@localhost"]["name"] == "Alice"

    # remove used to fail in the database and leave the item in memory
    await roster.feed(USER, iq_set("<item jid='a@localhost' subscription='remove'/>"))
    assert set(await items(roster)) == {"b@localhost"}
    assert await stored() == {("user@localhost", "b@localhost")}

    # and the memory matches the database after a restart
    await roster.start()
    assert set(await items(roster)) == {"b@localhost"}


async def test_client_cannot_change_the_subscription_state(roster):
    contact_id, item = await roster.search_and_create_contact(USER, "a@localhost")
    item.attrib.update({"subscription": "both"})
    await roster.update_contact(USER, contact_id, item)

    await roster.feed(
        USER, iq_set("<item jid='a@localhost' name='A' subscription='none' ask='x'/>")
    )
    assert (await items(roster))["a@localhost"] == {
        "jid": "a@localhost",
        "name": "A",
        "subscription": "both",
    }

    await roster.feed(USER, iq_set("<item jid='new@localhost' subscription='both'/>"))
    assert (await items(roster))["new@localhost"]["subscription"] == "none"


async def test_roster_push_to_online_resources(roster, monkeypatch):
    r1, r2 = MagicMock(), MagicMock()
    monkeypatch.setattr(
        ConnectionManager,
        "_peerList",
        {
            ("p", 1): Client(USER, r1, True),
            ("p", 2): Client(OTHER_RESOURCE, r2, True),
            ("p", 3): Client(JID("other@localhost/r1"), MagicMock(), True),
        },
    )
    await roster.feed(USER, iq_set("<item jid='a@localhost'/>"))

    for transport, jid in ((r1, USER), (r2, OTHER_RESOURCE)):
        push = ET.fromstring(transport.write.call_args.args[0])
        assert push.attrib["type"] == "set" and push.attrib["to"] == str(jid)
        assert push.find(f"{ROSTER}query/{ROSTER}item").attrib["jid"] == "a@localhost"


async def test_rosters_are_per_user(roster):
    await roster.feed(USER, iq_set("<item jid='a@localhost'/>"))
    other = JID("other@localhost/r1")
    assert await items(roster, other) == {}
    assert set(await items(roster, OTHER_RESOURCE)) == {"a@localhost"}  # same user


@pytest.mark.parametrize(
    "xml",
    [
        "<iq xmlns='jabber:client' type='set' id='1'/>",
        "<iq xmlns='jabber:client' type='set' id='1'><query xmlns='jabber:iq:roster'>"
        "<item jid='a@localhost'/><item jid='b@localhost'/></query></iq>",
        "<iq xmlns='jabber:client' type='set' id='1'><query xmlns='jabber:iq:roster'>"
        "<item/></query></iq>",
        "<iq xmlns='jabber:client' type='error' id='1'>"
        "<query xmlns='jabber:iq:roster'/></iq>",
    ],
)
async def test_invalid_requests(roster, xml):
    response = await roster.feed(USER, ET.fromstring(xml))
    assert b"error" in response


async def test_removing_an_unknown_contact(roster):
    response = await roster.feed(
        USER, iq_set("<item jid='nobody@localhost' subscription='remove'/>")
    )
    assert b"item-not-found" in response


async def test_result_is_ignored(roster):
    result = ET.fromstring(
        "<iq xmlns='jabber:client' type='result' id='1'><query/></iq>"
    )
    assert await roster.feed(USER, result) is None
