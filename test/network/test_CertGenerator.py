import datetime
import os
import stat

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from pyjabber.network import CertGenerator as CG

HOST = "example.com"


def assert_owner_only(path):
    # Windows has no POSIX permission bits: os.stat reports 0o666/0o444 only
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def load(path) -> x509.Certificate:
    with open(path, "rb") as f:
        return x509.load_pem_x509_certificate(f.read())


@pytest.fixture
def cert_path(tmp_path):
    path = tmp_path / "certs"
    path.mkdir()
    return path


@pytest.fixture
def published_ca(cert_path, monkeypatch):
    """A CA in cert_path that pyjabber considers published (private key public)."""
    CG.generate_ca(str(cert_path))
    fingerprint = load(cert_path / CG.CA_CERT).fingerprint(hashes.SHA256())
    monkeypatch.setattr(CG, "PUBLISHED_CA_FINGERPRINTS", frozenset({fingerprint}))
    return cert_path / CG.CA_CERT


def test_generate_ca(cert_path):
    CG.generate_ca(str(cert_path))

    ca = load(cert_path / CG.CA_CERT)
    constraints = ca.extensions.get_extension_for_class(x509.BasicConstraints)
    assert constraints.critical and constraints.value.ca
    assert ca.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign
    assert ca.extensions.get_extension_for_class(x509.SubjectKeyIdentifier)
    ca.verify_directly_issued_by(ca)  # self-signed
    assert_owner_only(cert_path / CG.CA_KEY)


def test_each_ca_is_different(tmp_path):
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        CG.generate_ca(str(tmp_path / name))
    one, two = (load(tmp_path / n / CG.CA_CERT) for n in ("one", "two"))
    assert one.public_key() != two.public_key()


def test_ensure_ca_generates_a_missing_ca(cert_path):
    assert CG.ensure_ca(str(cert_path)) is True
    assert (cert_path / CG.CA_CERT).is_file()
    assert (cert_path / CG.CA_KEY).is_file()


def test_ensure_ca_keeps_an_existing_ca(cert_path):
    CG.generate_ca(str(cert_path))
    before = (cert_path / CG.CA_CERT).read_bytes()

    assert CG.ensure_ca(str(cert_path)) is False
    assert (cert_path / CG.CA_CERT).read_bytes() == before


def test_ensure_ca_replaces_the_published_ca(cert_path, published_ca):
    before = published_ca.read_bytes()

    assert CG.ensure_ca(str(cert_path)) is True
    assert published_ca.read_bytes() != before
    assert not CG.is_published_ca(load(published_ca))


def test_the_ca_published_with_old_versions_is_known():
    assert len(CG.PUBLISHED_CA_FINGERPRINTS) >= 1
    assert all(len(f) == 32 for f in CG.PUBLISHED_CA_FINGERPRINTS)


def test_generate_hostname_cert(cert_path):
    CG.generate_ca(str(cert_path))
    CG.generate_hostname_cert(HOST, str(cert_path))

    cert = load(cert_path / f"{HOST}_cert.pem")
    ca = load(cert_path / CG.CA_CERT)
    cert.verify_directly_issued_by(ca)

    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    assert san.value.get_values_for_type(x509.DNSName) == [HOST]
    assert not cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert ExtendedKeyUsageOID.SERVER_AUTH in eku
    assert ExtendedKeyUsageOID.CLIENT_AUTH in eku
    aki = cert.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value
    ski = ca.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
    assert aki.key_identifier == ski.digest

    key_file = cert_path / f"{HOST}_key.pem"
    assert_owner_only(key_file)
    key = serialization.load_pem_private_key(key_file.read_bytes(), password=None)
    assert key.public_key() == cert.public_key()


def test_check_hostname_cert_exists_missing_files(cert_path):
    CG.generate_ca(str(cert_path))
    assert CG.check_hostname_cert_exists(HOST, str(cert_path)) is False


def test_check_hostname_cert_exists_signed_by_the_local_ca(cert_path):
    CG.generate_ca(str(cert_path))
    CG.generate_hostname_cert(HOST, str(cert_path))
    assert CG.check_hostname_cert_exists(HOST, str(cert_path)) is True


def test_check_hostname_cert_exists_signed_by_another_ca(cert_path):
    CG.generate_ca(str(cert_path))
    CG.generate_hostname_cert(HOST, str(cert_path))
    # The CA changes (e.g. the published one is replaced): the cert must be redone
    CG.generate_ca(str(cert_path))
    assert CG.check_hostname_cert_exists(HOST, str(cert_path)) is False


def test_check_hostname_cert_exists_without_ca(cert_path):
    CG.generate_ca(str(cert_path))
    CG.generate_hostname_cert(HOST, str(cert_path))
    os.remove(cert_path / CG.CA_CERT)
    assert CG.check_hostname_cert_exists(HOST, str(cert_path)) is False


