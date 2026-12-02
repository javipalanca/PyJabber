"""Certificates and S2S trust set up by the Server on start."""

import hashlib
import ssl
from unittest.mock import patch

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes

from pyjabber import AppConfig
from pyjabber.network import CertGenerator as CG
from pyjabber.server import Server
from pyjabber.server_parameters import Parameters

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
