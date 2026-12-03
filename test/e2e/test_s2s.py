"""
Server-to-server federation (RFC 6120 §13, XEP-0178): two pyjabber servers, on
different domains, authenticate each other with SASL EXTERNAL and the certificates
they generate, and route messages, IQs and presences of their users.
"""

import asyncio
import ssl
import sys

import pytest
from cryptography.x509.oid import ExtendedKeyUsageOID

from pyjabber.stream.server import dialback
from test.e2e.clients import Client
from test.e2e.servers import free_port
from test.network.test_CertGenerator import BOTH, issue

A = "server-a.test"
B = "server-b.test"
STANZAS = "urn:ietf:params:xml:ns:xmpp-stanzas"
STREAMS_NS = "http://etherx.jabber.org/streams"


@pytest.fixture
async def federation(start_servers):
    """alice@server-a.test and bob@server-b.test online, on federated servers."""
    server_a, server_b = start_servers({A: {}, B: {}})
    alice = Client(f"alice@{A}")
    bob = Client(f"bob@{B}")
    await alice.start(server_a.client_port)
    await bob.start(server_b.client_port)

    yield server_a, server_b, alice, bob

    for client in (alice, bob):
        await client.stop()


async def test_messages_in_both_directions(federation):
    *_, alice, bob = federation

    alice.send_message(mto=f"bob@{B}", mbody="hello bob", mtype="chat")
    message = await bob.next_message(from_=str(alice.boundjid))
    assert message["body"] == "hello bob"
    assert message["to"] == f"bob@{B}"

    bob.send_message(mto=alice.boundjid, mbody="hi alice", mtype="chat")
    message = await alice.next_message(from_=str(bob.boundjid))
    assert message["body"] == "hi alice"


async def test_iq_to_a_remote_server_and_a_remote_user(federation):
    *_, alice, bob = federation

    # XEP-0199: answered by server-b.test, back through its own stream to server-a
    rtt = await alice.plugin["xep_0199"].ping(jid=B, timeout=15)
    assert rtt is not None

    # to a full JID: delivered to bob, whose answer is routed back to alice
    rtt = await alice.plugin["xep_0199"].ping(jid=bob.boundjid, timeout=15)
    assert rtt is not None


async def test_presence_subscription_and_broadcast(federation):
    *_, alice, bob = federation

    alice.send_presence(pto=f"bob@{B}", ptype="subscribe")
    request = await bob.next_presence(type="subscribe")
    assert request["from"] == f"alice@{A}"

    bob.send_presence(pto=f"alice@{A}", ptype="subscribed")
    await alice.next_presence(type="subscribed", from_=f"bob@{B}")
    # RFC 6121 §3.1.5: followed by the presence of bob's available resources
    await alice.next_presence(type="available", from_=str(bob.boundjid))

    await alice.get_roster()
    assert alice.client_roster[f"bob@{B}"]["subscription"] == "to"

    bob.send_presence(pstatus="busy", pshow="dnd")
    presence = await alice.next_presence(type="available", from_=str(bob.boundjid))
    assert presence["status"] == "busy"
    assert presence["show"] == "dnd"

    await bob.stop()
    await alice.next_presence(type="unavailable", from_=str(bob.boundjid))


async def test_initial_presence_probes_the_remote_contacts(federation):
    server_a, server_b, alice, bob = federation

    alice.send_presence(pto=f"bob@{B}", ptype="subscribe")
    await bob.next_presence(type="subscribe")
    bob.send_presence(pto=f"alice@{A}", ptype="subscribed")
    await alice.next_presence(type="subscribed")

    # A new resource of alice: server-a probes bob, server-b answers for him
    tablet = Client(f"alice@{A}")
    await tablet.start(server_a.client_port)
    try:
        await tablet.next_presence(type="available", from_=str(bob.boundjid))
    finally:
        await tablet.stop()


