"""Certificates and S2S trust set up by the Server on start."""

import hashlib
import ssl
from unittest.mock import patch

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.x509.oid import ExtendedKeyUsageOID

from pyjabber import AppConfig
from pyjabber.network import CertGenerator as CG
from pyjabber.server import Server
from pyjabber.server_parameters import Parameters
from test.network.test_CertGenerator import BOTH, issue

HOST = "a.test"


@pytest.fixture(autouse=True)
def isolated():
    previous = AppConfig.app_config
    with patch("pyjabber.server.setup_query_local_ip", return_value=None):
        yield
    if AppConfig.app_config is not previous and AppConfig.app_config is not None:
        AppConfig.app_config.process_pool_exe.shutdown(wait=False)
    AppConfig.app_config = previous


def make_server(cert_path, **parameters) -> Server:
    return Server(Parameters(host=HOST, cert_path=str(cert_path), **parameters))


def fingerprint(path):
    with open(path, "rb") as f:
        return x509.load_pem_x509_certificate(f.read()).fingerprint(hashes.SHA256())


def trusted(context: ssl.SSLContext):
    return {
        hashlib.sha256(der).digest() for der in context.get_ca_certs(binary_form=True)
    }


def s2s_contexts():
    return (
        AppConfig.app_config.ssl_context_s2s,
        AppConfig.app_config.ssl_context_s2s_incoming,
    )


def test_generates_a_local_ca_and_the_host_cert(tmp_path):
    make_server(tmp_path)

    assert (tmp_path / CG.CA_CERT).is_file()
    assert CG.check_hostname_cert_exists(HOST, str(tmp_path))


def test_the_local_ca_is_not_trusted_for_s2s(tmp_path):
    make_server(tmp_path)

    local_ca = fingerprint(tmp_path / CG.CA_CERT)
    for context in s2s_contexts():
        assert local_ca not in trusted(context)
    assert AppConfig.app_config.ssl_context_s2s.verify_mode == ssl.CERT_REQUIRED
    assert AppConfig.app_config.ssl_context_s2s.check_hostname


def test_trusts_the_cas_given(tmp_path):
    ca_path = tmp_path / "ca"
    ca_path.mkdir()
    CG.generate_ca(str(ca_path))
    ca_file = ca_path / CG.CA_CERT
    (tmp_path / "certs").mkdir()

    make_server(tmp_path / "certs", s2s_trusted_cas=[str(ca_file)])

    for context in s2s_contexts():
        assert fingerprint(ca_file) in trusted(context)


def test_rejects_trusting_the_published_ca(tmp_path, monkeypatch):
    ca_path = tmp_path / "ca"
    ca_path.mkdir()
    CG.generate_ca(str(ca_path))
    ca_file = ca_path / CG.CA_CERT
    monkeypatch.setattr(
        CG, "PUBLISHED_CA_FINGERPRINTS", frozenset({fingerprint(ca_file)})
    )
    (tmp_path / "certs").mkdir()

    with pytest.raises(SystemExit):
        make_server(tmp_path / "certs", s2s_trusted_cas=[str(ca_file)])


def test_replaces_the_published_ca_and_its_host_cert(tmp_path, monkeypatch):
    make_server(tmp_path)
    old_ca = fingerprint(tmp_path / CG.CA_CERT)
    old_host = fingerprint(tmp_path / f"{HOST}_cert.pem")
    monkeypatch.setattr(CG, "PUBLISHED_CA_FINGERPRINTS", frozenset({old_ca}))

    make_server(tmp_path)

    assert fingerprint(tmp_path / CG.CA_CERT) != old_ca
    assert fingerprint(tmp_path / f"{HOST}_cert.pem") != old_host
    assert CG.check_hostname_cert_exists(HOST, str(tmp_path))


def test_missing_cert_path(tmp_path):
    with pytest.raises(SystemExit):
        make_server(tmp_path / "missing")


def test_default_cert_path_is_the_data_dir(pyjabber_home):
    Server(Parameters(host=HOST))

    cert_path = pyjabber_home / "certs"
    assert AppConfig.app_config.cert_path == str(cert_path)
    assert (cert_path / CG.CA_CERT).is_file()
    assert CG.check_hostname_cert_exists(HOST, str(cert_path))


