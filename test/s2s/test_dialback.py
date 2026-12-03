"""Server Dialback (XEP-0220): keys and the stream negotiation on both sides."""

import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pyjabber import AppConfig
from pyjabber.stream.negotiators.ServerIncomingStreamNegotiator import (
    ServerIncomingStreamNegotiator,
)
from pyjabber.stream.negotiators.ServerStreamNegotiator import (
    SASL_NS,
    StreamServerNegotiator,
)
from pyjabber.stream.server import dialback
from pyjabber.stream.utils.Enums import Signal, Stage
from pyjabber.stream.utils.Stream import DIALBACK_NS
from test.s2s.conftest import HOST, REMOTE, app_config, open_transport, written
from test.s2s.test_server_incoming_negotiator import header
from test.s2s.test_server_outgoing_negotiator import (
    features,
    mechanisms,
    negotiate_tls,
)

PEER = ("127.0.0.1", 40000)
OUT_PEER = ("127.0.0.1", 5269)  # the one of negotiate_tls
STANZAS = "urn:ietf:params:xml:ns:xmpp-stanzas"
INCOMING = "pyjabber.stream.negotiators.ServerIncomingStreamNegotiator"
OUTGOING = "pyjabber.stream.negotiators.ServerStreamNegotiator"


@pytest.fixture
def dialback_config(monkeypatch):
    config = app_config(s2s_dialback=True, s2s_routes={REMOTE: ("10.0.0.2", 5269)})
    monkeypatch.setattr(AppConfig, "app_config", config)
    return config


def db(name, from_, to, text=None, **attrib):
    elem = ET.Element(f"{{{DIALBACK_NS}}}{name}", {"from": from_, "to": to, **attrib})
    elem.text = text
    return elem


def parse(data: bytes) -> ET.Element:
    return ET.fromstring(data)


# Keys (XEP-0185)


def test_key_of_the_xep_0185_example():
    key = dialback.make_key(
        "xmpp.example.com", "example.org", "D60000229F", secret=b"s3cr3tf0rd14lb4ck"
    )
    assert key == "37c69b1cf07a3f67c04a5ef5902fa5114f2c76fe4a2686482ba5b89323075643"


def test_keys_depend_on_the_domains_and_the_stream():
    key = dialback.make_key(HOST, REMOTE, "id1")
    assert dialback.is_valid_key(key, HOST, REMOTE, "id1")
    assert dialback.is_valid_key(f" {key}\n", HOST, REMOTE, "id1")
    for other in [(REMOTE, HOST, "id1"), (HOST, REMOTE, "id2"), (HOST, "c", "id1")]:
        assert not dialback.is_valid_key(key, *other)
    assert not dialback.is_valid_key(None, HOST, REMOTE, "id1")
    assert not dialback.is_valid_key("", HOST, REMOTE, "id1")


def test_elements_declare_their_namespace():
    elem = parse(dialback.result(HOST, REMOTE, "k<'>"))
    assert elem.tag == dialback.RESULT
    assert elem.attrib == {"from": HOST, "to": REMOTE}
    assert elem.text == "k<'>"

    elem = parse(dialback.result_answer(HOST, REMOTE, "error", "item-not-found"))
    assert elem.attrib["type"] == "error"
    assert elem.find(f"error/{{{STANZAS}}}item-not-found") is not None

    elem = parse(dialback.verify_answer(HOST, REMOTE, "s1", valid=False))
    assert elem.tag == dialback.VERIFY
    assert elem.attrib == {"from": HOST, "to": REMOTE, "id": "s1", "type": "invalid"}


# Receiving and authoritative server (incoming streams)


@pytest.fixture
def incoming(dialback_config):
    with patch("pyjabber.stream.negotiators.StreamNegotiator.ConnectionManager"):
        negotiator = ServerIncomingStreamNegotiator(
            open_transport(PEER), MagicMock(), MagicMock(), MagicMock()
        )
    negotiator._connection_manager = AsyncMock()
    return negotiator


async def after_tls(negotiator):
    """Stream restarted after TLS: answered, with the dialback feature."""
    negotiator._stage = Stage.SSL
    negotiator._from_claim = REMOTE
    await negotiator.handle_open_stream(header())
    response, feats = written(negotiator._transport)
    negotiator._transport.write.reset_mock()
    return response, feats


async def test_incoming_offers_dialback_instead_of_sasl(incoming):
    response, feats = await after_tls(incoming)

    assert b"xmlns:db='jabber:server:dialback'" in response
    assert f"id='{incoming._stream_id}'".encode() in response
    assert (
        f'<dialback xmlns="{dialback.FEATURE_NS}"><errors /></dialback>'.encode()
        in feats
    )
    assert b"mechanisms" not in feats
    assert incoming._stage == Stage.SASL


async def test_incoming_valid_key(incoming, dialback_config):
    await after_tls(incoming)
    with patch(f"{INCOMING}.dialback.verify", new_callable=AsyncMock) as verify:
        verify.return_value = True
        result = await incoming.handle_open_stream(db("result", REMOTE, HOST, "key"))

    assert result == Signal.DONE
    assert verify.await_args.args == (
        HOST,
        REMOTE,
        incoming._stream_id,
        "key",
        dialback_config.ssl_context_s2s,
        dialback_config.s2s_routes,
        dialback_config.family,
    )
    (answer,) = written(incoming._transport)
    assert parse(answer).attrib == {"from": HOST, "to": REMOTE, "type": "valid"}
    incoming._connection_manager.set_host_server_incoming.assert_awaited_once_with(
        PEER, REMOTE
    )


