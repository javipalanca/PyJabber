import asyncio
from typing import Union
from xml.etree import ElementTree as ET

from loguru import logger

from pyjabber import AppConfig
from pyjabber.network.utils.TransportProxy import TransportProxy
from pyjabber.stream.negotiators.StreamNegotiator import Signal, StreamNegotiator
from pyjabber.stream.server import dialback

STREAMS_NS = "http://etherx.jabber.org/streams"
TLS_NS = "urn:ietf:params:xml:ns:xmpp-tls"
SASL_NS = "urn:ietf:params:xml:ns:xmpp-sasl"


class StreamServerNegotiator(StreamNegotiator):
    """
    Negotiation of a stream opened by this server to a remote one (RFC 6120,
    initiating entity):

    1. STARTTLS, checking the certificate of the remote server (RFC 6120 §13.7.2).
    2. SASL EXTERNAL (XEP-0178): the remote server checks our certificate.
       With ``s2s_dialback``, Server Dialback (XEP-0220) if the remote server
       offers it and SASL EXTERNAL is not offered or fails.
    3. The features of the last stream restart (or the <db:result type='valid'/>
       of dialback) close the negotiation: the connection is marked as ready and
       stanzas can be sent.

    The stream header is (re)sent by the parser (``XMLParserServerOutgoing``) when
    the connection opens and on every ``reset_stack``.
    """

    __slots__ = (
        "_remote_host",
        "_tls_requested",
        "_tls_done",
        "_authenticated",
        "_dialback_offered",
        "_dialback_sent",
    )

    def __init__(self, transport, protocol, parser, handler) -> None:
        super().__init__(transport, protocol, parser, handler)

        self._remote_host = parser.remote_host
        self._tls_requested = False
        self._tls_done = False
        self._authenticated = False
        self._dialback_offered = False
        self._dialback_sent = False

    async def handle_open_stream(self, elem: ET.Element = None) -> Union[Signal, None]:
        try:
            return await self._handle_element(elem)
        except Exception as e:
            logger.exception(f"Error negotiating the stream to <{self._remote_host}>")
            await self._abort(f"{e!r}")
            return Signal.FORCE_CLOSE

    async def _handle_element(self, elem: ET.Element) -> Union[Signal, None]:
        if elem.tag == f"{{{STREAMS_NS}}}features":
            return await self._handle_features(elem)

        elif elem.tag == f"{{{TLS_NS}}}proceed" and self._tls_requested:
            if self._tls_done:
                return await self._abort("unexpected <proceed/>")
            return await self._handle_tls_server()

        elif elem.tag == f"{{{SASL_NS}}}success" and self._tls_done:
            self._authenticated = True
            logger.info(f"Authenticated on <{self._remote_host}>")
            self._parser.reset_stack()  # stream restart (RFC 6120 §6.4.6)
            return None

        elif elem.tag == dialback.RESULT and self._dialback_sent:
            return await self._handle_dialback_result(elem)

        elif elem.tag == f"{{{SASL_NS}}}failure" and self._dialback_offered:
            logger.info(f"SASL EXTERNAL refused by <{self._remote_host}>: dialback")
            return self._send_dialback()

        elif elem.tag in (f"{{{TLS_NS}}}failure", f"{{{SASL_NS}}}failure"):
            return await self._abort(f"negotiation refused: {ET.tostring(elem)!r}")

        elif elem.tag == f"{{{STREAMS_NS}}}error":
            return await self._abort(f"stream error: {ET.tostring(elem)!r}")

        logger.debug(f"Ignored element from <{self._remote_host}>: {elem.tag}")
        return None

    async def _handle_features(self, elem: ET.Element) -> Union[Signal, None]:
        if not self._tls_done:
            if elem.find(f"{{{TLS_NS}}}starttls") is None:
                return await self._abort("STARTTLS not offered")
            self._transport.write(f"<starttls xmlns='{TLS_NS}'/>".encode())
            self._tls_requested = True
            return None

        if not self._authenticated:
            mechanisms = elem.find(f"{{{SASL_NS}}}mechanisms")
            offered = [] if mechanisms is None else [m.text for m in mechanisms]
            self._dialback_offered = (
                AppConfig.app_config.s2s_dialback
                and elem.find(f"{{{dialback.FEATURE_NS}}}dialback") is not None
            )
            if "EXTERNAL" not in offered:
                if self._dialback_offered:
                    return self._send_dialback()
                return await self._abort("SASL EXTERNAL not offered")
            # XEP-0178 §3: empty authorization identity ("=")
            self._transport.write(
                f"<auth xmlns='{SASL_NS}' mechanism='EXTERNAL'>=</auth>".encode()
            )
            return None

        # Features of the stream restarted after SASL: negotiation completed
        await self._connection_manager.set_server_ready(self._peer)
        logger.info(f"Stream to <{self._remote_host}> ready")
        return Signal.DONE

    def _send_dialback(self) -> None:
        """Sends the dialback key (XEP-0220 §2.1.1)."""
        stream_id = self._parser.remote_stream_id
        if not stream_id:
            raise ValueError("the stream header of the remote server has no 'id'")
        key = dialback.make_key(self._remote_host, self._host, stream_id)
        self._transport.write(dialback.result(self._host, self._remote_host, key))
        self._dialback_sent = True
        return None

    async def _handle_dialback_result(self, elem: ET.Element) -> Union[Signal, None]:
        type_ = elem.attrib.get("type")
        if type_ != "valid":
            return await self._abort(f"dialback refused: {ET.tostring(elem)!r}")
        await self._connection_manager.set_server_ready(self._peer)
        logger.info(f"Stream to <{self._remote_host}> ready (Server Dialback)")
        return Signal.DONE

    async def _handle_tls_server(self) -> Union[Signal, None]:
        transport_proxy_is_used = isinstance(self._transport, TransportProxy)
        if transport_proxy_is_used:
            original_transport = self._transport.original_transport
        else:
            original_transport = self._transport

        try:
            loop = asyncio.get_running_loop()
            new_transport = await loop.start_tls(
                transport=original_transport,
                protocol=self._protocol,
                sslcontext=AppConfig.app_config.ssl_context_s2s,
                server_hostname=self._remote_host,
            )
        except OSError as e:  # includes ssl.SSLError and ConnectionResetError
            logger.warning(
                f"Closing the stream to <{self._remote_host}>: TLS error: {e}"
            )
            self._protocol.tls_failed(e)
            return Signal.FORCE_CLOSE

        if transport_proxy_is_used:
            new_transport = TransportProxy(new_transport, self._peer, server=True)

        self._transport = new_transport
        self._protocol.transport = new_transport
        self._parser.transport = new_transport
        self._handler.transport = new_transport
        await self._connection_manager.update_transport_server(
            new_transport, self._peer
        )

        logger.debug(f"Done TLS with <{self._remote_host}>")
        self._tls_done = True
        self._parser.reset_stack()  # stream restart (RFC 6120 §5.4.3.3)
        return None

    async def _abort(self, reason: str) -> Signal:
        logger.warning(f"Closing the stream to <{self._remote_host}>: {reason}")
        # connection_lost of the protocol cleans up (and bounces the stanzas
        # waiting for this stream).
        self._protocol.close_stream()
        return Signal.FORCE_CLOSE
