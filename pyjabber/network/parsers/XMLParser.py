import asyncio
from asyncio import Transport
from xml.etree import ElementTree as ET
from xml.sax import ContentHandler

from pyjabber.network.ConnectionManager import ConnectionManager
from pyjabber.stream.handlers.StanzaHandler import StanzaHandler
from pyjabber.stream.negotiators.StreamNegotiator import StreamNegotiator
from pyjabber.stream.QueueBridge import QueueBridge
from pyjabber.utils import ClarkNotation as CN

STREAM_NS = "http://etherx.jabber.org/streams"
STREAM_ELEMENT = (STREAM_NS, "stream")


class NotWellFormedStream(Exception):
    """The peer sent XML that does not fit in an XMPP stream (RFC 6120 §4.9.3.13)."""


class XMLParser(ContentHandler):
    """
    Manages the stream data and process the XML objects.
    Inheriting from sax.ContentHandler

    :param transport: Transport instance of the connected client. Used to send replays
    """

    __slots__ = ()

    def __init__(
        self,
        transport,
        protocol,
        stream_negotiator=StreamNegotiator,
        stanza_handler=StanzaHandler,
        negotiation_gate=None,
    ):
        """Initialize the SAX handler and its asynchronous stream queue.

        Args:
            transport: Connection transport used to send protocol responses.
            protocol: Protocol owning this parser and its connection.
            stream_negotiator: Factory for the stream negotiation handler.
            stanza_handler: Factory for the established-session stanza handler.
            negotiation_gate: Optional shared gate limiting client negotiations.
        """
        super().__init__()
        self._stack = []
        # Set when the peer closes its stream (RFC 6120 §4.4: nothing after the
        # closing tag is processed). The same expat parser is reused across stream
        # restarts (STARTTLS, SASL), so for expat a restarted <stream:stream> is
        # nested in the first one and the document is still open after the peer
        # closes its stream: without this flag, data following </stream:stream>
        # in the same chunk reached the handlers.
        self._closed = False

        self._transport = transport
        self._protocol = protocol
        self._stream_negotiator = QueueBridge(
            transport, protocol, self, stream_negotiator, stanza_handler,
            negotiation_gate=negotiation_gate,
        )

        self._connection_manager = ConnectionManager()
        self._peer = transport.get_extra_info("peername")

        self._queue_bridge_task = asyncio.create_task(self._stream_negotiator.feed())

    @property
    def transport(self) -> Transport:
        return self._transport

    @transport.setter
    def transport(self, transport: Transport):
        self._transport = transport

    def startElementNS(self, name, qname, attrs):
        if self._closed:
            return

        if self._stack:  # "<stream:stream>" tag already present in the data stack
            elem = ET.Element(
                CN.clark_from_tuple(name),
                attrib={
                    CN.clark_from_tuple(key): item for key, item in dict(attrs).items()
                },
            )
            self._stack.append(elem)

        elif name == STREAM_ELEMENT:
            elem = ET.Element(
                CN.clark_from_tuple(name),
                attrib={
                    CN.clark_from_tuple(key): item for key, item in dict(attrs).items()
                },
            )
            self._stack.append(elem)

            self._stream_negotiator.put(elem)

        else:
            raise NotWellFormedStream(
                f"<{CN.clark_from_tuple(name)}> received outside an open stream"
            )

    def endElementNS(self, name, qname):
        if self._closed:
            return

        if name == STREAM_ELEMENT:
            self._closed = True
            self._close_stream()
            self._stack.clear()
            return

        if not self._stack:
            raise NotWellFormedStream(
                f"</{CN.clark_from_tuple(name)}> received outside an open stream"
            )

        elem = self._stack.pop()

        if elem.tag != CN.clark_from_tuple(name):
            raise NotWellFormedStream(
                f"</{CN.clark_from_tuple(name)}> does not close <{elem.tag}>"
            )

        if self._stack[-1].tag != "{http://etherx.jabber.org/streams}stream":
            self._stack[-1].append(elem)

        else:
            self._stream_negotiator.put(elem)

    def characters(self, content: str) -> None:
        if self._closed:
            return

        if not self._stack:
            if content.strip():
                raise NotWellFormedStream("text received outside an open stream")
            # whitespace between streams (e.g. a keepalive right after a restart)
            return

        elem = self._stack[-1]
        if len(elem) != 0:
            child = elem[-1]
            child.tail = (child.tail or "") + content

        else:
            elem.text = (elem.text or "") + content

    def _close_stream(self) -> None:
        """The peer closed its stream: close ours and the connection."""
        asyncio.create_task(self._connection_manager.close(self._peer))

    def reset_stack(self) -> None:
        self._stack.clear()

    def cancel_queue_bridge(self):
        self._queue_bridge_task.cancel()
