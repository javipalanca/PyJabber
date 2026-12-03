"""Negotiation of the streams opened to remote servers (initiating entity)."""

import ssl
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pyjabber.stream.negotiators.ServerStreamNegotiator import (
    SASL_NS,
    STREAMS_NS,
    TLS_NS,
    StreamServerNegotiator,
)
from pyjabber.stream.utils.Enums import Signal
from test.s2s.conftest import REMOTE, open_transport, written

MODULE = "pyjabber.stream.negotiators.ServerStreamNegotiator"
PEER = ("127.0.0.1", 5269)


def features(*children):
    element = ET.Element(f"{{{STREAMS_NS}}}features")
    for child in children:
        element.append(child)
    return element


def starttls():
    return ET.Element(f"{{{TLS_NS}}}starttls")


def mechanisms(*names):
    element = ET.Element(f"{{{SASL_NS}}}mechanisms")
    for name in names:
        ET.SubElement(element, f"{{{SASL_NS}}}mechanism").text = name
    return element


@pytest.fixture
def negotiator(config):
    parser = MagicMock()
    parser.remote_host = REMOTE
    with (
        patch("pyjabber.stream.negotiators.StreamNegotiator.ConnectionManager"),
        patch(f"{MODULE}.get_queue", create=True),
    ):
        negotiator = StreamServerNegotiator(
            open_transport(PEER), MagicMock(), parser, MagicMock()
        )
    negotiator._connection_manager = AsyncMock()
    return negotiator


async def negotiate_tls(negotiator, config):
    await negotiator.handle_open_stream(features(starttls()))
    assert written(negotiator._transport) == [f"<starttls xmlns='{TLS_NS}'/>".encode()]

    new_transport = open_transport(PEER)
    loop = MagicMock()
    loop.start_tls = AsyncMock(return_value=new_transport)
    with patch(f"{MODULE}.asyncio.get_running_loop", return_value=loop):
        assert (
            await negotiator.handle_open_stream(ET.Element(f"{{{TLS_NS}}}proceed"))
            is None
        )

    kwargs = loop.start_tls.await_args.kwargs
    assert kwargs["sslcontext"] is config.ssl_context_s2s
    assert kwargs["server_hostname"] == REMOTE  # certificate checked against it
    negotiator._connection_manager.update_transport_server.assert_awaited_once_with(
        new_transport, PEER
    )
    negotiator._parser.reset_stack.assert_called_once()  # new stream header
    return new_transport


async def test_full_negotiation(negotiator, config):
    transport = await negotiate_tls(negotiator, config)

    await negotiator.handle_open_stream(features(mechanisms("EXTERNAL")))
    assert written(transport) == [
        f"<auth xmlns='{SASL_NS}' mechanism='EXTERNAL'>=</auth>".encode()
    ]

    await negotiator.handle_open_stream(ET.Element(f"{{{SASL_NS}}}success"))
    assert negotiator._parser.reset_stack.call_count == 2

    assert await negotiator.handle_open_stream(features()) == Signal.DONE
    negotiator._connection_manager.set_server_ready.assert_awaited_once_with(PEER)


@pytest.mark.parametrize(
    "steps",
    [
        [features(mechanisms("EXTERNAL"))],  # no STARTTLS
        ["tls", features(mechanisms("PLAIN"))],  # no SASL EXTERNAL
        ["tls", ET.Element(f"{{{SASL_NS}}}failure")],
        [ET.Element(f"{{{STREAMS_NS}}}error")],
    ],
    ids=["no-starttls", "no-external", "sasl-failure", "stream-error"],
)
async def test_negotiation_failures_close_the_stream(negotiator, config, steps):
    for step in steps:
        if step == "tls":
            await negotiate_tls(negotiator, config)
            continue
        result = await negotiator.handle_open_stream(step)

    assert result == Signal.FORCE_CLOSE
    negotiator._protocol.close_stream.assert_called_once()
    negotiator._connection_manager.set_server_ready.assert_not_awaited()


async def test_tls_error_closes_the_stream(negotiator):
    await negotiator.handle_open_stream(features(starttls()))
    error = ssl.SSLCertVerificationError("certificate verify failed")
    loop = MagicMock()
    loop.start_tls = AsyncMock(side_effect=error)
    with patch(f"{MODULE}.asyncio.get_running_loop", return_value=loop):
        result = await negotiator.handle_open_stream(ET.Element(f"{{{TLS_NS}}}proceed"))
    assert result == Signal.FORCE_CLOSE
    # The protocol is told directly: Python < 3.11 does not call connection_lost
    negotiator._protocol.tls_failed.assert_called_once_with(error)