def test_own_certificate(tmp_path, pyjabber_home):
    cert_file, key_file = issue(tmp_path, [HOST], eku=BOTH)

    with patch("pyjabber.server.logger") as log:
        Server(Parameters(host=HOST, cert_file=cert_file, key_file=key_file))

    log.warning.assert_not_called()
    # Nothing generated
    assert not (pyjabber_home / "certs").exists()
    with open(cert_file, "rb") as f:
        own = x509.load_pem_x509_certificates(f.read())[0]
    # The server contexts (C2S, incoming S2S) present it; the outgoing S2S one is
    # built by the same code as the incoming one.
    for context in (
        AppConfig.app_config.ssl_context,
        AppConfig.app_config.ssl_context_s2s_incoming,
    ):
        assert presented_cert(context) == own


def test_own_certificate_problems_are_logged(tmp_path):
    cert_file, key_file = issue(tmp_path, ["other.org"])

    with patch("pyjabber.server.logger") as log:
        Server(Parameters(host=HOST, cert_file=cert_file, key_file=key_file))

    warnings = " ".join(str(c.args[0]) for c in log.warning.call_args_list)
    assert f"not valid for {HOST}" in warnings
    assert "clientAuth" in warnings


@pytest.mark.parametrize("given", ["cert_file", "key_file"])
def test_own_certificate_needs_cert_and_key(tmp_path, given):
    cert_file, key_file = issue(tmp_path, [HOST], eku=BOTH)
    files = {"cert_file": cert_file, "key_file": key_file}
    with pytest.raises(SystemExit):
        Server(Parameters(host=HOST, **{given: files[given]}))


def test_own_certificate_with_another_key(tmp_path):
    cert_file, _ = issue(tmp_path, [HOST], eku=BOTH)
    _, other_key = issue(tmp_path, [HOST], eku=BOTH)
    with pytest.raises(SystemExit):
        Server(Parameters(host=HOST, cert_file=cert_file, key_file=other_key))


def presented_cert(server_context: ssl.SSLContext) -> x509.Certificate:
    """The certificate a TLS handshake against ``server_context`` presents."""
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.check_hostname = False
    client.verify_mode = ssl.CERT_NONE
    c_in, c_out, s_in, s_out = (ssl.MemoryBIO() for _ in range(4))
    client_side = client.wrap_bio(c_in, c_out)
    server_side = server_context.wrap_bio(s_in, s_out, server_side=True)
    for _ in range(10):
        done = True
        for side, out, peer_in in (
            (client_side, c_out, s_in),
            (server_side, s_out, c_in),
        ):
            try:
                side.do_handshake()
            except ssl.SSLWantReadError:
                done = False
            peer_in.write(out.read())
        if done:
            der = client_side.getpeercert(binary_form=True)
            return x509.load_der_x509_certificate(der)
    raise AssertionError("no handshake")


@pytest.mark.parametrize("client_auth", [True, False])
def test_dialback_contexts(tmp_path, client_auth):
    eku = BOTH if client_auth else (ExtendedKeyUsageOID.SERVER_AUTH,)
    cert_file, key_file = issue(tmp_path, [HOST], eku=eku)

    with patch.object(
        Server, "_s2s_ssl_context", wraps=Server._s2s_ssl_context
    ) as contexts:
        Server(
            Parameters(
                host=HOST, cert_file=cert_file, key_file=key_file, s2s_dialback=True
            )
        )

    config = AppConfig.app_config
    assert config.s2s_dialback
    # The certificate of the remote servers is not requested (dialback instead)
    assert config.ssl_context_s2s_incoming.verify_mode == ssl.CERT_NONE
    # The one of the remote server is still checked in the connections it opens
    assert config.ssl_context_s2s.verify_mode == ssl.CERT_REQUIRED
    assert config.ssl_context_s2s.check_hostname
    # Its own certificate is only presented as a TLS client if valid for that
    presented = {c.args[0]: c.args[1] for c in contexts.call_args_list}
    assert presented[ssl.Purpose.SERVER_AUTH] == (cert_file if client_auth else None)
    assert presented[ssl.Purpose.CLIENT_AUTH] == cert_file


def test_without_dialback_the_certificate_is_requested(tmp_path):
    make_server(tmp_path)
    assert not AppConfig.app_config.s2s_dialback
    assert AppConfig.app_config.ssl_context_s2s_incoming.verify_mode == (
        ssl.CERT_OPTIONAL
    )
