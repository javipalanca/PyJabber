"""
Certificates of the server.

Unless the administrator gives its own certificate (e.g. from a public CA), each
installation has its own certificate authority (CA), generated in the cert path on
the first start, which signs the certificate of the host. Earlier versions shipped a
CA whose private key is public: it is replaced by a local one, and the servers never
trust it.
"""

import datetime
import os
from typing import Iterable, List

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from loguru import logger

CA_CERT = "ca_cert.pem"
CA_KEY = "ca_key.pem"
VALIDITY = datetime.timedelta(days=365 * 10)

# SHA-256 of the CA shipped with pyjabber <= 0.4.x. Its private key is public (it
# was in the repository and in the package): anyone can sign certificates with it.
PUBLISHED_CA_FINGERPRINTS = frozenset(
    {
        bytes.fromhex(
            "FA061CE9007EF094851E3F99507B04E8C1E63743DF51903A815C53066D1C87DD"
        ),
    }
)


class UntrustworthyCA(ValueError):
    """A CA that cannot be trusted (e.g. one whose private key is public)."""


def is_published_ca(cert: x509.Certificate) -> bool:
    return cert.fingerprint(hashes.SHA256()) in PUBLISHED_CA_FINGERPRINTS


def _host_files(host: str, cert_path: str):
    return (
        os.path.join(cert_path, f"{host}_cert.pem"),
        os.path.join(cert_path, f"{host}_key.pem"),
    )


def _load_cert(path: str) -> x509.Certificate:
    with open(path, "rb") as f:
        return x509.load_pem_x509_certificate(f.read())


def _write_key(path: str, key: rsa.RSAPrivateKey):
    data = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    )
    # Readable only by the owner
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def _write_cert(path: str, cert: x509.Certificate):
    with open(path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))


def _new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def generate_ca(cert_path: str, name: str = "pyjabber local CA"):
    """Generates a new CA (ca_cert.pem, ca_key.pem) in ``cert_path``."""
    key = _new_key()
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "pyjabber"),
            x509.NameAttribute(NameOID.COMMON_NAME, name),
        ]
    )
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + VALIDITY)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    _write_key(os.path.join(cert_path, CA_KEY), key)
    _write_cert(os.path.join(cert_path, CA_CERT), cert)
    logger.info(f"Local certificate authority generated in {cert_path}")


def ensure_ca(cert_path: str) -> bool:
    """
    Makes sure that ``cert_path`` has a CA of its own, generating it if missing or
    if it is the CA published with old versions. Returns True if it was generated.
    """
    cert_file = os.path.join(cert_path, CA_CERT)
    key_file = os.path.join(cert_path, CA_KEY)
    if os.path.isfile(cert_file) and os.path.isfile(key_file):
        if not is_published_ca(_load_cert(cert_file)):
            return False
        logger.warning(
            "The CA in the cert path is the one published with pyjabber <= 0.4 "
            "(its private key is public): replacing it with a local CA"
        )
    generate_ca(cert_path)
    return True


def check_hostname_cert_exists(host: str, cert_path: str) -> bool:
    """
    Whether ``cert_path`` has a certificate for ``host`` signed by its CA.
    A certificate signed by another CA (e.g. the published one) must be replaced.
    """
    cert_file, key_file = _host_files(host, cert_path)
    if not (os.path.isfile(cert_file) and os.path.isfile(key_file)):
        logger.debug("Missing hostname certificate")
        return False

    try:
        _load_cert(cert_file).verify_directly_issued_by(
            _load_cert(os.path.join(cert_path, CA_CERT))
        )
    except (InvalidSignature, ValueError, TypeError, OSError) as e:
        logger.warning(f"Hostname certificate not signed by the local CA: {e!r}")
        return False
    return True


