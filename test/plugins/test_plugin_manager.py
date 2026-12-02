from unittest.mock import AsyncMock, MagicMock, patch
from xml.etree.ElementTree import Element, SubElement

import pytest

from pyjabber.plugins.PluginManager import PluginManager
from pyjabber.stanzas.error import StanzaError as SE
from pyjabber.stream.JID import JID

MODULE = "pyjabber.plugins.PluginManager"


@pytest.fixture
def manager():
    with (
        patch(f"{MODULE}.Disco"),
        patch(f"{MODULE}.PubSub"),
        patch(f"{MODULE}.Roster"),
        patch(f"{MODULE}.Ping") as ping,
        patch(f"{MODULE}.HTTPFieldUpload"),
        patch(f"{MODULE}.RPC"),
        patch(f"{MODULE}.AppConfig") as mock_config,
    ):
        ping.feed = AsyncMock(return_value=b"pong")
        mock_config.app_config.plugins = [
            "http://jabber.org/protocol/pubsub",
            "http://jabber.org/protocol/disco#info",
        ]
        yield PluginManager(JID("example@localhost/r1"))


def test_plugins_enabled_by_configuration(manager):
    assert {
        "jabber:iq:roster",
        "urn:xmpp:ping",
        "http://jabber.org/protocol/disco*",
        "http://jabber.org/protocol/pubsub*",
    } <= set(manager._plugins)

    with patch(f"{MODULE}.AppConfig") as mock_config:
        mock_config.app_config.plugins = []
        plain = PluginManager(JID("example@localhost/r1"))
    assert not any("protocol" in ns for ns in plain._plugins)


async def test_feed_with_known_plugin(manager):
    element = Element("iq", {"type": "get"})
    SubElement(element, "{urn:xmpp:ping}ping")

    assert await manager.feed(element) == b"pong"
    manager._plugins["urn:xmpp:ping"].feed.assert_awaited_once_with(
        JID("example@localhost/r1"), element
    )


async def test_feed_with_a_namespace_variant(manager):
    pubsub = manager._plugins["http://jabber.org/protocol/pubsub*"]
    pubsub.feed = AsyncMock(return_value=b"ok")
    element = Element("iq", {"type": "set"})
    SubElement(element, "{http://jabber.org/protocol/pubsub#owner}pubsub")

    assert await manager.feed(element) == b"ok"


async def test_feed_with_unknown_plugin(manager):
    element = Element("iq", {"type": "get"})
    SubElement(element, "{jabber:iq:unknown}query")

    result = await manager.feed(element)
    assert result == SE.feature_not_implemented("query", "jabber:iq:unknown")


@pytest.mark.parametrize(
    "attrib,expected", [({"type": "result"}, None), ({}, SE.bad_request())]
)
async def test_feed_with_no_child(manager, attrib, expected):
    assert await manager.feed(Element("iq", attrib)) == expected


def test_disco_without_pubsub_does_not_enable_pubsub():
    with (
        patch(f"{MODULE}.Disco"),
        patch(f"{MODULE}.Roster"),
        patch(f"{MODULE}.HTTPFieldUpload"),
        patch(f"{MODULE}.RPC"),
        patch(f"{MODULE}.PubSub") as pubsub,
        patch(f"{MODULE}.AppConfig") as mock_config,
    ):
        mock_config.app_config.plugins = ["http://jabber.org/protocol/disco#items"]
        manager = PluginManager(MagicMock())
    pubsub.assert_not_called()
    assert "http://jabber.org/protocol/disco*" in manager._plugins
