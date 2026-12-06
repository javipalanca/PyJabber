import asyncio
from asyncio import Protocol, Transport
from xml.etree import ElementTree as ET

from loguru import logger

from pyjabber.network.NegotiationGate import NegotiationCapacityError
from pyjabber.stream.utils.Enums import Signal


class QueueBridge:
    __slots__ = (
        "_stream_ready",
        "_negotiation_gate",
        "_transport",
        "_protocol",
        "_parser",
        "_queue",
        "_stream_handler",
        "_stanza_handler",
        "_stanza_handler_class",
    )

    def __init__(
        self,
        transport,
        protocol,
        parser,
        stream_handler,
        stanza_handler,
        negotiation_gate=None,
    ):
        """Initialize the queue connecting XML parsing and stream handling.

        Args:
            transport: Connection transport used by the stream handlers.
            protocol: Protocol owning the connection.
            parser: XML parser that submits elements to this queue.
            stream_handler: Factory for the stream negotiation handler.
            stanza_handler: Factory for the established-session stanza handler.
            negotiation_gate: Shared client negotiation limiter, or None to bypass
                the gate for this stream.
        """
        self._negotiation_gate = negotiation_gate
        self._stream_ready = False

        self._transport: Transport = transport
        self._protocol: Protocol = protocol
        self._parser = parser

        self._queue = asyncio.Queue()

        self._stream_handler = stream_handler(transport, protocol, parser, self)

        self._stanza_handler_class = stanza_handler
        self._stanza_handler = None

    def put(self, element: ET.Element):
        self._queue.put_nowait(element)

    @property
    def transport(self):
        return self._transport

    @transport.setter
    def transport(self, transport):
        self._transport = transport

    async def _negotiate(self):
        """Process queued elements until the stream is ready or must close.

        Create and start the stanza handler after successful negotiation.
        Negotiation errors propagate to feed for transport cleanup.
        """
        while not self._stream_ready:
            element = await self._queue.get()
            res = await self._stream_handler.handle_open_stream(element)
            if res == Signal.FORCE_CLOSE:
                if self._transport is not None:
                    self._transport.close()
                return
            if res == Signal.DONE:
                self._stanza_handler = self._stanza_handler_class(self._transport)
                await self._stanza_handler.start()
                self._stream_handler = None
                self._stream_ready = True

    async def feed(self):
        """Negotiate the stream and dispatch established-session stanzas.

        Apply the optional shared gate only during negotiation. Reject excess or
        timed-out negotiations by logging the cause and closing the transport.
        Cancellation ends processing; handler references are always released.
        """
        try:
            if self._negotiation_gate is None:
                await self._negotiate()
            else:
                await self._negotiation_gate.run(self._negotiate)
            while self._stream_ready:
                await self._stanza_handler.feed(await self._queue.get())
        except asyncio.CancelledError:
            pass
        except (NegotiationCapacityError, asyncio.TimeoutError) as exc:
            logger.warning("XMPP negotiation rejected or timed out: {}", exc)
            if self._transport is not None and not self._transport.is_closing():
                self._transport.close()
        except Exception:
            logger.exception("Stream handling error: closing the connection")
            if self._transport is not None and not self._transport.is_closing():
                self._transport.close()
        finally:
            self._transport = None
            self._protocol = None
            self._parser = None
            self._stream_handler = None
            self._stanza_handler = None
