"""Stanzas received from authenticated remote servers."""

import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pyjabber.network.ConnectionManager import Client
from pyjabber.stream.JID import JID
from pyjabber.stream.server.incoming.StanzaServerIncomingHandler import (
    StanzaServerIncomingHandler,
)
from test.s2s.conftest import HOST, REMOTE, open_transport, written

MODULE = "pyjabber.stream.server.incoming.StanzaServerIncomingHandler"
BASE = "pyjabber.stream.handlers.StanzaHandler"
PEER = ("127.0.0.1", 40000)
STANZAS = "urn:ietf:params:xml:ns:xmpp-stanzas"


@pytest.fixture
async def handler(config):
    with (
        patch(f"{BASE}.ConnectionManager", return_value=AsyncMock()),
        patch(f"{BASE}.Presence", return_value=AsyncMock()),
        patch(f"{BASE}.get_queue"),
        patch(f"{MODULE}.route_remote", new_callable=AsyncMock) as route_remote,
    ):
        h = StanzaServerIncomingHandler(open_transport(PEER))
        h._connections.get_server_incoming_host.return_value = REMOTE
        h._connections.get_transport_online.return_value = []
        h.deliver_local_message = AsyncMock()
        await h.start()
        h.route_remote = route_remote
        yield h


def stanza(xml):
    return ET.fromstring(xml)


@pytest.mark.parametrize(
    "xml, condition",
    [
        (
            f"<message xmlns='jabber:server' from='x@evil.test' to='a@{HOST}'/>",
            b"invalid-from",
        ),
        (f"<message xmlns='jabber:server' to='a@{HOST}'/>", b"invalid-from"),
        (f"<message xmlns='jabber:server' from='x@{REMOTE}'/>", b"improper-addressing"),
        (
            f"<message xmlns='jabber:server' from='x@{REMOTE}' to='a@other.test'/>",
            b"host-unknown",
        ),
        (
            f"<foo xmlns='jabber:server' from='{REMOTE}' to='{HOST}'/>",
            b"unsupported-stanza-type",
        ),
    ],
)
async def test_addressing_errors_close_the_stream(handler, xml, condition):
    await handler.feed(stanza(xml))
    assert condition in written(handler._transport)[0]
    handler._connections.close_server_incoming.assert_awaited_once_with(PEER)
    handler.deliver_local_message.assert_not_awaited()


async def test_dialback_for_another_domain_is_refused_without_closing(handler):
    # XEP-0220 §2.5 (multiplexing) is not supported
    await handler.feed(
        stanza(
            "<db:result xmlns:db='jabber:server:dialback' "
            f"from='other.{REMOTE}' to='{HOST}'>key</db:result>"
        )
    )
    answer = ET.fromstring(written(handler._transport)[0])
    assert answer.tag == "{jabber:server:dialback}result"
    assert answer.attrib == {"from": HOST, "to": f"other.{REMOTE}", "type": "error"}
    assert answer.find(f"error/{{{STANZAS}}}not-acceptable") is not None
    handler._connections.close_server_incoming.assert_not_awaited()


async def test_message_is_delivered_in_the_client_namespace(handler):
    await handler.feed(
        stanza(
            f"<message xmlns='jabber:server' from='bob@{REMOTE}/r' to='a@{HOST}'>"
            "<body>hi</body></message>"
        )
    )
    jid, element = handler.deliver_local_message.await_args.args
    assert jid == JID(f"a@{HOST}")
    assert element.tag == "{jabber:client}message"
    assert element.find("{jabber:client}body").text == "hi"


async def test_iq_to_an_online_resource_is_delivered(handler):
    client = Client(JID(f"a@{HOST}/r1"), MagicMock(), True)
    handler._connections.get_transport_online.return_value = [client]
    await handler.feed(
        stanza(
            f"<iq xmlns='jabber:server' type='get' id='1' from='bob@{REMOTE}/r' "
            f"to='a@{HOST}/r1'><ping xmlns='urn:xmpp:ping'/></iq>"
        )
    )
    delivered = ET.fromstring(client.transport.write.call_args.args[0])
    assert delivered.tag == "{jabber:client}iq"
    handler.route_remote.assert_not_awaited()


async def test_iq_to_an_offline_resource_is_answered_with_an_error(handler):
    await handler.feed(
        stanza(
            f"<iq xmlns='jabber:server' type='get' id='1' from='bob@{REMOTE}/r' "
            f"to='a@{HOST}/r1'><ping xmlns='urn:xmpp:ping'/></iq>"
        )
    )
    (error,) = handler.route_remote.await_args.args
    assert error.attrib == {
        "type": "error",
        "id": "1",
        "from": f"a@{HOST}/r1",
        "to": f"bob@{REMOTE}/r",
    }
    assert (
        error.find(f"{{jabber:server}}error/{{{STANZAS}}}service-unavailable")
        is not None
    )


async def test_ping_to_the_server_is_answered(handler):
    await handler.feed(
        stanza(
            f"<iq xmlns='jabber:server' type='get' id='p1' from='{REMOTE}' "
            f"to='{HOST}'><ping xmlns='urn:xmpp:ping'/></iq>"
        )
    )
    (result,) = handler.route_remote.await_args.args
    assert result.tag == "{jabber:server}iq"
    assert result.attrib == {
        "type": "result",
        "id": "p1",
        "from": HOST,
        "to": REMOTE,
    }


async def test_other_requests_to_the_server_are_not_available(handler):
    await handler.feed(
        stanza(
            f"<iq xmlns='jabber:server' type='get' id='1' from='bob@{REMOTE}/r' "
            f"to='a@{HOST}'><query xmlns='jabber:iq:roster'/></iq>"
        )
    )
    (error,) = handler.route_remote.await_args.args
    assert error.attrib["type"] == "error"
    assert (
        error.find(f"{{jabber:server}}error/{{{STANZAS}}}service-unavailable")
        is not None
    )


@pytest.mark.parametrize("type_", ["result", "error"])
async def test_results_and_errors_to_the_server_are_not_answered(handler, type_):
    await handler.feed(
        stanza(
            f"<iq xmlns='jabber:server' type='{type_}' id='1' from='{REMOTE}' "
            f"to='{HOST}'/>"
        )
    )
    handler.route_remote.assert_not_awaited()


async def test_presence_goes_to_the_presence_feature(handler):
    element = stanza(
        f"<presence xmlns='jabber:server' from='bob@{REMOTE}/r' to='a@{HOST}'/>"
    )
    await handler.feed(element)
    handler._presenceManager.feed_remote.assert_awaited_once_with(element)
