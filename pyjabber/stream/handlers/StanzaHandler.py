import asyncio
import xml.etree.ElementTree as ET
from asyncio import Transport

from loguru import logger

from pyjabber import AppConfig
from pyjabber.features.presence.PresenceFeature import Presence
from pyjabber.network.ConnectionManager import ConnectionManager
from pyjabber.plugins.PluginManager import PluginManager
from pyjabber.queues.NewConnection import NewConnectionWrapper
from pyjabber.queues.PendingMessage import PendingMessageWrapper
from pyjabber.queues.QueueManager import QueueName, get_queue
from pyjabber.stream.JID import JID
from pyjabber.utils import ClarkNotation as CN
from pyjabber.utils.Exceptions import InternalServerError


class StanzaHandler:
    def __init__(self, transport: Transport) -> None:
        self._domains = AppConfig.app_config.domains
        self._transport = transport
        self._peername = transport.get_extra_info("peername")
        self._connections = ConnectionManager()
        self._jid = None
        self._pluginManager = None
        self._presenceManager = Presence()
        self._message_queue = get_queue(QueueName.MESSAGES)
        self._connection_queue: asyncio.Queue = get_queue(QueueName.CONNECTIONS)
        self._message_persistence = AppConfig.app_config.message_persistence
        self._functions = {
            "{jabber:client}iq": self.handle_iq,
            "{jabber:client}message": self.handle_msg,
            "{jabber:client}presence": self.handle_pre,
        }

    async def start(self):
        self._jid = await self._connections.get_jid(self._peername)
        if self._jid:
            self._pluginManager = PluginManager(self._jid)
            get_queue(QueueName.CONNECTIONS).put_nowait(NewConnectionWrapper(self._jid))

    async def feed(self, element: ET.Element):
        try:
            await self._functions[element.tag](element)
        except (KeyError, InternalServerError) as e:
            logger.exception(
                f"Internal protocols error {self._peername}. "
                f"Closing connection for protocols stability. Reason: {e!r}"
            )
            raise InternalServerError

    async def handle_iq(self, element: ET.Element):
        """
        Process the iq stanza with the PluginManager (PM) class

        :param element: The stanza in the ElementTree format
        """
        res = await self._pluginManager.feed(element)
        if res:
            self._transport.write(res)

    async def handle_msg(self, element: ET.Element):
        """
        Router the message to the client

        If the destination client is a user of a remote protocols,
        it will queue the message into the QueueMessage
        object and try to connect to the remote protocols

        :param element: the message in the ElementTree format
        """
        jid = JID(element.attrib.get("to"))

        # Local bound
        if "from" not in element.attrib:
            element.attrib["from"] = str(self._jid)

        if jid.domain in self._domains:
            await self.deliver_local_message(jid, element)

        # Remote protocols
        else:
            ns, tag = CN.break_down(element.tag)
            if ns == "jabber:client":
                CN.update_namespace("jabber:server", element)

            buffer = await self._connections.get_server_transport_host(jid.domain)
            if buffer:
                buffer.write(ET.tostring(element))
            else:
                await self._message_queue.put(
                    PendingMessageWrapper(
                        jid, ET.tostring(element), external_host=jid.domain
                    )
                )

    async def deliver_local_message(self, jid: JID, element: ET.Element):
        """
        Deliver a message to a local user, or keep it for later (message persistence)
        if none of the target resources is online.

        A full JID targets that resource; a bare JID targets the available resources
        with the highest priority (RFC 6121 §8.5.2.1).
        """
        if jid.resource:
            clients = await self._connections.get_transport_online(jid)
        else:
            clients = []
            for resource in self._presenceManager._message_resources(jid):
                clients += await self._connections.get_transport_online(
                    JID(user=jid.user, domain=jid.domain, resource=resource)
                )

        if clients:
            payload = ET.tostring(element)
            for client in clients:
                client.transport.write(payload)
        elif self._message_persistence:
            target = jid if jid.resource else JID(jid.bare())
            await self._message_queue.put(
                PendingMessageWrapper(jid=target, payload=ET.tostring(element))
            )

    async def handle_pre(self, element: ET.Element):
        """
        Handle the presences stanzas
        """
        res = await self._presenceManager.feed(self._jid, element)
        if res:
            self._transport.write(res)
