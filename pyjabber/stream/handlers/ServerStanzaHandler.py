import xml.etree.ElementTree as ET
from asyncio import Transport

from loguru import logger

from pyjabber.network.ConnectionManager import ConnectionManager
from pyjabber.queues.NewConnection import NewConnectionWrapper
from pyjabber.queues.QueueManager import QueueName, get_queue


class ServerStanzaHandler:
    """
    Stanza handler of a negotiated stream opened by this server to a remote one.

    S2S streams are unidirectional (RFC 6120 §4.1): this stream only sends stanzas,
    the remote server sends its own through the stream it opens to us.
    """

    def __init__(self, transport: Transport) -> None:
        self._transport = transport
        self._peername = transport.get_extra_info("peername")
        self._connections = ConnectionManager()
        self._host = None

    @property
    def transport(self):
        return self._transport

    @transport.setter
    def transport(self, transport):
        self._transport = transport

    async def start(self):
        self._host = await self._connections.get_server_host(self._peername)
        # Send the stanzas that were waiting for this connection
        await get_queue(QueueName.CONNECTIONS).put(
            NewConnectionWrapper(self._host, client=False)
        )

    async def feed(self, element: ET.Element):
        logger.debug(
            f"Ignored <{element.tag}> received from <{self._host}> on our stream"
        )
