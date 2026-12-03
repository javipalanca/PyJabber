import asyncio
from typing import Union
from uuid import uuid4
from xml.etree import ElementTree as ET

from loguru import logger

from pyjabber import AppConfig
from pyjabber.features.Features import (
    SASL_feature,
    in_band_registration_feature,
    resource_binding_feature,
    start_tls_feature,
    start_tls_proceed_response,
)
from pyjabber.features.SASL.SASL import SASL
from pyjabber.features.StreamFeature import StreamFeature
from pyjabber.network.ConnectionManager import ConnectionManager
from pyjabber.network.utils.TransportProxy import TransportProxy
from pyjabber.stanzas.error import StanzaError as SE
from pyjabber.stanzas.IQ import IQ
from pyjabber.stream.handlers.StanzaHandler import InternalServerError
from pyjabber.stream.utils.Enums import Signal, Stage
from pyjabber.stream.utils.Stream import Stream
from pyjabber.utils import Exceptions as EX
from pyjabber.utils.Exceptions import NotAuthorizerStreamNegotiationException


class StreamNegotiator:
    __slots__ = (
        "_host",
        "_transport",
        "_peer",
        "_protocol",
        "_parser",
        "_handler",
        "_stream_feature",
        "_connection_manager",
        "_stage",
        "_ibr_feature",
        "_sasl",
        "_stages_handlers",
    )

    def __init__(self, transport, protocol, parser, handler) -> None:
        self._host = AppConfig.app_config.host

        self._transport = transport
        self._peer = transport.get_extra_info("peername")
        self._protocol = protocol
        self._parser = parser
        self._handler = handler

        self._stream_feature = StreamFeature()
        self._connection_manager: ConnectionManager = ConnectionManager()
        self._stage = Stage.CONNECTED

        self._ibr_feature = "jabber:iq:register" in AppConfig.app_config.plugins

        self._sasl = None

        self._stages_handlers = {
            Stage.CONNECTED: self._handle_init,
            Stage.OPENED: self._handle_tls,
            Stage.SSL: self._handle_init_ssl,
            Stage.SASL: self._handle_ssl,
            Stage.AUTH: self._handle_init_resource_bind,
            Stage.BIND: self._handle_resource_bind,
        }

    async def handle_open_stream(self, elem: ET.Element) -> Union[Signal, None]:
        try:
            if elem.tag == "{http://etherx.jabber.org/streams}stream":
                self._transport.write(Stream.responseStream(elem.attrib))
            return await self._stages_handlers[self._stage](elem)
        except EX.NotAuthorizerStreamNegotiationException:
            self._transport.write(SE.not_authorized())
            await self._connection_manager.close(self._peer)
        except EX.BadRequestException:
            self._transport.write(SE.bad_request())
            await self._connection_manager.close(self._peer)
        except InternalServerError:
            self._transport.write(SE.internal_server_error())
            await self._connection_manager.close(self._peer)
        except Exception as e:
            logger.error(e)

    async def _handle_init(self, _):
        self._stream_feature.reset()
        self._stream_feature.register(start_tls_feature())
        self._transport.write(self._stream_feature.to_bytes())

        self._stage = Stage.OPENED

    async def _handle_tls(self, element: ET.Element):
        if element.tag == "{urn:ietf:params:xml:ns:xmpp-tls}starttls":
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
                    sslcontext=AppConfig.app_config.ssl_context,
                    server_side=True,
                )

                if transport_proxy_is_used:
                    new_transport = TransportProxy(new_transport, self._peer)

                self._transport = new_transport
                self._protocol.transport = new_transport
                self._parser.transport = new_transport
                self._handler.transport = new_transport
                await self._connection_manager.update_transport_peer(
                    new_transport, self._peer
                )

                logger.debug(f"Done TLS for <{self._peer}>")
                self._stage = Stage.SSL
                self._transport.resume_reading()
                return Signal.RESET

            except ConnectionResetError as e:
                logger.error(
                    f"Error during TLS upgrade with <{self._peer}> Reason: {e}"
                )
                await self._connection_manager.close(self._peer)
                return Signal.FORCE_CLOSE

        else:
            raise NotAuthorizerStreamNegotiationException()

    async def _handle_init_ssl(self, _):
        self._stream_feature.reset()

        if self._ibr_feature:
            self._stream_feature.register(in_band_registration_feature())

        self._stream_feature.register(SASL_feature())
        self._transport.write(self._stream_feature.to_bytes())

        self._stage = Stage.SASL

    async def _handle_ssl(self, element: ET.Element):
        if self._sasl is None:
            self._sasl = SASL(self._transport, self._parser, self._peer)

        res = await self._sasl.feed(element)

        if res and res == Stage.AUTH:
            self._stage = Stage.AUTH

    async def _handle_init_resource_bind(self, _):
        self._stream_feature.reset()
        self._stream_feature.register(resource_binding_feature())
        self._transport.write(self._stream_feature.to_bytes())

        self._stage = Stage.BIND

    async def _handle_resource_bind(self, element: ET.Element):
        if (
            element.tag == "{jabber:client}iq"
            and len(element) > 0
            and element[0].tag == "{urn:ietf:params:xml:ns:xmpp-bind}bind"
            and element.attrib.get("type") == "set"
        ):
            resource_id = str(uuid4())

            iq_res = IQ(type_=IQ.TYPE.RESULT, id_=element.get("id") or str(uuid4()))
            bind_res = ET.SubElement(
                iq_res, "bind", attrib={"xmlns": "urn:ietf:params:xml:ns:xmpp-bind"}
            )

            peername = self._transport.get_extra_info("peername")
            new_jid = await self._connection_manager.get_jid(peername)
            new_jid.resource = resource_id

            ET.SubElement(bind_res, "jid").text = str(new_jid)
            self._transport.write(ET.tostring(iq_res))

            await self._connection_manager.set_jid(peername, new_jid, self._transport)
            return Signal.DONE

        else:
            raise NotAuthorizerStreamNegotiationException()
