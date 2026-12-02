"""StanzaHandler: dispatch of client stanzas, IQ answers and message routing."""

import asyncio
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pyjabber.queues.PendingMessage import PendingMessageWrapper
from pyjabber.stream.handlers.StanzaHandler import InternalServerError, StanzaHandler
from pyjabber.stream.JID import JID

MODULE = "pyjabber.stream.handlers.StanzaHandler"
SENDER = JID("user@localhost/r1")


@pytest.fixture
def handler():
    transport = MagicMock()
    transport.get_extra_info.return_value = ("127.0.0.1", 5000)
    with (
        patch(f"{MODULE}.AppConfig") as mock_config,
        patch(f"{MODULE}.ConnectionManager", return_value=AsyncMock()),
        patch(f"{MODULE}.PluginManager") as plugin_manager,
        patch(f"{MODULE}.Presence", return_value=AsyncMock()),
        patch(f"{MODULE}.get_queue", side_effect=lambda _: asyncio.Queue()),
    ):
        mock_config.app_config.domains = ["localhost"]
        mock_config.app_config.message_persistence = True
        plugin_manager.return_value.feed = AsyncMock(return_value=None)
        h = StanzaHandler(transport)
        h._connections.get_jid.return_value = SENDER
        yield h


def stanza(xml):
    return ET.fromstring(xml)


async def test_start_creates_the_plugin_manager_for_the_bound_jid(handler):
    await handler.start()
    assert handler._jid == SENDER
    assert handler._pluginManager is not None


async def test_feed_dispatches_by_tag(handler):
    handler.handle_pre = AsyncMock()
    handler._functions["{jabber:client}presence"] = handler.handle_pre
    element = stanza("<presence xmlns='jabber:client'/>")
    await handler.feed(element)
    handler.handle_pre.assert_awaited_once_with(element)

    with pytest.raises(InternalServerError):
        await handler.feed(stanza("<unknown xmlns='jabber:client'/>"))


async def test_iq_answer_is_written(handler):
    await handler.start()
    handler._pluginManager.feed.return_value = b"<iq type='result' id='1'/>"
    await handler.handle_iq(stanza("<iq xmlns='jabber:client' type='get' id='1'/>"))
    handler._transport.write.assert_called_once_with(b"<iq type='result' id='1'/>")

    handler._transport.write.reset_mock()
    handler._pluginManager.feed.return_value = None
    await handler.handle_iq(stanza("<iq xmlns='jabber:client' type='result' id='2'/>"))
    handler._transport.write.assert_not_called()


async def test_bare_plugin_errors_are_sent_inside_an_iq_error(handler):
    await handler.start()
    handler._pluginManager.feed.return_value = (
        b"<error type='cancel'><item-not-found "
        b"xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'/></error>"
    )
    await handler.handle_iq(
        stanza("<iq xmlns='jabber:client' type='get' id='7' to='pubsub.localhost'/>")
    )
    iq = ET.fromstring(handler._transport.write.call_args.args[0])
    assert iq.tag == "iq"
    assert iq.attrib == {
        "type": "error",
        "id": "7",
        "from": "pubsub.localhost",
        "to": str(SENDER),
    }
    assert (
        iq.find("error/{urn:ietf:params:xml:ns:xmpp-stanzas}item-not-found") is not None
    )


async def test_message_from_is_stamped_by_the_server(handler):
    await handler.start()
    handler.deliver_local_message = AsyncMock()
    element = stanza(
        "<message xmlns='jabber:client' to='friend@localhost' from='admin@localhost'/>"
    )
    await handler.handle_msg(element)
    assert element.attrib["from"] == str(SENDER)  # no spoofing
    handler.deliver_local_message.assert_awaited_once_with(
        JID("friend@localhost"), element
    )


async def test_message_without_to_goes_to_the_own_account(handler):
    await handler.start()
    handler.deliver_local_message = AsyncMock()
    await handler.handle_msg(stanza("<message xmlns='jabber:client'/>"))
    jid, _ = handler.deliver_local_message.await_args.args
    assert jid == JID("user@localhost")


async def test_message_to_a_remote_server_with_an_open_connection(handler):
    await handler.start()
    remote = MagicMock()
    handler._connections.get_server_transport_host.return_value = remote
    await handler.handle_msg(
        stanza(
            "<message xmlns='jabber:client' to='friend@remote.org'><body>hi</body>"
            "<x xmlns='jabber:x:data'/></message>"
        )
    )
    sent = ET.fromstring(remote.write.call_args.args[0])
    assert [e.tag for e in sent.iter()] == [
        "{jabber:server}message",
        "{jabber:server}body",
        "{jabber:x:data}x",
    ]
    assert handler._message_queue.empty()


async def test_message_to_a_remote_server_waits_for_the_connection(handler):
    await handler.start()
    handler._connections.get_server_transport_host.return_value = None
    await handler.handle_msg(
        stanza("<message xmlns='jabber:client' to='friend@remote.org'/>")
    )
    pending: PendingMessageWrapper = handler._message_queue.get_nowait()
    assert pending.jid == JID("friend@remote.org")
    assert pending.external_host == "remote.org"


async def test_presence_answer_is_written(handler):
    await handler.start()
    handler._presenceManager.feed.return_value = b"<presence type='unsubscribe'/>"
    element = stanza("<presence xmlns='jabber:client' type='subscribed' to='a@b'/>")
    await handler.handle_pre(element)
    handler._presenceManager.feed.assert_awaited_once_with(SENDER, element)
    handler._transport.write.assert_called_once_with(b"<presence type='unsubscribe'/>")
