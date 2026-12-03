import asyncio
from typing import Optional, Union
from uuid import uuid4
from xml.etree import ElementTree as ET

from loguru import logger

from pyjabber import AppConfig
from pyjabber.features.Features import SASL_feature, start_tls_proceed_response
from pyjabber.features.SASL.Mechanism import MECHANISM
from pyjabber.features.SASL.SASL import SASL
from pyjabber.network.utils.TransportProxy import TransportProxy
from pyjabber.stanzas.error import StanzaError as SE
from pyjabber.stream.handlers.StanzaHandler import InternalServerError
from pyjabber.stream.negotiators.StreamNegotiator import StreamNegotiator
from pyjabber.stream.server import dialback
from pyjabber.stream.utils.Enums import Signal, Stage
from pyjabber.stream.utils.Stream import Stream
from pyjabber.utils import Exceptions as EX
from pyjabber.utils.Exceptions import NotAuthorizerStreamNegotiationException

STREAM_TAG = "{http://etherx.jabber.org/streams}stream"


class ServerIncomingStreamNegotiator(StreamNegotiator):
    """
    Negotiation of a stream opened by a remote server (RFC 6120, receiving entity):

    1. STARTTLS (mandatory), with a certificate requested from the remote server.
    2. SASL EXTERNAL (XEP-0178): the certificate must match the 'from' of its stream.
    3. An empty <stream:features/>: the stream is ready to receive stanzas.

    With ``s2s_dialback`` the certificate is not requested, and Server Dialback
    (XEP-0220) replaces SASL EXTERNAL in step 2: the key sent in <db:result> is
    checked with the authoritative server of the remote domain, and the stream is
    ready when it is valid. A <db:verify> received in step 2 is answered as the
    authoritative server of this domain.
    """

    __slots__ = ("_from_claim", "_stream_id", "_dialback")

    def __init__(self, transport, protocol, parser, handler) -> None:
        super().__init__(transport, protocol, parser, handler)
        self._from_claim: Optional[str] = None
        self._stream_id: Optional[str] = None
        self._dialback = AppConfig.app_config.s2s_dialback
        self._stages_handlers[Stage.AUTH] = self._handle_done_negotiation
        self._stages_handlers.pop(Stage.BIND, None)

    async def handle_open_stream(self, elem: ET.Element = None) -> Union[Signal, None]:
        try:
            if elem.tag == STREAM_TAG:
                self._open_stream(elem)
            return await self._stages_handlers[self._stage](elem)
        except EX.NotAuthorizerStreamNegotiationException as e:
            logger.warning(f"Stream from <{self._peer}> rejected: {e}")
            self._transport.write(SE.not_authorized())
            await self._connection_manager.close_server_incoming(self._peer)
        except EX.BadRequestException:
            self._transport.write(SE.bad_request())
            await self._connection_manager.close_server_incoming(self._peer)
        except InternalServerError:
            self._transport.write(SE.internal_server_error())
            await self._connection_manager.close_server_incoming(self._peer)
        except Exception as e:
            logger.exception(f"Error negotiating the stream of <{self._peer}>: {e}")
            await self._connection_manager.close_server_incoming(self._peer)

    def _open_stream(self, elem: ET.Element):
        """Answers a stream header of the remote server (RFC 6120 §4.7)."""
        # Dialback keys depend on the id of the (last) stream
        self._stream_id = str(uuid4())
        self._transport.write(
            Stream.responseStream(
                elem.attrib,
                server=True,
                from_=self._host,
                id_=self._stream_id,
                dialback=self._dialback,
            )
        )

        to = elem.attrib.get("to")
        if to is not None and to not in AppConfig.app_config.domains:
            raise NotAuthorizerStreamNegotiationException(f"unknown host {to}")

        from_claim = elem.attrib.get("from")
        if not from_claim:
            # XEP-0178 needs the domain of the remote server to check its cert
            raise NotAuthorizerStreamNegotiationException("stream without 'from'")
        if self._from_claim is not None and from_claim != self._from_claim:
            raise NotAuthorizerStreamNegotiationException(
                f"stream restarted from {from_claim} instead of {self._from_claim}"
            )
        self._from_claim = from_claim

    async def _handle_tls(self, element: ET.Element):
        if element.tag != "{urn:ietf:params:xml:ns:xmpp-tls}starttls":
            raise NotAuthorizerStreamNegotiationException("STARTTLS is required")

        self._transport.write(start_tls_proceed_response())
        self._transport.pause_reading()
        # RFC 6120 §5.4.3.3: the stream ends with <proceed/>. The stack is cleared
        # now: the new stream header can arrive while start_tls is completing.
        self._parser.reset_stack()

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
                sslcontext=AppConfig.app_config.ssl_context_s2s_incoming,
                server_side=True,
            )
        except OSError as e:  # includes ssl.SSLError and ConnectionResetError
            logger.error(f"Error during TLS upgrade with <{self._peer}> Reason: {e}")
            await self._connection_manager.close_server_incoming(self._peer)
            return Signal.FORCE_CLOSE

        if transport_proxy_is_used:
            new_transport = TransportProxy(new_transport, self._peer, server=True)

        self._transport = new_transport
        self._protocol.transport = new_transport
        self._parser.transport = new_transport
        self._handler.transport = new_transport
        # SASL EXTERNAL reads the certificate of the remote server from here
        await self._connection_manager.update_transport_server_incoming(
            new_transport, self._peer
        )

        logger.debug(f"Done TLS for <{self._peer}>")
        self._stage = Stage.SSL
        self._transport.resume_reading()
        return Signal.RESET

    async def _handle_init_ssl(self, _):
        self._stream_feature.reset()

        if self._dialback:
            # No certificate was requested: SASL EXTERNAL could not succeed
            self._stream_feature.register(dialback.feature())
        else:
            self._stream_feature.register(SASL_feature([MECHANISM.EXTERNAL]))
        self._transport.write(self._stream_feature.to_bytes())

        self._stage = Stage.SASL

    async def _handle_ssl(self, element: ET.Element):
        if element.tag == dialback.VERIFY:
            return self._answer_verify(element)
        if self._dialback:
            if element.tag == dialback.RESULT:
                return await self._handle_dialback_result(element)
            raise NotAuthorizerStreamNegotiationException("dialback is required")

        if element.tag != "{urn:ietf:params:xml:ns:xmpp-sasl}auth":
            raise NotAuthorizerStreamNegotiationException("SASL is required")

        if self._sasl is None:
            self._sasl = SASL(
                self._transport, self._parser, self._peer, from_claim=self._from_claim
            )

        res = await self._sasl.feed(element)

        if res == Stage.AUTH:
            await self._connection_manager.set_host_server_incoming(
                self._peer, self._from_claim
            )
            logger.info(f"Remote server <{self._from_claim}> authenticated")
            self._stage = Stage.AUTH

    def _answer_verify(self, element: ET.Element) -> None:
        """
        As the authoritative server (XEP-0220 §2.3.2): whether the key is the one
        this server generated for a stream to the receiving server.
        """
        receiving = element.attrib.get("from", "")
        originating = element.attrib.get("to", "")
        stream_id = element.attrib.get("id", "")
        valid = originating in AppConfig.app_config.domains and dialback.is_valid_key(
            element.text, receiving, originating, stream_id
        )
        logger.info(
            f"Dialback key of <{originating}> for <{receiving}> "
            f"{'valid' if valid else 'invalid'}"
        )
        self._transport.write(
            dialback.verify_answer(originating, receiving, stream_id, valid)
        )

    async def _handle_dialback_result(self, element: ET.Element):
        """
        As the receiving server (XEP-0220 §2.1.2): checks the key with the
        authoritative server of the remote domain.
        """
        originating = element.attrib.get("from")
        receiving = element.attrib.get("to")

        if receiving not in AppConfig.app_config.domains:
            self._transport.write(
                dialback.result_answer(
                    receiving or self._host,
                    originating or "",
                    "error",
                    "item-not-found",
                )
            )
            raise NotAuthorizerStreamNegotiationException(f"unknown host {receiving}")
        if originating != self._from_claim:
            # Only the domain of the stream (no multiplexing, XEP-0220 §2.5)
            self._transport.write(
                dialback.result_answer(
                    receiving, originating or "", "error", "not-acceptable"
                )
            )
            raise NotAuthorizerStreamNegotiationException(
                f"dialback for {originating} in a stream from {self._from_claim}"
            )

        try:
            valid = await dialback.verify(
                receiving,
                originating,
                self._stream_id,
                (element.text or "").strip(),
                AppConfig.app_config.ssl_context_s2s,
                AppConfig.app_config.s2s_routes,
                AppConfig.app_config.family,
            )
        except dialback.DialbackError as e:
            logger.warning(f"Unable to verify the dialback key of <{originating}>: {e}")
            self._transport.write(
                dialback.result_answer(
                    receiving, originating, "error", "remote-server-timeout"
                )
            )
            await self._connection_manager.close_server_incoming(self._peer)
            return Signal.FORCE_CLOSE

        if not valid:
            logger.warning(f"Invalid dialback key from <{originating}> ({self._peer})")
            self._transport.write(
                dialback.result_answer(receiving, originating, "invalid")
            )
            await self._connection_manager.close_server_incoming(self._peer)
            return Signal.FORCE_CLOSE

        self._transport.write(dialback.result_answer(receiving, originating, "valid"))
        await self._connection_manager.set_host_server_incoming(self._peer, originating)
        logger.info(f"Remote server <{originating}> authenticated (Server Dialback)")
        self._stage = Stage.READY
        return Signal.DONE

    async def _handle_done_negotiation(self, element: ET.Element):
        """Stream restarted after SASL: there are no more features to negotiate."""
        if element.tag != STREAM_TAG:
            raise NotAuthorizerStreamNegotiationException("stream restart expected")

        self._stream_feature.reset()
        self._transport.write(self._stream_feature.to_bytes())

        self._stage = Stage.READY
        return Signal.DONE