async def test_subscription_cancelled_by_the_remote_contact(federation):
    *_, alice, bob = federation

    alice.send_presence(pto=f"bob@{B}", ptype="subscribe")
    await bob.next_presence(type="subscribe")
    bob.send_presence(pto=f"alice@{A}", ptype="unsubscribed")

    await alice.next_presence(type="unsubscribed", from_=f"bob@{B}")
    await alice.get_roster()
    item = alice.client_roster[f"bob@{B}"]
    assert item["subscription"] == "none"
    assert not item["pending_out"]


async def test_message_to_an_unreachable_server_is_returned(start_servers):
    # down.test is routed to a port where nobody listens
    (server_a,) = start_servers(
        {A: {"s2s_routes": {"down.test": ("127.0.0.1", free_port())}}},
        federate=False,
    )
    alice = Client(f"alice@{A}")
    await alice.start(server_a.client_port)
    try:
        alice.send_message(mto="carol@down.test", mbody="anyone?", mtype="chat")
        error = await alice.next_message(type="error")
        assert error["from"] == "carol@down.test"
        assert error["error"]["condition"] == "service-unavailable"
        assert error["body"] == "anyone?"
    finally:
        await alice.stop()


async def test_servers_that_do_not_trust_each_other_do_not_federate(start_servers):
    # Each server signs its certificate with its own local CA, which the other one
    # does not trust: the TLS negotiation fails and the message is returned.
    server_a, server_b = start_servers({A: {}, B: {}}, trust=False)
    alice = Client(f"alice@{A}")
    bob = Client(f"bob@{B}")
    await alice.start(server_a.client_port)
    await bob.start(server_b.client_port)
    try:
        alice.send_message(mto=f"bob@{B}", mbody="hello?", mtype="chat")
        error = await alice.next_message(type="error")
        assert error["from"] == f"bob@{B}"
        assert error["error"]["condition"] == "service-unavailable"
        assert bob.messages.empty()
        assert "CERTIFICATE_VERIFY_FAILED" in server_a.log()
    finally:
        for client in (alice, bob):
            await client.stop()


def own_certificates(tmp_path, eku):
    """Certificates from a "public" CA, given with cert_file/key_file."""
    pki = tmp_path / "pki"
    pki.mkdir(exist_ok=True)
    domains = {}
    for domain in (A, B):
        cert_file, key_file = issue(pki, [domain], eku=eku)
        domains[domain] = {
            "cert_file": cert_file,
            "key_file": key_file,
            # The system CAs would already trust a real public CA
            "s2s_trusted_cas": [str(pki / "public-ca" / "ca_cert.pem")],
        }
    return domains


async def test_federation_with_own_certificates(start_servers, tmp_path):
    server_a, server_b = start_servers(own_certificates(tmp_path, BOTH), trust=False)
    alice = Client(f"alice@{A}")
    bob = Client(f"bob@{B}")
    await alice.start(server_a.client_port)
    await bob.start(server_b.client_port)
    try:
        alice.send_message(mto=f"bob@{B}", mbody="hi", mtype="chat")
        message = await bob.next_message(type="chat")
        assert message["body"] == "hi"
    finally:
        for client in (alice, bob):
            await client.stop()


async def test_certificates_without_client_auth_do_not_federate(
    start_servers, tmp_path
):
    # Like the certificates of Let's Encrypt since 2026: the remote server rejects
    # them in the connections this server opens (it is their TLS client).
    server_a, server_b = start_servers(
        own_certificates(tmp_path, [ExtendedKeyUsageOID.SERVER_AUTH]), trust=False
    )
    assert "clientAuth" in server_a.log()  # warned on start
    alice = Client(f"alice@{A}")
    await alice.start(server_a.client_port)
    try:
        alice.send_message(mto=f"bob@{B}", mbody="hello?", mtype="chat")
        error = await alice.next_message(type="error")
        assert error["error"]["condition"] == "service-unavailable"
        # "unsupported ..." with OpenSSL 1.1, "unsuitable ..." with OpenSSL 3
        log = server_b.log()
        assert "unsuitable certificate purpose" in log or (
            "unsupported certificate purpose" in log
        )
    finally:
        await alice.stop()