def test_check_trusted_cas(cert_path):
    CG.generate_ca(str(cert_path))
    ca_file = str(cert_path / CG.CA_CERT)
    assert CG.check_trusted_cas([]) == []
    assert CG.check_trusted_cas([ca_file]) == [ca_file]


def test_check_trusted_cas_rejects_the_published_ca(published_ca):
    with pytest.raises(CG.UntrustworthyCA):
        CG.check_trusted_cas([str(published_ca)])


def test_check_trusted_cas_missing_file(tmp_path):
    with pytest.raises(OSError):
        CG.check_trusted_cas([str(tmp_path / "missing.pem")])


def test_check_trusted_cas_not_a_certificate(tmp_path):
    path = tmp_path / "garbage.pem"
    path.write_text("not a certificate")
    with pytest.raises(ValueError):
        CG.check_trusted_cas([str(path)])


def issue(tmp_path, names, eku=(ExtendedKeyUsageOID.SERVER_AUTH,), days=(-1, 90)):
    """A certificate like the ones of a public CA, with its chain, and its key."""
    ca_path = tmp_path / "public-ca"
    if not ca_path.exists():
        ca_path.mkdir()
        CG.generate_ca(str(ca_path), name="Public CA")
    ca = load(ca_path / CG.CA_CERT)
    ca_key = serialization.load_pem_private_key(
        (ca_path / CG.CA_KEY).read_bytes(), password=None
    )
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "x")]))
        .issuer_name(ca.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + datetime.timedelta(days=days[0]))
        .not_valid_after(now + datetime.timedelta(days=days[1]))
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.public_key()), False
        )
    )
    if names:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(n) for n in names]), False
        )
    if eku is not None:
        builder = builder.add_extension(x509.ExtendedKeyUsage(list(eku)), False)
    cert = builder.sign(ca_key, hashes.SHA256())

    cert_file = tmp_path / f"fullchain-{len(list(tmp_path.iterdir()))}.pem"
    cert_file.write_bytes(
        cert.public_bytes(serialization.Encoding.PEM)
        + ca.public_bytes(serialization.Encoding.PEM)
    )
    key_file = tmp_path / f"privkey-{cert_file.stem}.pem"
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return str(cert_file), str(key_file)


BOTH = (ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH)


@pytest.mark.parametrize(
    "names",
    [[HOST], ["other.org", HOST.upper()], [f"*.{HOST}"]],
    ids=["exact", "case-insensitive", "wildcard"],
)
def test_check_own_cert_ok(tmp_path, names):
    host = f"xmpp.{HOST}" if names[0].startswith("*") else HOST
    cert_file, _ = issue(tmp_path, names, eku=BOTH)
    assert CG.check_own_cert(host, cert_file) == []


def test_check_own_cert_without_eku_is_ok(tmp_path):
    cert_file, _ = issue(tmp_path, [HOST], eku=None)
    assert CG.check_own_cert(HOST, cert_file) == []


@pytest.mark.parametrize(
    "names, host",
    [
        (["other.org"], HOST),
        ([], HOST),
        (["*.example.com"], "example.com"),  # a wildcard needs one more label
        (["*.example.com"], "a.b.example.com"),  # and only one
    ],
)
def test_check_own_cert_wrong_host(tmp_path, names, host):
    cert_file, _ = issue(tmp_path, names, eku=BOTH)
    (problem,) = CG.check_own_cert(host, cert_file)
    assert f"not valid for {host}" in problem


@pytest.mark.parametrize(
    "days, text", [((-90, -1), "expired"), ((1, 90), "not valid until")]
)
def test_check_own_cert_dates(tmp_path, days, text):
    cert_file, _ = issue(tmp_path, [HOST], eku=BOTH, days=days)
    (problem,) = CG.check_own_cert(HOST, cert_file)
    assert text in problem


def test_check_own_cert_without_client_auth(tmp_path):
    # Let's Encrypt certificates since 2026: serverAuth only
    cert_file, _ = issue(tmp_path, [HOST])
    (problem,) = CG.check_own_cert(HOST, cert_file)
    assert "clientAuth" in problem


@pytest.mark.parametrize(
    "eku, expected",
    [(BOTH, True), (None, True), ((ExtendedKeyUsageOID.SERVER_AUTH,), False)],
    ids=["both", "no-eku", "server-only"],
)
def test_has_client_auth(tmp_path, eku, expected):
    cert_file, _ = issue(tmp_path, [HOST], eku=eku)
    assert CG.has_client_auth(cert_file) is expected


def test_check_own_cert_unreadable(tmp_path):
    with pytest.raises(OSError):
        CG.check_own_cert(HOST, str(tmp_path / "missing.pem"))
    garbage = tmp_path / "garbage.pem"
    garbage.write_text("not a certificate")
    with pytest.raises(ValueError):
        CG.check_own_cert(HOST, str(garbage))
