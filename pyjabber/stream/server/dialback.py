"""
Server Dialback (XEP-0220): a weaker authentication of remote servers, for the
servers whose certificate cannot authenticate them (e.g. a certificate without the
clientAuth usage, like the ones of Let's Encrypt since 2026).

The *originating* server (the one that opens the stream) sends a key to the
*receiving* server; the receiving server asks the *authoritative* server of the
originating domain, found through the DNS like any other remote server, whether
that key is right. Only a server of that domain knows the secret that generates it
(XEP-0185), so the answer proves that the stream comes from that domain, as far as
the DNS can be trusted.
"""

import asyncio
import hashlib
import hmac
import secrets
import ssl
from typing import Dict, Optional, Tuple
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

from loguru import logger

from pyjabber.network import s2s_resolver
from pyjabber.stream.utils.Stream import DIALBACK_NS, Namespaces, Stream

FEATURE_NS = "urn:xmpp:features:dialback"
STREAMS_NS = Namespaces.XMLSTREAM.value
TLS_NS = "urn:ietf:params:xml:ns:xmpp-tls"
STANZAS_NS = "urn:ietf:params:xml:ns:xmpp-stanzas"

RESULT = f"{{{DIALBACK_NS}}}result"
VERIFY = f"{{{DIALBACK_NS}}}verify"

# Time to ask the authoritative server (connection, TLS and answer)
VERIFY_TIMEOUT = 20.0
# Time to open the TCP connection to each target of the authoritative server
CONNECT_TIMEOUT = 10.0

# The secret of this server: random on each start, which only invalidates the keys
# of the streams being negotiated while the server restarts.
_SECRET = secrets.token_bytes(32)


class DialbackError(Exception):
    """The authoritative server could not be asked (unreachable, TLS error...)."""


def make_key(
    receiving: str, originating: str, stream_id: str, secret: bytes = None
) -> str:
    """
    Dialback key (XEP-0185 §3): HMAC-SHA256, keyed with the hex SHA-256 of the
    secret, of "receiving originating stream_id", in hex.
    """
    secret = _SECRET if secret is None else secret
    key = hashlib.sha256(secret).hexdigest().encode()
    message = f"{receiving} {originating} {stream_id}".encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def is_valid_key(
    key: Optional[str], receiving: str, originating: str, stream_id: str
) -> bool:
    expected = make_key(receiving, originating, stream_id)
    return bool(key) and hmac.compare_digest(key.strip(), expected)


def feature() -> ET.Element:
    """<dialback xmlns='urn:xmpp:features:dialback'><errors/></dialback>"""
    elem = ET.Element("dialback", attrib={"xmlns": FEATURE_NS})
    ET.SubElement(elem, "errors")
    return elem


def _element(name: str, from_: str, to: str, **attrs: str) -> str:
    # The prefix is declared on the element itself: valid whatever the stream
    # header of the connection declared.
    attrib = {"xmlns:db": DIALBACK_NS, "from": from_, "to": to, **attrs}
    return f"<db:{name} " + " ".join(f"{k}={quoteattr(v)}" for k, v in attrib.items())


def result(from_: str, to: str, key: str) -> bytes:
    """<db:result> with the key, from the originating server (XEP-0220 §2.1.1)."""
    return (_element("result", from_, to) + f">{escape(key)}</db:result>").encode()


def result_answer(from_: str, to: str, type_: str, error: str = None) -> bytes:
    """Answer of the receiving server to a <db:result> (XEP-0220 §2.4)."""
    if error is None:
        return (_element("result", from_, to, type=type_) + "/>").encode()
    return (
        _element("result", from_, to, type="error")
        + f"><error type='cancel'><{error} xmlns='{STANZAS_NS}'/></error></db:result>"
    ).encode()


def verify_request(from_: str, to: str, stream_id: str, key: str) -> bytes:
    """<db:verify> to the authoritative server (XEP-0220 §2.3.1)."""
    return (
        _element("verify", from_, to, id=stream_id) + f">{escape(key)}</db:verify>"
    ).encode()


def verify_answer(from_: str, to: str, stream_id: str, valid: bool) -> bytes:
    """Answer of the authoritative server to a <db:verify> (XEP-0220 §2.3.2)."""
    type_ = "valid" if valid else "invalid"
    return (_element("verify", from_, to, id=stream_id, type=type_) + "/>").encode()


