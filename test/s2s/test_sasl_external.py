"""SASL EXTERNAL between servers (XEP-0178)."""

import base64
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pyjabber.features.SASL.SASL import SASL
from pyjabber.features.SASL.utils import validate_cert
from pyjabber.stream.utils.Enums import Stage
from pyjabber.utils.Exceptions import BadRequestException
from test.s2s.conftest import REMOTE, open_transport, written

SASL_NS = "urn:ietf:params:xml:ns:xmpp-sasl"
PEER = ("127.0.0.1", 5269)


def cert(common_name=None, dns_names=()):
    ssl_object = MagicMock()
    peer_cert = {"subjectAltName": tuple(("DNS", name) for name in dns_names)}
    if common_name:
        peer_cert["subject"] = ((("commonName", common_name),),)
    ssl_object.getpeercert.return_value = peer_cert
    return ssl_object


@pytest.mark.parametrize(
    "ssl_object, valid",
    [
        (cert(dns_names=[REMOTE]), True),
        (cert(common_name=REMOTE), True),
        (cert(common_name="other.test", dns_names=["other.test"]), False),
        (cert(), False),
    ],
)
def test_validate_cert(ssl_object, valid):
    assert validate_cert(REMOTE, ssl_object) is valid


@pytest.fixture
def external():
    def build(ssl_object, from_claim=REMOTE):
        with (
            patch("pyjabber.features.SASL.SASL.AppConfig"),
            patch("pyjabber.features.SASL.SASL.ConnectionManager") as manager,
        ):
            manager.return_value.get_connection_ssl_certificate = AsyncMock(
                return_value=ssl_object
            )
            sasl = SASL(open_transport(PEER), MagicMock(), PEER, from_claim)
        return sasl

    return build


def auth(text="="):
    element = ET.Element(f"{{{SASL_NS}}}auth", attrib={"mechanism": "EXTERNAL"})
    element.text = text
    return element


async def test_matching_certificate_authenticates(external):
    sasl = external(cert(dns_names=[REMOTE]))
    assert await sasl.feed(auth()) == Stage.AUTH
    assert b"<success" in written(sasl._transport)[0]
    sasl._parser.reset_stack.assert_called_once()


async def test_authzid_equal_to_the_claim_is_accepted(external):
    sasl = external(cert(dns_names=[REMOTE]))
    assert await sasl.feed(auth(base64.b64encode(REMOTE.encode()).decode()))


@pytest.mark.parametrize(
    "ssl_object, text",
    [
        (cert(dns_names=["other.test"]), "="),  # certificate of another domain
        (None, "="),  # no certificate presented
        (cert(dns_names=[REMOTE]), base64.b64encode(b"other.test").decode()),
        (cert(dns_names=[REMOTE]), "not base64!"),
    ],
)
async def test_failure(external, ssl_object, text):
    sasl = external(ssl_object)
    assert await sasl.feed(auth(text)) is None
    assert b"<failure" in written(sasl._transport)[0]
    sasl._parser.reset_stack.assert_not_called()


async def test_stream_without_from_is_a_bad_request(external):
    sasl = external(cert(dns_names=[REMOTE]), from_claim=None)
    with pytest.raises(BadRequestException):
        await sasl.feed(auth())
