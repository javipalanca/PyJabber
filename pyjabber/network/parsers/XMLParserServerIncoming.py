import asyncio

from pyjabber.network.parsers.XMLParser import XMLParser
from pyjabber.stream.negotiators.ServerIncomingStreamNegotiator import (
    ServerIncomingStreamNegotiator,
)
from pyjabber.stream.server.incoming.StanzaServerIncomingHandler import (
    StanzaServerIncomingHandler,
)


class XMLParserServerIncoming(XMLParser):
    """Parser of a stream opened by a remote server (S2S, receiving side)."""

    def __init__(self, transport, protocol):
        super().__init__(
            transport,
            protocol,
            stream_negotiator=ServerIncomingStreamNegotiator,
            stanza_handler=StanzaServerIncomingHandler,
        )

    def _close_stream(self) -> None:
        asyncio.create_task(self._connection_manager.close_server_incoming(self._peer))