class _VerifyProtocol(asyncio.Protocol):
    """
    The client side of a short stream to an authoritative server: the top-level
    elements received (and the stream headers) are put in ``elements``; None
    when the stream or the connection ends.
    """

    def __init__(self):
        self.transport = None
        self.elements: asyncio.Queue = asyncio.Queue()
        self._parser = None
        self._depth = 0
        self.restart()

    def restart(self):
        """A new stream (RFC 6120 §4.3.3): a new XML document."""
        self._parser = ET.XMLPullParser(events=("start", "end"))
        self._depth = 0

    def connection_made(self, transport):
        self.transport = transport

    def data_received(self, data: bytes):
        try:
            self._parser.feed(data)
            for event, elem in self._parser.read_events():
                if event == "start":
                    self._depth += 1
                    if self._depth == 1:  # the stream header
                        self.elements.put_nowait(elem)
                else:
                    self._depth -= 1
                    if self._depth == 1:
                        self.elements.put_nowait(elem)
                    elif self._depth == 0:
                        self.elements.put_nowait(None)
        except ET.ParseError as e:
            logger.warning(f"Dialback: invalid XML from the authoritative server: {e}")
            self.elements.put_nowait(None)
            self.transport.close()

    def connection_lost(self, exc):
        self.elements.put_nowait(None)


async def _next(protocol: _VerifyProtocol) -> ET.Element:
    elem = await protocol.elements.get()
    if elem is None:
        raise DialbackError("the authoritative server closed the stream")
    if elem.tag == f"{{{STREAMS_NS}}}error":
        raise DialbackError(f"stream error: {ET.tostring(elem)!r}")
    return elem


async def _expect(protocol: _VerifyProtocol, tag: str) -> ET.Element:
    while True:
        elem = await _next(protocol)
        if elem.tag == tag:
            return elem


async def _open(
    originating: str, routes: Optional[Dict[str, Tuple[str, int]]], family
) -> _VerifyProtocol:
    loop = asyncio.get_running_loop()
    try:
        targets = await s2s_resolver.resolve(originating, routes)
    except s2s_resolver.ServiceNotOffered:
        raise DialbackError(f"{originating} offers no XMPP server service")

    errors = []
    for address, port in targets:
        try:
            _, protocol = await asyncio.wait_for(
                loop.create_connection(
                    _VerifyProtocol, host=address, port=port, family=family
                ),
                CONNECT_TIMEOUT,
            )
            return protocol
        except (OSError, asyncio.TimeoutError) as e:
            errors.append(f"{address}:{port}: {e!r}")
    raise DialbackError(f"unreachable ({'; '.join(errors)})")


async def _ask(
    protocol: _VerifyProtocol,
    receiving: str,
    originating: str,
    stream_id: str,
    key: str,
    ssl_context: ssl.SSLContext,
) -> bool:
    def header() -> bytes:
        return Stream(
            from_=receiving,
            to=originating,
            xmlns=Namespaces.SERVER.value,
            dialback=True,
        ).open_tag()

    protocol.transport.write(header())
    await _expect(protocol, f"{{{STREAMS_NS}}}stream")
    features = await _expect(protocol, f"{{{STREAMS_NS}}}features")
    if features.find(f"{{{TLS_NS}}}starttls") is None:
        raise DialbackError("STARTTLS not offered")
    protocol.transport.write(f"<starttls xmlns='{TLS_NS}'/>".encode())
    await _expect(protocol, f"{{{TLS_NS}}}proceed")

    loop = asyncio.get_running_loop()
    protocol.restart()
    # The certificate of the authoritative server must be valid for its domain
    protocol.transport = await loop.start_tls(
        protocol.transport, protocol, ssl_context, server_hostname=originating
    )

    protocol.transport.write(header())
    await _expect(protocol, f"{{{STREAMS_NS}}}stream")
    await _expect(protocol, f"{{{STREAMS_NS}}}features")

    protocol.transport.write(verify_request(receiving, originating, stream_id, key))
    while True:
        answer = await _expect(protocol, VERIFY)
        if answer.attrib.get("id") == stream_id:
            break
    type_ = answer.attrib.get("type")
    if type_ not in ("valid", "invalid"):
        raise DialbackError(f"verification failed: {ET.tostring(answer)!r}")
    return type_ == "valid"


async def verify(
    receiving: str,
    originating: str,
    stream_id: str,
    key: str,
    ssl_context: ssl.SSLContext,
    routes: Optional[Dict[str, Tuple[str, int]]] = None,
    family=0,
    timeout: float = VERIFY_TIMEOUT,
) -> bool:
    """
    Asks the authoritative server of ``originating`` whether ``key`` is the one
    it generated for the stream ``stream_id`` to ``receiving`` (XEP-0220 §2.3).
    Raises DialbackError if it cannot be asked.
    """
    protocol = None

    async def run() -> bool:
        nonlocal protocol
        protocol = await _open(originating, routes, family)
        return await _ask(protocol, receiving, originating, stream_id, key, ssl_context)

    try:
        return await asyncio.wait_for(run(), timeout)
    except asyncio.TimeoutError:
        raise DialbackError("no answer in time")
    except OSError as e:  # includes ssl.SSLError
        raise DialbackError(f"{e!r}")
    finally:
        if protocol is not None and protocol.transport is not None:
            if not protocol.transport.is_closing():
                protocol.transport.write(b"</stream:stream>")
                protocol.transport.close()
