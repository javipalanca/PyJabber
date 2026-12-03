"""Data that arrives around the closing </stream:stream> tag.

The same expat parser is reused across stream restarts (STARTTLS, SASL), so for
expat each restarted <stream:stream> is an element nested in the first one: when a
client closes its stream, the XML document is still open and anything after the
closing tag in the same chunk (e.g. a stanza sent by another task of a client that
is disconnecting) reached the handlers with an empty stack and raised a bare
``Exception()`` that escaped ``data_received`` and was logged by the event loop as
"Fatal error on SSL protocol".
"""

import asyncio
from unittest.mock import MagicMock, patch
from xml import sax

import pytest

from pyjabber.network.parsers import XMLParser as xml_parser_module
from pyjabber.network.parsers.XMLParser import NotWellFormedStream, XMLParser
from pyjabber.network.protocols.XMLProtocol import XMLProtocol
from pyjabber.stanzas.error import StanzaError as SE

STREAM_HEADER = (
    b"<stream:stream to='localhost' xmlns:stream='http://etherx.jabber.org/streams' "
    b"xmlns='jabber:client' version='1.0'>"
)


@pytest.fixture
def parser():
    """A real expat parser driving XMLParser; queue bridge and connections mocked."""
    with (
        patch.object(xml_parser_module, "QueueBridge") as bridge_cls,
        patch.object(xml_parser_module, "ConnectionManager") as manager_cls,
        patch.object(xml_parser_module.asyncio, "create_task"),
    ):
        transport = MagicMock()
        transport.get_extra_info.return_value = ("127.0.0.1", 5000)
        handler = XMLParser(transport, MagicMock())
        expat = sax.make_parser()
        expat.setFeature(sax.handler.feature_namespaces, True)
        expat.setContentHandler(handler)
        yield expat, handler, bridge_cls.return_value, manager_cls.return_value


def open_restarted_stream(expat, handler):
    """Initial stream, then a restart as after STARTTLS/SASL (nested for expat)."""
    expat.feed(STREAM_HEADER)
    handler.reset_stack()
    expat.feed(STREAM_HEADER)
    expat.feed(b"<presence/>")


def queued_tags(bridge):
    return [call.args[0].tag for call in bridge.put.call_args_list]


def test_data_after_closing_a_restarted_stream_is_ignored(parser):
    expat, handler, bridge, manager = parser
    open_restarted_stream(expat, handler)

    expat.feed(b"</stream:stream><message to='a@localhost'><body>late</body></message>")
    expat.feed(b"<iq type='get'/> ")

    manager.close.assert_called_once_with(("127.0.0.1", 5000))
    assert "{jabber:client}message" not in queued_tags(bridge)
    assert "{jabber:client}iq" not in queued_tags(bridge)


def test_only_the_stream_element_closes_the_stream(parser):
    expat, handler, bridge, manager = parser
    expat.feed(STREAM_HEADER)

    # An element whose local name is "stream" in another namespace is ordinary content.
    expat.feed(b"<message><stream xmlns='urn:example'>data</stream></message>")

    manager.close.assert_not_called()
    assert queued_tags(bridge)[-1] == "{jabber:client}message"


def test_whitespace_between_streams_is_ignored(parser):
    expat, handler, bridge, manager = parser
    expat.feed(STREAM_HEADER)
    handler.reset_stack()

    expat.feed(b"  \n ")  # e.g. a whitespace keepalive right after a restart

    expat.feed(STREAM_HEADER)
    manager.close.assert_not_called()


def test_element_outside_a_stream_is_a_specific_error(parser):
    expat, handler, bridge, manager = parser
    expat.feed(STREAM_HEADER)
    handler.reset_stack()

    with pytest.raises(NotWellFormedStream):
        expat.feed(b"<message/>")


def test_mismatched_closing_tag_is_a_specific_error(parser):
    expat, handler, bridge, manager = parser
    expat.feed(STREAM_HEADER)
    expat.feed(b"<message>")
    handler._stack[-1].tag = "{jabber:client}presence"  # corrupt the stack

    with pytest.raises(NotWellFormedStream):
        expat.feed(b"</message>")


def test_protocol_answers_a_not_well_formed_stream_with_a_stream_error():
    protocol = XMLProtocol.__new__(XMLProtocol)
    protocol._peer = ("127.0.0.1", 5000)
    protocol._timeout_monitor = None
    protocol._transport = MagicMock()
    protocol._xml_parser = MagicMock()
    protocol._xml_parser.feed.side_effect = NotWellFormedStream("outside a stream")

    protocol.data_received(b"<message/>")  # must not raise into the event loop

    protocol._transport.write.assert_called_once_with(SE.not_well_formed())
    protocol._transport.close.assert_called_once()


def test_not_well_formed_stream_error_is_rfc6120_bytes():
    error = SE.not_well_formed()
    assert isinstance(error, bytes)
    assert b"<not-well-formed xmlns='urn:ietf:params:xml:ns:xmpp-streams'/>" in error
    assert error.endswith(b"</stream:stream>")


def test_create_task_is_only_patched_in_this_module():
    # Guard for the fixture: it must not leak the asyncio patch to other tests.
    assert asyncio.create_task.__module__ == "asyncio.tasks"
