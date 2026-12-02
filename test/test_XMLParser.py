from unittest.mock import MagicMock, patch
from xml.etree import ElementTree as ET

import pytest

from pyjabber.network.parsers.XMLParser import NotWellFormedStream, XMLParser
from pyjabber.utils import ClarkNotation as CN

STREAM = "{http://etherx.jabber.org/streams}stream"


@pytest.fixture
def setup():
    with (
        patch("pyjabber.network.parsers.XMLParser.QueueBridge") as mock_queue,
        patch("pyjabber.network.parsers.XMLParser.asyncio") as mock_asyncio,
        patch("pyjabber.network.parsers.XMLParser.ConnectionManager"),
    ):
        transport = MagicMock()
        starttls = MagicMock()
        yield XMLParser(transport, starttls), mock_queue, mock_asyncio


def test_initialization(setup):
    handler, mock_queue, _ = setup

    assert handler._transport is not None
    assert handler._protocol is not None
    assert handler._stream_negotiator is not None
    mock_queue.assert_called_once()
    assert handler._connection_manager is not None
    assert handler._peer is not None
    assert handler._stack == []


def test_start_element_ns_stream(setup):
    handler, _, _ = setup

    attrs = {("http://etherx.jabber.org/streams", "version"): "1.0"}
    handler.startElementNS(
        ("http://etherx.jabber.org/streams", "stream"), "stream", attrs
    )

    assert len(handler._stack) == 1
    assert handler._stack[0].tag == CN.clark_from_tuple(
        ("http://etherx.jabber.org/streams", "stream")
    )
    handler._stream_negotiator.put.assert_called_once()


def test_start_element_ns_normal_element(setup):
    handler, _, _ = setup

    attrs = {("namespace", "attr"): "value"}
    handler._stack.append(ET.Element("dummy"))

    handler.startElementNS(("namespace", "element"), "element", attrs)
    assert len(handler._stack) == 2
    assert handler._stack[-1].tag == CN.clark_from_tuple(("namespace", "element"))
    assert handler._stack[-1].attrib == {
        CN.clark_from_tuple(("namespace", "attr")): "value"
    }


def test_start_element_ns_outside_a_stream(setup):
    handler, _, _ = setup

    with pytest.raises(NotWellFormedStream):
        handler.startElementNS(("invalid", "element"), "element", {})


def test_end_element_ns_top_level_element_goes_to_the_negotiator(setup):
    handler, _, _ = setup
    handler._stack.append(ET.Element(STREAM))
    handler._stack.append(ET.Element("{element:ns}stream"))

    # an element called "stream" in another namespace does not close the stream
    handler.endElementNS(("element:ns", "stream"), "stream")

    assert [e.tag for e in handler._stack] == [STREAM]
    handler._stream_negotiator.put.assert_called_once()
    handler._connection_manager.close.assert_not_called()


def test_end_element_ns_stream_close(setup):
    handler, _, mock_asyncio = setup
    handler._stack.append(ET.Element(STREAM))

    handler.endElementNS(("http://etherx.jabber.org/streams", "stream"), "stream")

    assert len(handler._stack) == 0
    handler._connection_manager.close.assert_called_once_with(handler._peer)
    mock_asyncio.create_task.assert_called_with(
        handler._connection_manager.close.return_value
    )

    # nothing after the closing tag is processed
    handler.startElementNS(("jabber:client", "message"), "message", {})
    handler.characters("text")
    handler.endElementNS(("jabber:client", "message"), "message")
    assert handler._stack == []


def test_end_element_ns_normal_element(setup):
    handler, _, _ = setup

    parent = ET.Element(CN.clark_from_tuple(("namespace", "parent")))
    child = ET.Element(CN.clark_from_tuple(("namespace", "child")))

    handler._stack.append(parent)
    handler._stack.append(child)

    handler.endElementNS(("namespace", "child"), "child")

    assert len(handler._stack) == 1
    assert len(handler._stack[0]) == 1
    assert handler._stack[0][0].tag == CN.clark_from_tuple(("namespace", "child"))
    handler._stream_negotiator.put.assert_not_called()


def test_end_element_ns_invalid_stack(setup):
    handler, _, _ = setup

    with pytest.raises(NotWellFormedStream):
        handler.endElementNS(("namespace", "element"), "element")


def test_end_element_ns_mismatched_tag(setup):
    handler, _, _ = setup
    handler._stack.append(ET.Element(STREAM))
    handler._stack.append(ET.Element("different"))

    with pytest.raises(NotWellFormedStream):
        handler.endElementNS(("namespace", "element"), "element")


def test_characters(setup):
    handler, _, _ = setup
    parent = ET.Element("parent")
    child = ET.SubElement(parent, "child")
    handler._stack.append(parent)

    # the element has children: the text is the tail of the last one
    handler.characters("content")
    assert child.tail == "content"

    # no children: the text of the element
    handler._stack[-1] = ET.Element("parent_no_children")
    handler.characters("more content")
    assert handler._stack[-1].text == "more content"
    handler.characters(" additional content")
    assert handler._stack[-1].text == "more content additional content"


def test_characters_outside_a_stream(setup):
    handler, _, _ = setup
    handler.characters(" \n")  # whitespace keepalive: ignored
    with pytest.raises(NotWellFormedStream):
        handler.characters("text")
