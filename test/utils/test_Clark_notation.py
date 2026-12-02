import pytest

import xml.etree.ElementTree as ET

from pyjabber.utils.ClarkNotation import (
    break_down,
    clark_from_tuple,
    is_clark,
    update_namespace,
)


def test_deglose():
    assert break_down("{namespace}tag") == ("namespace", "tag")
    assert break_down("{http://example.com}element") == (
        "http://example.com",
        "element",
    )
    assert break_down("{urn:ietf:params:xml:ns:xmpp-stanzas}message") == (
        "urn:ietf:params:xml:ns:xmpp-stanzas",
        "message",
    )
    assert break_down("{}empty") == ("", "empty")


def test_clarkFromTuple():
    assert clark_from_tuple(("namespace", "tag")) == "{namespace}tag"
    assert (
        clark_from_tuple(("http://example.com", "element"))
        == "{http://example.com}element"
    )
    assert clark_from_tuple((None, "tag")) == "tag"


def test_isClark():
    assert is_clark("{namespace}tag") is True
    assert is_clark("{http://example.com}element") is True
    assert is_clark("tag") is False
    assert is_clark("{namespace} tag") is False
    assert is_clark("{namespace}") is False


def test_update_namespace_keeps_extension_payloads():
    message = ET.fromstring(
        "<message xmlns='jabber:server' to='a@localhost'><body>hi</body>"
        "<x xmlns='jabber:x:data'><field var='performative'/></x></message>"
    )
    update_namespace("jabber:client", message)
    assert [e.tag for e in message.iter()] == [
        "{jabber:client}message",
        "{jabber:client}body",
        "{jabber:x:data}x",
        "{jabber:x:data}field",
    ]
    plain = ET.fromstring("<message><body/></message>")
    update_namespace("jabber:server", plain)
    assert [e.tag for e in plain.iter()] == [
        "{jabber:server}message",
        "{jabber:server}body",
    ]


if __name__ == "__main__":
    pytest.main()
