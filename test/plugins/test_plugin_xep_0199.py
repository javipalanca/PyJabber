from unittest.mock import patch
from xml.etree import ElementTree as ET

import pytest

from pyjabber.plugins.xep_0199.xep_0199 import Ping
from pyjabber.stream.JID import JID

JID_ = JID("demo@localhost/123")


@pytest.fixture(autouse=True)
def config():
    with patch("pyjabber.plugins.xep_0199.xep_0199.AppConfig") as mock_config:
        mock_config.app_config.host = "localhost"
        yield


def ping(**attrib):
    element = ET.Element("iq", attrib={"type": "get", "id": "1234", **attrib})
    ET.SubElement(element, "{urn:xmpp:ping}ping")
    return element


@pytest.mark.parametrize("attrib", [{"to": "localhost"}, {}])
async def test_ping_to_the_server_is_answered(attrib):
    result = ET.fromstring(await Ping.feed(JID_, ping(**attrib)))

    assert result.tag == "iq"
    assert result.attrib == {
        "id": "1234",
        "type": "result",
        "from": "localhost",
        "to": "demo@localhost/123",
    }


async def test_ping_to_another_host_is_not_answered():
    assert await Ping.feed(JID_, ping(to="remotehost")) is None
