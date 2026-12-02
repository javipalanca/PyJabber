"""Negotiation of the streams opened by remote servers (receiving entity)."""

import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pyjabber.stream.negotiators.ServerIncomingStreamNegotiator import (
    ServerIncomingStreamNegotiator,
)
from pyjabber.stream.utils.Enums import Signal, Stage
from test.s2s.conftest import HOST, REMOTE, open_transport, written

MODULE = "pyjabber.stream.negotiators.ServerIncomingStreamNegotiator"
PEER = ("127.0.0.1", 40000)
STREAMS = "http://etherx.jabber.org/streams"


def header(from_=REMOTE, to=HOST):
    attrib = {"version": "1.0"}
    if from_:
        attrib["from"] = from_
    if to:
        attrib["to"] = to
    return ET.Element(f"{{{STREAMS}}}stream", attrib=attrib)


@pytest.fixture
def negotiator(config):
    with patch("pyjabber.stream.negotiators.StreamNegotiator.ConnectionManager"):
        negotiator = ServerIncomingStreamNegotiator(
            open_transport(PEER), MagicMock(), MagicMock(), MagicMock()
        )
    negotiator._connection_manager = AsyncMock()
    return negotiator


async def test_stream_header_is_answered_in_the_server_namespace(negotiator):
    await negotiator.handle_open_stream(header())

    response, features = written(negotiator._transport)
    assert response.startswith(b"<stream:stream")
    assert f"from='{HOST}'".encode() in response
    assert f"to='{REMOTE}'".encode() in response
    assert b"xmlns='jabber:server'" in response
    assert b"starttls" in features
    assert negotiator._stage == Stage.OPENED


@pytest.mark.parametrize(
    "element", [header(from_=None), header(to="unknown.test")], ids=["no-from", "to"]
)
async def test_invalid_stream_headers_are_rejected(negotiator, element):
    await negotiator.handle_open_stream(element)
    assert b"<not-authorized" in written(negotiator._transport)[-1]
    negotiator._connection_manager.close_server_incoming.assert_awaited_once_with(PEER)


async def test_starttls_is_required(negotiator):
    await negotiator.handle_open_stream(header())
    await negotiator.handle_open_stream(ET.Element("{jabber:server}message"))
    negotiator._connection_manager.close_server_incoming.assert_awaited_once()


async def test_starttls_requests_the_certificate_of_the_remote_server(
    negotiator, config
):
    await negotiator.handle_open_stream(header())
    new_transport = open_transport(PEER)
    loop = MagicMock()
    order = []
    negotiator._parser.reset_stack.side_effect = lambda: order.append("reset")

    async def start_tls(**kwargs):
        order.append("start_tls")
        return new_transport

    loop.start_tls = AsyncMock(side_effect=start_tls)
    with patch(f"{MODULE}.asyncio.get_running_loop", return_value=loop):
        result = await negotiator.handle_open_stream(
            ET.Element("{urn:ietf:params:xml:ns:xmpp-tls}starttls")
        )

    assert result == Signal.RESET
    assert loop.start_tls.await_args.kwargs["sslcontext"] is (
        config.ssl_context_s2s_incoming
    )
    assert loop.start_tls.await_args.kwargs["server_side"] is True
    # The stack is cleared before the handshake: the next stream header can
    # arrive before start_tls returns.
    assert order == ["reset", "start_tls"]
    negotiator._connection_manager.update_transport_server_incoming.assert_awaited_once_with(  # noqa: E501
        new_transport, PEER
    )
    assert negotiator._stage == Stage.SSL


async def test_only_sasl_external_is_offered_after_tls(negotiator):
    negotiator._stage = Stage.SSL
    await negotiator.handle_open_stream(header())
    features = written(negotiator._transport)[-1]
    assert b"EXTERNAL" in features
    assert b"PLAIN" not in features
    assert negotiator._stage == Stage.SASL


async def test_sasl_external_success_authenticates_the_claimed_domain(negotiator):
    negotiator._stage = Stage.SSL
    await negotiator.handle_open_stream(header())

    with patch(f"{MODULE}.SASL") as sasl:
        sasl.return_value.feed = AsyncMock(return_value=Stage.AUTH)
        await negotiator.handle_open_stream(
            ET.Element("{urn:ietf:params:xml:ns:xmpp-sasl}auth")
        )

    assert sasl.call_args.kwargs["from_claim"] == REMOTE
    negotiator._connection_manager.set_host_server_incoming.assert_awaited_once_with(
        PEER, REMOTE
    )
    assert negotiator._stage == Stage.AUTH


async def test_in_band_registration_is_not_available_to_servers(negotiator):
    negotiator._stage = Stage.SSL
    await negotiator.handle_open_stream(header())
    await negotiator.handle_open_stream(ET.Element("{jabber:server}iq"))
    negotiator._connection_manager.close_server_incoming.assert_awaited_once()


async def test_restarted_stream_gets_empty_features(negotiator):
    negotiator._stage = Stage.AUTH
    negotiator._from_claim = REMOTE
    result = await negotiator.handle_open_stream(header())

    assert result == Signal.DONE
    # (the stream: prefix is declared by the stream header)
    features = written(negotiator._transport)[-1]
    assert features.startswith(b"<stream:features")
    assert features.endswith(b"/>")


async def test_restarted_stream_from_another_domain_is_rejected(negotiator):
    negotiator._stage = Stage.AUTH
    negotiator._from_claim = REMOTE
    assert await negotiator.handle_open_stream(header(from_="evil.test")) is None
    negotiator._connection_manager.close_server_incoming.assert_awaited_once()