def generate_hostname_cert(host: str, cert_path: str):
    """Generates the certificate of ``host``, signed by the CA of ``cert_path``."""
    logger.debug("Generating hostname certificate")

    with open(os.path.join(cert_path, CA_KEY), "rb") as f:
        ca_key = serialization.load_pem_private_key(f.read(), password=None)
    ca_cert = _load_cert(os.path.join(cert_path, CA_CERT))

    key = _new_key()
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(
            x509.Name(
                [
                    x509.NameAttribute(NameOID.ORGANIZATION_NAME, "pyjabber"),
                    x509.NameAttribute(NameOID.COMMON_NAME, host),
                ]
            )
        )
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + VALIDITY)
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        # A server is the TLS client of the connections it opens to other servers
        .add_extension(
            x509.ExtendedKeyUsage(
                [ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]
            ),
            critical=False,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_cert.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    cert_file, key_file = _host_files(host, cert_path)
    _write_key(key_file, key)
    _write_cert(cert_file, cert)

    logger.debug(f"Certificate generated for => {host}")


def check_trusted_cas(paths: Iterable[str]) -> List[str]:
    """
    Validates the CA files that the server-to-server connections trust: they must
    exist, hold PEM certificates and not be the CA published with pyjabber.
    """
    checked = []
    for path in paths:
        with open(path, "rb") as f:
            certs = x509.load_pem_x509_certificates(f.read())
        if any(is_published_ca(cert) for cert in certs):
            raise UntrustworthyCA(
                f"{path} is the CA published with pyjabber <= 0.4: its private key "
                "is public, so it proves nothing about the remote servers"
            )
        checked.append(path)
    return checked


def _covers(pattern: str, host: str) -> bool:
    """Whether a DNS name of a certificate (maybe a wildcard) matches ``host``."""
    pattern, host = pattern.lower().rstrip("."), host.lower().rstrip(".")
    if pattern.startswith("*."):
        # A wildcard matches exactly one label (RFC 6125 §6.4.3)
        return "." in host and host.split(".", 1)[1] == pattern[2:]
    return pattern == host


def has_client_auth(cert_file: str) -> bool:
    """Whether the certificate can authenticate a TLS client (EKU clientAuth)."""
    with open(cert_file, "rb") as f:
        cert = x509.load_pem_x509_certificates(f.read())[0]
    try:
        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    except x509.ExtensionNotFound:
        return True  # no restriction
    return ExtendedKeyUsageOID.CLIENT_AUTH in eku


def check_own_cert(host: str, cert_file: str) -> List[str]:
    """
    Checks a certificate given by the administrator (e.g. from a public CA) for the
    domain ``host``. Raises if it cannot be read; returns the problems found, which
    do not stop the server but will make clients or remote servers reject it.
    """
    with open(cert_file, "rb") as f:
        certs = x509.load_pem_x509_certificates(f.read())
    cert = certs[0]  # the leaf; the rest of the file is its chain
    problems = []

    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        names = san.value.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        names = []
    if not any(_covers(name, host) for name in names):
        problems.append(
            f"the certificate {cert_file} is not valid for {host} "
            f"(its names: {', '.join(names) or 'none'})"
        )

    now = datetime.datetime.now(datetime.timezone.utc)
    if cert.not_valid_after_utc < now:
        problems.append(
            f"the certificate {cert_file} expired on {cert.not_valid_after_utc}"
        )
    elif cert.not_valid_before_utc > now:
        problems.append(
            f"the certificate {cert_file} is not valid until "
            f"{cert.not_valid_before_utc}"
        )

    try:
        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    except x509.ExtensionNotFound:
        eku = None
    if eku is not None and ExtendedKeyUsageOID.CLIENT_AUTH not in eku:
        # A server is the TLS client of the S2S connections it opens, and the
        # remote server checks the certificate for that use.
        problems.append(
            f"the certificate {cert_file} cannot authenticate TLS clients (no "
            "clientAuth extended key usage, as in the certificates of Let's Encrypt "
            "since 2026): the remote servers will reject it in the S2S connections "
            "opened by this server (use --s2s_dialback to federate with Server "
            "Dialback). Client connections (C2S) are not affected"
        )
    return problems