@pytest.mark.parametrize(
    "outcome, type_",
    [(False, "invalid"), (dialback.DialbackError("down"), "error")],
    ids=["invalid", "unverifiable"],
)
async def test_incoming_rejected_key(incoming, outcome, type_):
    await after_tls(incoming)
    with patch(f"{INCOMING}.dialback.verify", new_callable=AsyncMock) as verify:
        if isinstance(outcome, Exception):
            verify.side_effect = outcome
        else:
            verify.return_value = outcome
        result = await incoming.handle_open_stream(db("result", REMOTE, HOST, "key"))

    assert result == Signal.FORCE_CLOSE
    assert parse(written(incoming._transport)[0]).attrib["type"] == type_
    incoming._connection_manager.set_host_server_incoming.assert_not_awaited()
    incoming._connection_manager.close_server_incoming.assert_awaited_once_with(PEER)


@pytest.mark.parametrize(
    "from_, to, condition",
    [("evil.test", HOST, "not-acceptable"), (REMOTE, "other.test", "item-not-found")],
    ids=["other-domain", "unknown-host"],
)
async def test_incoming_result_for_wrong_domains(incoming, from_, to, condition):
    await after_tls(incoming)
    with patch(f"{INCOMING}.dialback.verify", new_callable=AsyncMock) as verify:
        await incoming.handle_open_stream(db("result", from_, to, "key"))

    verify.assert_not_awaited()
    answer = parse(written(incoming._transport)[0])
    assert answer.find(f"error/{{{STANZAS}}}{condition}") is not None
    incoming._connection_manager.close_server_incoming.assert_awaited_once_with(PEER)


async def test_incoming_requires_dialback(incoming):
    await after_tls(incoming)
    await incoming.handle_open_stream(
        ET.Element(f"{{{SASL_NS}}}auth", {"mechanism": "EXTERNAL"})
    )
    assert b"<not-authorized" in written(incoming._transport)[-1]
    incoming._connection_manager.close_server_incoming.assert_awaited_once()


@pytest.mark.parametrize("valid", [True, False])
async def test_authoritative_answers_verify(incoming, valid):
    # REMOTE (the receiving server) asks whether HOST generated this key
    await after_tls(incoming)
    key = dialback.make_key(REMOTE, HOST, "s1") if valid else "forged"
    await incoming.handle_open_stream(db("verify", REMOTE, HOST, key, id="s1"))

    (answer,) = written(incoming._transport)
    assert parse(answer).attrib == {
        "from": HOST,
        "to": REMOTE,
        "id": "s1",
        "type": "valid" if valid else "invalid",
    }


async def test_authoritative_rejects_keys_of_other_domains(incoming):
    await after_tls(incoming)
    key = dialback.make_key(REMOTE, "other.test", "s1")
    await incoming.handle_open_stream(db("verify", REMOTE, "other.test", key, id="s1"))
    assert parse(written(incoming._transport)[0]).attrib["type"] == "invalid"


# Originating server (outgoing streams)


@pytest.fixture
def outgoing(dialback_config):
    parser = MagicMock()
    parser.remote_host = REMOTE
    parser.remote_stream_id = "remote-id"
    with patch("pyjabber.stream.negotiators.StreamNegotiator.ConnectionManager"):
        negotiator = StreamServerNegotiator(
            open_transport(OUT_PEER), MagicMock(), parser, MagicMock()
        )
    negotiator._connection_manager = AsyncMock()
    return negotiator


def dialback_feature():
    return dialback.feature()


async def test_outgoing_uses_dialback_when_offered(outgoing, dialback_config):
    transport = await negotiate_tls(outgoing, dialback_config)
    feats = ET.fromstring(ET.tostring(features(dialback_feature())))

    assert await outgoing.handle_open_stream(feats) is None
    (sent,) = written(transport)
    sent = parse(sent)
    assert sent.tag == dialback.RESULT
    assert sent.attrib == {"from": HOST, "to": REMOTE}
    # Receiving server, originating server, and the id of the remote stream
    assert dialback.is_valid_key(sent.text, REMOTE, HOST, "remote-id")

    answer = db("result", REMOTE, HOST, type="valid")
    assert await outgoing.handle_open_stream(answer) == Signal.DONE
    outgoing._connection_manager.set_server_ready.assert_awaited_once_with(OUT_PEER)


async def test_outgoing_falls_back_to_dialback_if_sasl_fails(outgoing, dialback_config):
    transport = await negotiate_tls(outgoing, dialback_config)
    feats = ET.fromstring(
        ET.tostring(features(mechanisms("EXTERNAL"), dialback_feature()))
    )

    await outgoing.handle_open_stream(feats)
    assert b"mechanism='EXTERNAL'" in written(transport)[0]

    await outgoing.handle_open_stream(ET.Element(f"{{{SASL_NS}}}failure"))
    assert parse(written(transport)[1]).tag == dialback.RESULT


@pytest.mark.parametrize("type_", ["invalid", "error"])
async def test_outgoing_rejected_dialback_closes_the_stream(
    outgoing, dialback_config, type_
):
    await negotiate_tls(outgoing, dialback_config)
    await outgoing.handle_open_stream(
        ET.fromstring(ET.tostring(features(dialback_feature())))
    )
    result = await outgoing.handle_open_stream(db("result", REMOTE, HOST, type=type_))
    assert result == Signal.FORCE_CLOSE
    outgoing._protocol.close_stream.assert_called_once()
    outgoing._connection_manager.set_server_ready.assert_not_awaited()


async def test_outgoing_without_dialback_enabled_ignores_the_feature(
    outgoing, dialback_config, monkeypatch
):
    monkeypatch.setattr(AppConfig, "app_config", app_config())
    await negotiate_tls(outgoing, AppConfig.app_config)
    result = await outgoing.handle_open_stream(
        ET.fromstring(ET.tostring(features(dialback_feature())))
    )
    assert result == Signal.FORCE_CLOSE  # SASL EXTERNAL not offered
