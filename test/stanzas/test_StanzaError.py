import xml.etree.ElementTree as ET
from unittest.mock import patch

import pytest

from pyjabber.stanzas.error.StanzaError import (
    XMLNS,
    bad_request,
    conflict_error,
    feature_not_implemented,
    internal_server_error,
    invalid_xml,
    item_not_found,
    not_acceptable,
    not_authorized_sasl,
    service_unavaliable,
)


def test_bad_request():
    expected = b"<error type='modify'><bad-request xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'/></error>"
    assert bad_request() == expected


def test_conflict_error():
    id = "123"
    with patch("pyjabber.stanzas.error.StanzaError.AppConfig") as mock_config:
        mock_config.app_config.host = "localhost"
        result = conflict_error(id)

    root = ET.fromstring(result)

    assert root.tag == "iq"
    assert root.attrib["id"] == id
    assert root.attrib["type"] == "error"
    assert root.attrib["from"] == "localhost"

    error = root.find("error")
    assert error is not None
    assert error.attrib["type"] == "cancel"

    conflict = error.find(f"{{{XMLNS}}}conflict")
    if conflict is None:
        print(ET.tostring(root, encoding="unicode"))
    assert conflict is not None
    assert conflict.tag == f"{{{XMLNS}}}conflict"

    text = error.find(f"{{{XMLNS}}}text")
    assert text is not None
    assert text.tag == f"{{{XMLNS}}}text"
    assert text.text == "The requested username already exists"


def test_feature_not_implemented():
    ns = "custom:namespace"
    feature = "some_feature"
    expected = (
        f"<error type='cancel'><feature-not-implemented xmlns='{XMLNS}'/><unsupported "
        f"xmlns='{ns}' feature='{feature}'/></error>".encode()
    )
    assert feature_not_implemented(feature, ns) == expected


def test_invalid_xml():
    expected = f"<stream:error><invalid-xml xmlns='{XMLNS}'/></stream:error></stream:stream>".encode()
    assert invalid_xml() == expected


def test_item_not_found():
    expected = b"<error type='cancel'><item-not-found xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'/></error>"
    assert item_not_found() == expected


def test_not_acceptable_with_text():
    # RFC 6120 §8.3.2: <text/> is a sibling of the condition, not its child
    error = ET.fromstring(not_acceptable("Error message"))
    assert error.attrib == {"type": "modify"}
    assert [child.tag for child in error] == [
        f"{{{XMLNS}}}not-acceptable",
        f"{{{XMLNS}}}text",
    ]
    assert error[1].text == "Error message"


def test_not_acceptable_without_text():
    error = ET.fromstring(not_acceptable())
    assert [child.tag for child in error] == [f"{{{XMLNS}}}not-acceptable"]


def test_internal_server_error():
    assert b"<internal-server-error xmlns='urn:ietf:params:xml:ns:xmpp-streams'/>" in (
        internal_server_error()
    )


def test_not_authorized():
    expected = (
        b"<failure xmlns='urn:ietf:params:xml:ns:xmpp-sasl'><not-authorized/></failure>"
    )
    assert not_authorized_sasl() == expected


def test_service_unavaliable():
    expected = b"<error type='cancel'><service-unavailable xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'/></error>"
    assert service_unavaliable() == expected


if __name__ == "__main__":
    pytest.main()