def dialback_domains(tmp_path, enabled=(A, B)):
    """Certificates without clientAuth (Let's Encrypt like), with dialback."""
    domains = own_certificates(tmp_path, [ExtendedKeyUsageOID.SERVER_AUTH])
    for domain in enabled:
        domains[domain]["s2s_dialback"] = True
    return domains


async def test_dialback_federates_certificates_without_client_auth(
    start_servers, tmp_path
):
    server_a, server_b = start_servers(dialback_domains(tmp_path), trust=False)
    alice = Client(f"alice@{A}")
    bob = Client(f"bob@{B}")
    await alice.start(server_a.client_port)
    await bob.start(server_b.client_port)
    try:
        alice.send_message(mto=f"bob@{B}", mbody="hi bob", mtype="chat")
        message = await bob.next_message(type="chat")
        assert message["body"] == "hi bob"

        bob.send_message(mto=f"alice@{A}", mbody="hi alice", mtype="chat")
        message = await alice.next_message(type="chat")
        assert message["body"] == "hi alice"

        # Each one checked the key of the other with its authoritative server
        for server, remote in ((server_a, B), (server_b, A)):
            assert f"Remote server <{remote}> authenticated (Server Dialback)" in (
                server.log()
            )
    finally:
        for client in (alice, bob):
            await client.stop()


async def test_dialback_needs_both_servers(start_servers, tmp_path):
    server_a, server_b = start_servers(
        dialback_domains(tmp_path, enabled=[A]), trust=False
    )
    alice = Client(f"alice@{A}")
    await alice.start(server_a.client_port)
    try:
        alice.send_message(mto=f"bob@{B}", mbody="hello?", mtype="chat")
        error = await alice.next_message(type="error")
        assert error["error"]["condition"] == "service-unavailable"
    finally:
        await alice.stop()


async def read_until(reader, marker: bytes, timeout: float = 15) -> bytes:
    data = b""
    while marker not in data:
        chunk = await asyncio.wait_for(reader.read(4096), timeout)
        if not chunk:
            raise ConnectionError(f"closed before {marker!r}: {data!r}")
        data += chunk
    return data


@pytest.mark.skipif(
    sys.version_info < (3, 11), reason="StreamWriter.start_tls needs Python 3.11"
)
async def test_dialback_key_of_a_forged_domain_is_invalid(start_servers, tmp_path):
    # A forger claims to be server-a.test in a stream to server-b.test, which asks
    # the real server-a.test: it did not generate that key.
    _, server_b = start_servers(dialback_domains(tmp_path), trust=False)

    reader, writer = await asyncio.open_connection("127.0.0.1", server_b.server_port)
    header = (
        f"<stream:stream xmlns='jabber:server' xmlns:stream='{STREAMS_NS}' "
        f"xmlns:db='jabber:server:dialback' from='{A}' to='{B}' version='1.0'>"
    ).encode()
    no_check = ssl.create_default_context()
    no_check.check_hostname = False
    no_check.verify_mode = ssl.CERT_NONE
    try:
        writer.write(header)
        await read_until(reader, b"</stream:features>")
        writer.write(b"<starttls xmlns='urn:ietf:params:xml:ns:xmpp-tls'/>")
        await read_until(reader, b"proceed")
        await writer.start_tls(no_check)

        writer.write(header)
        data = await read_until(reader, b"</stream:features>")
        assert dialback.FEATURE_NS.encode() in data
        stream_id = data.split(b"id='", 1)[1].split(b"'", 1)[0].decode()
        key = dialback.make_key(B, A, stream_id, secret=b"not the secret of A")
        writer.write(dialback.result(A, B, key))

        data = await read_until(reader, b"type=")
        assert b'type="invalid"' in data
        assert "Invalid dialback key from <server-a.test>" in server_b.log()
    finally:
        writer.close()
