"""Client stream negotiation: STARTTLS, SASL and resource binding (RFC 6120)."""

from unittest.mock import AsyncMock, MagicMock, patch
from xml.etree import ElementTree as ET

import pytest

from pyjabber.stream.JID import JID
from pyjabber.stream.negotiators.StreamNegotiator import Signal, Stage, StreamNegotiator

MODULE = "pyjabber.stream.negotiators.StreamNegotiator"
STREAM = "{http://etherx.jabber.org/streams}stream"
PEER = ("127.0.0.1", 5000)
BIND = "{urn:ietf:params:xml:ns:xmpp-bind}"


@pytest.fixture
def setup():
    with (
        patch(f"{MODULE}.AppConfig") as mock_config,
        patch(f"{MODULE}.ConnectionManager", return_value=AsyncMock()),
        patch(f"{MODULE}.StreamFeature"),
    ):
        mock_config.app_config.host = "localhost"
        mock_config.app_config.plugins = ["jabber:iq:register"]
        transport = MagicMock()
        transport.get_extra_info.return_value = PEER
        protocol = MagicMock()
        parser = MagicMock()
        handler = MagicMock()
        yield StreamNegotiator(transport, protocol, parser, handler)


def stream_header():
    return ET.Element(STREAM, attrib={"to": "localhost", "version": "1.0"})


def written(negotiator):
    return [c.args[0] for c in negotiator._transport.write.call_args_list]


def test_stream_negotiator_initialization(setup):
    negotiator = setup

    assert negotiator._peer == PEER
    assert negotiator._ibr_feature is True
    assert negotiator._sasl is None
    assert negotiator._stage == Stage.CONNECTED


async def test_open_stream_offers_starttls(setup):
    negotiator = setup

    await negotiator.handle_open_stream(stream_header())

    assert negotiator._stage == Stage.OPENED
    negotiator._stream_feature.reset.assert_called_once()
    negotiator._stream_feature.register.assert_called_once()
    header, features = written(negotiator)
    assert header.startswith(b"<stream:stream")
    assert features is negotiator._stream_feature.to_bytes.return_value


async def test_starttls_upgrades_the_transport(setup):
    negotiator = setup
    negotiator._stage = Stage.OPENED
    old_transport = negotiator._transport
    new_transport = MagicMock()
    loop = MagicMock()
    loop.start_tls = AsyncMock(return_value=new_transport)

    with patch(f"{MODULE}.asyncio.get_running_loop", return_value=loop):
        result = await negotiator.handle_open_stream(
            ET.Element("{urn:ietf:params:xml:ns:xmpp-tls}starttls")
        )

    assert result == Signal.RESET
    assert negotiator._stage == Stage.SSL
    assert b"proceed" in old_transport.write.call_args.args[0]
    assert negotiator._transport is new_transport
    assert negotiator._parser.transport is new_transport
    negotiator._parser.reset_stack.assert_called_once()
    negotiator._connection_manager.update_transport_peer.assert_awaited_once_with(
        new_transport, PEER
    )


async def test_anything_but_starttls_is_not_authorized(setup):
    negotiator = setup
    negotiator._stage = Stage.OPENED
    transport = negotiator._transport

    await negotiator.handle_open_stream(ET.Element("{jabber:client}iq"))

    assert b"not-authorized" in transport.write.call_args.args[0]
    negotiator._connection_manager.close.assert_awaited_once_with(PEER)
    assert negotiator._stage == Stage.OPENED


async def test_stream_after_tls_offers_registration_and_sasl(setup):
    negotiator = setup
    negotiator._stage = Stage.SSL

    await negotiator.handle_open_stream(stream_header())

    assert negotiator._stage == Stage.SASL
    assert negotiator._stream_feature.register.call_count == 2  # IBR + SASL
    assert len(written(negotiator)) == 2


async def test_successful_sasl_moves_to_auth(setup):
    negotiator = setup
    negotiator._stage = Stage.SASL

    with patch(f"{MODULE}.SASL") as mock_sasl:
        mock_sasl.return_value.feed = AsyncMock(side_effect=[None, Stage.AUTH])
        auth = ET.Element("{urn:ietf:params:xml:ns:xmpp-sasl}auth")
        await negotiator.handle_open_stream(auth)
        assert negotiator._stage == Stage.SASL
        await negotiator.handle_open_stream(auth)

    assert negotiator._stage == Stage.AUTH
    mock_sasl.assert_called_once()  # one SASL negotiation per stream


async def test_stream_after_auth_offers_resource_binding(setup):
    negotiator = setup
    negotiator._stage = Stage.AUTH

    await negotiator.handle_open_stream(stream_header())

    assert negotiator._stage == Stage.BIND
    negotiator._stream_feature.register.assert_called_once()


async def test_resource_bind(setup):
    negotiator = setup
    negotiator._stage = Stage.BIND
    negotiator._connection_manager.get_jid.return_value = JID("user@localhost")

    iq = ET.fromstring(
        "<iq xmlns='jabber:client' type='set' id='123'>"
        "<bind xmlns='urn:ietf:params:xml:ns:xmpp-bind'><resource>r</resource></bind>"
        "</iq>"
    )
    result = await negotiator.handle_open_stream(iq)

    assert result == Signal.DONE
    response = ET.fromstring(written(negotiator)[0])
    assert response.attrib["id"] == "123" and response.attrib["type"] == "result"
    bound = JID(response.find(f"{BIND}bind/{BIND}jid").text)
    assert bound.bare() == "user@localhost" and bound.resource
    negotiator._connection_manager.set_jid.assert_awaited_once_with(
        PEER, bound, negotiator._transport
    )


async def test_resource_bind_rejects_other_stanzas(setup):
    negotiator = setup
    negotiator._stage = Stage.BIND

    await negotiator.handle_open_stream(
        ET.fromstring("<iq xmlns='jabber:client' type='get' id='1'/>")
    )

    assert b"not-authorized" in written(negotiator)[0]
    negotiator._connection_manager.close.assert_awaited_once_with(PEER)
